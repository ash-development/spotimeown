"""Spotify Web API (2026 Dev Mode): one request per track, every response cached."""

from __future__ import annotations

import requests
import spotipy
from rapidfuzz import fuzz
from spotipy.oauth2 import SpotifyClientCredentials, SpotifyOAuth

from ..config import Config
from ..db import DB
from ..models import TrackMeta
from ..net import NetworkError
from ..textnorm import clean_title, norm, version_words

SCOPES = "playlist-read-private playlist-read-collaborative"
TRACK_CACHE_AGE = 30 * 86400  # tags rarely change; re-runs shouldn't burn requests


class SpotifyError(Exception):
    """Non-retryable Spotify problem (bad ID, no access to playlist, missing credentials)."""


class SpotifyMeta:
    def __init__(self, cfg: Config, db: DB):
        if not (cfg.spotify_client_id and cfg.spotify_client_secret):
            raise SpotifyError("SPOTIFY_CLIENT_ID / SPOTIFY_CLIENT_SECRET missing from .env")
        if cfg.spotify_redirect_uri:
            auth = SpotifyOAuth(
                client_id=cfg.spotify_client_id,
                client_secret=cfg.spotify_client_secret,
                redirect_uri=cfg.spotify_redirect_uri,
                scope=SCOPES,
                cache_handler=spotipy.CacheFileHandler(cache_path=str(cfg.data / ".spotify-token")),
            )
        else:
            auth = SpotifyClientCredentials(cfg.spotify_client_id, cfg.spotify_client_secret)
        # English names where Spotify has them ("IU - Good day", not "아이유 - 좋은 날"), whatever the account's locale.
        self.sp = spotipy.Spotify(auth_manager=auth, retries=0, requests_timeout=20, language="en")
        self.db = db

    def _get(self, path: str, params: dict | None = None) -> dict:
        try:
            return self.sp._get(path, **(params or {}))
        except spotipy.SpotifyException as e:
            if e.http_status == 429 or e.http_status >= 500:
                raise NetworkError(f"Spotify {path}: HTTP {e.http_status}") from e
            raise SpotifyError(f"Spotify {path}: HTTP {e.http_status} {e.msg}") from e
        except requests.RequestException as e:
            raise NetworkError(f"Spotify {path}: {e}") from e

    def _cached(self, key: str, path: str, params: dict | None = None, max_age=TRACK_CACHE_AGE) -> dict:
        return self.db.cached(key, lambda: self._get(path, params), max_age=max_age)

    def track(self, track_id: str) -> TrackMeta:
        t = self._cached(f"sp:track:{track_id}", f"tracks/{track_id}")
        album = self._cached(f"sp:album:{t['album']['id']}", f"albums/{t['album']['id']}")
        return to_meta(t, album)

    def album_track_ids(self, album_id: str) -> list[str]:
        ids, path = [], f"albums/{album_id}/tracks?limit=50"
        while path:
            page = self._cached(f"sp:page:{path}", path, max_age=86400)
            ids += [it["id"] for it in page.get("items", []) if it and it.get("id")]
            path = _next_path(page.get("next"))
        return ids

    def search_track(self, query: str) -> dict | None:
        """Best Spotify track for a typed song name, or None if nothing matches confidently."""
        res = self._cached(f"sp:search:{query.lower()}", "search", {"q": query, "type": "track", "limit": 10})
        return pick_search_result(query, (res.get("tracks") or {}).get("items") or [])

    def episode(self, episode_id: str) -> TrackMeta:
        e = self._cached(f"sp:episode:{episode_id}", f"episodes/{episode_id}", {"market": "US"})
        return episode_meta(e)

    def playlist_track_ids(self, playlist_id: str) -> list[str]:
        return self.playlist_items(playlist_id)[0]

    def playlist_items(self, playlist_id: str) -> tuple[list[str], list[str]]:
        """Song IDs and podcast episode IDs in a playlist, in playlist order.

        Needs user login; Spotify only returns items for playlists you own or collaborate on.
        """
        ids, episodes, path = [], [], f"playlists/{playlist_id}/items?limit=50"
        while path:
            page = self._cached(f"sp:page:{path}", path, max_age=3600)
            for it in page.get("items", []):
                track = (it or {}).get("item") or (it or {}).get("track")  # renamed in 2026
                if track and track.get("type") == "episode" and track.get("id"):
                    episodes.append(track["id"])
                elif track and track.get("type") == "track" and track.get("id") and not track.get("is_local"):
                    ids.append(track["id"])
            path = _next_path(page.get("next"))
        if not ids and not episodes:
            raise SpotifyError(
                "playlist returned no tracks: Spotify only shares playlists you own or collaborate on. "
                "Save a copy to your account, and set SPOTIFY_REDIRECT_URI to log in."
            )
        return ids, episodes


_FILLER = {"by", "feat", "ft", "featuring", "with", "x", "and"}
TITLE_COVERAGE_MIN = 0.75  # share of the result's title words that must appear in what was typed


def _word_match(a: str, b: str) -> bool:
    return a == b or (min(len(a), len(b)) >= 4 and fuzz.ratio(a, b) >= 80)  # typo-tolerant for longer words


def _covered(words: list[str], pool: list[str]) -> float:
    return sum(any(_word_match(w, p) for p in pool) for w in words) / len(words) if words else 0.0


def pick_search_result(query: str, items: list[dict]) -> dict | None:
    """First result (Spotify's relevance order) that matches the typed words both ways, without a
    version the user didn't ask for.

    Every typed word must be in the artist or title (so chatter like "check this out lol" fails),
    and most of the title must have been typed (so "thanks!!" doesn't pick "Thanks for Coming").
    "Spring Day" never picks "Spring Day - Live".
    """
    typed = [w for w in norm(query).split() if w not in _FILLER]
    want_versions = version_words(query)
    for t in items:
        if not t or not t.get("id"):
            continue
        artists = " ".join(a["name"] for a in t.get("artists", []))
        pool = norm(f"{artists} {t['name']}").split()
        title_words = [w for w in clean_title(t["name"]).split() if w not in _FILLER]
        if _covered(typed, pool) < 1 or _covered(title_words, typed) < TITLE_COVERAGE_MIN:
            continue
        if not all(n <= want_versions.get(w, 0) for w, n in version_words(t["name"]).items()):
            continue
        return t
    return None


def _next_path(url: str | None) -> str | None:
    if not url:
        return None
    return url.split("/v1/", 1)[1]


def episode_meta(e: dict) -> TrackMeta:
    """A podcast episode as tags: title = episode, artist and album = show name."""
    show = e.get("show") or {}
    images = sorted(e.get("images") or show.get("images") or [], key=lambda i: -(i.get("width") or 0))
    name = show.get("name") or "Podcast"
    return TrackMeta(
        spotify_id=e["id"],
        title=e["name"],
        artists=[name],
        album=name,
        album_artist=name,
        track_number=1,
        disc_number=1,
        release_date=e.get("release_date") or "",
        duration_ms=e.get("duration_ms") or 0,
        isrc=None,
        explicit=bool(e.get("explicit")),
        cover_url=images[0]["url"] if images else None,
        album_type="podcast",
        url=(e.get("external_urls") or {}).get("spotify") or f"https://open.spotify.com/episode/{e['id']}",
        label=show.get("publisher"),
        genre="Podcast",
    )


def to_meta(t: dict, album: dict) -> TrackMeta:
    album_artists = [a["name"] for a in album.get("artists") or t["album"].get("artists", [])]
    images = sorted(album.get("images") or [], key=lambda i: -(i.get("width") or 0))
    total_discs = None
    tracks = (album.get("tracks") or {}).get("items") or []
    if tracks and not (album.get("tracks") or {}).get("next"):
        total_discs = max(x.get("disc_number", 1) for x in tracks)
    return TrackMeta(
        spotify_id=t["id"],
        title=t["name"],
        artists=[a["name"] for a in t["artists"]],
        album=album.get("name") or t["album"]["name"],
        album_artist=album_artists[0] if album_artists else t["artists"][0]["name"],
        track_number=t.get("track_number") or 1,
        disc_number=t.get("disc_number") or 1,
        total_tracks=album.get("total_tracks"),
        total_discs=total_discs,
        release_date=album.get("release_date") or t["album"].get("release_date", ""),
        duration_ms=t["duration_ms"],
        isrc=((t.get("external_ids") or {}).get("isrc") or "").upper() or None,
        explicit=bool(t.get("explicit")),
        cover_url=images[0]["url"] if images else None,
        album_type=album.get("album_type") or t["album"].get("album_type", "album"),
        url=(t.get("external_urls") or {}).get("spotify") or f"https://open.spotify.com/track/{t['id']}",
        label=album.get("label"),  # dropped in 2026 but harmless if it comes back
    )
