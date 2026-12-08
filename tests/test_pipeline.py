"""End to end with fake Spotify and fake sources: no network."""

import shutil
import subprocess
from pathlib import Path

import pytest

from spotimeown.db import DB
from spotimeown.links import extract_links
from spotimeown.models import Status
from spotimeown.pipeline import Pipeline
from spotimeown.runner import Runner, create_batch
from spotimeown.sources.base import Source
from spotimeown.tagger import read_tags

from .conftest import make_cand, make_meta

pytestmark = pytest.mark.skipif(not shutil.which("ffmpeg"), reason="ffmpeg not installed")

IDS = {
    "good": "1" * 22,   # ISRC hit on a Topic upload
    "meh": "2" * 22,    # text-search hit only: needs a fingerprint, so rejected here
    "trap": "3" * 22,   # only a live version exists
    "dup": "4" * 22,    # same ISRC as "good"
}


class FakeSpotify:
    def track(self, tid):
        if tid == IDS["good"]:
            return make_meta(spotify_id=tid)
        if tid == IDS["dup"]:
            return make_meta(spotify_id=tid, album="Single", album_type="single")
        if tid == IDS["meh"]:
            return make_meta(spotify_id=tid, title="Somebody Told Me", isrc="USIR20400275")
        return make_meta(spotify_id=tid, title="All These Things", isrc="USIR20400276")

    def search_track(self, query):
        return {"id": IDS["trap"]} if query == "Killers All These Things" else None

    def album_track_ids(self, aid):
        return [IDS["good"], IDS["meh"]]

    def playlist_items(self, pid):
        return [IDS["good"]], ["e" * 22, "f" * 22]


class FakeSource(Source):
    name = "ytmusic"

    def search(self, meta, limit):
        if meta.title == "Mr. Brightside":
            return [make_cand(id="good")]
        if meta.title == "Somebody Told Me":
            return [make_cand(id="meh", title="Somebody Told Me", found_by_isrc=False)]
        return [make_cand(id="live", title="All These Things (Live)")]

    def fetch(self, c, dest_dir: Path, fmt):
        p = dest_dir / f"{c.id}.m4a"
        subprocess.run(["ffmpeg", "-loglevel", "error", "-f", "lavfi", "-i", "anullsrc", "-t", "1",
                        "-c:a", "aac", str(p)], check=True)
        return p


@pytest.fixture
def pipe(cfg, monkeypatch):
    monkeypatch.setattr("spotimeown.pipeline.enrich", lambda meta, *a: meta)
    db = DB(cfg.db_path)
    p = Pipeline(cfg, db, spotify=FakeSpotify(), sources=[FakeSource()])
    monkeypatch.setattr(p, "_cover", lambda meta: None)
    return p


def test_batch(pipe, cfg):
    text = "\n".join([
        "https://open.spotify.com/album/" + "a" * 22,          # expands to good + meh
        "https://open.spotify.com/track/" + IDS["good"],       # dup of album track: dropped
        "https://open.spotify.com/track/" + IDS["trap"],
        "https://open.spotify.com/track/" + IDS["dup"],
        "not a link",
    ])
    batch = create_batch(pipe, extract_links(text, resolve=lambda u: None))
    Runner(pipe).run(batch)

    jobs = {j["spotify_id"]: j for j in pipe.db.jobs(batch)}
    assert len(jobs) == 4
    good = jobs[IDS["good"]]
    assert good["status"] == Status.VERIFIED and good["score"] == 100
    assert Path(good["path"]) == cfg.library / "The Killers" / "Hot Fuss" / "1-02 Mr. Brightside.m4a"
    assert read_tags(Path(good["path"]))["isrc"] == "USIR20400274"

    assert jobs[IDS["meh"]]["status"] == Status.REJECTED
    assert "no fingerprint" in jobs[IDS["meh"]]["reason"]
    assert jobs[IDS["trap"]]["status"] == Status.REJECTED
    assert "version mismatch" in jobs[IDS["trap"]]["reason"]
    assert jobs[IDS["dup"]]["status"] == Status.DUPLICATE
    assert pipe.db.ignored(batch) == ["not a link (no confident Spotify match)"]

    # Second batch with the same track: skipped via the ISRC library index.
    again = create_batch(pipe, extract_links("https://open.spotify.com/track/" + IDS["good"]))
    Runner(pipe).run(again)
    assert pipe.db.jobs(again)[0]["status"] == Status.ALREADY


def test_review_then_approve(pipe, cfg):
    cfg.match.verify_threshold = 101  # force the ISRC hit into review
    batch = create_batch(pipe, extract_links("https://open.spotify.com/track/" + IDS["good"]))
    Runner(pipe).run(batch)
    job = pipe.db.jobs(batch)[0]
    assert job["status"] == Status.REVIEW
    assert cfg.review in Path(job["path"]).parents

    dest = pipe.approve(job)
    assert cfg.library in dest.parents and cfg.review not in dest.parents
    assert pipe.db.job(job["id"])["status"] == Status.VERIFIED


def test_playlist_podcasts_skipped(pipe):
    url = "https://open.spotify.com/playlist/" + "p" * 22
    batch = create_batch(pipe, extract_links(url), podcasts=False)
    assert [j["spotify_id"] for j in pipe.db.jobs(batch)] == [IDS["good"]]
    assert pipe.db.ignored(batch) == [f"{url} (2 podcast episodes skipped)"]

    with_pods = create_batch(pipe, extract_links(url))
    urls = [j["spotify_url"] for j in pipe.db.jobs(with_pods)]
    assert urls[1:] == ["https://open.spotify.com/episode/" + "e" * 22, "https://open.spotify.com/episode/" + "f" * 22]
    assert pipe.db.ignored(with_pods) == []


def test_song_name_is_searched(pipe):
    batch = create_batch(pipe, extract_links("Killers All These Things"))
    jobs = pipe.db.jobs(batch)
    assert [(j["spotify_id"], j["query"]) for j in jobs] == [(IDS["trap"], "Killers All These Things")]


class AgeGatedSource(FakeSource):
    """First upload is age-restricted; optionally the second works."""

    def __init__(self, second_ok: bool):
        self.second_ok = second_ok

    def search(self, meta, limit):
        return [make_cand(id="gated"), make_cand(id="ok", found_by_isrc=False)]

    def fetch(self, c, dest_dir, fmt):
        from spotimeown.sources.ytdl import AGE_FIX, AgeRestrictedError
        if c.id == "gated" or not self.second_ok:
            raise AgeRestrictedError(AGE_FIX)
        return super().fetch(c, dest_dir, fmt)


@pytest.mark.parametrize("second_ok", [True, False])
def test_age_restricted_upload(pipe, cfg, second_ok):
    cfg.match.review_threshold = 60  # let the non-ISRC fallback through without a fingerprint
    pipe.sources = [AgeGatedSource(second_ok)]
    pipe.by_name = {"ytmusic": pipe.sources[0]}
    batch = create_batch(pipe, extract_links("https://open.spotify.com/track/" + IDS["good"]))
    Runner(pipe).run(batch)
    job = pipe.db.jobs(batch)[0]
    if second_ok:
        assert job["status"] == Status.REVIEW and job["source_url"].endswith("v=abc")
    else:
        assert job["status"] == Status.FAILED and "YTDLP_COOKIES_FROM_BROWSER" in job["reason"]


def test_auth_opts():
    from spotimeown.sources.ytdl import auth_opts
    assert auth_opts() == {}
    assert auth_opts("c.txt") == {"cookiefile": "c.txt"}
    assert auth_opts("c.txt", "chrome") == {"cookiesfrombrowser": ("chrome", None)}
    assert auth_opts(browser="chrome:Profile 2") == {"cookiesfrombrowser": ("chrome", "Profile 2")}


FEED = b"""<?xml version="1.0"?><rss><channel>
<item><title>Ep 41: Other</title><pubDate>Mon, 01 Jan 2024 10:00:00 GMT</pubDate><enclosure url="https://cdn.example/41.mp3"/></item>
<item><title>Ep 42: The Answer</title><pubDate>Tue, 02 Jan 2024 10:00:00 GMT</pubDate><enclosure url="https://cdn.example/42.mp3"/></item>
</channel></rss>"""


def test_podcast_episode(pipe, cfg, monkeypatch):
    from spotimeown import podcast

    ep = make_meta(spotify_id="e" * 22, title="Ep 42: The Answer", artists=["Show"], album="Show", album_artist="Show",
                   isrc=None, album_type="podcast", release_date="2024-01-02", genre="Podcast",
                   url="https://open.spotify.com/episode/" + "e" * 22)
    pipe._spotify.episode = lambda eid: ep
    monkeypatch.setattr(podcast, "find_feed", lambda show, pub, db: "https://feed.example/rss")
    monkeypatch.setattr(podcast, "_feed_items", lambda url, db: podcast.parse_feed(FEED))

    def fake_download(url, dest):
        assert url == "https://cdn.example/42.mp3"
        subprocess.run(["ffmpeg", "-loglevel", "error", "-f", "lavfi", "-i", "anullsrc", "-t", "1",
                        "-c:a", "libmp3lame", "-f", "mp3", str(dest)], check=True)
        return dest

    monkeypatch.setattr(podcast, "download", fake_download)
    cfg.format = "mp3"
    batch = create_batch(pipe, extract_links("https://open.spotify.com/episode/" + "e" * 22), podcasts=True)
    Runner(pipe).run(batch)
    job = pipe.db.jobs(batch)[0]
    assert job["status"] == Status.VERIFIED, job["reason"]
    assert Path(job["path"]) == cfg.library / "Podcasts" / "Show" / "2024-01-02 Ep 42_ The Answer.mp3"
    assert read_tags(Path(job["path"]))["title"] == "Ep 42: The Answer"


def test_episode_skipped_with_option(pipe):
    url = "https://open.spotify.com/episode/" + "e" * 22
    batch = create_batch(pipe, extract_links(url), podcasts=False)
    assert pipe.db.jobs(batch) == []
    assert pipe.db.ignored(batch) == [f"{url} (podcast episode skipped)"]


def test_no_format_retries_other_clients(monkeypatch, tmp_path):
    from yt_dlp.utils import DownloadError

    from spotimeown.sources import ytdl
    calls = []

    def fake(url, dest, fmt, auth=None):
        calls.append(auth)
        if len(calls) == 1:
            raise DownloadError("ERROR: [youtube] x: Requested format is not available.")
        return tmp_path / "x.mp3"

    monkeypatch.setattr(ytdl, "_download", fake)
    assert ytdl.download("u", tmp_path, "mp3", {"cookiefile": "c"}).name == "x.mp3"
    assert calls[1]["cookiefile"] == "c" and "player_client" in calls[1]["extractor_args"]["youtube"]
