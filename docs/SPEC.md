# Spotify Downloader: Project Spec

Sep 25, 2026 · @ash

## Overview and goals

The tool takes one or many Spotify links, finds the matching audio, tags it with Spotify's metadata, and refuses to save a file it can't prove is the right recording. The main difference from existing Spotify downloaders is that wrong-song matches get caught and flagged instead of silently saved.

**Success criteria**

- Zero wrong songs saved as "verified." A track that can't be confirmed goes to a review list, not your library.
- Every file carries title, artist(s), album, track number, release date, ISRC, and cover art.
- A batch of 200 links runs unattended and can resume after a crash or closed laptop.
- At the end of each batch you get a report: verified, needs review, failed, with the reason for each.

**Out of scope for v1:** podcasts, audiobooks, music videos, lyrics syncing, and any kind of public or multi-user hosting.

## Sourcing and legal

Spotify is used for metadata only. The audio comes from a separate source, the same way tools like spotDL work. Spotify's streams are DRM-protected, and ripping them breaks both Spotify's terms and anti-circumvention law, so the tool never touches Spotify audio.

**Audio sources, in priority order**

1. **Local library.** If the track already exists on disk (a Bandcamp purchase, a promo file from a label or publicist), use it and just fix the tags. This is the cleanest option legally and quality-wise.
2. **YouTube Music**, fetched with yt-dlp. Official "Topic" channel uploads come from the label's distributor and are usually the exact master Spotify has.
3. **Plain YouTube videos**, only as a last resort and never auto-verified (see Match verification).

Each source is a plug-in "adapter," so a new one can be added later without touching the matching logic.

**Legal note:** downloading from YouTube without permission still goes against YouTube's terms and, for most commercial releases, copyright. Keep it to personal use. For radio or press work, promo files from labels and publicists are the safe route.

**Practical note:** YouTube often blocks downloads from datacenter IPs like a Hetzner box with "confirm you're not a bot" checks. Plan to run the download worker on your Mac or home network, even if the web UI lives on ASHubuntu.

## Inputs and bulk mode

You paste any number of links (one per line, or mixed in with other text) or drop in a .txt/.csv file. The tool pulls out every Spotify URL, expands albums into tracks, and queues each track as its own job.

| Input | What happens | Notes |
| --- | --- | --- |
| Track link (`open.spotify.com/track/...`) | One job | Also accepts `spotify:track:` URIs and `spotify.link` short links |
| Album link | One job per track, tagged with track and disc numbers |  |
| Playlist link | One job per track | Spotify's API now only returns contents of playlists you own or collaborate on. For someone else's playlist, save a copy to your account first |
| Artist link | Not supported in v1 | Too easy to accidentally queue hundreds of songs |
| Non-Spotify text | Ignored and listed in the report |  |

**Bulk behavior**

- **Dedupe** by Spotify track ID, then by ISRC, so the same song pasted twice or appearing on an album and a single only downloads once.
- **Skip existing:** if a file with the same ISRC is already in the output folder, mark it "already have" and move on.
- **Queue with a concurrency limit** (default 3 downloads at once) plus a short random delay, to avoid rate limits on both Spotify and YouTube.
- **Resumable:** job state lives in a small SQLite file. Closing the app mid-batch and reopening picks up where it left off.
- **Retries:** network errors retry 3 times with backoff; matching failures do not retry, they go to review.

## Metadata

Spotify is the source of truth for every tag it still provides. Two free APIs fill the gaps Spotify's 2026 changes left, both looked up by ISRC so there's no guessing.

| Tag | Primary source | Fallback | ID3 frame |
| --- | --- | --- | --- |
| Title | Spotify |  | TIT2 |
| Artist(s), all of them | Spotify |  | TPE1 |
| Album artist | Spotify |  | TPE2 |
| Album | Spotify |  | TALB |
| Track / disc number | Spotify |  | TRCK / TPOS |
| Release date | Spotify |  | TDRC |
| ISRC | Spotify (`external_ids`) | Deezer | TSRC |
| Explicit flag | Spotify |  | iTunes advisory atom (M4A) |
| Cover art, 640px | Spotify | Deezer (1000px) | APIC |
| Record label | Deezer | MusicBrainz | TPUB |
| Genre | Deezer | MusicBrainz tags | TCON |
| Spotify track URL | Spotify |  | WOAS + comment |

**API setup:** Spotify's Development Mode now requires the app owner to have Premium, allows up to 5 users per app, removed batch lookups (one request per track), and dropped the album `label` field ([migration guide](https://developer.spotify.com/documentation/web-api/tutorials/february-2026-migration-guide), [TechCrunch](https://techcrunch.com/2026/02/06/spotify-changes-developer-mode-api-to-require-premium-accounts-limits-test-users/)). ISRCs were briefly removed and then restored in March 2026. That's fine for a personal tool, but cache every Spotify response so re-runs don't burn requests.

**Multiple artists** are written as separate values (ID3v2.4 null-separated), not a single "A, B & C" string, so Apple Music, Plex and similar apps index features correctly.

## Match verification

Every candidate has to pass hard filters, earn a confidence score, and ideally get confirmed by an audio fingerprint before it counts as the right song. Most "wrong song, same title" mistakes happen because other downloaders match on title text alone. Here, a candidate with the right title but the wrong artist or length is thrown out before it's ever downloaded.

```mermaid
flowchart TD
  A[Spotify track<br/>title, artists, length, ISRC] --> B[Search sources<br/>ISRC first, then artist + title]
  B --> C{Hard filters}
  C -- fail --> R[Rejected<br/>not saved]
  C -- pass --> D[Score top candidates]
  D --> E[Download best candidate]
  E --> F{Fingerprint via AcoustID}
  F -- ISRC matches --> V[Verified]
  F -- different song --> R
  F -- no data --> G{Score 85+?}
  G -- yes --> V
  G -- 70 to 84 --> Q[Needs review]
  G -- under 70 --> R
```

The fingerprint check is the strongest proof, but AcoustID has thin coverage for smaller bands, so the score still matters.

**Step 1: Search.** Search YouTube Music by ISRC first, which often lands directly on the official Topic upload. If that comes up empty, search `artist + title` and collect the top 10 results.

**Step 2: Hard filters.** A candidate is dropped if any of these are true:

- Length differs from Spotify by more than 5 seconds (or 3% for tracks over 3 minutes).
- None of the Spotify artists appear in the candidate's artist/channel name (normalized: lowercase, accents stripped, "the" and punctuation removed).
- A version word appears on one side but not the other: live, remix, acoustic, cover, karaoke, instrumental, sped up, slowed, nightcore, 8D, demo, edit, version.

**Step 3: Score (0 to 100).**

| Signal | Points |
| --- | --- |
| Found through the ISRC search | 35 |
| Artist match (all Spotify artists present) | 20 |
| Title similarity (fuzzy, after stripping "feat." and brackets) | 20 |
| Length within 2 seconds | 10 |
| Official Topic channel or verified artist channel | 10 |
| Album name matches | 5 |

**Step 4: Fingerprint.** After download, run Chromaprint (`fpcalc`) and look the result up on AcoustID. That returns MusicBrainz recordings, which carry ISRCs. If one matches Spotify's ISRC, the track is verified no matter the score. If AcoustID confidently says it's a different recording by a different artist, the file is deleted.

**Outcomes**

- **Verified:** tagged and moved into your library.
- **Needs review:** tagged and kept in a separate `_review` folder. The review screen shows the Spotify track and the candidate side by side with a 15-second preview, the top 5 alternatives, and a box to paste your own YouTube link.
- **Rejected:** nothing saved; the report lists the reason (for example "length off by 41s" or "artist mismatch").

All thresholds live in a config file so they can be tuned after testing on real batches.

## Output

Files keep the source's original audio stream wherever possible, because re-encoding lossy audio only loses quality. YouTube Music audio tops out around 128 to 256 kbps, so a "320 kbps MP3" made from it is just a bigger file, not a better one.

| Format | When to use | Conversion |
| --- | --- | --- |
| M4A (AAC) | Default. Plays everywhere, including Apple Music and phones | None if the source is AAC; otherwise one encode at 256 kbps |
| Opus | Smallest files, best quality per MB | None (native YouTube format) |
| MP3 | Only for software that needs it, like some radio automation systems | One encode at V0 |
| Original | Local-library adapter | Tags only, audio untouched |

**File naming** uses a template in the config. Default: `{album_artist}/{album}/{disc}-{track:02} {title}.m4a`. Singles go in `{album_artist}/Singles/`. Characters that break file systems (`/ : ? * " < > |`) are replaced.

**Cover art** is embedded in every file, and `cover.jpg` is also written once per album folder.

**Batch report** is saved as a CSV (and shown on screen) with one row per link: Spotify URL, title, artist, status, confidence score, the source URL used, and the reason for any rejection. The CSV can be pasted straight back in to retry only the failed rows.

## Architecture and stack

A Python app with a CLI first and a small web UI on top, all running locally on your Mac. It can later be packaged as a Docker Compose stack if you want the UI on ASHubuntu with the worker still running at home.

```mermaid
flowchart LR
  UI[Web UI / CLI] --> Q[Job queue<br/>SQLite]
  Q --> M[Metadata service<br/>Spotify, Deezer, MusicBrainz]
  Q --> S[Source adapters<br/>local, YT Music, YouTube]
  S --> V[Verifier<br/>filters, score, fingerprint]
  V --> T[Tagger + file writer]
  T --> L[Library folder<br/>+ report CSV]
```

| Piece | Tool | Why |
| --- | --- | --- |
| Language | Python 3.12 | Every library below is Python |
| Spotify API | spotipy | Handles auth and token refresh |
| YouTube Music search | ytmusicapi | Returns structured results (artist, album, length, Topic flag) instead of scraped titles |
| Downloading | yt-dlp + ffmpeg | Standard, actively maintained |
| Fingerprinting | Chromaprint `fpcalc` + pyacoustid | Free AcoustID API key |
| Fuzzy text matching | rapidfuzz | Fast title and artist similarity |
| Tagging | mutagen | Writes ID3v2.4, MP4 and Opus tags |
| Job state | SQLite | Resume support, no server needed |
| Web UI | FastAPI + a single HTML page | Paste box, live progress, review screen |

**Build vs. extend:** spotDL already covers searching, downloading, and tagging. A faster path is to use it as a library for downloads and write only the verifier, review queue, and report yourself. The downside is less control over how it picks candidates, since its matcher is the part causing wrong songs.

**Secrets** (Spotify client ID/secret, AcoustID key, optional YouTube cookies) go in a `.env` file that's never committed.

## Milestones and open questions

| # | Milestone | Done when |
| --- | --- | --- |
| 1 | Single-track CLI | One Spotify link in, one correctly tagged M4A out |
| 2 | Verifier | Filters, scoring and fingerprinting pass a 50-track test set that includes known trap songs (same title, different artist; live vs. studio; sped-up versions) with zero wrong "verified" results |
| 3 | Bulk mode | Paste box or file input, album and playlist expansion, dedupe, resume after a forced quit |
| 4 | Review queue + report | Side-by-side review screen, manual link override, CSV report with retry |
| 5 | Web UI | Local page with live progress per track |
| 6 | Optional: Docker deploy | UI on ASHubuntu behind Apache, worker on home network |

The test set in milestone 2 matters most. Collect songs that other downloaders got wrong for you before, since those are the real failure cases.

**Open questions**

- [ ] Which format do you want by default: M4A, Opus, or MP3?
- [ ] Should "needs review" tracks be saved to disk at all, or only listed until you approve them?
- [ ] Do you already have a local library (Bandcamp, promos) the tool should check before downloading?
- [ ] Where should the finished library live: a Mac folder, an external drive, or the server?

## Sources

- [Spotify: February 2026 Web API Dev Mode changes](https://developer.spotify.com/documentation/web-api/tutorials/february-2026-migration-guide)
- [TechCrunch: Spotify changes developer mode API to require Premium](https://techcrunch.com/2026/02/06/spotify-changes-developer-mode-api-to-require-premium-accounts-limits-test-users/)
- [rspotify issue #550: field-level list of the 2026 changes](https://github.com/ramsayleung/rspotify/issues/550)
