"""Trap cases: the ways other downloaders save the wrong song."""

from spotimeown.models import Status
from spotimeown.textnorm import artist_in, clean_title, version_words
from spotimeown.verify import FP_DIFFERENT, FP_MATCH, FP_NONE, decide, hard_filter, rank, score

from .conftest import make_cand, make_meta


def test_artist_normalization():
    assert artist_in("The Killers", "Killers - Topic")
    assert artist_in("Beyoncé", "Beyonce")
    assert artist_in("blink-182", "blink 182")
    assert artist_in("Taylor Swift", "TaylorSwiftVEVO")
    assert artist_in("Simon & Garfunkel", "Simon and Garfunkel")
    assert not artist_in("Ash", "Flashback Records")
    assert not artist_in("", "anything")


def test_version_words_count():
    assert version_words("Song (Live at Wembley)") == {"live": 1}
    assert version_words("Live Forever (Live)") == {"live": 2}
    assert version_words("song - sped-up") == {"sped up": 1}
    assert version_words("Radio Edition") == {}


def test_clean_title():
    assert clean_title("Song (feat. X) [Remastered]") == "song"
    assert clean_title("Song feat. X") == "song"
    assert clean_title("The Killers - Mr. Brightside (Official Video)", ["The Killers"]) == "mr brightside"
    assert clean_title("Dance With Me") == "dance with me"


def test_passes_clean_match(mcfg):
    assert hard_filter(make_meta(), make_cand(), mcfg) is None


def test_same_title_different_artist(mcfg):
    c = make_cand(artists=["Cover Band"], channel="Cover Band - Topic")
    assert hard_filter(make_meta(), c, mcfg) == "artist mismatch"


def test_live_vs_studio(mcfg):
    c = make_cand(title="Mr. Brightside (Live from Glastonbury)")
    assert "version mismatch" in hard_filter(make_meta(), c, mcfg)


def test_live_forever_needs_equal_counts(mcfg):
    meta = make_meta(title="Live Forever", artists=["Oasis"], duration_ms=276_000)
    ok = make_cand(title="Live Forever", artists=["Oasis"], duration_s=276)
    live = make_cand(title="Live Forever (Live)", artists=["Oasis"], duration_s=276)
    assert hard_filter(meta, ok, mcfg) is None
    assert "live" in hard_filter(meta, live, mcfg)


def test_sped_up(mcfg):
    c = make_cand(title="Mr. Brightside (Sped Up)", duration_s=220)
    assert "sped up" in hard_filter(make_meta(), c, mcfg)


def test_version_only_on_spotify_side(mcfg):
    meta = make_meta(title="Mr. Brightside - Radio Edit")
    assert "Spotify side" in hard_filter(meta, make_cand(), mcfg)


def test_length_tolerance(mcfg):
    short = make_meta(duration_ms=150_000)  # under 3 min: 5 s
    assert hard_filter(short, make_cand(duration_s=156), mcfg) == "length off by 6s"
    assert hard_filter(short, make_cand(duration_s=154), mcfg) is None
    long = make_meta(duration_ms=300_000)  # over 3 min: 3% = 9 s
    assert hard_filter(long, make_cand(duration_s=308), mcfg) is None
    assert hard_filter(long, make_cand(duration_s=341), mcfg) == "length off by 41s"
    assert hard_filter(long, make_cand(duration_s=None), mcfg) == "unknown length"


def test_score_perfect(mcfg):
    s, b = score(make_meta(), make_cand(), mcfg)
    assert s == 100 and b["isrc"] == 35


def test_score_without_isrc_caps_at_65(mcfg):
    s, _ = score(make_meta(), make_cand(found_by_isrc=False), mcfg)
    assert s == 65


def test_score_missing_feature(mcfg):
    meta = make_meta(artists=["The Killers", "Guest"])
    _, b = score(meta, make_cand(), mcfg)
    assert b["artist"] == 10


def test_rank_orders_and_filters(mcfg):
    good = make_cand(id="good")
    meh = make_cand(id="meh", found_by_isrc=False)
    wrong = make_cand(id="wrong", artists=["Someone"], channel="")
    ranked = rank(make_meta(), [meh, wrong, good], mcfg)
    assert [c.id for c in ranked] == ["good", "meh"]
    assert wrong.rejected == "artist mismatch"


def test_decide(mcfg):
    c = make_cand(score=90)
    assert decide(c, FP_NONE, mcfg)[0] == Status.VERIFIED
    assert decide(c, FP_DIFFERENT, mcfg)[0] == Status.REJECTED
    assert decide(make_cand(score=75), FP_NONE, mcfg)[0] == Status.REVIEW
    assert decide(make_cand(score=60), FP_NONE, mcfg)[0] == Status.REJECTED
    assert decide(make_cand(score=40), FP_MATCH, mcfg)[0] == Status.VERIFIED


def test_plain_youtube_never_verified(mcfg):
    c = make_cand(source="youtube", score=100)
    assert decide(c, FP_MATCH, mcfg)[0] == Status.REVIEW
    assert decide(c, FP_NONE, mcfg)[0] == Status.REVIEW


def test_isrc_points_need_matching_title(mcfg):
    # Same artist, same length, wrong song returned by an ISRC search that YouTube doesn't index.
    c = make_cand(title="Somebody Told Me", album="Hot Fuss")
    s, b = score(make_meta(), c, mcfg)
    assert "isrc" not in b and s < mcfg.review_threshold
