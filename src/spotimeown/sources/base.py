"""Source adapter interface. Add a source by subclassing and registering it in sources/__init__.py."""

from __future__ import annotations

from abc import ABC, abstractmethod
from pathlib import Path

from ..models import Candidate, TrackMeta


class Source(ABC):
    name: str

    @abstractmethod
    def search(self, meta: TrackMeta, limit: int) -> list[Candidate]:
        """Return candidates for a track. ISRC hits must set found_by_isrc=True."""

    @abstractmethod
    def fetch(self, c: Candidate, dest_dir: Path, fmt: str) -> Path:
        """Put the candidate's audio in dest_dir and return the file path."""
