import shutil
import subprocess

import pytest
from mutagen.id3 import ID3
from mutagen.mp4 import MP4

from spotimeown.tagger import latin1, pretty_date, read_tags, write_tags

from .conftest import make_meta

pytestmark = pytest.mark.skipif(not shutil.which("ffmpeg"), reason="ffmpeg not installed")

# 1x1 JPEG
JPEG = bytes.fromhex(
    "ffd8ffe000104a46494600010100000100010000ffdb004300080606070605080707070909080a0c140d0c0b0b0c1912130f141d1a1f1e1d1a1c1c"
    "20242e2720222c231c1c2837292c30313434341f27393d38323c2e333432ffc0000b080001000101011100ffc4001f00000105010101010101000000"
    "00000000000102030405060708090a0bffc400b5100002010303020403050504040000017d01020300041105122131410613516107227114328191a1"
    "082342b1c11552d1f02433627282090a161718191a25262728292a3435363738393a434445464748494a535455565758595a636465666768696a7374"
    "75767778797a838485868788898a92939495969798999aa2a3a4a5a6a7a8a9aab2b3b4b5b6b7b8b9bac2c3c4c5c6c7c8c9cad2d3d4d5d6d7d8d9da"
    "e1e2e3e4e5e6e7e8e9eaf1f2f3f4f5f6f7f8f9faffda0008010100003f00fbd3ffd9"
)

CODECS = {".m4a": ["-c:a", "aac"], ".mp3": ["-c:a", "libmp3lame"], ".opus": ["-c:a", "libopus"]}


def silence(path):
    subprocess.run(
        ["ffmpeg", "-loglevel", "error", "-f", "lavfi", "-i", "anullsrc=r=48000:cl=stereo", "-t", "1",
         *CODECS[path.suffix], str(path)],
        check=True,
    )


@pytest.mark.parametrize("ext", [".m4a", ".mp3", ".opus"])
def test_roundtrip(tmp_path, ext):
    p = tmp_path / f"t{ext}"
    silence(p)
    meta = make_meta(artists=["The Killers", "Guest Star"], label="Island", genre="Rock", explicit=True)
    write_tags(p, meta, JPEG, "verified")
    got = read_tags(p)
    assert got["title"] == "Mr. Brightside"
    assert got["artists"] == ["The Killers", "Guest Star"]  # separate values, not "A, B"
    assert got["isrc"] == "USIR20400274"


def test_mp3_is_nexgen_friendly(tmp_path):
    p = tmp_path / "t.mp3"
    silence(p)
    write_tags(p, make_meta(label="Island", genre="Rock"), JPEG)
    t = ID3(p, translate=False)
    assert t.version[:2] == (2, 3)
    for frame in ("TIT2", "TPE1", "TPE2", "TALB", "TRCK", "TPOS", "TYER", "TSRC", "TPUB", "TCON", "WOAS"):
        assert frame in t, frame
    assert t["TRCK"].text == ["2/11"]
    assert t.getall("APIC")


def test_m4a_explicit_and_cover(tmp_path):
    p = tmp_path / "t.m4a"
    silence(p)
    write_tags(p, make_meta(explicit=True), JPEG)
    t = MP4(p).tags
    assert t["rtng"] == [1]
    assert t["covr"]
    assert t["trkn"] == [(2, 11)]


def test_pretty_date():
    assert pretty_date("2001-09-11") == "September 11, 2001"
    assert pretty_date("2004-06") == "June 2004"
    assert pretty_date("1999") == "1999"
    assert pretty_date("") == ""


def test_mp3_visible_fields(tmp_path):
    p = tmp_path / "t.mp3"
    silence(p)
    write_tags(p, make_meta(artists=["The Killers", "Guest Star"], release_date="2001-09-11"), None)
    t = ID3(p, translate=False)
    assert t["TIT2"].text == ["Mr. Brightside"]
    assert t["TPE1"].text == ["The Killers, Guest Star"]
    assert t["TALB"].text == ["Hot Fuss"]
    assert t["TYER"].text == ["2001"]
    assert t.getall("COMM")[0].text == ["September 11, 2001"]


def test_latin1():
    assert latin1("Beyoncé") == "Beyoncé"
    assert latin1("Don\u2019t Stop \u2013 Live\u2026") == "Don't Stop - Live..."
    assert latin1("Mot\u00f6rhead \u0141\u00f3d\u017a") == "Mot\u00f6rhead L\u00f3dz"
    assert latin1("좋은 날") == "Joheun Nal"
    assert latin1("IU (아이유)") == "IU (Aiyu)"
    assert latin1("Кино") == "Kino"


def test_mp3_raw_bytes_are_latin1_with_v1_tag(tmp_path):
    p = tmp_path / "t.mp3"
    silence(p)
    write_tags(p, make_meta(title="Don\u2019t Café", artists=["Beyoncé"], album="Hot Fuss"), JPEG)
    raw = p.read_bytes()
    assert raw[:5] == b"ID3\x03\x00"          # ID3v2.3 header
    assert b"Don't Caf\xe9" in raw               # single-byte Latin-1, no UTF-16/UTF-8
    tail = raw[-128:]
    assert tail[:3] == b"TAG" and tail[3:13] == b"Don't Caf\xe9"  # ID3v1 backup
    for f in ID3(p, translate=False).values():
        if hasattr(f, "encoding"):
            assert f.encoding == 0, f.FrameID
