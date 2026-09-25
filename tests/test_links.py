from spotimeown.links import SpotifyLink, extract_links

TRACK = "https://open.spotify.com/track/3n3Ppam7vgaVa1iaRUc9Lp"


def no_resolve(url):
    raise AssertionError("should not resolve")


def test_mixed_text():
    text = f"""check this {TRACK}?si=abc123 out
    spotify:album:4OHNH3sDzIxnmUADXzv2kT
    https://open.spotify.com/intl-de/playlist/37i9dQZF1DXcBWIGoYBM5M
    just some words
    https://open.spotify.com/artist/0C0XlULifJtAgn6ZNCW2eu
    """
    ex = extract_links(text, resolve=no_resolve)
    assert ex.links == [
        SpotifyLink("track", "3n3Ppam7vgaVa1iaRUc9Lp"),
        SpotifyLink("album", "4OHNH3sDzIxnmUADXzv2kT"),
        SpotifyLink("playlist", "37i9dQZF1DXcBWIGoYBM5M"),
    ]
    assert "just some words" in ex.ignored
    assert any("artist links not supported" in i for i in ex.ignored)


def test_two_links_one_line():
    ex = extract_links(f"{TRACK} {TRACK.replace('3n3P', '4n3P')}", resolve=no_resolve)
    assert len(ex.links) == 2


def test_short_link():
    ex = extract_links("https://spotify.link/AbCdEf", resolve=lambda u: TRACK + "?si=x")
    assert ex.links == [SpotifyLink("track", "3n3Ppam7vgaVa1iaRUc9Lp")]


def test_short_link_unresolved():
    ex = extract_links("https://spotify.link/AbCdEf", resolve=lambda u: None)
    assert not ex.links and "did not resolve" in ex.ignored[0]


def test_report_csv_retries_only_failed():
    csv_text = (
        "spotify_url,title,artist,status,confidence,source_url,reason,path\n"
        f"{TRACK},A,B,verified,90,,,\n"
        "https://open.spotify.com/track/1111111111111111111111,A,B,failed,,,timeout,\n"
        "https://open.spotify.com/track/2222222222222222222222,A,B,rejected,,,artist mismatch,\n"
        "https://open.spotify.com/track/3333333333333333333333,A,B,needs_review,75,,,\n"
    )
    ex = extract_links(csv_text, resolve=no_resolve)
    assert [l.id for l in ex.links] == ["1" * 22, "2" * 22]
