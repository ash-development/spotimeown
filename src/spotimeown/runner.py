"""Batch queue: expand links into track jobs, then run them with a concurrency limit."""

from __future__ import annotations

import logging
import random
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from typing import Callable

from .db import DB
from .links import Extracted
from .metadata.spotify import SpotifyError
from .net import NetworkError
from .pipeline import Pipeline

log = logging.getLogger(__name__)


def expand(
    pipeline: Pipeline, extracted: Extracted, podcasts: bool = True
) -> tuple[list[tuple[str, str, str | None]], list[str]]:
    """Turn links and song names into (id, url, query) triples. Order kept, first occurrence wins.

    Podcast episodes are left out when `podcasts` is off; the ignored list says how many.
    """
    tracks: list[tuple[str, str, str | None]] = []
    ignored = list(extracted.ignored)
    seen: set[str] = set()
    for link in extracted.links:
        episodes: list[str] = []
        try:
            if link.kind == "episode":
                ids, episodes = [], [link.id]
            elif link.kind == "track":
                ids = [link.id]
            elif link.kind == "album":
                ids = pipeline.retry(lambda: pipeline.spotify.album_track_ids(link.id))
            else:
                ids, episodes = pipeline.retry(lambda: pipeline.spotify.playlist_items(link.id))
        except (SpotifyError, NetworkError) as e:
            ignored.append(f"{link.url} ({e})")
            continue
        if episodes and not podcasts:
            n = len(episodes)
            what = "podcast episode" if link.kind == "episode" else f"{n} podcast episode{'s' if n != 1 else ''}"
            ignored.append(f"{link.url} ({what} skipped)")
            episodes = []
        if not ids and not episodes and link.kind == "playlist":
            ignored.append(f"{link.url} (playlist has no songs)")
        for kind, items in (("track", ids), ("episode", episodes)):
            for tid in items:
                if tid not in seen:
                    seen.add(tid)
                    tracks.append((tid, f"https://open.spotify.com/{kind}/{tid}", None))
    for query in extracted.queries:
        try:
            hit = pipeline.retry(lambda: pipeline.spotify.search_track(query))
        except (SpotifyError, NetworkError) as e:
            ignored.append(f"{query} (search failed: {e})")
            continue
        if not hit:
            ignored.append(f"{query} (no confident Spotify match)")
        elif hit["id"] not in seen:
            seen.add(hit["id"])
            tracks.append((hit["id"], f"https://open.spotify.com/track/{hit['id']}", query))
    return tracks, ignored


def create_batch(pipeline: Pipeline, extracted: Extracted, source: str = "", podcasts: bool = True) -> int:
    tracks, ignored = expand(pipeline, extracted, podcasts)
    return pipeline.db.create_batch(tracks, ignored, source)


class Runner:
    """Pulls queued jobs from SQLite. Killing the process mid-batch is safe: rerun and it resumes."""

    def __init__(self, pipeline: Pipeline, on_update: Callable[[dict, str], None] | None = None):
        self.pipeline = pipeline
        self.db: DB = pipeline.db
        self.cfg = pipeline.cfg
        self.on_update = on_update
        self.stop = threading.Event()

    def _worker(self, batch_id: int | None) -> None:
        while not self.stop.is_set():
            job = self.db.claim_next(batch_id)
            if job is None:
                return
            time.sleep(random.uniform(self.cfg.delay_min, self.cfg.delay_max))
            status = self.pipeline.run_job(job)
            if self.on_update:
                self.on_update(self.db.job(job["id"]), status)

    def run(self, batch_id: int | None = None) -> None:
        self.db.reset_interrupted()
        self.pipeline.index_library()
        n = max(1, self.cfg.concurrency)
        with ThreadPoolExecutor(max_workers=n, thread_name_prefix="job") as pool:
            futures = [pool.submit(self._worker, batch_id) for _ in range(n)]
            for f in futures:
                f.result()
