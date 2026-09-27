from __future__ import annotations

from ..config import Config
from .base import Source
from .ytdl import auth_opts
from .local import LocalSource
from .youtube import YouTubeSource
from .ytmusic import YTMusicSource


def build_sources(cfg: Config) -> list[Source]:
    """Sources in priority order: local library, YouTube Music, then plain YouTube."""
    sources: list[Source] = []
    if cfg.local_library:
        sources.append(LocalSource(cfg.local_library))
    auth = auth_opts(cfg.ytdlp_cookies, cfg.ytdlp_cookies_browser)
    sources.append(YTMusicSource(auth))
    if cfg.match.youtube_fallback:
        sources.append(YouTubeSource(auth))
    return sources


__all__ = ["Source", "build_sources", "LocalSource", "YTMusicSource", "YouTubeSource"]
