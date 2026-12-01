"""Output paths from the config template, safe for macOS, Windows and Linux file systems."""

from __future__ import annotations

import re
import string
from pathlib import Path

from .models import TrackMeta

_BAD = re.compile(r'[/\\:?*"<>|\x00-\x1f]')
MAX_PART = 180


def safe(part: str) -> str:
    part = _BAD.sub("_", part).strip().rstrip(".")
    part = re.sub(r"\s+", " ", part)
    return (part or "_")[:MAX_PART].strip()


class _SafeFields(dict):
    def __missing__(self, key: str) -> str:
        raise KeyError(f"unknown template field {{{key}}}")


def fields(meta: TrackMeta, ext: str) -> dict:
    return {
        "title": safe(meta.title),
        "artist": safe(meta.artists[0]),
        "artists": safe(", ".join(meta.artists)),
        "album_artist": safe(meta.album_artist),
        "album": safe(meta.album),
        "track": meta.track_number,
        "disc": meta.disc_number,
        "year": (meta.release_date or "")[:4],
        "date": meta.release_date or "",
        "isrc": meta.isrc or "",
        "ext": ext.lstrip("."),
    }


PODCAST_TEMPLATE = "Podcasts/{album}/{date} {title}.{ext}"


def output_path(root: Path, meta: TrackMeta, template: str, singles_template: str, ext: str) -> Path:
    if meta.album_type == "podcast":
        tmpl = PODCAST_TEMPLATE
    else:
        tmpl = singles_template if meta.is_single else template
    rel = string.Formatter().vformat(tmpl, (), _SafeFields(fields(meta, ext)))
    # Values were sanitized before formatting, so any "/" left came from the template itself.
    return root.joinpath(*[p for p in rel.split("/") if p])


def unique(path: Path) -> Path:
    """Avoid clobbering an existing file that isn't the same track."""
    if not path.exists():
        return path
    for n in range(2, 1000):
        alt = path.with_name(f"{path.stem} ({n}){path.suffix}")
        if not alt.exists():
            return alt
    raise FileExistsError(path)
