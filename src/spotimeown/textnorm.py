"""Text normalization shared by the hard filters and the scorer."""

from __future__ import annotations

import re
import unicodedata

VERSION_WORDS = (
    "live", "remix", "acoustic", "cover", "karaoke", "instrumental", "sped up",
    "slowed", "nightcore", "8d", "demo", "edit", "version",
)

# Bracketed credits go with _BRACKETS_RE; this catches a trailing unbracketed "feat. X".
_FEAT_RE = re.compile(r"\s+(feat\.?|ft\.?|featuring)\s.*$", re.I)
_BRACKETS_RE = re.compile(r"\s*[\(\[][^\)\]]*[\)\]]")


def strip_accents(s: str) -> str:
    return "".join(c for c in unicodedata.normalize("NFKD", s) if not unicodedata.combining(c))


def norm(s: str) -> str:
    """Lowercase, accents stripped, punctuation and the word "the" removed."""
    s = strip_accents(s).lower().replace("&", " and ")
    s = re.sub(r"[^\w\s]", "", s)
    return " ".join(w for w in s.split() if w != "the")


def artist_in(artist: str, haystack: str) -> bool:
    """True if the normalized artist appears as whole words in the haystack.

    Falls back to a space-insensitive check for longer names, so "blink-182"
    matches "blink 182" and "Taylor Swift" matches "TaylorSwiftVEVO".
    """
    a, h = norm(artist), norm(haystack)
    if not a:
        return False
    if re.search(rf"(?<!\w){re.escape(a)}(?!\w)", h):
        return True
    ac, hc = a.replace(" ", ""), h.replace(" ", "")
    return len(ac) >= 5 and ac in hc


def version_words(title: str) -> dict[str, int]:
    t = strip_accents(title).lower().replace("-", " ").replace("_", " ")
    t = re.sub(r"\s+", " ", t)
    counts = {}
    for w in VERSION_WORDS:
        n = len(re.findall(rf"(?<!\w){re.escape(w)}(?!\w)", t))
        if n:
            counts[w] = n
    return counts


def clean_title(title: str, artists: list[str] | None = None) -> str:
    """Strip feat. credits, bracketed parts and a leading "Artist - " prefix."""
    t = _BRACKETS_RE.sub("", title)
    t = _FEAT_RE.sub("", t)
    if artists and " - " in t:
        left, right = t.split(" - ", 1)
        if any(artist_in(a, left) for a in artists):
            t = right
    return norm(t)
