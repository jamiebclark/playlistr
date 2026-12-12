# Using Playlistr

The idea: each year-end "best of" list becomes a private YouTube Music playlist. You listen
through it, mark the albums you liked (**keep**) and the ones you didn't (**ignore**), and over
time Playlistr shows which sites' picks you tend to like.

You can do everything by talking to Claude, or in the web UI at `http://<server-ip>:8080`. Both
work on the same data, so mix them freely.

## The workflow

1. **Import a list**: the albums from one article, with their ranks.
2. **Match** each album to a YouTube Music album. Most match automatically; you check the rest.
3. **Build** the playlist. Albums go in rank order, track by track.
4. **Listen and decide**: keep or ignore albums. Ignoring removes the album from the playlist.

## What the statuses mean

| Status | Meaning | In the playlist? |
|---|---|---|
| pending | Not matched yet | No |
| matched | Found on YouTube Music with confidence (or you accepted it) | Yes, after a build |
| needs review | A plausible match that someone should check | No, until accepted |
| no match | Nothing close was found; there may be a weak "best guess" | No |
| kept | You liked it (future: send to Lidarr) | Yes |
| ignored | You didn't like it | No (its tracks are removed) |

How confident a match must be is set by `AUTO_MATCH_THRESHOLD` (85) and `REVIEW_THRESHOLD` (60):
a score of 85+ is matched, 60–85 needs review, below 60 is no match.

Some rules worth knowing:

- **Keep needs a confirmed match.** You can't keep an album whose match is still a guess (needs
  review / no match). Accept the guess first, or pick the right album.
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

- **Match pending** searches YouTube Music for every unmatched album (about a second each).
  **Re-match all** searches again for everything you haven't confirmed, kept, ignored or built.
- **Build playlist** / **Update playlist** creates the playlist and adds whatever's missing. It's
  always safe to press again.
- Each row shows what the list said, the status, the match score and the YouTube Music album
  (a link). Row buttons:
  - **Accept**: confirm a "best guess" as the right album.
  - **Keep** / **Ignore**: your verdict.
  - **Undo**: back to matched (an un-ignored album returns on the next Update playlist).
  - **other matches**: pick another search result with **Use**, search with your own words, or
    paste a YouTube Music album id (`MPREb_...`). Those ids appear in Playlistr's own album links
    (`music.youtube.com/browse/MPREb_...`); the address YouTube Music shows on an album page
    (`playlist?list=OLAK5...`) won't work here. Searching with your own words is usually easier.
  - **edit**: fix the artist, album or rank if the import got it wrong.
- **Bulk actions:** tick rows (or the box in the header for all), then **Keep**, **Ignore** or
  **Accept**. Albums that can't take the action are listed by rank and the rest go ahead.
- **Add more entries** and **Edit or delete this list** are at the bottom. Deleting a list never
  deletes its YouTube Music playlist.

**Sources:** each site with its lists and **kept rate**: kept ÷ (kept + ignored), i.e. how often
its picks landed with you. Albums you haven't decided on don't count. You can edit each site's
domain and notes.

**Overlap:** albums that appear on several lists, optionally for one year.

**YouTube Music:** which account is connected, and where to reconnect or disconnect.

## How playlists behave

- Albums are added track by track rather than as album links, so ignoring an album removes
  exactly its tracks and nothing else.
- Albums added later (an accepted guess, an un-ignore, a rematch) are moved into rank position.
- Rebuilding never re-adds ignored albums and never duplicates tracks.
- You can edit a playlist by hand in YouTube Music; Playlistr finds its own rows again when it
  needs to.

## Other ways in

- The JSON API is documented at `http://<server-ip>:8080/api/docs`.
- `GET /api/health` reports whether YouTube Music is connected (`saved`, `file`, `missing` or
  `fake`).
