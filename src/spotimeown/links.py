"""Pull Spotify links out of pasted text, .txt files and report CSVs."""

from __future__ import annotations

import csv
import io
import re
from dataclasses import dataclass

import requests

from .models import Status

_URL_RE = re.compile(
    r"https?://open\.spotify\.com/(?:intl-[a-z]{2}(?:-[a-z]{2})?/)?(?:embed/)?"
    r"(track|album|playlist|artist)/([A-Za-z0-9]{22})"
)
_URI_RE = re.compile(r"spotify:(track|album|playlist|artist):([A-Za-z0-9]{22})")
_SHORT_RE = re.compile(r"https?://spotify\.link/[A-Za-z0-9]+")


@dataclass(frozen=True)
class SpotifyLink:
    kind: str  # track | album | playlist | artist
    id: str

    @property
    def url(self) -> str:
        return f"https://open.spotify.com/{self.kind}/{self.id}"


@dataclass
class Extracted:
    links: list[SpotifyLink]
    ignored: list[str]  # non-Spotify text and unsupported links, for the report


def resolve_short_link(url: str) -> str | None:
    try:
        r = requests.get(url, allow_redirects=True, timeout=15)
        return r.url
    except requests.RequestException:
        return None


def _parse(text: str) -> list[tuple[int, SpotifyLink | str]]:
    """Return (position, link-or-short-url) for every Spotify reference in text."""
    found: list[tuple[int, SpotifyLink | str]] = []
    for rx in (_URL_RE, _URI_RE):
        for m in rx.finditer(text):
            found.append((m.start(), SpotifyLink(m.group(1), m.group(2))))
    for m in _SHORT_RE.finditer(text):
        found.append((m.start(), m.group(0)))
    return sorted(found, key=lambda x: x[0])


def extract_links(text: str, resolve=resolve_short_link) -> Extracted:
    """Find every Spotify link in free text. Lines with no link are reported as ignored."""
    if _looks_like_report(text):
        return _extract_from_report(text)

    links: list[SpotifyLink] = []
    ignored: list[str] = []
    for line in text.splitlines():
        stripped = line.strip()
        if not stripped:
            continue
        hits = _parse(stripped)
        if not hits:
            ignored.append(stripped)
            continue
        for _, hit in hits:
            if isinstance(hit, str):
                target = resolve(hit)
                sub = _parse(target or "")
                if not sub or isinstance(sub[0][1], str):
                    ignored.append(f"{hit} (short link did not resolve)")
                    continue
                hit = sub[0][1]
            if hit.kind == "artist":
                ignored.append(f"{hit.url} (artist links not supported)")
                continue
            links.append(hit)
    return Extracted(links=links, ignored=ignored)


def _looks_like_report(text: str) -> bool:
    first = text.lstrip().split("\n", 1)[0].lower()
    return "spotify_url" in first and "status" in first


def _extract_from_report(text: str) -> Extracted:
    """A pasted-back report CSV: retry only failed and rejected rows."""
    links, ignored = [], []
    for row in csv.DictReader(io.StringIO(text.strip())):
        if row.get("status") not in Status.RETRYABLE:
            continue
        hits = _parse(row.get("spotify_url") or "")
        if hits and isinstance(hits[0][1], SpotifyLink):
            links.append(hits[0][1])
    return Extracted(links=links, ignored=ignored)
