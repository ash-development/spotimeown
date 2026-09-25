"""Fill tags Spotify no longer provides, looked up by ISRC: Deezer first, then MusicBrainz."""

from __future__ import annotations

import logging

from rapidfuzz import fuzz

from ..db import DB
from ..models import TrackMeta
from ..net import Throttle, get_json
from ..textnorm import artist_in, clean_title

log = logging.getLogger(__name__)

DEEZER = "https://api.deezer.com"
MB = "https://musicbrainz.org/ws/2"
_mb_throttle = Throttle(1.1)


class Deezer:
    def __init__(self, db: DB):
        self.db = db

    def _get(self, path: str, params: dict | None = None) -> dict:
        key = f"dz:{path}:{sorted((params or {}).items())}"
        data = self.db.cached(key, lambda: get_json(f"{DEEZER}/{path}", params))
        return {} if not data or "error" in data else data

    def track_by_isrc(self, isrc: str) -> dict:
        return self._get(f"track/isrc:{isrc}")

    def album(self, album_id: int) -> dict:
        return self._get(f"album/{album_id}")

    def find_isrc(self, meta: TrackMeta) -> str | None:
        """ISRC fallback: search Deezer and accept only a tight artist/title/length match."""
        q = f'artist:"{meta.artists[0]}" track:"{meta.title}"'
        for hit in self._get("search", {"q": q}).get("data", [])[:10]:
            if abs(hit.get("duration", 0) - meta.duration_s) > 2:
                continue
            if not artist_in(meta.artists[0], hit.get("artist", {}).get("name", "")):
                continue
            if fuzz.ratio(clean_title(meta.title), clean_title(hit.get("title", ""))) < 90:
                continue
            isrc = self._get(f"track/{hit['id']}").get("isrc")
            if isrc:
                return isrc.upper()
        return None


class MusicBrainz:
    def __init__(self, db: DB):
        self.db = db

    def _get(self, path: str, params: dict) -> dict:
        def fetch():
            _mb_throttle.wait()
            return get_json(f"{MB}/{path}", {**params, "fmt": "json"})

        return self.db.cached(f"mb:{path}:{sorted(params.items())}", fetch) or {}

    def recordings_by_isrc(self, isrc: str) -> list[dict]:
        return self._get(f"isrc/{isrc}", {"inc": "releases+tags+genres"}).get("recordings", [])

    def recording_isrcs(self, recording_id: str) -> list[str]:
        return [i.upper() for i in self._get(f"recording/{recording_id}", {"inc": "isrcs"}).get("isrcs", [])]

    def release_label(self, release_id: str) -> str | None:
        for li in self._get(f"release/{release_id}", {"inc": "labels"}).get("label-info", []):
            if (li.get("label") or {}).get("name"):
                return li["label"]["name"]
        return None


def enrich(meta: TrackMeta, deezer: Deezer, mb: MusicBrainz) -> TrackMeta:
    """Fill ISRC, label, genre and a hi-res cover fallback in place. Never raises on lookup gaps."""
    try:
        if not meta.isrc:
            meta.isrc = deezer.find_isrc(meta)
        if not meta.isrc:
            return meta

        dz = deezer.track_by_isrc(meta.isrc)
        if dz:
            dz_album = dz.get("album") or {}
            meta.cover_url_fallback = dz_album.get("cover_xl")
            if dz_album.get("id") and not (meta.label and meta.genre):
                full = deezer.album(dz_album["id"])
                meta.label = meta.label or full.get("label") or None
                genres = [g["name"] for g in (full.get("genres") or {}).get("data", [])]
                meta.genre = meta.genre or (genres[0] if genres else None)

        if not (meta.label and meta.genre):
            recs = mb.recordings_by_isrc(meta.isrc)
            if recs:
                rec = recs[0]
                tags = sorted(rec.get("genres") or rec.get("tags") or [], key=lambda t: -t.get("count", 0))
                if not meta.genre and tags:
                    meta.genre = tags[0]["name"].title()
                if not meta.label and rec.get("releases"):
                    meta.label = mb.release_label(rec["releases"][0]["id"])
    except Exception as e:  # enrichment is best-effort; Spotify tags still get written
        log.warning("enrichment failed for %s: %s", meta.spotify_id, e)
    return meta
