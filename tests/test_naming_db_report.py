from pathlib import Path

from spotimeown import report
from spotimeown.db import DB
from spotimeown.links import extract_links
from spotimeown.naming import output_path, safe, unique

from .conftest import make_meta

T = "{album_artist}/{album}/{disc}-{track:02} {title}.{ext}"
S = "{album_artist}/Singles/{title}.{ext}"


def test_safe():
    assert safe('AC/DC: "Live" <b>?') == "AC_DC_ _Live_ _b__"
    assert safe("...") == "_"


def test_output_path_album_and_single():
    root = Path("/lib")
    assert output_path(root, make_meta(), T, S, ".m4a") == Path("/lib/The Killers/Hot Fuss/1-02 Mr. Brightside.m4a")
    single = make_meta(album_type="single", title="What/Ever")
    assert output_path(root, single, T, S, "opus") == Path("/lib/The Killers/Singles/What_Ever.opus")


def test_unique(tmp_path):
    p = tmp_path / "a.m4a"
    assert unique(p) == p
    p.write_text("x")
    assert unique(p).name == "a (2).m4a"


def test_queue_resume_and_isrc_dedupe(tmp_path):
    db = DB(tmp_path / "db.sqlite")
    b = db.create_batch([("a" * 22, "u1"), ("b" * 22, "u2"), ("a" * 22, "u1")], ["junk"])
    jobs = db.jobs(b)
    assert len(jobs) == 2  # duplicate track id dropped

    j1 = db.claim_next(b)
    j2 = db.claim_next(b)
    assert db.claim_next(b) is None
    assert db.claim_isrc(j1, "ISRC1") is None
    assert db.claim_isrc(j2, "ISRC1") == j1["id"]

    # simulate a crash: both jobs left 'running'
    db2 = DB(tmp_path / "db.sqlite")
    assert db2.reset_interrupted() == 2
    assert db2.claim_next(b)["attempts"] == 2


def test_cache(tmp_path):
    db = DB(tmp_path / "db.sqlite")
    calls = []
    fetch = lambda: calls.append(1) or {"x": 1}  # noqa: E731
    assert db.cached("k", fetch) == {"x": 1}
    assert db.cached("k", fetch) == {"x": 1}
    assert len(calls) == 1


def test_report_roundtrip(tmp_path):
    db = DB(tmp_path / "db.sqlite")
    b = db.create_batch([("a" * 22, "https://open.spotify.com/track/" + "a" * 22),
                         ("b" * 22, "https://open.spotify.com/track/" + "b" * 22)], ["hello"])
    ja, jb = db.jobs(b)
    db.update_job(ja["id"], status="verified", score=95)
    db.update_job(jb["id"], status="failed", reason="timeout")
    text = report.to_csv(db, b)
    assert "ignored" in text and "hello" in text
    again = extract_links(text)
    assert [l.id for l in again.links] == ["b" * 22]
    assert report.summary(db, b) == {"verified": 1, "failed": 1, "ignored": 1}
