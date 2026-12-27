# Troubleshooting

Find the symptom, then the cause and the fix. Most problems show up in the container log:

```sh
docker logs --tail 50 playlistr
```

## Starting the container

### "Bind for 0.0.0.0:8080 failed: port is already allocated"

Another container already uses that host port. In `docker-compose.yml` change only the **left**
number of the mapping, e.g. `"8280:8080"` and `"8281:8081"`, then `docker compose up -d`. Leave
`UI_PORT` / `MCP_PORT` in `.env` alone. To see what's using a port:

```sh
docker ps --format '{{.Names}}\t{{.Ports}}' | grep -E ':(8080|8081)->'
```

Afterwards the web UI is on the new host port, and the reverse proxy must point at the new MCP
host port.

### "DATA_DIR /data isn't writable by uid 99, gid 100"

The container was started as a fixed user, so it couldn't take ownership of the data folder.
Remove any `user:` line from `docker-compose.yml` (or `--user` from `docker run`) and set
`PUID` / `PGID` in `.env` instead. Then recreate:

```sh
docker compose up -d --force-recreate
```

If you must run as a fixed user, give the host folder to that user yourself:
`chown -R 99:100 /mnt/user/appdata/playlistr`.

### "unable to open database file" (older versions)

Same cause as above, from before v0.2.1. Update the image, or `chown` the folder as above.

### "MCP_AUTH=github needs: PUBLIC_URL, GITHUB_CLIENT_ID, ..."

Those `.env` values are empty or missing. Check that the `.env` you edited is the one next to the
compose file that's running. The Compose Manager plugin keeps its own copy, edited with the
stack's **Edit Stack → Env File** button.

### "PUBLIC_URL is still the placeholder https://bestof.example.com"

Set `PUBLIC_URL` in `.env` to your real address and recreate the container.

### I changed `.env` but nothing changed

A restart keeps the old values. Recreate the container: `docker compose up -d --force-recreate`,
or **Compose Down** then **Compose Up**. Check what the container actually sees:

```sh
docker exec playlistr printenv PUBLIC_URL
```

If a variable appears twice in `.env`, the later line wins.

## Reaching it

### The public address shows "Not Found"

That's normal. The public address only serves Claude's connection; `/` has nothing on it. Check
it with `PUBLIC_URL/.well-known/oauth-authorization-server` (JSON) and `PUBLIC_URL/mcp` (401).

### I can't open the web UI or the YouTube Music page on my public address

By design: the web UI has no login, so it's only on your home network at
`http://<server-ip>:8080` (or your remapped port). To use it away from home, use a VPN such as
Tailscale, or put it on a *separate* hostname behind a login (Cloudflare Access, an Nginx Proxy
Manager access list, Authelia). Never proxy the web UI without a login.

### Cloudflare "Bad gateway" (502)

Cloudflare couldn't get an answer from your server. In order:

1. Is the container running? `docker ps --filter name=playlistr` should say `Up`, not
   `Restarting`. If it's restarting, the log says why (see above).
2. Does the MCP port answer on your network?
   `curl http://<server-ip>:8081/.well-known/oauth-authorization-server` should print JSON.
3. Is the proxy target right? It must be `http://` (not https) to the server's IP and the MCP host
   port. With a Cloudflare Tunnel, `localhost` means the cloudflared container itself, so use the
   server's IP.

## Connecting Claude

### "ENOTFOUND bestof.example.com" or the login goes to the wrong address

Playlistr announces `PUBLIC_URL` as its own address, and it's still the example value or the
container wasn't recreated after you changed it. Check:

```sh
curl https://playlistr.example.com/.well-known/oauth-protected-resource/mcp
```

The addresses in the JSON must be your `PUBLIC_URL`. Fix `.env`, recreate, then reconnect Claude.

### GitHub says the redirect URI isn't valid

The OAuth App's **Authorization callback URL** must be exactly `PUBLIC_URL/auth/callback`.

### Logged in, but Claude has no Playlistr tools, or calls are refused

Your GitHub username isn't in `ALLOWED_GITHUB_USERS` (it isn't case-sensitive; separate several
with commas). Fix it, recreate the container, and reconnect.

### Claude Code doesn't list the server in `/mcp`

Claude Code loads MCP servers when it starts. After `claude mcp add`, restart it
(`claude --continue` keeps your conversation), then `/mcp` → **playlistr** → **Authenticate**.
`claude mcp list` shows the connection status.

### Claude has to sign in again after every update

`JWT_SIGNING_KEY` changed, or `/data/fastmcp` isn't persisted. Keep the key fixed in `.env` and
keep the `/data` volume mapped.

## YouTube Music

### "YouTube Music isn't connected"

Connect it on the web UI's YouTube Music page (`http://<server-ip>:8080/ytm`), see
[setup.md](setup.md#youtube-music).

### "The headers have no 'authorization: SAPISIDHASH …' line"

You copied the wrong request, or the response headers instead of the request headers. Copy them
from a **POST** to `/youtubei/v1/browse` while signed in.

### "Your cookie is missing the required value …" or "The following entries are missing … cookie"

The headers came from a request made while signed out, or were cut short. Make sure you're
signed in to music.youtube.com and copy all of the request headers.

### "YouTube Music didn't accept this login"

The session behind those headers has ended, usually because you signed out of YouTube in that
browser. Copy fresh headers and connect again. Signing out in that browser later will end
Playlistr's session too, so use a browser where you stay signed in.

### Albums go to the wrong account or channel

The login belongs to whichever account (or brand channel) was selected when you copied the
headers. Switch to the right one in YouTube Music, copy the headers again and reconnect.

Playlists already built stay with the old account (YouTube Music can't move them). The
next **Build playlist** on each list notices the new account doesn't own its playlist and
builds a new one with the same matches; delete the old ones from the other account.

### Rate limiting or "429" errors while matching

Raise `YTM_REQUEST_DELAY` (seconds between requests, default `0.4`) and recreate the container.
Entries that failed stay pending, so press **Match pending** again.

## Spotify

### Spotify says "INVALID_CLIENT: Invalid redirect URI"

The app in the Spotify dashboard doesn't list the exact redirect URI the Spotify page shows (by
default `http://127.0.0.1:8080/spotify/callback`). Add it under **Redirect URIs**, save, and try
again. `localhost` isn't accepted; use `127.0.0.1`.

### After approving, the browser shows "This site can't be reached"

Expected when Playlistr isn't on the computer you're using: Spotify sends you to `127.0.0.1`.
Copy the whole address from the address bar (it has `?code=…&state=…`) into **Finish
connecting** on the Spotify page.

### "That address is from an older login attempt"

You clicked **Continue to Spotify** again after the address was made, or pasted an old one. Start
again from **Continue to Spotify** and paste the newest address. Each one works once.

### "Spotify isn't connected" or "The Spotify login stopped working"

Connect (again) on the Spotify page. A login stops working if you remove the app's access under
your Spotify account's **Manage apps**, or delete the app in the dashboard.

### 403 errors from Spotify for another user

Spotify apps in the Personal tier work only for their owner (who needs Premium) and up to five
users added under **User Management** in the dashboard. Add the account there.

## Plex

### "Couldn't reach Plex at …"

The URL must be reachable from inside the container: use the server's IP and port
(`http://192.168.1.10:32400`), not `localhost`. If Plex requires secure connections, use its
`https://…plex.direct:32400` address or set **Secure connections** to *Preferred* in Plex.

### "That server has no music library"

The server has no library of type Music, or `PLEX_LIBRARIES` names ones that don't exist (it
compares names, ignoring case).

### Albums are matched from the wrong Plex library

Every music library on the server is searched until you choose. On the Plex page (**Setup →
Plex**) tick only the libraries you want under **Libraries** and click **Save**. Albums matched
before keep their match; pick another under **other matches** on the list page if one is wrong.

### An album I own shows as "not in library"

The album list is refreshed every five minutes, so wait if you just added it. Otherwise the tags
differ too much from the list's spelling: use **other matches** → search with your own words, or
paste its id (the number after `/library/metadata/` in the album's address in Plex Web).

## Lidarr

### "Couldn't reach Lidarr at …" or "doesn't look like Lidarr"

Use the address the container can reach, with its port (usually `:8686`), not `localhost`. If
Lidarr has a URL base (Settings → General), include it: `http://192.168.1.10:8686/lidarr`.

### "Lidarr rejected the API key"

Copy it again from Lidarr's **Settings → General → Security → API Key** and reconnect.

### An album shows "Lidarr: not on MusicBrainz"

Lidarr only knows albums that are on MusicBrainz. Check [musicbrainz.org](https://musicbrainz.org);
if it's there under another spelling, paste its release group id (the id in the address of its
release group page) on the album's Lidarr line. If it isn't, wait for someone to add it, or
add it yourself, then click **Look up again** (MusicBrainz changes reach Lidarr within a day).

### "Lidarr said 400: …" when adding

Usually the root folder or a profile no longer exists in Lidarr. Open **Setup → Lidarr**, pick
them again under **New albums** and click **Save**, then send again; failed albums are retried.

## Upgrading to multi-service versions

The first start of a version with Spotify and Plex support converts the database in place: each
album's YouTube Music match, playlist and kept/ignored status carry over. Back up the data folder
before updating if you want to be able to go back to the older image.

## Lists and matching

### Claude can't read the list's web page (403 Forbidden)

Some sites block automated readers. Paste the album lines into the chat along with the URL, or
paste them into the web UI's **New list** page.

### "already imported" when creating a list

Each article URL can be imported once. Claude will offer the existing list; in the web UI find it
on the Lists page. Delete it first if you really want to start over.

### An album matched the wrong release

Common with self-titled albums and deluxe editions. On the list page open **other matches** and
pick the right one with **Use**, or search with your own words. If the album is already in the
playlist it's swapped in place. If it's simply not on that service (some Bandcamp-only
releases), leave it as no match or ignore it.

### "its match is only a guess; accept it (matched) or rematch first"

You tried to keep an album whose match hasn't been confirmed. Check the match, then **Accept**
it (or pick the right one) before keeping it.

### An album I accepted or un-ignored isn't in the playlist

Accepting doesn't add tracks by itself. Press **Update playlist** (or ask Claude to build it).
Each service has its own playlist, so update it on each tab you use.
