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


def expand(pipeline: Pipeline, extracted: Extracted) -> tuple[list[tuple[str, str]], list[str]]:
    """Turn album/playlist links into (track_id, source_url) pairs. Order kept, first occurrence wins."""
    tracks: list[tuple[str, str]] = []
    ignored = list(extracted.ignored)
    seen: set[str] = set()
    for link in extracted.links:
        try:
            if link.kind == "track":
                ids = [link.id]
            elif link.kind == "album":
                ids = pipeline.retry(lambda: pipeline.spotify.album_track_ids(link.id))
            else:
                ids = pipeline.retry(lambda: pipeline.spotify.playlist_track_ids(link.id))
        except (SpotifyError, NetworkError) as e:
            ignored.append(f"{link.url} ({e})")
            continue
        for tid in ids:
            if tid not in seen:
                seen.add(tid)
                tracks.append((tid, f"https://open.spotify.com/track/{tid}"))
    return tracks, ignored


def create_batch(pipeline: Pipeline, extracted: Extracted, source: str = "") -> int:
    tracks, ignored = expand(pipeline, extracted)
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
