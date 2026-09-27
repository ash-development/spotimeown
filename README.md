# spotimeown

Paste Spotify links and get tagged audio files. The tool won't save a file it can't prove is the right recording. Wrong-song matches go to a review list, never into your library.

Spotify supplies metadata only. Audio comes from your local library first, then YouTube Music (official Topic uploads), then plain YouTube as a last resort. Full design: [docs/SPEC.md](docs/SPEC.md).

> Personal use only. Downloading from YouTube without permission goes against YouTube's terms and, for most commercial releases, copyright. For radio or press work, use label and publicist promo files (put them in `local_library`).

## Setup (macOS)

```bash
brew install ffmpeg chromaprint uv deno   # deno 2+: yt-dlp needs it for YouTube's JS challenges
uv sync
cp .env.example .env              # fill in Spotify + AcoustID keys
cp config.example.toml config.toml
uv run spotimeown doctor          # shows anything still missing
```

- **Spotify:** create an app at developer.spotify.com. In Dev Mode the app owner needs Premium. Add `http://127.0.0.1:8888/callback` as a redirect URI and keep `SPOTIFY_REDIRECT_URI` set, because playlists only load for playlists you own or collaborate on, and that requires logging in as yourself. The first run opens a browser to log in.
- **AcoustID:** free key at acoustid.org/new-application. Without it, fingerprinting is off (see "Without fingerprinting" below).
- **YouTube bot checks:** run the downloader on your Mac or home network. Datacenter IPs get "confirm you're not a bot" blocks. If you're blocked at home too, export cookies and set `YTDLP_COOKIES`.

## Desktop shortcut (macOS)

```bash
./scripts/make-shortcut.sh   # puts spotimeown.app and Stop spotimeown.app on the Desktop
```

Double-click `spotimeown` to start the web UI in the background and open it in Chrome. Double-clicking again while it's running just opens Chrome. Double-click `Stop spotimeown` to shut it down. The server log is in `data/serve.log`.

## Sharing with others (WMSC staff)

Run it on your Mac and share it with Tailscale. Downloads still happen on your home connection, which YouTube doesn't block. Staff log in with a shared password, then download files (one at a time, or a whole batch as a zip) to upload to NexGen.

1. Set `SPOTIMEOWN_PASSWORD` in `.env`. Without it, only your own computer can use the site.
2. Start the site (Desktop shortcut or `uv run spotimeown serve`).
3. Log in to Tailscale, then share it:
   - **Funnel** (staff just open a link, no install): `tailscale funnel --bg 8765`
   - **Tailnet only** (more private, each person installs Tailscale): `tailscale serve --bg 8765`, then share your Mac with them from the Tailscale admin console.
4. `tailscale funnel status` (or `serve status`) shows the https link to send.

Your Mac has to be on and awake for staff to use it. Open folder only appears on your own computer.

## Use

```bash
uv run spotimeown get https://open.spotify.com/track/...   # tracks, albums, playlists, spotify: URIs, spotify.link
uv run spotimeown get "The Killers - Mr Brightside"        # song names work too (one per line in files/paste box)
uv run spotimeown get -f links.txt                         # links and song names, one per line
uv run spotimeown get -f data/reports/batch-3.csv          # retry only failed/rejected rows
uv run spotimeown resume                                   # continue after a crash or closed laptop
uv run spotimeown review list                              # needs-review tracks + top alternatives
uv run spotimeown review approve 42 | reject 42 | use 42 <youtube-url>
uv run spotimeown retag                                    # rewrite tags on files already downloaded
uv run spotimeown serve                                    # web UI at http://127.0.0.1:8765 (Open folder shows a song in Finder)
```

Each batch writes `data/reports/batch-N.csv` with one row per link: status, confidence, source URL, and the reason for any rejection.

## How a match is decided

1. **Search:** local library, then YouTube Music by ISRC, then `artist + title` (top 10), then plain YouTube.
2. **Hard filters** (fail = never downloaded): length off by more than 5 s (3% over 3 min); no Spotify artist in the candidate's artists/channel; a version word (live, remix, sped up, edit, ...) on one side only.
3. **Score 0–100:** ISRC hit 35, all artists 20, title similarity 20, length within 2 s 10, official Topic upload 10, album match 5.
4. **Fingerprint:** Chromaprint → AcoustID → MusicBrainz ISRCs. If Spotify's ISRC matches, the track is verified. If AcoustID confidently says it's another song by another artist, the file is deleted.
5. **Outcome:** verified (85+ or ISRC fingerprint) → library. 70–84 → `library/_review`. Below 70 → rejected. Plain YouTube is capped at review. Up to 3 candidates are tried per track.

All thresholds live in `config.toml` under `[match]`.

### Without fingerprinting

Without an ISRC hit a candidate can score at most 65, which is under the review threshold. So with fingerprinting off, only ISRC matches get saved. Set up AcoustID, or lower `review_threshold` if you'd rather review more tracks.

## Output

- `mp3` (default) is built for NexGen: one V0 encode, tags in ID3v2.3 with Latin-1 text plus an ID3v1 backup tag. Characters outside Latin-1 (curly quotes, dashes, non-Latin scripts) are swapped for plain equivalents. `m4a` copies YouTube's AAC stream with no re-encode. `opus` is native. Local-library files keep their original audio and only get new tags.
- Tags: title, artist (every artist, e.g. "Lil Nas X, Billy Ray Cyrus", with separate values in `ARTISTS` for Plex/Apple Music), album, year, comment = release date ("June 21, 2019"), album artist, track/disc, ISRC, explicit flag, cover art, label and genre (Deezer, then MusicBrainz), Spotify URL.
- Path template `{album_artist}/{album}/{disc}-{track:02} {title}.{ext}`, and singles go in `{album_artist}/Singles/`. A `cover.jpg` is written per album folder.
- Skips tracks whose ISRC is already in the library, and dedupes by track ID and ISRC within a batch.

## Develop

```bash
uv run pytest
```

Source adapters live in `src/spotimeown/sources/`. To add one, subclass `Source` (`search` + `fetch`) and register it in `sources/__init__.py`.
