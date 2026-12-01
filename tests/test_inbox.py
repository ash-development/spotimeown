"""Inbox folder: files dropped in get matched to Spotify, tagged, filed, and moved to _done."""

import os
import shutil
import subprocess
import time
from pathlib import Path

import pytest

from spotimeown import inbox
from spotimeown.models import Status
from spotimeown.runner import Runner
from spotimeown.tagger import read_tags

from .test_pipeline import IDS, FakeSpotify, pipe  # noqa: F401  (fixture)

pytestmark = pytest.mark.skipif(not shutil.which("ffmpeg"), reason="ffmpeg not installed")


class InboxSpotify(FakeSpotify):
    def search_track(self, query):
        q = query.lower()
        if "brightside" in q:
            return {"id": IDS["good"]}
        if "all these things" in q:
            return {"id": IDS["trap"]}
        return None


def drop(cfg, name: str, seconds: float = 222, ext_args=("-c:a", "libmp3lame")) -> Path:
    p = cfg.inbox / name
    p.parent.mkdir(parents=True, exist_ok=True)
    subprocess.run(["ffmpeg", "-loglevel", "error", "-f", "lavfi", "-i", "anullsrc", "-t", str(seconds),
                    *ext_args, str(p)], check=True)
    old = time.time() - 60  # past the "still copying" window
    os.utime(p, (old, old))
    return p


@pytest.fixture
def ipipe(pipe):  # noqa: F811
    pipe._spotify = InboxSpotify()
    return pipe


def test_query_for_filename():
    assert inbox.query_for(Path("/x/01 - The Killers - Mr Brightside.mp3")) == "The Killers - Mr Brightside"
    assert inbox.query_for(Path("/x/1-02. The_Killers - Mr Brightside.wav")) == "The Killers - Mr Brightside"


def test_inbox_files_are_filed(ipipe, cfg):
    good = drop(cfg, "promos/01 The Killers - Mr Brightside.wav", ext_args=("-c:a", "pcm_s16le"))
    wrong_len = drop(cfg, "The Killers - All These Things.mp3", seconds=60)
    unknown = drop(cfg, "Nobody - Nothing.mp3")
    fresh = cfg.inbox / "copying.mp3"
    shutil.copy(unknown, fresh)  # mtime is now: skipped until it settles
    fresh.touch()

    batch = inbox.import_inbox(ipipe)
    assert batch is not None
    assert any("Nobody - Nothing.mp3" in t for t in ipipe.db.ignored(batch))
    Runner(ipipe).run(batch)

    jobs = {j["spotify_id"]: j for j in ipipe.db.jobs(batch)}
    ok = jobs[IDS["good"]]
    # No ISRC tag and no fingerprint: a low score, but a file someone picked goes to review, not the bin.
    assert ok["status"] == Status.REVIEW, ok["reason"]
    out = Path(ok["path"])
    assert out.suffix == ".mp3" and read_tags(out)["title"] == "Mr. Brightside"
    assert not good.exists() and (cfg.inbox / "_done" / "promos" / good.name).exists()

    bad = jobs[IDS["trap"]]
    assert bad["status"] == Status.REJECTED and "length off" in bad["reason"]
    assert wrong_len.exists()  # stays in the inbox

    # Nothing new: already-tried files aren't re-queued every poll.
    assert inbox.import_inbox(ipipe) is None
    assert fresh.exists()
