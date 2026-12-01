"""Settings from config.toml (thresholds, paths) and .env (secrets)."""

from __future__ import annotations

import os
import tomllib
from dataclasses import dataclass, field, fields
from pathlib import Path

from dotenv import load_dotenv


@dataclass
class MatchConfig:
    max_search_results: int = 10
    candidates_to_try: int = 3
    length_tolerance_s: float = 5
    length_tolerance_pct: float = 3
    verify_threshold: int = 85
    review_threshold: int = 70
    isrc_points: int = 35
    artist_points: int = 20
    title_points: int = 20
    length_points: int = 10
    official_points: int = 10
    album_points: int = 5
    fingerprint: bool = True
    fingerprint_min_score: float = 0.5
    fingerprint_confident: float = 0.9
    youtube_fallback: bool = True


@dataclass
class Config:
    library: Path = Path("library")
    review: Path = Path("library/_review")
    data: Path = Path("data")
    local_library: list[Path] = field(default_factory=list)
    inbox: Path = Path("inbox")

    format: str = "mp3"
    template: str = "{album_artist}/{album}/{disc}-{track:02} {title}.{ext}"
    singles_template: str = "{album_artist}/Singles/{title}.{ext}"
    write_cover_jpg: bool = True

    concurrency: int = 3
    delay_min: float = 0.5
    delay_max: float = 2.0
    network_retries: int = 3

    match: MatchConfig = field(default_factory=MatchConfig)

    spotify_client_id: str = ""
    spotify_client_secret: str = ""
    spotify_redirect_uri: str = ""
    acoustid_api_key: str = ""
    ytdlp_cookies: str = ""
    ytdlp_cookies_browser: str = ""  # e.g. "chrome": use that browser's YouTube login
    web_password: str = ""  # required login for the web UI when other people can reach it

    @property
    def db_path(self) -> Path:
        return self.data / "spotimeown.sqlite"

    @property
    def work_dir(self) -> Path:
        return self.data / "work"

    def ensure_dirs(self) -> None:
        for p in (self.library, self.review, self.data, self.work_dir, self.inbox):
            p.mkdir(parents=True, exist_ok=True)


def _apply(obj, values: dict) -> None:
    names = {f.name: f for f in fields(obj)}
    for key, val in values.items():
        if key not in names:
            raise ValueError(f"unknown config key: {key}")
        current = getattr(obj, key)
        if isinstance(current, Path):
            val = Path(val).expanduser()
        elif key == "local_library":
            val = [Path(v).expanduser() for v in val]
        setattr(obj, key, val)


def load_config(path: str | Path | None = None, env_file: str | Path | None = None) -> Config:
    load_dotenv(env_file or ".env")
    cfg = Config()
    path = Path(path) if path else Path("config.toml")
    if path.exists():
        raw = tomllib.loads(path.read_text())
        for section in ("paths", "output", "queue"):
            _apply(cfg, raw.get(section, {}))
        _apply(cfg.match, raw.get("match", {}))

    cfg.spotify_client_id = os.getenv("SPOTIFY_CLIENT_ID", "")
    cfg.spotify_client_secret = os.getenv("SPOTIFY_CLIENT_SECRET", "")
    cfg.spotify_redirect_uri = os.getenv("SPOTIFY_REDIRECT_URI", "")
    cfg.acoustid_api_key = os.getenv("ACOUSTID_API_KEY", "")
    cfg.ytdlp_cookies = os.getenv("YTDLP_COOKIES", "")
    cfg.ytdlp_cookies_browser = os.getenv("YTDLP_COOKIES_FROM_BROWSER", "")
    cfg.web_password = os.getenv("SPOTIMEOWN_PASSWORD", "")

    if cfg.format not in ("m4a", "opus", "mp3"):
        raise ValueError(f"output.format must be m4a, opus or mp3, got {cfg.format!r}")
    return cfg
