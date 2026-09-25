"""Plain YouTube search. Last resort: results from here are never auto-verified."""

from __future__ import annotations

from pathlib import Path

import yt_dlp
from yt_dlp.utils import DownloadError

from ..models import Candidate, TrackMeta
from ..net import NetworkError
from .base import Source
from .ytdl import download


class YouTubeSource(Source):
    name = "youtube"

    def __init__(self, cookies: str = ""):
        self.cookies = cookies

    def search(self, meta: TrackMeta, limit: int) -> list[Candidate]:
        query = f"ytsearch{limit}:{meta.artists[0]} {meta.title}"
        opts = {"quiet": True, "no_warnings": True, "extract_flat": True, "skip_download": True}
        if self.cookies:
            opts["cookiefile"] = self.cookies
        try:
            with yt_dlp.YoutubeDL(opts) as ydl:
                info = ydl.extract_info(query, download=False)
        except DownloadError as e:
            raise NetworkError(f"YouTube search: {e}") from e
        out = []
        for e in info.get("entries") or []:
            if not e or not e.get("id"):
                continue
            channel = e.get("channel") or e.get("uploader") or ""
            out.append(
                Candidate(
                    source="youtube",
                    id=e["id"],
                    url=f"https://www.youtube.com/watch?v={e['id']}",
                    title=e.get("title") or "",
                    artists=[],
                    channel=channel,
                    duration_s=e.get("duration"),
                    official=channel.endswith(" - Topic") or bool(e.get("channel_is_verified")),
                )
            )
        return out

    def fetch(self, c: Candidate, dest_dir: Path, fmt: str) -> Path:
        return download(c.url, dest_dir, fmt, self.cookies)
