# ytm-bestof — Spec for Claude Code

A small self-hosted web app that tracks year-end "best of" album lists (e.g. MetalSucks, Decibel, Angry Metal Guy), turns each one into a YouTube Music playlist for previewing, and records which albums I kept or dismissed, so I can tell which sites are worth following. Claude talks to it through an MCP server. Later phases hand kept albums to Lidarr.

## 1. How it's used

1. In a Claude chat I paste a list URL. Claude reads the article and extracts `[{rank, artist, album, year?}]`.
2. Claude calls `create_list` → `match_list`. The service searches YTM and returns a match report.
3. Claude shows me the `needs_review` / `no_match` entries. I pick alternatives (`rematch_entry`) or skip them.
4. Claude calls `build_playlist`. A private YTM playlist appears, albums in rank order.
5. While I'm listening I say "ignore #14, keep #3 and #22". Ignored albums are **removed from the playlist**.
6. Over time, per-source stats show which sites surface albums I keep.

**Responsibility split:** Claude does the extraction, which is the fuzzy part. The service is deterministic: it has **no LLM inside**, and it does the matching, YTM mutations and bookkeeping.

## 2. Decisions already made

| Topic | Decision |
|---|---|
| Language | Python 3.12+ (ytmusicapi is Python) |
| Web | FastAPI. JSON API under `/api/*`. Server-rendered Jinja2 + HTMX UI that calls the **same service layer**, so a future SPA can replace the UI by consuming `/api` without touching the logic |
| DB | SQLite (WAL) via SQLModel, file in `/data` |
| MCP | `fastmcp` package (v4.x was installed when this was written) over Streamable HTTP |
| MCP auth | GitHub OAuth via fastmcp's `GitHubProvider` (free). Restricted to an allowlist of GitHub usernames |
| YTM | `ytmusicapi` with **browser-header auth** (`browser.json`) |
| Deploy | Docker Compose on Unraid. I run the reverse proxy myself |
| UI | Functional first. Must not block a nicer UI later (see the API-first point above) |

### Two ports, one process
- **`UI_PORT` 8080**: web UI + `/api`. **LAN only**, never exposed. It can mutate my YTM account and has no auth of its own.
- **`MCP_PORT` 8081**: the MCP endpoint (`/mcp`) plus fastmcp's OAuth routes (`/.well-known/*`, `/authorize`, `/token`, `/register`, `/auth/callback`, consent page). This is the **only** port the reverse proxy exposes publicly.
- Run both uvicorn servers in one asyncio loop (or two processes sharing the SQLite file). Both use the same service layer.

## 3. Architecture

```
app/
  config.py      env settings (dataclass, no extra deps)
  models.py      SQLModel tables
  db.py          engine (WAL, foreign_keys=ON), session_scope()
  matching.py    normalize + score album search results (any provider)
  errors.py      ProviderError, the base of each service's error
  providers.py   Provider protocol, YTMProvider adapter, FakeProvider, registry/default
  ytm.py         YTMClient protocol, RealYTM (ytmusicapi), FakeYTM (tests / YTM_FAKE=1)
  spotify.py     Spotify Web API client + PKCE login (httpx), SpotifyProvider
  plex.py        Plex server calls (plexapi), PlexProvider
  service.py     all business logic; returns plain JSON-serializable dicts
  api.py         FastAPI router /api/* -> service
  ui.py          Jinja/HTMX routes -> service
  templates/
  mcp_server.py  FastMCP tools -> service (run sync service calls via anyio.to_thread)
  main.py        starts UI server + MCP server
tests/
Dockerfile, docker-compose.yml, .env.example, README.md
```

Rule: **service.py is the only place with logic.** api.py, ui.py and mcp_server.py are thin adapters.

## 4. Data model

```
source         id, name (unique, case-insensitive), domain, notes, created_at
bestof_list    id, source_id, title, year, url (unique), notes, created_at
entry          id, list_id, rank, artist, album, year_hint, verdict (null | kept | ignored),
               note, updated_at
entry_match    id, entry_id, provider (ytm | spotify | plex), status, score, manual,
               album_id, title, artist, year, type,
               candidates (JSON: top 5 alternatives {score, id, title, artist, year, type}),
               in_playlist, updated_at                           UNIQUE(entry_id, provider)
list_playlist  id, list_id, provider, playlist_id                UNIQUE(list_id, provider)
entry_track    id, match_id, position, track_id, item_id         UNIQUE(match_id, track_id)
```

Each provider ("ytm", "spotify", "plex") has its own match per entry and its own playlist per
list. `entry_match.status`: `pending → matched | needs_review | no_match`. The user's verdict
(`kept` / `ignored`) is on the entry and applies to every provider: ignoring removes the album
from every playlist. The status shown for an entry on a provider is `ignored` if ignored, `kept`
if kept and matched there, else the match status. An album belongs in a provider's playlist when
its match there is `matched` and it isn't ignored.

`entry_track` exists because removing or moving a playlist row needs that row's own id
(`item_id`): YTM's `setVideoId` (see §7), Plex's `playlistItemID`, or on Spotify the track URI
(rows have no id there; adds skip tracks already present, so a URI is unique in the playlist).
Without it, "ignore album" can't work. v0.3 databases (one YTM match on the entry) are
migrated in place on startup (`db.migrate_v03`).

Leave room for Phase 3 (§10): add an `album` identity table or `mb_release_group_id` / `lidarr_status` columns. A migration tool (Alembic) is optional. A simple versioned `ALTER TABLE` runner is fine.

## 5. Matching (matching.py)

- `normalize()`: NFKD, strip accents, lowercase, `&`→`and`, strip punctuation, collapse whitespace, drop a leading "the ". For album titles also strip parentheticals containing deluxe/edition/remaster/bonus/expanded/anniversary/version/explicit.
- Score each search result 0–100 with rapidfuzz: `max(token_sort_ratio, ratio)` for artist (best over each listed artist and their joined names) and for title. Combined = 0.5·artist + 0.5·title.
  - Artist < 70 → cap at 50. A perfect title by the wrong band is the most common bad match for metal ("Ascension", "Void"…).
  - Title < 60 → cap at 55.
  - Year hint ±1 → +5. Otherwise −10. Type "Album" → +1 (tie-breaker).
- Search `"{artist} {album}"` with `filter="albums"`. If the best score is under the auto threshold, also search `"{album}"` alone and merge (dedupe by browseId).
- Thresholds (env): `AUTO_MATCH_THRESHOLD=85` → `matched`. `REVIEW_THRESHOLD=60` → `needs_review`. Below → `no_match`.
- Throttle YTM calls (`YTM_REQUEST_DELAY`, default 0.4 s).

## 6. Service operations (also the MCP tool set)

Keep the MCP tool list small, with good docstrings, because Claude reads them.

| Tool | Behaviour |
|---|---|
| `list_sources()` | Per source: lists, years, entry counts by status, `kept_rate = kept/(kept+ignored)` |
| `find_lists(source?, year?)` | List summaries with counts and playlist URL |
| `get_list(list_id)` | Full list with entries, ordered by rank |
| `create_list(url, source, title, entries[], year?, notes?)` | Get-or-create the source (domain from the URL). Error if the URL already exists (return its id and point to `add_entries`) |
| `add_entries(list_id, entries[])` | For lists extracted in chunks |
| `match_list(list_id, rematch_all=false)` | Match pending entries. Return the list plus `needs_attention` and per-entry `errors` (one failure must not abort the run) |
| `build_playlist(list_id, title?)` | Create the playlist if missing (privacy from `PLAYLIST_PRIVACY`, default PRIVATE; description = source URL). Add every matched/kept entry not yet `in_playlist`, **in rank order** |
| `set_entry_status(entry_id, status, note?)` | `ignored` removes its tracks from the playlist. `kept` / `matched` need a YTM match |
| `rematch_entry(entry_id, browse_id? \| query?)` | Point the entry at a different album. If the old one was in the playlist, swap tracks |
| `update_entry(entry_id, artist?, album?, rank?)` | Fix extraction typos. Resets to pending if the text changed |
| `overlap(year?, min_lists=2)` | Albums on several lists, grouped by YTM browseId |

Also via `/api` + UI only (not MCP): `update_list`, `update_source(notes, domain)`, `delete_list` (deletes DB rows only, **never** the YTM playlist).

A single process-wide lock serializes all playlist mutations.

## 7. YouTube Music facts (checked against ytmusicapi 1.12.4)

- Signatures: `search(query, filter='albums', limit=20)`, `get_album(browseId)`, `create_playlist(title, description, privacy_status='PRIVATE', video_ids=None, source_playlist=None) -> str | dict`, `add_playlist_items(playlistId, videoIds=None, source_playlist=None, duplicates=False)`, `remove_playlist_items(playlistId, videos)`, `get_playlist(playlistId, limit=100)` (pass `limit=None` for all).
- `get_album` returns `audioPlaylistId` (`OLAK5uy_…`) and `tracks[]` with `videoId`. Skip tracks with no videoId or `isAvailable == False`.
- **Add albums with explicit `videoIds`, not `source_playlist`.** You need to know which playlist rows came from which album so you can remove them later.
- `add_playlist_items` returns `{"status", "playlistEditResults": [...]}` on success. Each result is the raw `playlistEditVideoAddedResultData`, which should hold `videoId` + `setVideoId`. **This shape hasn't been verified against a live account.** If any setVideoId is missing, fall back to `get_playlist(pid, limit=None)` and map videoId → setVideoId.
- With `duplicates=False`, ytmusicapi raises if the *input* list has duplicate ids, and YTM fails the batch if a track is already in the playlist. Dedupe input, and use `duplicates=True` (YTM then skips duplicates) or check the existing rows first.
- `remove_playlist_items` needs dicts with **both** `videoId` and `setVideoId`.
- Auth: `ytmusicapi browser` → `browser.json` (paste request headers from a logged-in music.youtube.com POST). The docs say it lasts about 2 years unless you log out. OAuth needs your own Google Cloud client since Nov 2024, so don't use it.
- Don't use the official YouTube Data API. The default quota is 10,000 units a day and `playlistItems.insert` costs 50, so about 200 tracks a day.
- ytmusicapi is unofficial and emulates the web client, so wrap every call in ytm.py and surface errors per entry.

## 8. MCP server & auth (checked against fastmcp 4.2.9)

- `GitHubProvider(client_id, client_secret, base_url=PUBLIC_URL, jwt_signing_key=...)`. It's an OAuthProxy (GitHub has no DCR), and its default GitHub callback path is `/auth/callback`.
- GitHub OAuth App: callback URL = `{PUBLIC_URL}/auth/callback`.
- Claude connector URL = `{PUBLIC_URL}/mcp`. In Claude: Customize → Connectors → Add custom connector. Claude's own OAuth callback is `https://claude.ai/api/mcp/auth_callback`. The proxy handles that, so it doesn't go into GitHub.
- **Allowlist is required.** `GitHubProvider` accepts any GitHub user. Add `AuthMiddleware(auth=check)` (from `fastmcp.server.middleware`), where `check(ctx)` returns `ctx.token is not None and ctx.token.claims.get("login","").lower() in ALLOWED_GITHUB_USERS`. Verified token claims include `login`, `name`, `email`, `sub`.
- OAuth state persists to an encrypted file store under `fastmcp.settings.home`. Set `FASTMCP_HOME=/data/fastmcp` so it survives container restarts. Set a stable `JWT_SIGNING_KEY`.
- Claude's requirements: publicly reachable on 443 from Anthropic's IP ranges (allowlist them at the proxy), refresh tokens issued so the connection stays signed in, Streamable HTTP transport.
- `MCP_AUTH=none` is allowed for local testing only. Log a loud warning.
- Tools are `async` and call the sync service with `anyio.to_thread.run_sync`. `ServiceError` → a clean tool error message.

## 9. Config (.env)

```
DATA_DIR=/data
YTM_AUTH_FILE=/data/browser.json   # default
YTM_FAKE=0                         # 1 = in-memory fake YTM for UI dev
YTM_REQUEST_DELAY=0.4
PLAYLIST_PRIVACY=PRIVATE
AUTO_MATCH_THRESHOLD=85
REVIEW_THRESHOLD=60
UI_PORT=8080
MCP_PORT=8081
MCP_AUTH=github                    # or none (local only)
PUBLIC_URL=https://bestof.example.com
GITHUB_CLIENT_ID=
GITHUB_CLIENT_SECRET=
ALLOWED_GITHUB_USERS=myghlogin
JWT_SIGNING_KEY=<long random string>
FASTMCP_HOME=/data/fastmcp
```

Docker: slim Python image, non-root user, `/data` volume, healthcheck on `GET /api/health`. Compose maps 8080 to the LAN and 8081 to the proxy. README: Unraid notes, `browser.json` creation, GitHub OAuth App setup, adding the connector in Claude, the proxy only exposing 8081.

## 10. Phases

**Phase 1 (build now):** everything above. Minimal UI pages:
- Lists index: filter by source/year, counts, playlist link
- List detail: entries table with status badges, score, matched album + link, candidate picker (HTMX swap), ignore/keep/accept buttons, "Match" and "Build playlist" buttons
- Sources: stats table, editable notes
- Manual "new list" form: URL, source, title, year, textarea of `rank. Artist - Album` lines, so it works without Claude

**Phase 2:** cross-list overlap page, per-source trends by year, CSV/JSON export.

**Phase 3 (Lidarr):** for `kept` entries, resolve a MusicBrainz release group (Lidarr `GET /api/v1/album/lookup?term=`), then `POST /api/v1/album` with `foreignAlbumId`, `monitored`, `addOptions`, and the artist block. Store the MBID + `lidarr_status` per entry. Expect misses for small-label releases that aren't on MusicBrainz, and surface them as such.

## 11. Acceptance criteria / tests

Use `FakeYTM` (`YTM_FAKE=1`) for all tests. No network in CI.
- Matching: exact match ≥ 85. Same title by a different artist < 60. An edition suffix doesn't hurt. A year mismatch penalizes.
- create → match → build: the playlist has tracks in rank order. `entry_track` rows have setVideoIds.
- Ignore an in-playlist entry → its tracks are gone from the fake playlist, `in_playlist=false`.
- Rematch an in-playlist entry → old tracks removed, new tracks added.
- A duplicate URL in `create_list` errors with the existing id.
- `build_playlist` is idempotent: a second run adds nothing.
- The MCP allowlist rejects a token whose `login` isn't listed (unit-test the check function).
- The MCP server starts with `MCP_AUTH=none`. An MCP client can list the tools and call `list_sources`.
- One manual smoke test against real YTM before calling Phase 1 done: verify the `playlistEditResults` shape (§7).

## 12. Starter code

`app/config.py`, `models.py`, `db.py`, `matching.py`, `ytm.py` and `service.py` were drafted to this spec. They passed one quick smoke run against `FakeYTM` (create → match → build → ignore → rebuild) but have **no test suite and have never touched real YouTube Music**. Treat them as a starting point to review, not finished code. Not written yet: `api.py`, `ui.py`, templates, `mcp_server.py`, `main.py`, Docker files, tests, README.
