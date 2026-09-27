"""YouTube Music via ytmusicapi: structured artist/album/length, and a flag for official Topic uploads."""

from __future__ import annotations

import threading
from pathlib import Path

import requests
from ytmusicapi import YTMusic
from ytmusicapi.exceptions import YTMusicServerError

from ..models import Candidate, TrackMeta
from ..net import NetworkError
from .base import Source
from .ytdl import download

ISRC_TRUSTED_RESULTS = 1  # ISRC search pads with unrelated songs after the real hit


class YTMusicSource(Source):
    name = "ytmusic"

    def __init__(self, auth: dict | None = None):
        self.auth = auth or {}
        self._local = threading.local()  # YTMusic keeps a requests session; one per thread

    @property
    def yt(self) -> YTMusic:
        if not hasattr(self._local, "yt"):
            self._local.yt = YTMusic()
        return self._local.yt

    def _search(self, query: str, filter: str, limit: int) -> list[dict]:
        try:
            return self.yt.search(query, filter=filter, limit=limit) or []
        except requests.RequestException as e:
            raise NetworkError(f"YouTube Music search: {e}") from e
        except YTMusicServerError as e:
            # YouTube answers some queries (e.g. ISRCs it doesn't index) with a 400; that means "no results".
            if "HTTP 5" in str(e) or "HTTP 429" in str(e):
                raise NetworkError(f"YouTube Music search: {e}") from e
            return []

    def search(self, meta: TrackMeta, limit: int) -> list[Candidate]:
        out: list[Candidate] = []
        seen: set[str] = set()
        if meta.isrc:
            for i, r in enumerate(self._search(meta.isrc, "songs", limit)):
                c = _to_candidate(r, found_by_isrc=i < ISRC_TRUSTED_RESULTS)
                if c and c.id not in seen:
                    seen.add(c.id)
                    out.append(c)
        # Always run the text search too: an ISRC YouTube doesn't index returns unrelated songs, not nothing.
        query = f"{' '.join(meta.artists[:2])} {meta.title}"
        for filt in ("songs", "videos"):
            for r in self._search(query, filt, limit)[:limit]:
                c = _to_candidate(r)
                if c and c.id not in seen:
                    seen.add(c.id)
                    out.append(c)
        return out

    def fetch(self, c: Candidate, dest_dir: Path, fmt: str) -> Path:
        return download(c.url, dest_dir, fmt, self.auth)


def _to_candidate(r: dict, found_by_isrc: bool = False) -> Candidate | None:
    vid = r.get("videoId")
    if not vid:
        return None
    artists = [a["name"] for a in r.get("artists") or [] if a.get("name")]
    # "songs" results are the label-distributed Topic uploads; a video only counts if it is the ATV (art track) upload.
    official = r.get("resultType") == "song" or r.get("videoType") == "MUSIC_VIDEO_TYPE_ATV"
    return Candidate(
        source="ytmusic",
        id=vid,
        url=f"https://music.youtube.com/watch?v={vid}",
        title=r.get("title") or "",
        artists=artists,
        album=(r.get("album") or {}).get("name"),
        duration_s=r.get("duration_seconds"),
        official=official,
        found_by_isrc=found_by_isrc,
    )
