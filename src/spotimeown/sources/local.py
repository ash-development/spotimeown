"""Local library: files already on disk (Bandcamp purchases, label promos). Tags fixed, audio untouched."""

from __future__ import annotations

import logging
import shutil
import threading
from pathlib import Path

from ..models import Candidate, TrackMeta
from ..tagger import AUDIO_EXTS, read_tags
from ..textnorm import artist_in, clean_title
from .base import Source

log = logging.getLogger(__name__)


class LocalSource(Source):
    name = "local"

    def __init__(self, dirs: list[Path]):
        self.dirs = dirs
        self._index: list[dict] | None = None
        self._lock = threading.Lock()

    def index(self) -> list[dict]:
        with self._lock:
            if self._index is None:
                self._index = []
                for d in self.dirs:
                    for p in d.rglob("*"):
                        if p.suffix.lower() not in AUDIO_EXTS or p.name.startswith("."):
                            continue
                        try:
                            tags = read_tags(p)
                        except Exception as e:
                            log.debug("skip %s: %s", p, e)
                            continue
                        if tags:
                            self._index.append({**tags, "path": str(p)})
                log.info("local library: %d files indexed", len(self._index))
            return self._index

    def search(self, meta: TrackMeta, limit: int) -> list[Candidate]:
        out = []
        want = clean_title(meta.title)
        for f in self.index():
            by_isrc = bool(meta.isrc and f["isrc"] == meta.isrc)
            loose = clean_title(f["title"]) == want and any(
                artist_in(a, " ".join(f["artists"])) for a in meta.artists
            )
            if not (by_isrc or loose):
                continue
            out.append(
                Candidate(
                    source="local",
                    id=f["path"],
                    url=Path(f["path"]).as_uri(),
                    title=f["title"],
                    artists=f["artists"],
                    album=f["album"],
                    duration_s=f["duration_s"],
                    official=True,
                    found_by_isrc=by_isrc,
                    isrc=f["isrc"] if by_isrc else None,
                )
            )
        return out[:limit]

    def fetch(self, c: Candidate, dest_dir: Path, fmt: str) -> Path:
        # Copy, never move: the original stays where the user keeps it.
        src = Path(c.id)
        dest = dest_dir / f"local-{abs(hash(c.id))}{src.suffix.lower()}"
        shutil.copy2(src, dest)
        return dest
