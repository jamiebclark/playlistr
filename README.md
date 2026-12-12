# Playlistr

Turn year-end "best of" album lists into playlists for previewing, on YouTube Music, Spotify or
Plex, then keep track of which albums you kept or skipped so you can see which sites are worth
following.

Give Claude a list's URL and it reads the article, imports the albums, matches them on your music
service and builds a private playlist in rank order. While you listen, tell it what to keep or
ignore. A plain web UI does everything without Claude too.

Connect one service or several. Each list can be matched and built on each of them separately;
on Plex it's matched against your own library, so you also see which albums you don't have yet.

```
Claude ──HTTPS──> reverse proxy ──> :8081  /mcp + GitHub login   (public)
Home network browser ────────────> :8080  web UI + /api           (LAN only, no login)
                                     │
      SQLite in /data · YouTube Music (ytmusicapi) · Spotify Web API · Plex server
```

## Documentation

- **[Setup](docs/setup.md)**: install on Unraid (or any Docker host), connect YouTube Music,
  Spotify and/or Plex and Claude, update and back up.
- **[Usage](docs/usage.md)**: the workflow, what the statuses mean, things to say to Claude, and
  the web UI.
- **[Troubleshooting](docs/troubleshooting.md)**: symptoms, causes and fixes.
- [SPEC.md](SPEC.md): the design. [CHANGELOG.md](CHANGELOG.md): what changed in each release.

## Quick try (no accounts needed)

```sh
docker run --rm -p 8080:8080 -e YTM_FAKE=1 -e SPOTIFY_FAKE=1 -e PLEX_FAKE=1 -e MCP_AUTH=none ghcr.io/jamiebclark/playlistr
```

Open http://localhost:8080, click **New list** and paste:

```
1. Ulcerate - Cutting the Throat of God
2. Deafheaven - Lonely People With Power
3. Gojira - Ascension
```

Then **Match pending** and **Build playlist**, and switch between the YouTube Music, Spotify and
Plex tabs. Each demo catalog has a handful of albums, enough to see matched, needs review and
no match.

## Status

Phase 1 of [SPEC.md](SPEC.md) is built and in use: importing, matching and building playlists
work against a real YouTube Music account. Spotify and Plex use the same flow, and kept albums
can be sent to Lidarr (Phase 3). Still to come:

- Phase 2: per-source trends by year, CSV/JSON export.

## Development

Needs [uv](https://docs.astral.sh/uv/).

```sh
uv sync
uv run pytest
YTM_FAKE=1 MCP_AUTH=none DATA_DIR=./data uv run python -m app.main
```

All logic lives in `app/service.py`; `api.py`, `ui.py` and `mcp_server.py` are thin adapters over
it. Each music service sits behind the `Provider` interface in `app/providers.py`; the
service-specific code is in `app/ytm.py`, `app/spotify.py` and `app/plex.py`. Tests run with no
network, against in-memory fakes (`FakeYTM`, `FakeProvider`, a stub Spotify API and a stub Plex
server).

`scripts/ytm_smoke.py` checks the real YouTube Music integration end to end on a temporary
playlist (see [setup](docs/setup.md#youtube-music)).

### Commits and releases

Commit messages follow [Conventional Commits](https://www.conventionalcommits.org)
(`feat(ui): add CSV export`, `fix(ytm): …`). Enable the local check with
`git config core.hooksPath .githooks`; CI checks every pushed commit as well.

Each push to `main` runs the tests, then
[python-semantic-release](https://python-semantic-release.readthedocs.io) works out the next
version from the commits since the last release (`fix` → patch, `feat` → minor, breaking → major,
minor while on 0.x), bumps the version, updates the changelog, tags `vX.Y.Z` and creates a GitHub
Release. The image is published as `ghcr.io/jamiebclark/playlistr:latest` and, for releases,
`:X.Y.Z` and `:X.Y`.
