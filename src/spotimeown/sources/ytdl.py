"""Download audio with yt-dlp, keeping the original stream whenever the format allows."""

from __future__ import annotations

from pathlib import Path

import yt_dlp
from yt_dlp.utils import DownloadError

from ..net import NetworkError

_NETWORK_HINTS = ("timed out", "connection", "temporary failure", "http error 5", "http error 429", "network")

# Source AAC is copied into M4A; anything else is encoded once. Opus is YouTube's native format.
_FORMATS = {
    "m4a": ("bestaudio[ext=m4a]/bestaudio", {"preferredcodec": "m4a", "preferredquality": "256"}),
    "opus": ("bestaudio[acodec=opus]/bestaudio", {"preferredcodec": "opus"}),
    "mp3": ("bestaudio", {"preferredcodec": "mp3", "preferredquality": "0"}),  # V0
}


class BotCheckError(Exception):
    """YouTube wants a 'confirm you're not a bot' check. Run from a home network or set cookies."""


def download(url: str, dest_dir: Path, fmt: str, cookies: str = "") -> Path:
    fmt_selector, pp = _FORMATS[fmt]
    opts = {
        "format": fmt_selector,
        "outtmpl": str(dest_dir / "%(id)s.%(ext)s"),
        "quiet": True,
        "no_warnings": True,
        "noprogress": True,
        "noplaylist": True,
        "postprocessors": [{"key": "FFmpegExtractAudio", **pp}],
    }
    if cookies:
        opts["cookiefile"] = cookies
    try:
        with yt_dlp.YoutubeDL(opts) as ydl:
            info = ydl.extract_info(url, download=True)
    except DownloadError as e:
        msg = str(e).lower()
        if "not a bot" in msg or "sign in to confirm" in msg:
            raise BotCheckError(str(e)) from e
        if any(h in msg for h in _NETWORK_HINTS):
            raise NetworkError(str(e)) from e
        raise
    path = dest_dir / f"{info['id']}.{fmt}"
    if not path.exists():
        found = sorted(dest_dir.glob(f"{info['id']}.*"))
        if not found:
            raise FileNotFoundError(f"yt-dlp finished but no file for {info['id']}")
        path = found[0]
    return path
