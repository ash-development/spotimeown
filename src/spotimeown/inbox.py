"""Inbox folder: drop purchased or promo files in, get them matched to Spotify, tagged and filed.

Each file becomes a job whose only candidate is that file. A file that matches is moved to
inbox/_done (the tagged copy goes to the library). A file that can't be matched stays put,
and the batch's ignored list or the job's reason says why.
"""

from __future__ import annotations

import logging
import re
import shutil
import time
from pathlib import Path

from .metadata.spotify import SpotifyError
from .models import Candidate, Status
from .net import NetworkError
from .tagger import AUDIO_EXTS, read_tags

log = logging.getLogger(__name__)

DONE_DIR = "_done"
SETTLE_S = 10  # skip files modified this recently: they may still be copying
_TRACK_NO = re.compile(r"^\s*(\d{1,3}[\s.\-_]+)+")  # "01 ", "1-02. ", "03 - "


def files(inbox: Path) -> list[Path]:
    """Audio files waiting in the inbox (any depth, except _done and hidden folders)."""
    if not inbox.exists():
        return []
    now = time.time()
    out = []
    for p in sorted(inbox.rglob("*")):
        rel = p.relative_to(inbox).parts
        if p.suffix.lower() not in AUDIO_EXTS or any(part.startswith((".", "_")) for part in rel):
            continue
        if not p.is_file() or now - p.stat().st_mtime < SETTLE_S:
            continue
        out.append(p)
    return out


def query_for(path: Path) -> str:
    """'Artist - Title' from the file's tags, else from its filename."""
    try:
        tags = read_tags(path)
    except Exception:
        tags = {}
    title, artists = tags.get("title"), tags.get("artists")
    if title and artists:
        return f"{', '.join(artists)} - {title}"
    name = _TRACK_NO.sub("", path.stem).replace("_", " ").strip()
    if title and title.lower() not in name.lower():
        name = f"{name} {title}"
    return name


def candidate(path: Path, meta) -> Candidate | None:
    """The inbox file as the job's one candidate. Tags fill in title/artist when present."""
    try:
        tags = read_tags(path)
    except Exception as e:
        log.warning("can't read %s: %s", path, e)
        return None
    if not tags:
        return None
    by_isrc = bool(meta.isrc and tags.get("isrc") == meta.isrc)
    return Candidate(
        source="local",
        id=str(path),
        url=path.as_uri(),
        title=tags.get("title") or _TRACK_NO.sub("", path.stem),
        artists=tags.get("artists") or [],
        channel=path.stem,  # filename counts for the artist check when the file has no tags
        album=tags.get("album") or "",
        duration_s=tags.get("duration_s"),
        official=True,
        found_by_isrc=by_isrc,
        isrc=meta.isrc if by_isrc else None,
    )


def _seen_key(p: Path) -> str:
    return f"inbox:{p.resolve()}"


def import_inbox(pipeline) -> int | None:
    """Queue a batch for every new inbox file. Returns the batch id, or None if nothing new."""
    inbox = pipeline.cfg.inbox
    # Each file is tried once. Renaming or replacing it (new path or mtime) tries it again.
    todo = [p for p in files(inbox) if pipeline.db.cache_get(_seen_key(p)) != p.stat().st_mtime]
    if not todo:
        return None
    tracks: list[tuple] = []
    ignored: list[str] = []
    claimed: dict[str, Path] = {}
    for p in todo:
        pipeline.db.cache_set(_seen_key(p), p.stat().st_mtime)
        name = p.relative_to(inbox)
        query = query_for(p)
        try:
            hit = pipeline.retry(lambda: pipeline.spotify.search_track(query))
        except (SpotifyError, NetworkError) as e:
            ignored.append(f"{name} (Spotify search failed: {e})")
            continue
        if not hit:
            ignored.append(f"{name} (no Spotify match for “{query}”; rename it 'Artist - Title' and it'll be retried)")
            continue
        tid = hit["id"]
        if tid in claimed:
            ignored.append(f"{name} (same song as {claimed[tid].relative_to(inbox)}; left in the inbox)")
            continue
        claimed[tid] = p
        tracks.append((tid, f"https://open.spotify.com/track/{tid}", str(name), str(p)))
    if not tracks and not ignored:
        return None
    return pipeline.db.create_batch(tracks, ignored, source="inbox")


def archive(inbox: Path, src: Path) -> None:
    """Move a handled inbox file into inbox/_done, keeping its subfolder."""
    try:
        rel = src.resolve().relative_to(inbox.resolve())
    except ValueError:
        return
    dest = inbox / DONE_DIR / rel
    dest.parent.mkdir(parents=True, exist_ok=True)
    n = 2
    while dest.exists():
        dest = dest.with_name(f"{src.stem} ({n}){src.suffix}")
        n += 1
    shutil.move(str(src), dest)


HANDLED = {Status.VERIFIED, Status.REVIEW, Status.ALREADY, Status.DUPLICATE}
