# Using Playlistr

The idea: each year-end "best of" list becomes a private playlist on YouTube Music, Spotify or
Plex. You listen
through it, mark the albums you liked (**keep**) and the ones you didn't (**ignore**), and over
time Playlistr shows which sites' picks you tend to like.

You can do everything by talking to Claude, or in the web UI at `http://<server-ip>:8080`. Both
work on the same data, so mix them freely.

## The workflow

1. **Import a list**: the albums from one article, with their ranks.
2. **Match** each album to an album on your music service. Most match automatically; you check
   the rest.
3. **Build** the playlist. Albums go in rank order, track by track.
4. **Listen and decide**: keep or ignore albums. Ignoring removes the album from the playlist.

## Several music services

Each connected service (YouTube Music, Spotify, Plex) is a separate **provider**. A list is
matched and built on each one independently: matching on Spotify doesn't touch the YouTube Music
matches, and each gets its own playlist. In the web UI each list has a tab per connected service;
Claude uses the default one (`DEFAULT_PROVIDER`, else the first connected) unless you name one
("build it on Spotify too").

What's shared is **your verdict**: keep and ignore are about the album, not the service. Ignoring
an album removes it from every service's playlist, and a kept album shows as kept on every service
where its match is confirmed.

**Plex is different:** it searches your own library, not a catalog. "No match" there shows as
**not in library**: you don't have that album (or it's tagged very differently). That makes a
Plex tab a quick "which of these do I already own" check.

## What the statuses mean

The first four describe how matching went on the service you're looking at; the last two are your
verdict and apply everywhere.

| Status | Meaning | In the playlist? |
|---|---|---|
| pending | Not matched on this service yet | No |
| matched | Found with confidence (or you accepted it) | Yes, after a build |
| needs review | A plausible match that someone should check | No, until accepted |
| no match | Nothing close was found; there may be a weak "best guess". On Plex: **not in library** | No |
| kept | You liked it; can be sent to Lidarr | Yes |
| ignored | You didn't like it | No (its tracks are removed from every playlist) |

A kept album whose match on another service is still a guess shows that guess's status there
(with "kept" underneath) until you accept it.

How confident a match must be is set by `AUTO_MATCH_THRESHOLD` (85) and `REVIEW_THRESHOLD` (60):
a score of 85+ is matched, 60–85 needs review, below 60 is no match.

Some rules worth knowing:

- **Keep needs a confirmed match** on the service you're keeping it from. You can't keep an album
  whose match is still a guess (needs review / no match). Accept the guess first, or pick the
  right album.
- **Keep and ignore apply to one list.** The same album on two lists is two entries. Ignoring
  Neurosis on Metal Injection's list leaves it in Loudwire's playlist. Ask Claude to "ignore
  Neurosis on all lists" if you mean everywhere.
- **Everything is reversible.** Undo an ignore and rebuild, and the album goes back in its rank
  position.

## With Claude

Give Claude the article's URL:

> Here's Metal Injection's best of 2026: https://metalinjection.net/lists/best-metal-albums-2026.
> Make me a playlist.

Claude reads the article, imports it, matches it, shows you only the matches it's unsure about,
builds the playlist and gives you the link.

**If Claude can't read the page.** Some sites block automated readers (Metal Injection returns
"403 Forbidden"). Copy the list from the article (just the artist and album lines are enough)
and paste it into the chat with the URL. In Claude Code with the Chrome extension, Claude can
also read the page through your browser.

**Lists that aren't a simple top 25:**

- **Unranked lists** (alphabetical or by release date) are numbered in page order.
- **Two albums in one entry** (e.g. Converge's *Love Is Not Enough / Hum of Hurt*) become two
  entries. A single double album stays one.
- **Aggregator pages** like Album of the Year's per-site ratings list every album a site reviewed,
  hundreds of them. Tell Claude where to cut off ("top 25", "everything rated 4.5 and up").
- **Honorable mentions** are left out unless you ask for them.

**Things you can say afterwards:**

| You say | What happens |
|---|---|
| "ignore #14, keep #3 and #22" on Loudwire | Ranks are looked up on that list; #14's tracks leave the playlist |
| "keep everything Angry Metal Guy rated 5.0" | One bulk keep for those albums |
| "ignore the rock albums on the Loudwire list" | Claude picks them, then one bulk ignore |
| "#7 matched the wrong album, it should be the 2026 one" | Claude searches again and swaps it in place |
| "which albums are on more than one list?" | The overlap report |
| "which site's picks do I like most?" | Sources with their kept rates |
| "add #26 Artist - Album to that list and update the playlist" | Adds, matches and builds |
| "build the Decibel list on Spotify too" | Matches and builds it there, with its own playlist |
| "which albums on that list do I have in Plex?" | Matches it on Plex; the rest show as not in library |
| "send the kept albums from Decibel to Lidarr" | Adds them to Lidarr and shows the ones it couldn't place |

Playlists are named "\<source> – \<list title>"; ask for a different name before the first build.

## In the web UI

**New list:** the source (site name), title, year and article URL, then one album per line:

```
1. Ulcerate - Cutting the Throat of God
2) Deafheaven – Lonely People With Power
#3 Gojira — Fortitude (2021)
Spirit Adrift - Infinite Illumination
```

The separator between artist and album can be `-`, `–` or `—` with spaces around it. A trailing
`(2021)` or `[2021]` is read as the year. Lines without a number get the next rank after the
highest one so far. Reuse the exact source name of earlier lists so its stats group together.

**List page:**

- **Tabs** at the top switch between your connected services; everything below them (matches,
  buttons, the playlist) is for that service.
- **Match pending** searches the service for every unmatched album (about a second each).
  **Re-match all** searches again for everything you haven't confirmed, kept, ignored or built.
- **Build playlist** / **Update playlist** creates the playlist and adds whatever's missing. It's
  always safe to press again.
- Each row shows what the list said, the status, the match score and the matched album (a link).
  Row buttons:
  - **Accept**: confirm a "best guess" as the right album.
  - **Keep** / **Ignore**: your verdict (for every service).
  - **Undo**: back to matched (an un-ignored album returns on the next Update playlist).
  - **other matches**: pick another search result with **Use**, search with your own words, or
    paste an album id. On YouTube Music that's the `MPREb_...` id from Playlistr's own album links
    (`music.youtube.com/browse/MPREb_...`); the address YouTube Music shows on an album page
    (`playlist?list=OLAK5...`) won't work here. On Spotify it's the id at the end of
    `open.spotify.com/album/<id>`; on Plex, the number after `/library/metadata/` in the album's
    address. Searching with your own words is usually easier.
  - **edit**: fix the artist, album or rank if the import got it wrong.
- **Bulk actions:** tick rows (or the box in the header for all), then **Keep**, **Ignore** or
  **Accept**. Albums that can't take the action are listed by rank and the rest go ahead.
- **Add more entries** and **Edit or delete this list** are at the bottom. Deleting a list never
  deletes its playlists.

**Sources:** each site with its lists and **kept rate**: kept ÷ (kept + ignored), i.e. how often
its picks landed with you. Albums you haven't decided on don't count. You can edit each site's
domain and notes.

**Overlap:** albums that appear on several lists (by their album on one service), optionally for
one year.

**Setup:** each music service, whether it's connected and which is the default. Each one's page
is where to connect, reconnect or disconnect it; the Plex page also chooses which music
libraries are searched. Lidarr is connected there too.

## Sending kept albums to Lidarr

With Lidarr connected, each row of a list says what Lidarr already has of that album a moment
after the page opens: **in Lidarr · downloaded**, **4 of 10 tracks**, **not downloaded**, or
(for kept albums) **not in Lidarr**. This only reads Lidarr, changing nothing, and an album
that's already downloaded loses its **Send to Lidarr** button. The answers are kept for five
minutes; if Lidarr can't be reached the row says **Lidarr: couldn't check**.

Albums you've sent show how the download is going: **searching…** (for two minutes after
sending), **downloading 45%**, **importing**, then **downloaded**, or **download failed** with
Lidarr's reason. While an album is searching, downloading or importing, its line checks again
every 15 seconds; the others don't poll at all.

With Lidarr connected, a list page has a **Send kept to Lidarr** button, and each kept row
has a **Send to Lidarr** button for just that album. For each kept album not sent yet,
Lidarr looks it up on MusicBrainz:

- **A confident match** is added to Lidarr, monitored, and Lidarr searches for it. If its artist
  is new to Lidarr, the artist is added with no other albums monitored. An album that was
  already in Lidarr isn't added twice: the row says whether it's already downloaded (left
  alone), partly downloaded or not downloaded yet (both monitored and searched for). The
  album then shows **in Lidarr**, linking to it there.
- **A plausible match** shows **Lidarr: pick album** under its status, with the closest
  MusicBrainz albums. Click **Use** on the right one, or paste a MusicBrainz release group id.
- **Nothing close** shows **Lidarr: not on MusicBrainz**. Small-label albums often aren't
  there yet; **Look up again** later.

Pressing the button again only sends albums kept since. Un-keeping or ignoring an album
doesn't remove it from Lidarr.

## How playlists behave

- Albums are added track by track rather than as album links, so ignoring an album removes
  exactly its tracks and nothing else.
- Albums added later (an accepted guess, an un-ignore, a rematch) are moved into rank position.
- Rebuilding never re-adds ignored albums and never duplicates tracks.
- You can edit a playlist by hand in the service's app; Playlistr finds its own rows again when
  it needs to.
- Playlists are created along with their first album, so building a list with nothing matched
  yet doesn't create an empty playlist.

## Other ways in

- The JSON API is documented at `http://<server-ip>:8080/api/docs`.
- Endpoints that touch a music service take `?provider=ytm|spotify|plex`.
- `GET /api/health` reports each service's connection (`saved`, `file`/`env`, `missing` or
  `fake`); `GET /api/providers` has the details and which one is the default.
