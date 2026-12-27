"""Thin wrapper around ytmusicapi, plus an in-memory fake for tests and dry runs.

Everything YTM-specific lives here so the rest of the app can be tested
without a YouTube account, and so a library change only touches one file.
"""

from __future__ import annotations

import itertools
import json
import threading
import time
from typing import Any, Protocol

from .config import settings
from .db import get_setting
from .errors import ProviderError


class YTMError(ProviderError):
    service = "YouTube Music"


class YTMClient(Protocol):
    def search_albums(self, query: str, limit: int = 10) -> list[dict[str, Any]]: ...
    def get_album(self, browse_id: str) -> dict[str, Any]: ...
    def create_playlist(self, title: str, description: str, privacy: str) -> str: ...
    def add_tracks(self, playlist_id: str, video_ids: list[str]) -> dict[str, str | None]: ...
    def remove_tracks(self, playlist_id: str, tracks: list[dict[str, str]]) -> None: ...
    def move_tracks(self, playlist_id: str, set_video_ids: list[str], before: str) -> None: ...
    def playlist_rows(self, playlist_id: str) -> list[dict[str, str]]: ...
    def owns_playlist(self, playlist_id: str) -> bool: ...


def album_video_ids(album: dict[str, Any]) -> list[str]:
    """Playable track ids of an album, in order, without duplicates."""
    out: list[str] = []
    for t in album.get("tracks") or []:
        vid = t.get("videoId")
        if vid and t.get("isAvailable", True) is not False and vid not in out:
            out.append(vid)
    return out


def browser_auth_from_headers(headers_raw: str) -> str:
    """Request headers copied from the browser -> ytmusicapi browser auth (a JSON string)."""
    from ytmusicapi import setup

    # Form posts use CRLF; a trailing \r would end up inside the cookie value.
    raw = headers_raw.replace("\r\n", "\n").replace("\r", "\n").strip()
    if not raw:
        raise YTMError("Paste the request headers first.")
    try:
        auth = setup(headers_raw=raw)
    except Exception as exc:  # noqa: BLE001  (ytmusicapi raises several types)
        raise YTMError(str(exc)) from exc
    # Without it ytmusicapi takes the headers for an OAuth token and fails confusingly.
    if "SAPISIDHASH" not in str(json.loads(auth).get("authorization", "")):
        raise YTMError(
            "The headers have no 'authorization: SAPISIDHASH …' line. Copy them from a POST to "
            "/youtubei/v1/browse while signed in to music.youtube.com."
        )
    return auth


class RealYTM:
    def __init__(self, auth: str, delay: float = 0.4) -> None:
        """`auth` is a browser.json path or its contents as a JSON string."""
        from ytmusicapi import YTMusic

        try:
            self._yt = YTMusic(auth)
        except Exception as exc:  # noqa: BLE001
            raise YTMError(f"Couldn't load the YouTube Music login: {exc}") from exc
        self._delay = delay
        self._lock = threading.Lock()
        self._last = 0.0

    def _throttle(self) -> None:
        with self._lock:
            wait = self._delay - (time.monotonic() - self._last)
            if wait > 0:
                time.sleep(wait)
            self._last = time.monotonic()

    def account_name(self) -> str:
        """Who the login belongs to; fails if YouTube doesn't accept it."""
        self._throttle()
        try:
            info = self._yt.get_account_info()
        except Exception as exc:  # noqa: BLE001  (signed out: the account header is missing)
            raise YTMError(
                "YouTube Music didn't accept this login. Copy fresh headers from a tab where "
                "you're signed in to music.youtube.com."
            ) from exc
        name = info.get("accountName") or ""
        handle = info.get("channelHandle") or ""
        return f"{name} ({handle})" if name and handle else name or handle or "unknown account"

    def search_albums(self, query: str, limit: int = 10) -> list[dict[str, Any]]:
        self._throttle()
        return self._yt.search(query, filter="albums", limit=limit)

    def get_album(self, browse_id: str) -> dict[str, Any]:
        self._throttle()
        return self._yt.get_album(browse_id)

    def create_playlist(self, title: str, description: str, privacy: str) -> str:
        self._throttle()
        res = self._yt.create_playlist(title, description, privacy_status=privacy)
        if not isinstance(res, str):
            raise YTMError(f"create_playlist failed: {res}")
        return res

    def add_tracks(self, playlist_id: str, video_ids: list[str]) -> dict[str, str | None]:
        if not video_ids:
            return {}
        self._throttle()
        # duplicates=True only means "don't fail the whole batch on a dup"; YTM skips them.
        res = self._yt.add_playlist_items(playlist_id, video_ids, duplicates=True)
        if not isinstance(res, dict) or "SUCCEEDED" not in str(res.get("status", "")):
            raise YTMError(f"add_playlist_items failed: {res}")
        mapping: dict[str, str | None] = {v: None for v in video_ids}
        for item in res.get("playlistEditResults") or []:
            if isinstance(item, dict) and item.get("videoId"):
                mapping[item["videoId"]] = item.get("setVideoId")
        return mapping

    def remove_tracks(self, playlist_id: str, tracks: list[dict[str, str]]) -> None:
        if not tracks:
            return
        self._throttle()
        res = self._yt.remove_playlist_items(playlist_id, tracks)
        if "SUCCEEDED" not in str(res):
            raise YTMError(f"remove_playlist_items failed: {res}")

    def move_tracks(self, playlist_id: str, set_video_ids: list[str], before: str) -> None:
        # One move per request; moving each in order before the same successor keeps their order.
        for sid in set_video_ids:
            self._throttle()
            res = self._yt.edit_playlist(playlist_id, moveItem=(sid, before))
            if "SUCCEEDED" not in str(res):
                raise YTMError(f"edit_playlist(moveItem) failed: {res}")

    def playlist_rows(self, playlist_id: str) -> list[dict[str, str]]:
        """Every row of the playlist, in order. A videoId can appear more than once."""
        self._throttle()
        pl = self._yt.get_playlist(playlist_id, limit=None)
        return [
            {"videoId": t["videoId"], "setVideoId": t["setVideoId"]}
            for t in pl.get("tracks") or []
            if t.get("videoId") and t.get("setVideoId")
        ]

    def owns_playlist(self, playlist_id: str) -> bool:
        """Whether this login's account owns the playlist (False after switching accounts)."""
        self._throttle()
        try:
            return bool(self._yt.get_playlist(playlist_id, limit=1).get("owned"))
        except Exception:  # noqa: BLE001  (another account's private playlist doesn't load)
            pass
        # Only "not ours" if it isn't in our library either; a network error raises from here.
        self._throttle()
        try:
            library = self._yt.get_library_playlists(limit=None)
        except Exception as exc:  # noqa: BLE001
            raise YTMError(f"Couldn't check who owns playlist {playlist_id}: {exc}") from exc
        return any(p.get("playlistId") == playlist_id for p in library)


class FakeYTM:
    """Deterministic in-memory stand-in. Seed it with `catalog` entries."""

    def __init__(self, catalog: list[dict[str, Any]] | None = None) -> None:
        self.catalog: list[dict[str, Any]] = catalog or []
        self.playlists: dict[str, list[dict[str, str]]] = {}
        self.account = "demo"  # change it to act as a different signed-in account
        self.owners: dict[str, str] = {}
        self._ids = itertools.count(1)

    @classmethod
    def demo(cls) -> FakeYTM:
        """A small catalog for clicking around the UI with YTM_FAKE=1."""
        fake = cls()
        for artist, title, year in [
            ("Ulcerate", "Cutting the Throat of God", "2024"),
            ("Blood Incantation", "Absolute Elsewhere", "2024"),
            ("Deafheaven", "Lonely Power", "2025"),
            ("Gojira", "Fortitude", "2021"),
            ("Gojira", "Magma", "2016"),
            ("Spirit Adrift", "Ascension", "2025"),
            ("Mgła", "Age of Excuse", "2019"),
            ("Panopticon", "The Rime of Memory", "2023"),
            ("Kvelertak", "Endling", "2023"),
            ("Chat Pile", "Cool World", "2024"),
        ]:
            fake.add_album(artist, title, year, tracks=4)
        return fake

    def add_album(self, artist: str, title: str, year: str = "2025", tracks: int = 3) -> str:
        n = next(self._ids)
        bid = f"MPREb_fake{n}"
        self.catalog.append(
            {
                "browseId": bid,
                "title": title,
                "type": "Album",
                "year": year,
                "artists": [{"name": artist}],
                "audioPlaylistId": f"OLAK5uy_fake{n}",
                "tracks": [{"videoId": f"v{n}_{i}", "title": f"Track {i}"} for i in range(tracks)],
            }
        )
        return bid

    def search_albums(self, query: str, limit: int = 10) -> list[dict[str, Any]]:
        from .matching import normalize

        words = set(normalize(query).split())
        hits = []
        for a in self.catalog:
            hay = set(normalize(f"{a['artists'][0]['name']} {a['title']}").split())
            if words & hay:
                hits.append({k: v for k, v in a.items() if k != "tracks"})
        return hits[:limit]

    def get_album(self, browse_id: str) -> dict[str, Any]:
        for a in self.catalog:
            if a["browseId"] == browse_id:
                return a
        raise YTMError(f"no album {browse_id}")

    def create_playlist(self, title: str, description: str, privacy: str) -> str:
        pid = f"PLfake{next(self._ids)}"
        self.playlists[pid] = []
        self.owners[pid] = self.account
        return pid

    def add_tracks(self, playlist_id: str, video_ids: list[str]) -> dict[str, str | None]:
        rows = self.playlists[playlist_id]
        present = {r["videoId"] for r in rows}
        out: dict[str, str | None] = {}
        for v in video_ids:
            if v in present:
                continue
            sid = f"set_{v}_{next(self._ids)}"
            rows.append({"videoId": v, "setVideoId": sid})
            out[v] = sid
        return out

    def remove_tracks(self, playlist_id: str, tracks: list[dict[str, str]]) -> None:
        drop = {t["setVideoId"] for t in tracks}
        if unknown := drop - {r["setVideoId"] for r in self.playlists[playlist_id]}:
            raise YTMError(f"setVideoIds not in playlist: {sorted(unknown)}")
        self.playlists[playlist_id] = [
            r for r in self.playlists[playlist_id] if r["setVideoId"] not in drop
        ]

    def move_tracks(self, playlist_id: str, set_video_ids: list[str], before: str) -> None:
        rows = self.playlists[playlist_id]
        for sid in set_video_ids:
            row = next(r for r in rows if r["setVideoId"] == sid)
            rows.remove(row)
            rows.insert(next(i for i, r in enumerate(rows) if r["setVideoId"] == before), row)

    def playlist_rows(self, playlist_id: str) -> list[dict[str, str]]:
        return [dict(r) for r in self.playlists[playlist_id]]

    def owns_playlist(self, playlist_id: str) -> bool:
        return self.owners.get(playlist_id) == self.account


_client: YTMClient | None = None
_client_lock = threading.Lock()


# Where the login saved from the web UI lives (app_setting table).
AUTH_KEY = "ytm_auth"
ACCOUNT_KEY = "ytm_account"


def get_ytm() -> YTMClient:
    """The login saved in the web UI wins over the browser.json file."""
    global _client
    with _client_lock:
        if _client is None:
            if settings.ytm_fake:
                _client = FakeYTM.demo()
            elif saved := get_setting(AUTH_KEY):
                _client = RealYTM(saved.value, delay=settings.ytm_request_delay)
            else:
                path = settings.resolved_ytm_auth_file
                if not path.exists():
                    raise YTMError(
                        "YouTube Music isn't connected. Paste your request headers on the "
                        "web UI's YouTube Music page (see README)."
                    )
                _client = RealYTM(str(path), delay=settings.ytm_request_delay)
        return _client


def set_ytm(client: YTMClient | None) -> None:
    """Swap the client (None = load it again on next use). Also used by tests."""
    global _client
    with _client_lock:
        _client = client
