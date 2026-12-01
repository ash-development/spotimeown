import pytest

from spotimeown.config import Config, MatchConfig
from spotimeown.models import Candidate, TrackMeta


def make_meta(**kw) -> TrackMeta:
    base = dict(
        spotify_id="3n3Ppam7vgaVa1iaRUc9Lp",
        title="Mr. Brightside",
        artists=["The Killers"],
        album="Hot Fuss",
        album_artist="The Killers",
        track_number=2,
        disc_number=1,
        release_date="2004-06-15",
        duration_ms=222_000,
        isrc="USIR20400274",
        explicit=False,
        cover_url=None,
        album_type="album",
        url="https://open.spotify.com/track/3n3Ppam7vgaVa1iaRUc9Lp",
        total_tracks=11,
    )
    base.update(kw)
    return TrackMeta(**base)


def make_cand(**kw) -> Candidate:
    base = dict(
        source="ytmusic",
        id="abc",
        url="https://music.youtube.com/watch?v=abc",
        title="Mr. Brightside",
        artists=["The Killers"],
        album="Hot Fuss",
        duration_s=222,
        official=True,
        found_by_isrc=True,
    )
    base.update(kw)
    return Candidate(**base)


@pytest.fixture
def mcfg() -> MatchConfig:
    return MatchConfig()


@pytest.fixture
def cfg(tmp_path) -> Config:
    c = Config(library=tmp_path / "library", review=tmp_path / "library" / "_review", data=tmp_path / "data",
               inbox=tmp_path / "inbox")
    c.match.fingerprint = False
    c.delay_min = c.delay_max = 0
    c.ensure_dirs()
    return c
