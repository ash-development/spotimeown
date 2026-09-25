"""Hard filters, confidence score, and the final verified / review / rejected decision."""

from __future__ import annotations

from rapidfuzz import fuzz

from .config import MatchConfig
from .models import Candidate, Status, TrackMeta
from .textnorm import artist_in, clean_title, norm, version_words

# Fingerprint outcomes
FP_MATCH = "isrc_match"
FP_DIFFERENT = "different_song"
FP_NONE = "no_data"

ISRC_MIN_TITLE_SIMILARITY = 80


def _haystack(c: Candidate) -> str:
    return " ".join([*c.artists, c.channel])


def length_tolerance(meta: TrackMeta, cfg: MatchConfig) -> float:
    if meta.duration_s > 180:
        return max(cfg.length_tolerance_s, meta.duration_s * cfg.length_tolerance_pct / 100)
    return cfg.length_tolerance_s


def hard_filter(meta: TrackMeta, c: Candidate, cfg: MatchConfig) -> str | None:
    """Return the rejection reason, or None if the candidate passes."""
    if c.duration_s is None:
        return "unknown length"
    diff = abs(c.duration_s - meta.duration_s)
    if diff > length_tolerance(meta, cfg):
        return f"length off by {diff:.0f}s"

    if not any(artist_in(a, _haystack(c)) for a in meta.artists):
        return "artist mismatch"

    want, got = version_words(meta.title), version_words(c.title)
    for word in sorted(set(want) | set(got)):
        if want.get(word, 0) != got.get(word, 0):
            side = "candidate" if got.get(word, 0) > want.get(word, 0) else "Spotify"
            return f"version mismatch: '{word}' only on {side} side"
    return None


def title_similarity(meta: TrackMeta, c: Candidate) -> float:
    a = clean_title(meta.title)
    b = clean_title(c.title, meta.artists)
    return float(fuzz.token_sort_ratio(a, b))


def score(meta: TrackMeta, c: Candidate, cfg: MatchConfig) -> tuple[int, dict]:
    b: dict[str, int] = {}
    similarity = title_similarity(meta, c)
    # An ISRC search on an unindexed code returns unrelated songs, so the hit only counts if the title agrees.
    if c.found_by_isrc and similarity >= ISRC_MIN_TITLE_SIMILARITY:
        b["isrc"] = cfg.isrc_points

    hay = _haystack(c)
    present = [artist_in(a, hay) for a in meta.artists]
    if all(present):
        b["artist"] = cfg.artist_points
    elif present[0]:
        b["artist"] = cfg.artist_points // 2  # primary present, a featured artist missing

    b["title"] = round(cfg.title_points * similarity / 100)

    if c.duration_s is not None and abs(c.duration_s - meta.duration_s) <= 2:
        b["length"] = cfg.length_points
    if c.official:
        b["official"] = cfg.official_points
    if c.album and meta.album and fuzz.token_sort_ratio(norm(c.album), norm(meta.album)) >= 90:
        b["album"] = cfg.album_points
    return min(100, sum(b.values())), b


def rank(meta: TrackMeta, candidates: list[Candidate], cfg: MatchConfig) -> list[Candidate]:
    """Filter and score in place. Returns passing candidates, best first."""
    passing = []
    for c in candidates:
        c.rejected = hard_filter(meta, c, cfg)
        if c.rejected:
            continue
        c.score, c.breakdown = score(meta, c, cfg)
        passing.append(c)
    # Prefer higher score; break ties toward better sources.
    order = {"local": 0, "ytmusic": 1, "youtube": 2}
    passing.sort(key=lambda c: (-c.score, order.get(c.source, 3)))
    return passing


def decide(c: Candidate, fp: str, cfg: MatchConfig) -> tuple[str, str]:
    """Final outcome for a downloaded candidate. Returns (status, reason)."""
    if fp == FP_DIFFERENT:
        return Status.REJECTED, "fingerprint says different recording"
    if c.source == "youtube":
        # Plain YouTube is never auto-verified, whatever the evidence.
        if fp == FP_MATCH or c.score >= cfg.review_threshold:
            return Status.REVIEW, "plain YouTube source"
        return Status.REJECTED, f"score {c.score} below {cfg.review_threshold}"
    if fp == FP_MATCH:
        return Status.VERIFIED, "fingerprint ISRC match"
    if c.source == "local" and c.isrc:
        return Status.VERIFIED, "local file ISRC match"
    if c.score >= cfg.verify_threshold:
        return Status.VERIFIED, f"score {c.score}"
    if c.score >= cfg.review_threshold:
        return Status.REVIEW, f"score {c.score} below {cfg.verify_threshold}"
    return Status.REJECTED, f"score {c.score} below {cfg.review_threshold}"
