"""Spotify Web API client and Provider, plus the PKCE login.

Written against the API as of the February/December 2026 changes: playlists are created with
POST /me/playlists and edited under /playlists/{id}/items (not /tracks), search returns at
most 10 results, and an app in the Personal tier is limited to its owner (who needs Premium)
plus up to five users added in the developer dashboard.

Spotify playlist rows have no id of their own, so a row's item_id is its track URI; that works
because adding skips tracks already in the playlist.
"""

from __future__ import annotations

import base64
import hashlib
import json
import secrets
import threading
import time
from typing import Any, Callable
from urllib.parse import parse_qs, urlencode, urlparse

import httpx

from .config import settings
from .db import delete_setting, get_setting, set_setting
from .errors import ProviderError

API = "https://api.spotify.com/v1"
ACCOUNTS = "https://accounts.spotify.com"
SCOPES = "playlist-read-private playlist-modify-private playlist-modify-public"

AUTH_KEY = "spotify_auth"  # {client_id, access_token, refresh_token, expires_at}
ACCOUNT_KEY = "spotify_account"
PENDING_KEY = "spotify_pending"  # {client_id, verifier, state, redirect_uri} while logging in


class SpotifyError(ProviderError):
    service = "Spotify"


# ---------------------------------------------------------------- PKCE login


def _challenge(verifier: str) -> str:
    digest = hashlib.sha256(verifier.encode()).digest()
    return base64.urlsafe_b64encode(digest).rstrip(b"=").decode()


def begin_login(client_id: str, redirect_uri: str) -> str:
    """Remember a fresh verifier/state and return the URL to send the user to."""
    client_id = client_id.strip()
    if not client_id:
        raise SpotifyError("Enter your Spotify app's Client ID first.")
    verifier = secrets.token_urlsafe(64)
    state = secrets.token_urlsafe(16)
    set_setting(PENDING_KEY, json.dumps({"client_id": client_id, "verifier": verifier,
                                         "state": state, "redirect_uri": redirect_uri}))
    return f"{ACCOUNTS}/authorize?" + urlencode({
        "client_id": client_id, "response_type": "code", "redirect_uri": redirect_uri,
        "state": state, "scope": SCOPES, "code_challenge_method": "S256",
        "code_challenge": _challenge(verifier),
    })


def parse_callback(callback: str) -> tuple[str, str]:
    """(code, state) from the URL Spotify redirected to, or from just its query string."""
    text = callback.strip()
    query = urlparse(text).query if "://" in text else text.lstrip("?")
    params = {k: v[0] for k, v in parse_qs(query).items()}
    if "error" in params:
        raise SpotifyError(f"Spotify refused the login: {params['error']}")
    if not params.get("code") or not params.get("state"):
        raise SpotifyError("Paste the whole address you were sent to; it has ?code=…&state=… in it.")
    return params["code"], params["state"]


def finish_login(callback: str, transport: httpx.BaseTransport | None = None) -> dict[str, Any]:
    """Exchange the code for tokens. Returns the auth dict to save (not yet saved)."""
    code, state = parse_callback(callback)
    pending = get_setting(PENDING_KEY)
    if not pending:
        raise SpotifyError("No Spotify login in progress; start again from the Spotify page.")
    p = json.loads(pending.value)
    if state != p["state"]:
        raise SpotifyError("That address is from an older login attempt; start again.")
    with httpx.Client(transport=transport, timeout=20) as http:
        r = http.post(f"{ACCOUNTS}/api/token", data={
            "grant_type": "authorization_code", "code": code, "redirect_uri": p["redirect_uri"],
            "client_id": p["client_id"], "code_verifier": p["verifier"],
        })
    if r.status_code != 200:
        raise SpotifyError(f"Spotify didn't accept the login code: {_error_text(r)}")
    tok = r.json()
    return {
        "client_id": p["client_id"],
        "access_token": tok["access_token"],
        "refresh_token": tok["refresh_token"],
        "expires_at": time.time() + int(tok.get("expires_in", 3600)),
    }


def _error_text(r: httpx.Response) -> str:
    try:
        body = r.json()
    except ValueError:
        return f"HTTP {r.status_code}"
    err = body.get("error")
    if isinstance(err, dict):
        return f"HTTP {r.status_code}: {err.get('message', '')}".rstrip(": ")
    return f"HTTP {r.status_code}: {body.get('error_description') or err or ''}".rstrip(": ")


# ---------------------------------------------------------------- HTTP client


class SpotifyAPI:
    """Bearer-token requests with refresh and 429 back-off."""

    def __init__(self, auth: dict[str, Any], on_refresh: Callable[[dict[str, Any]], None],
                 transport: httpx.BaseTransport | None = None) -> None:
        self.auth = dict(auth)
        self._on_refresh = on_refresh
        self._http = httpx.Client(transport=transport, timeout=30)
        self._lock = threading.Lock()

    def _refresh(self) -> None:
        r = self._http.post(f"{ACCOUNTS}/api/token", data={
            "grant_type": "refresh_token", "refresh_token": self.auth["refresh_token"],
            "client_id": self.auth["client_id"],
        })
        if r.status_code != 200:
            raise SpotifyError(
                f"The Spotify login stopped working ({_error_text(r)}); reconnect on the Spotify page."
            )
        tok = r.json()
        self.auth.update(
            access_token=tok["access_token"],
            # PKCE refresh tokens rotate; keep the old one if a new one isn't sent.
            refresh_token=tok.get("refresh_token") or self.auth["refresh_token"],
            expires_at=time.time() + int(tok.get("expires_in", 3600)),
        )
        self._on_refresh(self.auth)

    def request(self, method: str, path: str, **kwargs: Any) -> dict[str, Any]:
        url = path if path.startswith("https://") else f"{API}{path}"
        refreshed = False
        for attempt in range(4):
            with self._lock:
                if time.time() > self.auth["expires_at"] - 60:
                    self._refresh()
                    refreshed = True
                token = self.auth["access_token"]
            r = self._http.request(method, url, headers={"Authorization": f"Bearer {token}"},
                                   **kwargs)
            if r.status_code == 401 and not refreshed:
                with self._lock:
                    self._refresh()
                refreshed = True
                continue
            if r.status_code == 429 and attempt < 3:
                time.sleep(min(float(r.headers.get("Retry-After", "1")), 30))
                continue
            if r.status_code >= 400:
                raise SpotifyError(f"{method} {path}: {_error_text(r)}")
            return r.json() if r.content else {}
        raise SpotifyError(f"{method} {path}: rate limited")

    def pages(self, path: str, **params: Any) -> list[dict[str, Any]]:
        """Every item of a paged list, following `next`."""
        out: list[dict[str, Any]] = []
        page = self.request("GET", path, params=params)
        while True:
            out.extend(page.get("items") or [])
            if not page.get("next"):
                return out
            page = self.request("GET", page["next"])


def reorder_plan(order: list[str], ids: list[str], before: str) -> list[tuple[int, int, int]]:
    """Spotify reorder calls (range_start, insert_before, range_length) that move `ids`, in that
    order, to just before `before`. One call when they're already together (a freshly added
    album always is), else one per track."""
    order = list(order)
    idx = [order.index(i) for i in ids]
    if idx == list(range(idx[0], idx[0] + len(ids))):
        return [(idx[0], order.index(before), len(ids))]
    ops = []
    for i in ids:
        start, target = order.index(i), order.index(before)
        ops.append((start, target, 1))
        order.insert(target if target < start else target - 1, order.pop(start))
    return ops


# ---------------------------------------------------------------- provider


class SpotifyProvider:
    key = "spotify"
    label = "Spotify"

    def __init__(self, transport: httpx.BaseTransport | None = None) -> None:
        self._transport = transport
        self._api: SpotifyAPI | None = None
        self._lock = threading.Lock()

    def status(self) -> dict[str, Any]:
        out: dict[str, Any] = {"mode": "missing", "account": None, "saved_at": None,
                               "client_id": settings.spotify_client_id or None,
                               "redirect_uri": settings.resolved_spotify_redirect_uri}
        if saved := get_setting(AUTH_KEY):
            account = get_setting(ACCOUNT_KEY)
            out.update(mode="saved", account=account.value if account else None,
                       saved_at=saved.updated_at.isoformat(),
                       client_id=json.loads(saved.value)["client_id"])
        return out

    def connect(self, auth: dict[str, Any]) -> str:
        """Check a fresh login, then save it. Returns the account name."""
        api = SpotifyAPI(auth, on_refresh=self._save, transport=self._transport)
        me = api.request("GET", "/me")
        account = me.get("display_name") or me.get("id") or "unknown account"
        self._save(api.auth)
        set_setting(ACCOUNT_KEY, account)
        delete_setting(PENDING_KEY)
        with self._lock:
            self._api = api
        return account

    def disconnect(self) -> None:
        delete_setting(AUTH_KEY)
        delete_setting(ACCOUNT_KEY)
        with self._lock:
            self._api = None

    @staticmethod
    def _save(auth: dict[str, Any]) -> None:
        set_setting(AUTH_KEY, json.dumps(auth))

    def api(self) -> SpotifyAPI:
        with self._lock:
            if self._api is None:
                saved = get_setting(AUTH_KEY)
                if not saved:
                    raise SpotifyError(
                        "Spotify isn't connected. Connect it on the web UI's Spotify page."
                    )
                self._api = SpotifyAPI(json.loads(saved.value), on_refresh=self._save,
                                       transport=self._transport)
            return self._api

    @staticmethod
    def _album(a: dict[str, Any]) -> dict[str, Any]:
        return {
            "id": a.get("id"),
            "title": a.get("name"),
            "artists": [{"name": x.get("name", "")} for x in a.get("artists") or []],
            "year": (a.get("release_date") or "")[:4] or None,
            "type": (a.get("album_type") or "").capitalize() or None,
        }

    def search_albums(self, query: str) -> list[dict[str, Any]]:
        res = self.api().request("GET", "/search", params={"q": query, "type": "album",
                                                          "limit": 10})
        return [self._album(a) for a in (res.get("albums") or {}).get("items") or [] if a]

    def get_album(self, album_id: str) -> dict[str, Any]:
        api = self.api()
        a = api.request("GET", f"/albums/{album_id}")
        tracks = list((a.get("tracks") or {}).get("items") or [])
        nxt = (a.get("tracks") or {}).get("next")
        while nxt:
            page = api.request("GET", nxt)
            tracks.extend(page.get("items") or [])
            nxt = page.get("next")
        uris = [t["uri"] for t in tracks if t and t.get("uri") and t.get("is_playable") is not False]
        return {**self._album(a), "track_ids": list(dict.fromkeys(uris))}

    def album_url(self, album_id: str) -> str | None:
        return f"https://open.spotify.com/album/{album_id}"

    def playlist_url(self, playlist_id: str) -> str | None:
        return f"https://open.spotify.com/playlist/{playlist_id}"

    def create_playlist(self, title: str, description: str, track_ids: list[str]):
        pl = self.api().request("POST", "/me/playlists", json={
            "name": title, "description": description,
            "public": settings.playlist_privacy == "PUBLIC",
        })
        return pl["id"], self.add_tracks(pl["id"], track_ids)

    def _uris(self, playlist_id: str) -> list[str]:
        out = []
        for row in self.api().pages(f"/playlists/{playlist_id}/items", limit=100):
            item = row.get("item") or row.get("track")  # renamed in 2026; accept both
            if item and item.get("uri"):
                out.append(item["uri"])
        return out

    def playlist_rows(self, playlist_id: str) -> list[dict[str, str]]:
        return [{"track_id": u, "item_id": u} for u in self._uris(playlist_id)]

    def owns_playlist(self, playlist_id: str) -> bool:
        return True  # not checked yet: switching Spotify accounts keeps the old playlists

    def add_tracks(self, playlist_id: str, track_ids: list[str]) -> dict[str, str | None]:
        present = set(self._uris(playlist_id))
        new = [t for t in dict.fromkeys(track_ids) if t not in present]
        for i in range(0, len(new), 100):
            self.api().request("POST", f"/playlists/{playlist_id}/items",
                               json={"uris": new[i:i + 100]})
        return {t: t for t in new}

    def remove_tracks(self, playlist_id: str, rows: list[dict[str, str]]) -> None:
        uris = list(dict.fromkeys(r["item_id"] for r in rows))
        for i in range(0, len(uris), 100):
            self.api().request("DELETE", f"/playlists/{playlist_id}/items",
                               json={"items": [{"uri": u} for u in uris[i:i + 100]]})

    def move_tracks(self, playlist_id: str, item_ids: list[str], before: str) -> None:
        order = self._uris(playlist_id)
        missing = [i for i in [*item_ids, before] if i not in order]
        if missing:
            raise SpotifyError(f"not in the playlist any more: {missing}")
        for start, insert_before, length in reorder_plan(order, item_ids, before):
            self.api().request("PUT", f"/playlists/{playlist_id}/items", json={
                "range_start": start, "insert_before": insert_before, "range_length": length,
            })


_provider: Any = None
_provider_lock = threading.Lock()


def get_spotify():
    global _provider
    with _provider_lock:
        if _provider is None:
            if settings.spotify_fake:
                from .providers import FakeProvider

                _provider = FakeProvider.demo("spotify", "Spotify")
            else:
                _provider = SpotifyProvider()
        return _provider
