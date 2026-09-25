"""Write and read tags for M4A, MP3 (ID3v2.4) and Opus with mutagen."""

from __future__ import annotations

import base64
from datetime import date
from pathlib import Path

import mutagen
from mutagen.flac import Picture
from mutagen.id3 import (
    APIC, COMM, ID3, TALB, TCON, TDRC, TIT2, TPE1, TPE2, TPOS, TPUB, TRCK, TSRC, TXXX, WOAS, ID3NoHeaderError,
)
from mutagen.mp4 import MP4, MP4Cover, MP4FreeForm
from mutagen.oggopus import OggOpus

from .models import TrackMeta

AUDIO_EXTS = {".m4a", ".mp4", ".mp3", ".opus", ".ogg", ".flac", ".aac", ".wav", ".aiff", ".aif"}


def _num(n: int | None, total: int | None) -> str:
    return f"{n}/{total}" if total else str(n or "")


def display_artist(m: TrackMeta) -> str:
    """Every artist in one visible string ("Artist, Feature"); separate values go in ARTISTS."""
    return ", ".join(m.artists)


def year(m: TrackMeta) -> str:
    return (m.release_date or "")[:4]


def pretty_date(release_date: str) -> str:
    """Spotify's date at whatever precision it has: "2001-09-11" -> "September 11, 2001"."""
    parts = [int(p) for p in (release_date or "").split("-") if p.isdigit()]
    if len(parts) == 3:
        d = date(*parts)
        return f"{d:%B} {d.day}, {d.year}"
    if len(parts) == 2:
        return f"{date(parts[0], parts[1], 1):%B %Y}"
    return str(parts[0]) if parts else ""


def write_tags(path: Path, meta: TrackMeta, cover: bytes | None, status: str = "") -> None:
    ext = path.suffix.lower()
    if ext in (".m4a", ".mp4"):
        _write_mp4(path, meta, cover, status)
    elif ext == ".mp3":
        _write_id3(path, meta, cover, status)
    elif ext in (".opus", ".ogg"):
        _write_vorbis(path, meta, cover, status)
    elif ext == ".flac":
        _write_flac(path, meta, cover, status)
    else:
        raise ValueError(f"can't tag {ext} files")


def _write_mp4(path: Path, m: TrackMeta, cover: bytes | None, status: str) -> None:
    f = MP4(path)
    if f.tags is None:
        f.add_tags()
    t = f.tags
    t.clear()

    def ff(key: str, value: str) -> None:
        t[f"----:com.apple.iTunes:{key}"] = [MP4FreeForm(value.encode())]

    t["\xa9nam"] = [m.title]
    t["\xa9ART"] = [display_artist(m)]
    t["aART"] = [m.album_artist]
    t["\xa9alb"] = [m.album]
    t["trkn"] = [(m.track_number, m.total_tracks or 0)]
    t["disk"] = [(m.disc_number, m.total_discs or 0)]
    t["\xa9day"] = [year(m)]
    t["rtng"] = [1 if m.explicit else 0]  # iTunes advisory: 1 explicit, 0 none
    t["\xa9cmt"] = [pretty_date(m.release_date)]
    t["----:com.apple.iTunes:ARTISTS"] = [MP4FreeForm(a.encode()) for a in m.artists]
    ff("RELEASEDATE", m.release_date)
    if m.isrc:
        ff("ISRC", m.isrc)
    if m.label:
        ff("LABEL", m.label)
    if m.genre:
        t["\xa9gen"] = [m.genre]
    ff("SPOTIFY_URL", m.url)
    ff("SPOTIFY_ID", m.spotify_id)
    if status:
        ff("SPOTIMEOWN_STATUS", status)
    if cover:
        fmt = MP4Cover.FORMAT_PNG if cover[:4] == b"\x89PNG" else MP4Cover.FORMAT_JPEG
        t["covr"] = [MP4Cover(cover, imageformat=fmt)]
    f.save()


def _write_id3(path: Path, m: TrackMeta, cover: bytes | None, status: str) -> None:
    try:
        t = ID3(path)
        t.delete(path)
    except ID3NoHeaderError:
        pass
    t = ID3()
    t.add(TIT2(encoding=3, text=m.title))
    t.add(TPE1(encoding=3, text=display_artist(m)))
    t.add(TXXX(encoding=3, desc="ARTISTS", text=list(m.artists)))  # v2.4 null-separated values
    t.add(TPE2(encoding=3, text=m.album_artist))
    t.add(TALB(encoding=3, text=m.album))
    t.add(TRCK(encoding=3, text=_num(m.track_number, m.total_tracks)))
    t.add(TPOS(encoding=3, text=_num(m.disc_number, m.total_discs)))
    t.add(TDRC(encoding=3, text=year(m)))
    t.add(TXXX(encoding=3, desc="RELEASEDATE", text=m.release_date))
    if m.isrc:
        t.add(TSRC(encoding=3, text=m.isrc))
    if m.label:
        t.add(TPUB(encoding=3, text=m.label))
    if m.genre:
        t.add(TCON(encoding=3, text=m.genre))
    t.add(WOAS(url=m.url))
    t.add(COMM(encoding=3, lang="eng", desc="", text=pretty_date(m.release_date)))
    t.add(TXXX(encoding=3, desc="SPOTIFY_ID", text=m.spotify_id))
    t.add(TXXX(encoding=3, desc="ITUNESADVISORY", text="1" if m.explicit else "0"))
    if status:
        t.add(TXXX(encoding=3, desc="SPOTIMEOWN_STATUS", text=status))
    if cover:
        mime = "image/png" if cover[:4] == b"\x89PNG" else "image/jpeg"
        t.add(APIC(encoding=3, mime=mime, type=3, desc="Cover", data=cover))
    t.save(path, v2_version=4)


def _vorbis_fields(m: TrackMeta, status: str) -> dict[str, list[str]]:
    d = {
        "TITLE": [m.title],
        "ARTIST": [display_artist(m)],
        "ARTISTS": list(m.artists),
        "ALBUMARTIST": [m.album_artist],
        "ALBUM": [m.album],
        "TRACKNUMBER": [str(m.track_number)],
        "DISCNUMBER": [str(m.disc_number)],
        "DATE": [year(m)],
        "RELEASEDATE": [m.release_date],
        "COMMENT": [pretty_date(m.release_date)],
        "SPOTIFY_URL": [m.url],
        "SPOTIFY_ID": [m.spotify_id],
        "ITUNESADVISORY": ["1" if m.explicit else "0"],
    }
    if m.total_tracks:
        d["TRACKTOTAL"] = [str(m.total_tracks)]
    if m.total_discs:
        d["DISCTOTAL"] = [str(m.total_discs)]
    if m.isrc:
        d["ISRC"] = [m.isrc]
    if m.label:
        d["LABEL"] = [m.label]
    if m.genre:
        d["GENRE"] = [m.genre]
    if status:
        d["SPOTIMEOWN_STATUS"] = [status]
    return d


def _picture(cover: bytes) -> Picture:
    p = Picture()
    p.type = 3
    p.mime = "image/png" if cover[:4] == b"\x89PNG" else "image/jpeg"
    p.desc = "Cover"
    p.data = cover
    return p


def _write_vorbis(path: Path, m: TrackMeta, cover: bytes | None, status: str) -> None:
    f = OggOpus(path)
    f.delete()
    for k, v in _vorbis_fields(m, status).items():
        f[k] = v
    if cover:
        f["METADATA_BLOCK_PICTURE"] = [base64.b64encode(_picture(cover).write()).decode()]
    f.save()


def _write_flac(path: Path, m: TrackMeta, cover: bytes | None, status: str) -> None:
    from mutagen.flac import FLAC

    f = FLAC(path)
    f.delete()
    f.clear_pictures()
    for k, v in _vorbis_fields(m, status).items():
        f[k] = v
    if cover:
        f.add_picture(_picture(cover))
    f.save()


def read_tags(path: Path) -> dict:
    """Minimal tag read used by the local-library adapter and the library ISRC index."""
    f = mutagen.File(path)
    if f is None:
        return {}
    out = {"duration_s": getattr(f.info, "length", None), "title": "", "artists": [], "album": "", "isrc": None}
    t = f.tags or {}
    if isinstance(f, MP4):
        out["title"] = (t.get("\xa9nam") or [""])[0]
        multi = t.get("----:com.apple.iTunes:ARTISTS")
        out["artists"] = [bytes(v).decode() for v in multi] if multi else list(t.get("\xa9ART") or [])
        out["album"] = (t.get("\xa9alb") or [""])[0]
        raw = t.get("----:com.apple.iTunes:ISRC")
        out["isrc"] = bytes(raw[0]).decode() if raw else None
    elif isinstance(t, ID3):
        out["title"] = str(t.get("TIT2", ""))
        if "TXXX:ARTISTS" in t:
            out["artists"] = list(t["TXXX:ARTISTS"].text)
        else:
            out["artists"] = list(t["TPE1"].text) if "TPE1" in t else []
        out["album"] = str(t.get("TALB", ""))
        out["isrc"] = str(t["TSRC"]) if "TSRC" in t else None
    else:  # Vorbis-style (Opus, Ogg, FLAC)
        get = lambda k: t.get(k) or t.get(k.lower()) or []  # noqa: E731
        out["title"] = (get("TITLE") or [""])[0]
        out["artists"] = list(get("ARTISTS") or get("ARTIST"))
        out["album"] = (get("ALBUM") or [""])[0]
        out["isrc"] = (get("ISRC") or [None])[0]
    if out["isrc"]:
        out["isrc"] = out["isrc"].strip().upper().replace("-", "")
    return out
