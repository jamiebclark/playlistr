# Playlistr

Turn year-end "best of" album lists into YouTube Music playlists for previewing, then keep track
of which albums you kept or skipped so you can see which sites are worth following.

You paste a list URL into Claude. Claude reads the article and extracts the albums, and this
service (through its MCP tools) matches them on YouTube Music, builds a private playlist in rank
order, and records what you keep or ignore. There's also a plain web UI that does everything
without Claude.

See [SPEC.md](SPEC.md) for the design.

```
Claude ──HTTPS──> reverse proxy ──> :8081  /mcp + OAuth   (public, GitHub login + allowlist)
LAN browser ─────────────────────> :8080  web UI + /api  (LAN only, no auth)
                                     │
                         SQLite in /data, YouTube Music via ytmusicapi
```

## Quick try (no YouTube account)

```sh
docker run --rm -p 8080:8080 -e YTM_FAKE=1 -e MCP_AUTH=none ghcr.io/jamiebclark/playlistr
```

Open http://localhost:8080, click **New list** and paste something like:

```
1. Ulcerate - Cutting the Throat of God
2. Deafheaven - Lonely People With Power
3. Gojira - Ascension
```

The fake catalog has a handful of albums, enough to see matched / needs review / no match.

## Install on Unraid

1. **Data folder**: `/mnt/user/appdata/playlistr`. The container creates it if needed and, on
   every start, hands it to `PUID`:`PGID` (default `99`:`100`, Unraid's nobody:users) before
   dropping to that user, so you don't need to `chown` it.
2. **GitHub OAuth App** and **`.env`** (see below).
3. **Run** with [docker-compose.yml](docker-compose.yml) (Compose Manager plugin), or as a plain
   Docker container with the same image, ports, volume and env vars.
4. **Connect YouTube Music** from the web UI (see below).
5. **Reverse proxy**: expose port **8081 only**, over HTTPS, at `PUBLIC_URL`. Never expose 8080.
6. **Connect Claude** (see below).

### Connect YouTube Music

Open the web UI's **YouTube Music** page (`http://<unraid-ip>:8080/ytm`) and follow the steps
there: copy the request headers of a `/youtubei/v1/browse` request from a browser tab where you're
signed in to music.youtube.com, and paste them in. Playlistr checks them with YouTube, shows which
account they belong to, saves them in its database and uses them straight away.

This is ytmusicapi's browser-header auth: it acts as your signed-in web session and lasts until you
sign out of YouTube in that browser (roughly two years otherwise). Treat backups of the data folder
like a password. Claude's tools can't read or change it. (ytmusicapi labels browser auth deprecated
in favour of OAuth, but OAuth now needs your own Google Cloud client; browser auth still works.)

A `browser.json` made with `ytmusicapi browser --file /data/browser.json` still works too; a login
saved on the page takes precedence. `GET /api/health` reports which one is in use.

**Check it works** (creates a temporary private playlist, runs match → build → late add →
ignore → rematch on it, then deletes it):

```sh
docker exec -it -u 99:100 playlistr python scripts/ytm_smoke.py
```

### GitHub OAuth App

GitHub → Settings → Developer settings → OAuth Apps → New OAuth App:

- Homepage URL: your `PUBLIC_URL`
- Authorization callback URL: `PUBLIC_URL/auth/callback`, e.g. `https://bestof.example.com/auth/callback`

Copy the client ID and generate a client secret into `.env`.

### `.env`

Copy [.env.example](.env.example) to `.env` next to the compose file and fill in:

| Variable | |
|---|---|
| `PUID` / `PGID` | User and group to run as and own the data folder. Default `99` / `100` |
| `PUBLIC_URL` | The HTTPS URL your proxy serves port 8081 on, no trailing slash |
| `GITHUB_CLIENT_ID` / `GITHUB_CLIENT_SECRET` | From the OAuth App |
| `ALLOWED_GITHUB_USERS` | Your GitHub username (comma-separated for more). Anyone else who logs in gets no tools |
| `JWT_SIGNING_KEY` | `python -c "import secrets; print(secrets.token_urlsafe(48))"`. Keep it stable |
| `PLAYLIST_PRIVACY` | `PRIVATE` (default), `UNLISTED` or `PUBLIC` |
| `AUTO_MATCH_THRESHOLD` / `REVIEW_THRESHOLD` | Match score cut-offs, default 85 / 60 |

OAuth state (registered clients, tokens) is kept encrypted under `/data/fastmcp`, so Claude stays
connected across restarts.

### Reverse proxy

Proxy `https://PUBLIC_URL/` → `http://<unraid-ip>:8081/` (the whole host, not just `/mcp`: the
OAuth routes `/.well-known/*`, `/authorize`, `/token`, `/register`, `/auth/callback` and the consent
page live there too). Claude needs it on port 443 with a valid certificate. Optionally allowlist
Anthropic's published outbound IP ranges at the proxy.

### Connect Claude

In Claude: **Customize → Connectors → Add custom connector**, URL `PUBLIC_URL/mcp`. You'll be
sent through GitHub login and a consent page. Then in a chat:

> Here's MetalSucks' best of 2025: https://… Make me a playlist.

Claude extracts the list, calls `create_list` → `match_list`, asks you about uncertain matches,
then `build_playlist`. Later: "ignore #14, keep #3 and #22".

## Web UI

`http://<unraid-ip>:8080`

- **Lists**: every imported list with status counts and a playlist link.
- **List page**: match, build/update the playlist, and per album accept / keep / ignore, pick
  another candidate, search again, or fix the extracted text. Tick several rows (or all) to
  keep, ignore or accept them in one go; keeping skips albums whose match is still a guess.
- **New list**: paste `rank. Artist - Album` lines; works without Claude.
- **Sources**: per-site kept rate (kept ÷ (kept + ignored)) and notes.
- **Overlap**: albums that appear on several lists.
- **YouTube Music**: connect, check or replace the YouTube Music login.

JSON API docs at `/api/docs`.

## How playlists behave

- Albums are added track by track (not as linked album playlists), so ignoring one removes exactly its tracks.
- Albums added later (an accepted guess, an un-ignore, a rematch) are moved into rank position.
- **Build / Update playlist** is safe to re-run; it only adds what's missing.
- Deleting a list in Playlistr never deletes the YouTube Music playlist.
- Editing your playlist by hand in YouTube Music is fine; Playlistr looks up rows it can't find.

## Development

Needs [uv](https://docs.astral.sh/uv/).

```sh
uv sync
uv run pytest
YTM_FAKE=1 MCP_AUTH=none DATA_DIR=./data uv run python -m app.main
```

All logic lives in `app/service.py`; `api.py`, `ui.py` and `mcp_server.py` are thin adapters over it.
Tests run against an in-memory fake YouTube Music (`FakeYTM`), no network.

### Commits and releases

Commit messages follow [Conventional Commits](https://www.conventionalcommits.org)
(`feat(ui): add CSV export`, `fix(ytm): …`). Enable the local check with
`git config core.hooksPath .githooks`; CI checks every pushed commit as well.

Each push to `main` runs the tests, then
[python-semantic-release](https://python-semantic-release.readthedocs.io) works out the next
version from the commits since the last release (`fix` → patch, `feat` → minor, breaking → major,
minor while on 0.x), bumps `pyproject.toml`, updates [CHANGELOG.md](CHANGELOG.md), tags `vX.Y.Z`
and creates a GitHub Release. The image is published as `ghcr.io/jamiebclark/playlistr:latest`
and, for releases, `:X.Y.Z` and `:X.Y`, so on Unraid you can pin a version instead of `latest`.

## Status

Phase 1 of [SPEC.md](SPEC.md) is built. Still to do:

- A first run against a real YouTube Music account (the shape of ytmusicapi's add-to-playlist
  result and playlist reordering are only tested against the fake).
- Phase 2: per-source trends by year, CSV/JSON export.
- Phase 3: send kept albums to Lidarr.
