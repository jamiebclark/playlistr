"""The Spotify client against an in-memory stand-in for the Web API (httpx.MockTransport)."""

import base64
import hashlib
import json
import time
from urllib.parse import parse_qs, urlparse

import httpx
import pytest

from app import providers, service, spotify
from app.spotify import SpotifyError, SpotifyProvider, reorder_plan


class FakeSpotifyAPI:
    """Just enough of accounts.spotify.com and api.spotify.com/v1, with small pages."""

    PAGE = 2

    def __init__(self):
        self.albums = {}
        self.playlists = {}
        self.valid_tokens = {"tok1"}
        self.challenge = None
        self.calls = []

    def add_album(self, artist, name, n_tracks=3, year="2025"):
        aid = f"alb{len(self.albums) + 1}"
        self.albums[aid] = {
            "id": aid, "name": name, "artists": [{"name": artist}], "release_date": f"{year}-03-01",
            "album_type": "album", "uris": [f"spotify:track:{aid}t{i}" for i in range(n_tracks)],
        }
        return aid

    def _page(self, items, request, path):
        offset = int(request.url.params.get("offset", 0))
        nxt = None
        if offset + self.PAGE < len(items):
            nxt = f"https://api.spotify.com/v1{path}?offset={offset + self.PAGE}"
        return {"items": items[offset:offset + self.PAGE], "next": nxt}

    def __call__(self, request: httpx.Request) -> httpx.Response:
        path = request.url.path
        self.calls.append((request.method, path))
        if request.url.host == "accounts.spotify.com":
            form = {k: v[0] for k, v in parse_qs(request.content.decode()).items()}
            if form["grant_type"] == "authorization_code":
                digest = hashlib.sha256(form["code_verifier"].encode()).digest()
                if base64.urlsafe_b64encode(digest).rstrip(b"=").decode() != self.challenge:
                    return httpx.Response(400, json={"error": "invalid_grant"})
                return httpx.Response(200, json={"access_token": "tok1", "refresh_token": "r1",
                                                 "expires_in": 3600})
            self.valid_tokens = {"tok2"}
            return httpx.Response(200, json={"access_token": "tok2", "refresh_token": "r2",
                                             "expires_in": 3600})
        token = request.headers.get("Authorization", "").removeprefix("Bearer ")
        if token not in self.valid_tokens:
            return httpx.Response(401, json={"error": {"status": 401, "message": "expired"}})
        path = path.removeprefix("/v1")
        body = json.loads(request.content) if request.content else {}
        if path == "/me":
            return httpx.Response(200, json={"id": "jamie", "display_name": "Jamie"})
        if path == "/search":
            q = request.url.params["q"].lower()
            hits = [{k: v for k, v in a.items() if k != "uris"} for a in self.albums.values()
                    if any(w in f"{a['artists'][0]['name']} {a['name']}".lower() for w in q.split())]
            return httpx.Response(200, json={"albums": {"items": hits[:10]}})
        if path.startswith("/albums/"):
            parts = path.split("/")
            a = self.albums[parts[2]]
            items = [{"uri": u} for u in a["uris"]]
            if len(parts) == 4:  # /albums/{id}/tracks
                return httpx.Response(200, json=self._page(items, request, path))
            return httpx.Response(200, json={**{k: v for k, v in a.items() if k != "uris"},
                                             "tracks": self._page(items, request, f"{path}/tracks")})
        if path == "/me/playlists" and request.method == "POST":
            pid = f"pl{len(self.playlists) + 1}"
            self.playlists[pid] = []
            return httpx.Response(201, json={"id": pid, "name": body["name"]})
        if path.startswith("/playlists/") and path.endswith("/items"):
            rows = self.playlists[path.split("/")[2]]
            if request.method == "GET":
                items = [{"item": {"uri": u}} for u in rows]
                return httpx.Response(200, json=self._page(items, request, path))
            if request.method == "POST":
                rows.extend(body["uris"])
            elif request.method == "DELETE":
                drop = {i["uri"] for i in body["items"]}
                rows[:] = [u for u in rows if u not in drop]
            elif request.method == "PUT":
                s, b, n = body["range_start"], body["insert_before"], body.get("range_length", 1)
                block = rows[s:s + n]
                rest = rows[:s] + rows[s + n:]
                at = b if b <= s else b - n
                rows[:] = rest[:at] + block + rest[at:]
            return httpx.Response(200 if request.method != "POST" else 201,
                                  json={"snapshot_id": "s"})
        return httpx.Response(404, json={"error": {"status": 404, "message": path}})


@pytest.fixture
def api(fake):
    return FakeSpotifyAPI()


@pytest.fixture
def connected(api):
    """Log in through the PKCE flow and install the provider."""
    prov = SpotifyProvider(transport=httpx.MockTransport(api))
    url = spotify.begin_login("client123", "http://127.0.0.1:8080/spotify/callback")
    params = {k: v[0] for k, v in parse_qs(urlparse(url).query).items()}
    assert params["code_challenge_method"] == "S256" and "playlist-modify-private" in params["scope"]
    api.challenge = params["code_challenge"]
    callback = f"http://127.0.0.1:8080/spotify/callback?code=abc&state={params['state']}"
    auth = spotify.finish_login(callback, transport=httpx.MockTransport(api))
    assert prov.connect(auth) == "Jamie"
    providers.set_provider("spotify", prov)
    return prov


def test_login_state_and_errors(api):
    spotify.begin_login("client123", "http://127.0.0.1:8080/spotify/callback")
    with pytest.raises(SpotifyError, match="older login"):
        spotify.finish_login("?code=abc&state=wrong", transport=httpx.MockTransport(api))
    with pytest.raises(SpotifyError, match="refused"):
        spotify.parse_callback("http://127.0.0.1/cb?error=access_denied&state=x")
    with pytest.raises(SpotifyError, match="whole address"):
        spotify.parse_callback("http://127.0.0.1/cb")
    with pytest.raises(SpotifyError, match="Client ID"):
        spotify.begin_login(" ", "http://127.0.0.1:8080/spotify/callback")


def test_status_never_shows_tokens(connected):
    st = service.spotify_status()
    assert st["mode"] == "saved" and st["account"] == "Jamie" and st["client_id"] == "client123"
    assert "tok1" not in json.dumps(st) and "r1" not in json.dumps(st)
    service.disconnect_spotify()
    assert service.spotify_status()["mode"] == "missing"
    with pytest.raises(SpotifyError, match="isn't connected"):
        connected.search_albums("x")


def test_full_flow_on_spotify(api, connected):
    ids = {name: api.add_album(artist, name, n_tracks=n) for artist, name, n in [
        ("Ulcerate", "Cutting the Throat of God", 3), ("Gojira", "Fortitude", 5),
        ("Spirit Adrift", "Ascension", 2),
    ]}
    lst = service.create_list("https://x/top", "Decibel", "Top", [
        {"rank": 1, "artist": "Ulcerate", "album": "Cutting the Throat of God"},
        {"rank": 2, "artist": "Gojira", "album": "Fortitude"},
        {"rank": 3, "artist": "Spirit Adrift", "album": "Ascension"},
    ], provider="spotify")
    report = service.match_list(lst["id"], provider="spotify")
    assert [e["status"] for e in report["entries"]] == ["matched"] * 3
    assert report["entries"][0]["match"]["url"] == f"https://open.spotify.com/album/{ids['Cutting the Throat of God']}"

    # Build without Gojira first, then accept it late: it must land between the other two.
    gojira = report["entries"][1]["id"]
    service.set_entry_status(gojira, "ignored", provider="spotify")
    built = service.build_playlist(lst["id"], provider="spotify")
    assert built["albums_added"] == 2 and built["playlist_url"].endswith(built["playlist_id"])
    service.set_entry_status(gojira, "matched", provider="spotify")
    assert service.build_playlist(lst["id"], provider="spotify")["errors"] == []
    rows = api.playlists[built["playlist_id"]]
    assert [u.split(":")[2][:4] for u in rows] == ["alb1"] * 3 + ["alb2"] * 5 + ["alb3"] * 2
    assert ("PUT", f"/v1/playlists/{built['playlist_id']}/items") in api.calls

    # Rebuilding adds nothing; ignoring removes exactly that album.
    assert service.build_playlist(lst["id"], provider="spotify")["tracks_added"] == 0
    assert service.set_entry_status(gojira, "ignored", provider="spotify")["tracks_removed"] == 5
    assert [u.split(":")[2][:4] for u in rows] == ["alb1"] * 3 + ["alb3"] * 2


def test_expired_token_is_refreshed_and_saved(api, connected):
    api.add_album("Gojira", "Fortitude")
    api.valid_tokens = set()  # the access token was revoked early
    connected.api().auth["expires_at"] = time.time() + 3600
    # The server only accepts the refreshed token; one 401 triggers the refresh.
    with pytest.MonkeyPatch.context() as mp:
        mp.setattr(api, "valid_tokens", {"tok2"})
        assert connected.search_albums("gojira")[0]["title"] == "Fortitude"
    saved = json.loads(spotify.get_setting(spotify.AUTH_KEY).value)
    assert saved["access_token"] == "tok2" and saved["refresh_token"] == "r2"


@pytest.mark.parametrize("order,ids,before,expected", [
    (["a", "b", "c", "x", "y"], ["x", "y"], "b", ["a", "x", "y", "b", "c"]),
    (["x", "a", "y", "b"], ["x", "y"], "b", ["a", "x", "y", "b"]),
    (["b", "a", "x"], ["x"], "b", ["x", "b", "a"]),
])
def test_reorder_plan(order, ids, before, expected):
    rows = list(order)
    for s, b, n in reorder_plan(order, ids, before):
        block, rest = rows[s:s + n], rows[:s] + rows[s + n:]
        at = b if b <= s else b - n
        rows = rest[:at] + block + rest[at:]
    assert rows == expected
