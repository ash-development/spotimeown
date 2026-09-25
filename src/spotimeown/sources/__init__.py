from __future__ import annotations

from ..config import Config
from .base import Source
from .local import LocalSource
from .youtube import YouTubeSource
from .ytmusic import YTMusicSource


def build_sources(cfg: Config) -> list[Source]:
    """Sources in priority order: local library, YouTube Music, then plain YouTube."""
    sources: list[Source] = []
    if cfg.local_library:
        sources.append(LocalSource(cfg.local_library))
    sources.append(YTMusicSource(cfg.ytdlp_cookies))
    if cfg.match.youtube_fallback:
        sources.append(YouTubeSource(cfg.ytdlp_cookies))
    return sources


__all__ = ["Source", "build_sources", "LocalSource", "YTMusicSource", "YouTubeSource"]
