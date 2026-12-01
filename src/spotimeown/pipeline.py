"""One job, start to finish: metadata, search, filter/score, download, fingerprint, tag, file."""

from __future__ import annotations

import logging
import shutil
import subprocess
from pathlib import Path

from . import fingerprint, inbox, podcast
from .config import Config
from .db import DB
from .metadata.enrich import Deezer, MusicBrainz, enrich
from .metadata.spotify import SpotifyError, SpotifyMeta
from .models import Candidate, Status, TrackMeta
from .naming import output_path, unique
from .net import NetworkError, session, with_retries
from .sources import Source, build_sources
from .sources.ytdl import AGE_FIX, AgeRestrictedError, BotCheckError, UnavailableError, auth_opts, download
from .tagger import AUDIO_EXTS, read_tags, write_tags
from .verify import FP_DIFFERENT, decide, rank

log = logging.getLogger(__name__)

KEEP_CANDIDATES = 6  # stored per job for the review screen (chosen + top 5 alternatives)


class Pipeline:
    def __init__(self, cfg: Config, db: DB, spotify: SpotifyMeta | None = None, sources: list[Source] | None = None):
        self.cfg = cfg
        self.db = db
        self._spotify = spotify
        self.sources = sources if sources is not None else build_sources(cfg)
        self.by_name = {s.name: s for s in self.sources}
        self.deezer = Deezer(db)
        self.mb = MusicBrainz(db)

    @property
    def spotify(self) -> SpotifyMeta:
        if self._spotify is None:
            self._spotify = SpotifyMeta(self.cfg, self.db)
        return self._spotify

    def retry(self, fn):
        return with_retries(fn, retries=self.cfg.network_retries)

    # --- entry point -------------------------------------------------------

    def run_job(self, job: dict) -> str:
        work = self.cfg.work_dir / f"job-{job['id']}"
        work.mkdir(parents=True, exist_ok=True)
        try:
            status, fields = self._run(job, work)
        except (NetworkError, BotCheckError, SpotifyError) as e:
            status, fields = Status.FAILED, {"reason": str(e)[:500]}
        except Exception as e:  # keep the batch going; the report carries the error
            log.exception("job %s crashed", job["id"])
            status, fields = Status.FAILED, {"reason": f"{type(e).__name__}: {e}"[:500]}
        finally:
            shutil.rmtree(work, ignore_errors=True)
        self.db.update_job(job["id"], status=status, stage=None, **fields)
        return status

    def _stage(self, job: dict, stage: str) -> None:
        self.db.update_job(job["id"], stage=stage)

    def _run(self, job: dict, work: Path) -> tuple[str, dict]:
        self._stage(job, "metadata")
        is_episode = "/episode/" in job["spotify_url"]
        meta = job.get("meta") and TrackMeta.from_dict(job["meta"])
        if not meta and is_episode:
            meta = self.retry(lambda: self.spotify.episode(job["spotify_id"]))
        elif not meta:
            meta = self.retry(lambda: self.spotify.track(job["spotify_id"]))
            enrich(meta, self.deezer, self.mb)
        self.db.update_job(
            job["id"], meta=meta.to_dict(), title=meta.title, artist=", ".join(meta.artists), isrc=meta.isrc
        )

        if meta.isrc:
            dup = self.db.claim_isrc(job, meta.isrc)
            if dup:
                if job.get("source_file") and Path(job["source_file"]).exists():
                    inbox.archive(self.cfg.inbox, Path(job["source_file"]))
                return Status.DUPLICATE, {"reason": f"same ISRC as job {dup}"}
            have = self.db.library_path(meta.isrc)
            if have:
                if job.get("source_file") and Path(job["source_file"]).exists():
                    inbox.archive(self.cfg.inbox, Path(job["source_file"]))
                return Status.ALREADY, {"path": have, "reason": "same ISRC already in library"}

        if is_episode:
            return self._run_episode(job, meta, work)
        if job.get("source_file"):
            return self._run_inbox(job, meta, work)

        self._stage(job, "searching")
        ranked, rejected = self._search(meta)
        kept = ranked[:KEEP_CANDIDATES]
        self.db.update_job(job["id"], candidates=[c.to_dict() for c in kept])
        if not ranked:
            return Status.REJECTED, {"reason": _summarize_rejections(rejected)}

        return self._try_candidates(job, meta, ranked[: self.cfg.match.candidates_to_try], work)

    def _run_episode(self, job: dict, meta: TrackMeta, work: Path) -> tuple[str, dict]:
        """Podcast episode: the publisher's own file from the show's RSS feed. No YouTube, no fingerprint."""
        self._stage(job, "finding podcast feed")
        try:
            url, confident, why = self.retry(lambda: podcast.find_audio(meta, self.db))
        except podcast.PodcastError as e:
            return Status.REJECTED, {"reason": str(e)}
        self._stage(job, "downloading (podcast feed)")
        try:
            raw = self.retry(lambda: podcast.download(url, work / "episode.audio"))
        except podcast.PodcastError as e:
            return Status.FAILED, {"reason": str(e)}
        ext = _sniff_ext(raw)
        src = raw.rename(raw.with_suffix(ext))
        c = Candidate(source="podcast", id=str(src), url=url, title=meta.title, artists=meta.artists, official=True)
        path = _COPY.fetch(c, work / "out", self.cfg.format)
        status = Status.VERIFIED if confident else Status.REVIEW
        status_out, fields = self._finish(job, meta, c, path, status, why)
        return status_out, {**fields, "score": None}

    def _run_inbox(self, job: dict, meta: TrackMeta, work: Path) -> tuple[str, dict]:
        """An inbox file: the only candidate is the file itself. Never searches or downloads."""
        src = Path(job["source_file"])
        if not src.exists():
            return Status.FAILED, {"reason": f"inbox file is gone: {src.name}"}
        c = inbox.candidate(src, meta)
        if c is None:
            return Status.REJECTED, {"reason": f"can't read audio from {src.name}"}
        if not rank(meta, [c], self.cfg.match):
            return Status.REJECTED, {"reason": f"{src.name} doesn't match {meta.title}: {c.rejected}"}
        self.db.update_job(job["id"], candidates=[c.to_dict()])

        self._stage(job, "fingerprinting")
        path = _COPY.fetch(c, work, self.cfg.format)
        fp, detail = self.retry(lambda: fingerprint.check(path, meta, self.cfg, self.mb))
        status, why = decide(c, fp, self.cfg.match)
        if status == Status.REJECTED and fp != FP_DIFFERENT:
            # Someone chose this file on purpose, so a low score means "check it", not "throw it out".
            status, why = Status.REVIEW, f"inbox file, {why}"
        if status == Status.REJECTED:
            path.unlink(missing_ok=True)
            return status, {"reason": f"{src.name}: {detail or why}"}
        out = self._finish(job, meta, c, path, status, why)
        inbox.archive(self.cfg.inbox, src)
        return out

    def _search(self, meta: TrackMeta) -> tuple[list[Candidate], list[Candidate]]:
        """Search sources in priority order; stop once one yields a reviewable candidate."""
        passing: list[Candidate] = []
        seen: list[Candidate] = []
        for src in self.sources:
            found = self.retry(lambda: src.search(meta, self.cfg.match.max_search_results))
            seen += found
            passing += rank(meta, found, self.cfg.match)
            if passing and max(c.score for c in passing) >= self.cfg.match.review_threshold:
                break
        order = {"local": 0, "ytmusic": 1, "youtube": 2}
        passing.sort(key=lambda c: (-c.score, order.get(c.source, 3)))
        return passing, [c for c in seen if c.rejected]

    def _try_candidates(self, job: dict, meta: TrackMeta, cands: list[Candidate], work: Path) -> tuple[str, dict]:
        fp_off = fingerprint.available(self.cfg)
        reasons: list[str] = []
        fallback: tuple[Candidate, Path, str] | None = None  # best needs-review file so far
        age_blocked = False

        for c in cands:
            if fp_off and c.score < self.cfg.match.review_threshold and not c.isrc:
                reasons.append(f"{c.url}: score {c.score}, no fingerprint to rescue it")
                continue
            self._stage(job, f"downloading ({c.source})")
            try:
                path = self.retry(lambda: self.by_name[c.source].fetch(c, work, self.cfg.format))
            except (AgeRestrictedError, UnavailableError) as e:
                # One bad upload shouldn't sink the track: note it and try the next candidate.
                age_blocked = age_blocked or isinstance(e, AgeRestrictedError)
                reasons.append(f"{c.url}: {'age-restricted' if isinstance(e, AgeRestrictedError) else e}")
                continue

            self._stage(job, "fingerprinting")
            fp, detail = self.retry(lambda: fingerprint.check(path, meta, self.cfg, self.mb))
            status, why = decide(c, fp, self.cfg.match)
            log.info("job %s candidate %s: %s (%s; %s)", job["id"], c.url, status, why, detail)

            if status == Status.VERIFIED:
                if fallback:
                    fallback[1].unlink(missing_ok=True)
                return self._finish(job, meta, c, path, status, why)
            if status == Status.REVIEW and fallback is None:
                fallback = (c, path, why)
                continue
            if fp == FP_DIFFERENT:
                why = detail
            elif detail:
                why = f"{why} ({detail})"
            reasons.append(f"{c.url}: {why}")
            if not (fallback and fallback[1] == path):
                path.unlink(missing_ok=True)

        if fallback:
            c, path, why = fallback
            return self._finish(job, meta, c, path, Status.REVIEW, why)
        if age_blocked:
            # Not a matching problem: signing in fixes it, so it's a retryable failure.
            return Status.FAILED, {"reason": AGE_FIX}
        return Status.REJECTED, {"reason": "; ".join(reasons)[:500] or "no candidate downloaded"}

    # --- writing files -----------------------------------------------------

    def _cover(self, meta: TrackMeta) -> bytes | None:
        for url in (meta.cover_url, meta.cover_url_fallback):
            if not url:
                continue
            try:
                r = session.get(url, timeout=20)
                if r.ok and r.content:
                    return r.content
            except Exception as e:
                log.warning("cover download failed %s: %s", url, e)
        return None

    def _finish(self, job: dict, meta: TrackMeta, c: Candidate, path: Path, status: str, why: str) -> tuple[str, dict]:
        self._stage(job, "tagging")
        cover = self._cover(meta)
        write_tags(path, meta, cover, status)
        dest = self.place(path, meta, status, cover)
        return status, {"path": str(dest), "score": c.score, "source_url": c.url, "reason": why}

    def place(self, path: Path, meta: TrackMeta, status: str, cover: bytes | None = None) -> Path:
        root = self.cfg.library if status == Status.VERIFIED else self.cfg.review
        dest = unique(output_path(root, meta, self.cfg.template, self.cfg.singles_template, path.suffix))
        dest.parent.mkdir(parents=True, exist_ok=True)
        shutil.move(str(path), dest)
        if status == Status.VERIFIED:
            if meta.isrc:
                self.db.add_to_library(meta.isrc, str(dest))
            if cover and self.cfg.write_cover_jpg and not meta.is_single:
                jpg = dest.parent / "cover.jpg"
                if not jpg.exists():
                    jpg.write_bytes(cover)
        return dest

    # --- review actions ----------------------------------------------------

    def approve(self, job: dict) -> Path:
        """Move a needs-review file into the library."""
        meta = TrackMeta.from_dict(job["meta"])
        src = Path(job["path"])
        cover = self._cover(meta)
        write_tags(src, meta, cover, Status.VERIFIED)
        dest = self.place(src, meta, Status.VERIFIED, cover)
        self.db.update_job(job["id"], status=Status.VERIFIED, path=str(dest), reason="approved in review")
        return dest

    def reject(self, job: dict) -> None:
        if job.get("path"):
            Path(job["path"]).unlink(missing_ok=True)
        self.db.update_job(job["id"], status=Status.REJECTED, path=None, reason="rejected in review")

    def override(self, job: dict, url: str) -> str:
        """Use a link the user picked (an alternative or their own paste)."""
        meta = TrackMeta.from_dict(job["meta"])
        work = self.cfg.work_dir / f"job-{job['id']}-manual"
        work.mkdir(parents=True, exist_ok=True)
        try:
            auth = auth_opts(self.cfg.ytdlp_cookies, self.cfg.ytdlp_cookies_browser)
            path = self.retry(lambda: download(url, work, self.cfg.format, auth))
            fp, detail = self.retry(lambda: fingerprint.check(path, meta, self.cfg, self.mb))
            # The user's choice counts as verification unless the fingerprint says it's another song.
            status = Status.REVIEW if fp == FP_DIFFERENT else Status.VERIFIED
            reason = f"manual pick; {detail}" if fp == FP_DIFFERENT else "manual pick"
            cover = self._cover(meta)
            write_tags(path, meta, cover, status)
            if job.get("path"):
                Path(job["path"]).unlink(missing_ok=True)
            dest = self.place(path, meta, status, cover)
            self.db.update_job(job["id"], status=status, path=str(dest), source_url=url, reason=reason, score=None)
            return status
        finally:
            shutil.rmtree(work, ignore_errors=True)

    # --- library index -----------------------------------------------------

    def index_library(self) -> int:
        """Record ISRCs of files already in the library so they are skipped as 'already have'."""
        known = self.db.library_paths()
        added = 0
        review = self.cfg.review.resolve()
        for p in self.cfg.library.rglob("*"):
            if p.suffix.lower() not in AUDIO_EXTS or str(p) in known or review in p.resolve().parents:
                continue
            try:
                isrc = read_tags(p).get("isrc")
            except Exception:
                continue
            if isrc:
                self.db.add_to_library(isrc, str(p))
                added += 1
        return added


_ENCODE = {
    "mp3": ["-c:a", "libmp3lame", "-q:a", "0"],  # V0, same as YouTube downloads
    "m4a": ["-c:a", "aac", "-b:a", "256k"],
    "opus": ["-c:a", "libopus", "-b:a", "160k"],
}
_UNTAGGABLE = {".wav", ".aiff", ".aif", ".aac"}


class _Copy:
    """Copies an inbox file into the work folder; the original moves to inbox/_done once it's filed.

    MP3 output (NexGen) converts anything that isn't MP3 already. Other formats keep the file as is
    unless it's a type that can't hold tags (WAV, AIFF, raw AAC).
    """

    def fetch(self, c: Candidate, dest_dir: Path, fmt: str) -> Path:
        dest_dir.mkdir(parents=True, exist_ok=True)
        src = Path(c.id)
        ext = src.suffix.lower()
        if ext == f".{fmt}" or (fmt != "mp3" and ext not in _UNTAGGABLE):
            dest = dest_dir / f"inbox{ext}"
            shutil.copy2(src, dest)
            return dest
        dest = dest_dir / f"inbox.{fmt}"
        subprocess.run(
            ["ffmpeg", "-nostdin", "-loglevel", "error", "-y", "-i", str(src), "-vn", "-map_metadata", "-1",
             *_ENCODE[fmt], str(dest)],
            check=True,
        )
        return dest


_COPY = _Copy()


def _sniff_ext(path: Path) -> str:
    """Podcast enclosures are nearly always MP3; check the bytes rather than trust the URL."""
    head = path.read_bytes()[:12]
    if head[:3] == b"ID3" or head[:2] in (b"\xff\xfb", b"\xff\xf3", b"\xff\xf2"):
        return ".mp3"
    if head[4:8] == b"ftyp":
        return ".m4a"
    if head[:4] == b"OggS":
        return ".ogg"
    return ".mp3"


def _summarize_rejections(rejected: list[Candidate]) -> str:
    if not rejected:
        return "no search results"
    counts: dict[str, int] = {}
    for c in rejected:
        key = c.rejected
        counts[key] = counts.get(key, 0) + 1
    top = sorted(counts.items(), key=lambda kv: -kv[1])[:3]
    return "no candidate passed filters: " + ", ".join(f"{k} (x{n})" if n > 1 else k for k, n in top)
