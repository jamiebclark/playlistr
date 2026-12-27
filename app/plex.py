"""Plex Media Server Provider: matches against your own music library.

Unlike YouTube Music and Spotify there's no catalog, so "no match" usually means the album
isn't in your library. Albums are listed once and searched locally (Plex's own search wants
either the artist or the title, not both), and the list is refreshed every few minutes.

Playlist edits go straight to the server's HTTP API through plexapi's `query`, using each
row's playlistItemID. Plex can't create an empty playlist, so it's created with the first album.
"""

from __future__ import annotations

import json
import threading
import time
from typing import Any
from urllib.parse import quote

from rapidfuzz import fuzz

from .config import settings
from .db import delete_setting, get_setting, set_setting
from .errors import ProviderError
from .matching import normalize

AUTH_KEY = "plex_auth"  # {url, token}
ACCOUNT_KEY = "plex_account"
LIBRARIES_KEY = "plex_libraries"  # lower-case titles of the libraries to search, as a JSON list
ALBUM_CACHE_SECONDS = 300


class PlexError(ProviderError):
    service = "Plex"


def move_plan(order: list[str], ids: list[str], before: str) -> list[tuple[str, str | None]]:
    """Plex moves one row to just *after* another (or to the top). Returns (row, after) moves
    that put `ids`, in that order, just before `before`."""
    rest = [i for i in order if i not in set(ids)]
    pos = rest.index(before)
    after = rest[pos - 1] if pos else None
    plan = []
    for i in ids:
        plan.append((i, after))
        after = i
    return plan


class PlexServerAPI:
    """The few Plex calls we need. Wraps a plexapi PlexServer."""

    def __init__(self, url: str, token: str) -> None:
        from plexapi.exceptions import PlexApiException
        from plexapi.server import PlexServer

        self._plex_errors = (PlexApiException, OSError)
        try:
            self.server = PlexServer(url, token, timeout=20)
        except Exception as exc:  # noqa: BLE001  (requests and plexapi raise several types)
            raise PlexError(f"Couldn't reach Plex at {url}: {exc}") from exc
        self.machine_id = self.server.machineIdentifier

    def _call(self, fn, *args: Any, **kwargs: Any) -> Any:
        try:
            return fn(*args, **kwargs)
        except self._plex_errors as exc:
            raise PlexError(str(exc)) from exc

    def name(self) -> str:
        return self.server.friendlyName

    def music_sections(self, only: list[str] | None = None) -> list[Any]:
        """The server's music libraries; `only` (lower-case titles) narrows them."""
        sections = [s for s in self._call(self.server.library.sections) if s.type == "artist"]
        if only:
            sections = [s for s in sections if s.title.lower() in only]
        return sections

    def albums(self, only: list[str] | None = None) -> list[dict[str, Any]]:
        out = []
        for section in self.music_sections(only):
            for a in self._call(section.albums):
                out.append({
                    "id": str(a.ratingKey), "title": a.title,
                    "artists": [{"name": a.parentTitle or ""}],
                    "year": str(a.year) if a.year else None, "type": "Album",
                })
        return out

    def album(self, album_id: str) -> dict[str, Any]:
        a = self._call(self.server.fetchItem, int(album_id))
        tracks = self._call(a.tracks)
        return {
            "id": album_id, "title": a.title, "artists": [{"name": a.parentTitle or ""}],
            "year": str(a.year) if a.year else None, "type": "Album",
            "track_ids": [str(t.ratingKey) for t in tracks],
        }

    def _uri(self, track_ids: list[str]) -> str:
        return (f"server://{self.machine_id}/com.plexapp.plugins.library"
                f"/library/metadata/{','.join(track_ids)}")

    def create(self, title: str, track_ids: list[str]) -> str:
        path = (f"/playlists?type=audio&smart=0&title={quote(title)}"
                f"&uri={quote(self._uri(track_ids))}")
        data = self._call(self.server.query, path, method=self.server._session.post)
        return data[0].attrib["ratingKey"]

    def rows(self, playlist_id: str) -> list[dict[str, str]]:
        data = self._call(self.server.query, f"/playlists/{playlist_id}/items")
        return [
            {"track_id": el.attrib["ratingKey"], "item_id": el.attrib["playlistItemID"]}
            for el in data if "playlistItemID" in el.attrib
        ]

    def add(self, playlist_id: str, track_ids: list[str]) -> None:
        self._call(self.server.query,
                   f"/playlists/{playlist_id}/items?uri={quote(self._uri(track_ids))}",
                   method=self.server._session.put)

    def remove(self, playlist_id: str, item_id: str) -> None:
        self._call(self.server.query, f"/playlists/{playlist_id}/items/{item_id}",
                   method=self.server._session.delete)

    def move(self, playlist_id: str, item_id: str, after: str | None) -> None:
        path = f"/playlists/{playlist_id}/items/{item_id}/move"
        if after:
            path += f"?after={after}"
        self._call(self.server.query, path, method=self.server._session.put)


class PlexProvider:
    key = "plex"
    label = "Plex"

    def __init__(self) -> None:
        self._api: Any = None
        self._albums: list[dict[str, Any]] = []
        self._albums_at: float | None = None  # None = not loaded yet
        self._lock = threading.Lock()

    @staticmethod
    def _login() -> tuple[str, str, str] | None:
        """(url, token, where from): saved in the UI wins over PLEX_URL/PLEX_TOKEN."""
        if saved := get_setting(AUTH_KEY):
            d = json.loads(saved.value)
            return d["url"], d["token"], "saved"
        if settings.plex_url and settings.plex_token:
            return settings.plex_url, settings.plex_token, "env"
        return None

    def status(self) -> dict[str, Any]:
        login = self._login()
        out: dict[str, Any] = {"mode": "missing", "account": None, "url": None}
        if login:
            account = get_setting(ACCOUNT_KEY)
            out.update(mode=login[2], url=login[0], account=account.value if account else None)
        return out

    def connect(self, url: str, token: str, api: Any = None) -> str:
        """Check the server and its music libraries, then save. Returns a description."""
        url, token = url.strip().rstrip("/"), token.strip()
        if not url or not token:
            raise PlexError("Enter both the server URL and the token.")
        api = api or PlexServerAPI(url, token)
        if not api.music_sections():
            raise PlexError("That server has no music library.")
        # A library choice made for another server doesn't carry over.
        if (saved := self._saved_libraries()) and not api.music_sections(saved):
            delete_setting(LIBRARIES_KEY)
        sections = api.music_sections(self.selected_libraries())
        if not sections:
            raise PlexError("That server has no music library matching PLEX_LIBRARIES.")
        account = self._describe(api, sections)
        set_setting(AUTH_KEY, json.dumps({"url": url, "token": token}))
        set_setting(ACCOUNT_KEY, account)
        with self._lock:
            self._api, self._albums_at = api, None
        return account

    def disconnect(self) -> None:
        delete_setting(AUTH_KEY)
        delete_setting(ACCOUNT_KEY)
        delete_setting(LIBRARIES_KEY)
        with self._lock:
            self._api, self._albums_at = None, None

    @staticmethod
    def _describe(api: Any, sections: list[Any]) -> str:
        return f"{api.name()} ({', '.join(s.title for s in sections)})"

    @staticmethod
    def _saved_libraries() -> list[str] | None:
        saved = get_setting(LIBRARIES_KEY)
        return json.loads(saved.value) if saved else None

    def selected_libraries(self) -> list[str] | None:
        """Libraries to search (lower-case titles): chosen in the UI, else PLEX_LIBRARIES,
        else None for all of them."""
        return self._saved_libraries() or settings.plex_libraries or None

    def libraries(self) -> list[dict[str, Any]]:
        """Every music library on the server and whether it's searched."""
        chosen = self.selected_libraries()
        return [{"title": s.title, "selected": not chosen or s.title.lower() in chosen}
                for s in self.api().music_sections()]

    def set_libraries(self, titles: list[str]) -> str:
        api = self.api()
        wanted = {t.strip().lower() for t in titles if t.strip()}
        if not wanted:
            raise PlexError("Pick at least one library.")
        known = {s.title.lower() for s in api.music_sections()}
        if unknown := wanted - known:
            raise PlexError(f"No music library called {', '.join(sorted(unknown))} on this server.")
        set_setting(LIBRARIES_KEY, json.dumps(sorted(wanted)))
        account = self._describe(api, api.music_sections(sorted(wanted)))
        set_setting(ACCOUNT_KEY, account)
        with self._lock:
            self._albums_at = None  # search the new set from the next match on
        return account

    def api(self) -> Any:
        with self._lock:
            if self._api is None:
                login = self._login()
                if not login:
                    raise PlexError("Plex isn't connected. Connect it on the web UI's Plex page.")
                self._api = PlexServerAPI(login[0], login[1])
            return self._api

    def _all_albums(self) -> list[dict[str, Any]]:
        api = self.api()
        with self._lock:
            if self._albums_at is None or time.monotonic() - self._albums_at > ALBUM_CACHE_SECONDS:
                self._albums = api.albums(self.selected_libraries())
                self._albums_at = time.monotonic()
            return self._albums

    def search_albums(self, query: str) -> list[dict[str, Any]]:
        q = normalize(query, strip_editions=True)
        scored = []
        for a in self._all_albums():
            hay = normalize(f"{a['artists'][0]['name']} {a['title']}", strip_editions=True)
            score = fuzz.token_set_ratio(q, hay)
            if score >= 60:
                scored.append((score, a))
        scored.sort(key=lambda t: t[0], reverse=True)
        return [a for _, a in scored[:10]]

    def get_album(self, album_id: str) -> dict[str, Any]:
        return self.api().album(album_id)

    def album_url(self, album_id: str) -> str | None:
        return (f"https://app.plex.tv/desktop/#!/server/{self.api().machine_id}/details"
                f"?key=%2Flibrary%2Fmetadata%2F{album_id}")

    def playlist_url(self, playlist_id: str) -> str | None:
        return (f"https://app.plex.tv/desktop/#!/server/{self.api().machine_id}/playlist"
                f"?key=%2Fplaylists%2F{playlist_id}")

    def _new_rows(self, playlist_id: str, before: set[str]) -> dict[str, str | None]:
        return {r["track_id"]: r["item_id"] for r in self.api().rows(playlist_id)
                if r["item_id"] not in before}

    def create_playlist(self, title: str, description: str, track_ids: list[str]):
        if not track_ids:
            raise PlexError("Plex can't create an empty playlist")
        pid = self.api().create(title, list(dict.fromkeys(track_ids)))
        return pid, self._new_rows(pid, set())

    def add_tracks(self, playlist_id: str, track_ids: list[str]) -> dict[str, str | None]:
        rows = self.api().rows(playlist_id)
        present = {r["track_id"] for r in rows}
        new = [t for t in dict.fromkeys(track_ids) if t not in present]
        if not new:
            return {}
        self.api().add(playlist_id, new)
        return self._new_rows(playlist_id, {r["item_id"] for r in rows})

    def remove_tracks(self, playlist_id: str, rows: list[dict[str, str]]) -> None:
        for r in rows:
            self.api().remove(playlist_id, r["item_id"])

    def move_tracks(self, playlist_id: str, item_ids: list[str], before: str) -> None:
        order = [r["item_id"] for r in self.api().rows(playlist_id)]
        if missing := [i for i in [*item_ids, before] if i not in order]:
            raise PlexError(f"not in the playlist any more: {missing}")
        for item, after in move_plan(order, item_ids, before):
            self.api().move(playlist_id, item, after)

    def playlist_rows(self, playlist_id: str) -> list[dict[str, str]]:
        return self.api().rows(playlist_id)

    def owns_playlist(self, playlist_id: str) -> bool:
        return True  # not checked yet: switching Plex servers keeps the old playlists


_provider: Any = None
_provider_lock = threading.Lock()


def get_plex():
    global _provider
    with _provider_lock:
        if _provider is None:
            if settings.plex_fake:
                from .providers import FakeProvider

                _provider = FakeProvider.demo("plex", "Plex")
            else:
                _provider = PlexProvider()
        return _provider
