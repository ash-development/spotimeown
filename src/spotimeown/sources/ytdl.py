"""Download audio with yt-dlp, keeping the original stream whenever the format allows."""

from __future__ import annotations

from pathlib import Path

import yt_dlp
from yt_dlp.utils import DownloadError

from ..net import NetworkError

_NETWORK_HINTS = ("timed out", "connection", "temporary failure", "http error 5", "http error 429", "network")

# Source AAC is copied into M4A; anything else is encoded once. Opus is YouTube's native format.
# "/best" is the last resort: some signed-in (age-restricted) videos only offer a combined video+audio stream.
_FORMATS = {
    "m4a": ("bestaudio[ext=m4a]/bestaudio/best", {"preferredcodec": "m4a", "preferredquality": "256"}),
    "opus": ("bestaudio[acodec=opus]/bestaudio/best", {"preferredcodec": "opus"}),
    "mp3": ("bestaudio/best", {"preferredcodec": "mp3", "preferredquality": "0"}),  # V0
}


class BotCheckError(Exception):
    """YouTube wants a 'confirm you're not a bot' check. Run from a home network or set cookies."""


class AgeRestrictedError(Exception):
    """YouTube only plays this video to a signed-in adult account (common for explicit songs)."""


class UnavailableError(Exception):
    """Video removed, private, or blocked in this country."""


AGE_FIX = "age-restricted on YouTube: set YTDLP_COOKIES_FROM_BROWSER=chrome in .env (Chrome signed in to YouTube)"
_AGE_HINTS = ("confirm your age", "age-restricted", "inappropriate for some users")
# YouTube sometimes hands one player client a format list with no usable audio. Other clients usually work.
_NO_FORMAT_HINT = "requested format is not available"
_FALLBACK_CLIENTS = {"extractor_args": {"youtube": {"player_client": ["tv", "web_safari", "mweb"]}}}
_UNAVAILABLE_HINTS = ("video unavailable", "private video", "not available in your country", "has been removed")


def auth_opts(cookie_file: str = "", browser: str = "") -> dict:
    """yt-dlp options for a YouTube login: a browser's cookies, or an exported cookies.txt."""
    if browser:
        # "chrome" or "chrome:Profile 2" (yt-dlp's browser[:profile] form)
        name, _, profile = browser.partition(":")
        return {"cookiesfrombrowser": (name.strip(), profile.strip() or None)}
    if cookie_file:
        return {"cookiefile": cookie_file}
    return {}


def download(url: str, dest_dir: Path, fmt: str, auth: dict | None = None) -> Path:
    try:
        return _download(url, dest_dir, fmt, auth)
    except DownloadError as e:
        if _NO_FORMAT_HINT not in str(e).lower():
            raise
        return _download(url, dest_dir, fmt, {**(auth or {}), **_FALLBACK_CLIENTS})


def _download(url: str, dest_dir: Path, fmt: str, auth: dict | None = None) -> Path:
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
    opts.update(auth or {})
    try:
        with yt_dlp.YoutubeDL(opts) as ydl:
            info = ydl.extract_info(url, download=True)
    except DownloadError as e:
        msg = str(e).lower()
        if any(h in msg for h in _AGE_HINTS):
            raise AgeRestrictedError(AGE_FIX) from e
        if "not a bot" in msg or "sign in to confirm" in msg:
            raise BotCheckError(str(e)) from e
        if any(h in msg for h in _UNAVAILABLE_HINTS):
            raise UnavailableError(str(e).removeprefix("ERROR: ")[:200]) from e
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
