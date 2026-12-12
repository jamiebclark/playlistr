# Setting up Playlistr

This guide installs Playlistr on an Unraid server (any Docker host works the same way) and
connects it to your music services (YouTube Music, Spotify and/or Plex) and to Claude. Each step ends with a check, so you know it worked
before moving on. If a check fails, see [troubleshooting.md](troubleshooting.md).

You'll need:

- At least one music service:
  - a YouTube Music account (Premium isn't required),
  - a Spotify Premium account (needed to create the Spotify app Playlistr logs in with), or
  - a Plex Media Server with a music library (Playlistr then matches against your own albums).
- A GitHub account (Claude signs in to Playlistr with it).
- A domain you control and a reverse proxy that can serve it over HTTPS (Nginx Proxy Manager,
  SWAG, Caddy, Traefik or a Cloudflare Tunnel).

## How the pieces fit

Playlistr runs as one container with two ports:

| Container port | Serves | Who reaches it |
|---|---|---|
| 8080 | Web UI and JSON API (`/api`). **No login.** | Your home network only |
| 8081 | Claude's connection (`/mcp`) and its GitHub login pages | The internet, through your reverse proxy |

Never expose 8080 to the internet: anyone who reached it could change your lists and your
playlists.

Everything Playlistr stores (its SQLite database, your music service logins, Claude's login
state) lives in one folder, mounted at `/data` inside the container.

## 1. Pick a hostname

Choose the public address Claude will use, e.g. `https://playlistr.example.com`. This is your
`PUBLIC_URL`. Point its DNS at your reverse proxy now. You'll need the exact URL in steps 2 and 3.

## 2. Create a GitHub OAuth App

GitHub → **Settings → Developer settings → OAuth Apps → New OAuth App**:

| Field | Value |
|---|---|
| Application name | Playlistr (anything) |
| Homepage URL | your `PUBLIC_URL` |
| Authorization callback URL | `PUBLIC_URL/auth/callback`, e.g. `https://playlistr.example.com/auth/callback` |

Leave "Enable Device Flow" off. After registering, copy the **Client ID**, then click **Generate a
new client secret** and copy it immediately (GitHub only shows it once).

## 3. Write `.env`

Make a folder for the stack (the Compose Manager plugin makes one per stack) and put
[docker-compose.yml](../docker-compose.yml) and a `.env` file in it. Start from
[.env.example](../.env.example). The values you must set:

```env
MCP_AUTH=github
PUBLIC_URL=https://playlistr.example.com
GITHUB_CLIENT_ID=Ov23li...
GITHUB_CLIENT_SECRET=...
ALLOWED_GITHUB_USERS=your-github-username
JWT_SIGNING_KEY=...
```

- `PUBLIC_URL`: exactly the address from step 1, `https://`, no trailing slash, no `/mcp`.
- `ALLOWED_GITHUB_USERS`: comma-separated GitHub usernames allowed to use the tools. Anyone else
  can get through the GitHub login but gets no tools.
- `JWT_SIGNING_KEY`: a long random string that signs Claude's tokens. Generate one with
  `python -c "import secrets; print(secrets.token_urlsafe(48))"` and keep it: changing it
  signs Claude out.

Optional settings (the defaults are fine):

| Variable | Default | Change it when |
|---|---|---|
| `PUID` / `PGID` | `99` / `100` | You want the data folder owned by another user (99:100 is Unraid's nobody:users) |
| `PLAYLIST_PRIVACY` | `PRIVATE` | You want `UNLISTED` (shareable by link; YouTube Music only) or `PUBLIC` playlists. Plex playlists are always private to your server |
| `DEFAULT_PROVIDER` | first connected | You use several services and want `ytm`, `spotify` or `plex` to be the one Claude and the pages use unless told otherwise |
| `AUTO_MATCH_THRESHOLD` | `85` | Too many wrong albums are matched automatically (raise it) |
| `REVIEW_THRESHOLD` | `60` | Real albums end up as "no match" (lower it) |
| `YTM_REQUEST_DELAY` | `0.4` | YouTube Music starts rate-limiting you (raise it, in seconds) |
| `YTM_FAKE` / `SPOTIFY_FAKE` / `PLEX_FAKE` | `0` | `1` uses a small demo catalog instead of that service |
| `SPOTIFY_CLIENT_ID` | empty | You'd rather set the Spotify app's Client ID here than type it on the Spotify page |
| `SPOTIFY_REDIRECT_URI` | `http://127.0.0.1:8080/spotify/callback` | See [Spotify](#spotify) below |
| `PLEX_URL` / `PLEX_TOKEN` | empty | You'd rather configure Plex here than on the Plex page |
| `PLEX_LIBRARIES` | all music libraries | Default for which Plex music libraries are searched (comma-separated names). Choosing them on the Plex page overrides it |

Leave `DATA_DIR`, `YTM_AUTH_FILE`, `FASTMCP_HOME`, `UI_PORT` and `MCP_PORT` alone: they're paths and
ports *inside* the container.

`.env` holds secrets. Don't commit it or paste it anywhere.

## 4. Start the container

The compose file maps the container's ports to the same numbers on the host and mounts
`/mnt/user/appdata/playlistr` as `/data`:

```yaml
    volumes:
      - /mnt/user/appdata/playlistr:/data
    ports:
      - "8080:8080"   # web UI: http://<server-ip>:8080
      - "8081:8081"   # Claude: point the reverse proxy here
```

If 8080 or 8081 is already used by another container, change only the **left** number, e.g.
`"8280:8080"` and `"8281:8081"`, and use those host ports below.

Don't add a `user:` line: the container starts as root only long enough to give the data folder to
`PUID`:`PGID`, then runs as that user. You don't need to create or `chown` the folder.

Start it:

```sh
docker compose up -d
docker logs --tail 20 playlistr
```

In Compose Manager: **Compose Up**.

**Check:** the log ends with `Uvicorn running on http://0.0.0.0:8080` and `...:8081`, and
`http://<server-ip>:8080` shows the Playlistr web UI. If the container stops instead, the last log
line says why.

## 5. Connect your music services

Connect any of them; you can add the others later. With more than one, each list gets a tab per
service, and each is matched and built separately. Your keep/ignore decisions are shared: ignoring
an album removes it from every service's playlist.

### YouTube Music

Open `http://<server-ip>:8080/ytm` (**Setup → YouTube Music** in the menu) and follow the steps
on the page:

1. In a desktop browser, open [music.youtube.com](https://music.youtube.com) signed in to the
   account your playlists should go to.
2. Open DevTools (F12) → **Network**, type `browse` in the filter box, and click **Library**.
3. Pick a **POST** request to `/youtubei/v1/browse` and copy its request headers:
   - Firefox: right-click → **Copy Value → Copy Request Headers**.
   - Chrome / Edge: **Headers** → **Request Headers** → tick **Raw**, select it all and copy.
4. Paste them into the box and click **Connect**.

Playlistr checks the headers with YouTube before saving them. Nothing is saved if they're wrong.

**Check:** the page says **Connected as \<your account\>**. Then run the end-to-end test, which
builds a temporary private playlist, adds, reorders and removes albums in it, and deletes it:

```sh
docker exec -it -u 99:100 playlistr python scripts/ytm_smoke.py
```

It should finish with `ALL PASSED`.

About this login: it's your signed-in browser session, not a password. It lasts until you sign
out of YouTube in that browser (roughly two years otherwise), and anyone with a copy of the data
folder could use it. Claude's tools can never read it. If your Google account has several
channels, copy the headers while the right one is selected.

### Spotify

Spotify only lets registered apps edit playlists, so you create a (free, private) app once:

1. Sign in at [developer.spotify.com/dashboard](https://developer.spotify.com/dashboard) with a
   **Premium** account and click **Create app**. Any name and description; tick **Web API**.
2. Under **Redirect URIs** add exactly `http://127.0.0.1:8080/spotify/callback` (the address the
   Spotify page shows, if you changed `UI_PORT`). Spotify accepts plain `http` only for `127.0.0.1`,
   and doesn't accept `localhost`.
3. Copy the app's **Client ID**. Playlistr doesn't need the client secret.
4. To use other Spotify accounts than the app owner's, add them (up to five) under **User
   Management** in the app.

Then open `http://<server-ip>:8080/spotify` (**Setup → Spotify**), paste the Client ID and
click **Continue to Spotify**. Approve access. Spotify then sends your browser to
`127.0.0.1`, which only loads if Playlistr runs on the computer you're using. Usually it won't
load, and that's fine: copy the whole address from the address bar (it contains `?code=`), paste
it into the second box on the Spotify page, and click **Finish connecting**.

If you'd rather have the redirect work directly, set `SPOTIFY_REDIRECT_URI` to an **https**
address that reaches the web UI's `/spotify/callback` (only behind a login, see step 6), and
register that address in the Spotify app instead.

**Check:** the page says **Connected as \<your Spotify name\>**. New playlists are private unless
`PLAYLIST_PRIVACY=PUBLIC`.

### Plex

Plex matches against the albums already in your library, so it doubles as a "what don't I have"
check: albums that aren't there show as **not in library**.

1. Find the address Playlistr can reach your server at, e.g. `http://192.168.1.10:32400` (from
   inside the container, so use the IP rather than `localhost`).
2. Find your token: in Plex Web open any album → **⋯** → **Get Info** → **View XML**. The token is
   the `X-Plex-Token=` value at the end of the address of the page that opens.
3. Open `http://<server-ip>:8080/plex` (**Setup → Plex**), enter both and click **Connect**.

**Check:** the page says **Connected to \<server name\> (\<music libraries\>)**. Playlistr reads
the album list once and refreshes it every five minutes, so an album you just added may take
that long to match. Playlists appear in Plex and Plexamp under **Playlists**.

If the server has several music libraries (say, one per person), all of them are searched.
To match only against some, tick them under **Libraries** on the Plex page and click **Save**.
This applies to future matches; albums already matched keep their match.

The token gives full access to your Plex server; like the other logins it's kept in the data
folder and Claude's tools can't read it.

### Lidarr (optional)

Connect Lidarr if you want the albums you keep downloaded.

1. Find the address Playlistr can reach Lidarr at, e.g. `http://192.168.1.10:8686` (the IP,
   not `localhost`).
2. Copy Lidarr's API key from **Settings → General → Security**.
3. Open **Setup → Lidarr**, enter both and click **Connect**.

**Check:** the page says **Connected to Lidarr \<version\>** and lists your root folders and
profiles under **New albums**. New albums go to the first root folder with its default
profiles until you pick others there. Lidarr starts searching for each album as soon as it's
added; untick **Search** to only add them.

## 6. Set up the reverse proxy

Proxy the **whole host** `PUBLIC_URL` to `http://<server-ip>:8081` (plain HTTP, the host port from
step 4). Don't proxy just `/mcp`: the login pages (`/.well-known/...`, `/authorize`, `/token`,
`/register`, `/auth/callback`) live next to it. It must be served on port 443 with a valid
certificate.

Don't put another login (a proxy access list, Cloudflare Access) in front of this host: Claude
can't get through it. Playlistr's own GitHub login protects it.

**Check:** open these in a browser:

| URL | Expected |
|---|---|
| `PUBLIC_URL/.well-known/oauth-authorization-server` | JSON that mentions your `PUBLIC_URL` |
| `PUBLIC_URL/mcp` | An error with status 401 (a login is required, which is correct) |
| `PUBLIC_URL/` | "Not Found" (nothing lives there, which is also correct) |

If the JSON mentions a different address, `PUBLIC_URL` in `.env` is wrong or the container
wasn't recreated after you changed it (see troubleshooting).

## 7. Connect Claude

**claude.ai** (and the Claude apps): **Customize → Connectors → Add custom connector**, URL
`PUBLIC_URL/mcp`. You'll be sent to GitHub to sign in, then to Playlistr's consent page.

**Claude Code:**

```sh
claude mcp add --transport http playlistr https://playlistr.example.com/mcp
```

Then restart Claude Code (it loads MCP servers at startup), run `/mcp`, pick **playlistr** and
choose **Authenticate**.

**Check:** ask Claude "which music services does Playlistr have?". It lists the services and
which are connected. Then go to [usage.md](usage.md).

## Updating

Releases are published as `ghcr.io/jamiebclark/playlistr:latest` and as `:X.Y.Z` / `:X.Y`
(see the [changelog](../CHANGELOG.md)). To update:

```sh
docker compose pull && docker compose up -d
```

To stay on a version, replace `latest` in the compose file with e.g. `0.4`.

After editing `.env`, run `docker compose up -d --force-recreate` (or Compose Down, then Up). A
plain restart keeps the old values.

## Backups

Back up `/mnt/user/appdata/playlistr` (the Appdata Backup plugin covers it). It holds the database
(`bestof.db`), your music service logins and Claude's login state, so keep the backups private.
To copy the database by hand, stop the container first or copy all of `bestof.db*` together.
