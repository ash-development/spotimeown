"""Chromaprint + AcoustID: prove a downloaded file is the recording Spotify means."""

from __future__ import annotations

import logging
import shutil
from pathlib import Path

import acoustid
from rapidfuzz import fuzz

from .config import Config
from .metadata.enrich import MusicBrainz
from .models import TrackMeta
from .net import NetworkError
from .textnorm import artist_in, clean_title
from .verify import FP_DIFFERENT, FP_MATCH, FP_NONE

log = logging.getLogger(__name__)

MAX_RECORDINGS = 8  # MusicBrainz lookups per file (1/s rate limit)


def available(cfg: Config) -> str | None:
    """None if fingerprinting can run, otherwise the reason it can't."""
    if not cfg.match.fingerprint:
        return "disabled in config"
    if not cfg.acoustid_api_key:
        return "ACOUSTID_API_KEY not set"
    if not shutil.which("fpcalc"):
        return "fpcalc not installed (brew install chromaprint)"
    return None


def check(path: Path, meta: TrackMeta, cfg: Config, mb: MusicBrainz) -> tuple[str, str]:
    """Return (FP_MATCH | FP_DIFFERENT | FP_NONE, detail)."""
    why_not = available(cfg)
    if why_not:
        return FP_NONE, why_not
    try:
        duration, fp = acoustid.fingerprint_file(str(path))
        resp = acoustid.lookup(cfg.acoustid_api_key, fp, duration, meta="recordings")
    except acoustid.WebServiceError as e:
        raise NetworkError(f"AcoustID: {e}") from e
    except acoustid.FingerprintGenerationError as e:
        return FP_NONE, f"fpcalc failed: {e}"

    if resp.get("status") != "ok":
        err = (resp.get("error") or {}).get("message", "unknown error")
        log.warning("AcoustID lookup failed: %s", err)
        return FP_NONE, f"AcoustID error: {err}"

    results = sorted(
        (r for r in resp.get("results", []) if r.get("score", 0) >= cfg.match.fingerprint_min_score),
        key=lambda r: -r["score"],
    )
    if not results:
        return FP_NONE, "no AcoustID match"

    # 1) Any matched recording carrying Spotify's ISRC proves it.
    if meta.isrc:
        checked = 0
        for r in results:
            for rec in r.get("recordings", []):
                if checked >= MAX_RECORDINGS:
                    break
                checked += 1
                if meta.isrc in mb.recording_isrcs(rec["id"]):
                    return FP_MATCH, f"AcoustID {r['score']:.2f} -> MusicBrainz {rec['id']}"

    # 2) A confident match to a different song by a different artist disproves it.
    top = results[0]
    recs = [x for x in top.get("recordings", []) if x.get("title")]
    if top["score"] >= cfg.match.fingerprint_confident and recs:
        def same_song(rec: dict) -> bool:
            names = " ".join(a.get("name", "") for a in rec.get("artists", []))
            title_ok = fuzz.token_sort_ratio(clean_title(rec["title"]), clean_title(meta.title)) >= 70
            return title_ok or any(artist_in(a, names) for a in meta.artists)

        if not any(same_song(r) for r in recs):
            rec = recs[0]
            who = ", ".join(a.get("name", "") for a in rec.get("artists", []))
            return FP_DIFFERENT, f"fingerprint is '{rec['title']}' by {who}"

    return FP_NONE, "AcoustID match without Spotify's ISRC"


def check_key(key: str) -> str | None:
    """None if AcoustID accepts the key, otherwise its error message."""
    try:
        resp = acoustid.lookup(key, "AQAAAA", 1, meta="recordings")  # dummy print: only the key is judged
    except acoustid.WebServiceError as e:
        return str(e)
    err = (resp.get("error") or {}).get("message", "")
    return err if "api key" in err.lower() else None
