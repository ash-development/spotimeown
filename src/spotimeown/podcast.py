"""Podcast episodes: find the publisher's own audio file through the show's public RSS feed.

Spotify has the episode's metadata. Apple's podcast directory gives the show's RSS feed, and the
feed's <enclosure> is the MP3 the publisher distributes. Spotify-exclusive shows have no feed.
"""

from __future__ import annotations

import logging
import xml.etree.ElementTree as ET
from datetime import date, datetime
from email.utils import parsedate_to_datetime
from pathlib import Path

from rapidfuzz import fuzz

from .models import TrackMeta
from .net import NetworkError, get_json, session
from .textnorm import norm

log = logging.getLogger(__name__)

ITUNES_SEARCH = "https://itunes.apple.com/search"
FEED_CACHE_AGE = 6 * 3600
SHOW_MIN_SIMILARITY = 90
TITLE_CONFIDENT = 90  # title this close and published within DATE_SLACK days: verified
TITLE_MIN = 75  # below this the episode isn't considered at all
DATE_SLACK = 2
MAX_FEED_BYTES = 50 * 1024 * 1024


class PodcastError(Exception):
    """No public feed, or the episode isn't in it."""


def find_feed(show: str, publisher: str, db) -> str:
    """The show's RSS feed URL from Apple's podcast directory."""
    def fetch():
        return get_json(ITUNES_SEARCH, {"media": "podcast", "entity": "podcast", "term": show, "limit": 10})

    res = db.cached(f"itunes:show:{show.lower()}", fetch, max_age=7 * 86400) or {}
    best, best_score = None, 0.0
    for r in res.get("results", []):
        if not r.get("feedUrl"):
            continue
        s = fuzz.ratio(norm(r.get("collectionName", "")), norm(show))
        if publisher and fuzz.partial_ratio(norm(r.get("artistName", "")), norm(publisher)) >= 80:
            s += 5  # tie-break between same-named shows
        if s > best_score:
            best, best_score = r, s
    if not best or best_score < SHOW_MIN_SIMILARITY:
        raise PodcastError(f"no public RSS feed found for “{show}” (Spotify-exclusive shows don't have one)")
    return best["feedUrl"]


def _feed_items(feed_url: str, db) -> list[dict]:
    def fetch():
        try:
            r = session.get(feed_url, timeout=30)
        except Exception as e:
            raise NetworkError(f"{feed_url}: {e}") from e
        if r.status_code >= 500 or r.status_code == 429:
            raise NetworkError(f"{feed_url}: HTTP {r.status_code}")
        if not r.ok:
            raise PodcastError(f"podcast feed returned HTTP {r.status_code}")
        if len(r.content) > MAX_FEED_BYTES:
            raise PodcastError("podcast feed is too big to read")
        return parse_feed(r.content)

    return db.cached(f"feed:{feed_url}", fetch, max_age=FEED_CACHE_AGE) or []


def parse_feed(xml: bytes) -> list[dict]:
    """[{title, url, date (YYYY-MM-DD or None)}] for every item with an audio enclosure."""
    try:
        root = ET.fromstring(xml)
    except ET.ParseError as e:
        raise PodcastError(f"podcast feed isn't valid XML: {e}") from e
    out = []
    for item in root.iter("item"):
        enc = item.find("enclosure")
        url = enc.get("url") if enc is not None else None
        if not url:
            continue
        day = None
        raw = (item.findtext("pubDate") or "").strip()
        if raw:
            try:
                day = parsedate_to_datetime(raw).date().isoformat()
            except (TypeError, ValueError):
                pass
        out.append({"title": (item.findtext("title") or "").strip(), "url": url, "date": day})
    return out


def _day(s: str | None) -> date | None:
    try:
        return datetime.strptime(s[:10], "%Y-%m-%d").date() if s and len(s) >= 10 else None
    except ValueError:
        return None


def match_episode(meta: TrackMeta, items: list[dict]) -> tuple[dict, bool]:
    """Best feed item for the Spotify episode. Returns (item, confident)."""
    want_day = _day(meta.release_date)
    best, best_key = None, (-1.0, 0)
    for it in items:
        sim = fuzz.token_sort_ratio(norm(it["title"]), norm(meta.title))
        got_day = _day(it.get("date"))
        near = bool(want_day and got_day and abs((got_day - want_day).days) <= DATE_SLACK)
        key = (sim + (10 if near else 0), near)
        if sim >= TITLE_MIN and key > best_key:
            best, best_key = {**it, "similarity": sim, "near": near}, key
    if not best:
        raise PodcastError(f"episode “{meta.title}” isn't in the show's public feed")
    confident = best["similarity"] >= TITLE_CONFIDENT and (best["near"] or not want_day)
    return best, confident


def find_audio(meta: TrackMeta, db) -> tuple[str, bool, str]:
    """(audio URL, confident, reason) for a Spotify episode."""
    feed = find_feed(meta.album, meta.label or "", db)
    item, confident = match_episode(meta, _feed_items(feed, db))
    why = f"podcast feed: title {item['similarity']:.0f}% match" + (", same date" if item["near"] else ", date differs")
    return item["url"], confident, why


def download(url: str, dest: Path) -> Path:
    try:
        with session.get(url, stream=True, timeout=60) as r:
            if r.status_code >= 500 or r.status_code == 429:
                raise NetworkError(f"episode download: HTTP {r.status_code}")
            if not r.ok:
                raise PodcastError(f"episode download failed: HTTP {r.status_code}")
            with open(dest, "wb") as f:
                for chunk in r.iter_content(1 << 16):
                    f.write(chunk)
    except (OSError, ConnectionError) as e:
        raise NetworkError(f"episode download: {e}") from e
    return dest
