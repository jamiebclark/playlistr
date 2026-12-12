"""Thin wrapper around ytmusicapi, plus an in-memory fake for tests and dry runs.

Everything YTM-specific lives here so the rest of the app can be tested
without a YouTube account, and so a library change only touches one file.
"""

from __future__ import annotations

import itertools
import threading
import time
from typing import Any, Protocol

from .config import settings


class YTMError(RuntimeError):
    pass


class YTMClient(Protocol):
    def search_albums(self, query: str, limit: int = 10) -> list[dict[str, Any]]: ...
    def get_album(self, browse_id: str) -> dict[str, Any]: ...
    def create_playlist(self, title: str, description: str, privacy: str) -> str: ...
    def add_tracks(self, playlist_id: str, video_ids: list[str]) -> dict[str, str | None]: ...
    def remove_tracks(self, playlist_id: str, tracks: list[dict[str, str]]) -> None: ...
    def move_tracks(self, playlist_id: str, set_video_ids: list[str], before: str) -> None: ...
    def playlist_rows(self, playlist_id: str) -> list[dict[str, str]]: ...


def album_video_ids(album: dict[str, Any]) -> list[str]:
    """Playable track ids of an album, in order, without duplicates."""
    out: list[str] = []
    for t in album.get("tracks") or []:
        vid = t.get("videoId")
        if vid and t.get("isAvailable", True) is not False and vid not in out:
            out.append(vid)
    return out


class RealYTM:
    def __init__(self, auth_file: str, delay: float = 0.4) -> None:
        from ytmusicapi import YTMusic

        self._yt = YTMusic(auth_file)
        self._delay = delay
        self._lock = threading.Lock()
        self._last = 0.0

    def _throttle(self) -> None:
        with self._lock:
            wait = self._delay - (time.monotonic() - self._last)
            if wait > 0:
                time.sleep(wait)
            self._last = time.monotonic()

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


class FakeYTM:
    """Deterministic in-memory stand-in. Seed it with `catalog` entries."""

    def __init__(self, catalog: list[dict[str, Any]] | None = None) -> None:
        self.catalog: list[dict[str, Any]] = catalog or []
        self.playlists: dict[str, list[dict[str, str]]] = {}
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


_client: YTMClient | None = None
_client_lock = threading.Lock()


def get_ytm() -> YTMClient:
    global _client
    with _client_lock:
        if _client is None:
            if settings.ytm_fake:
                _client = FakeYTM.demo()
            else:
                path = settings.resolved_ytm_auth_file
                if not path.exists():
                    raise YTMError(
                        f"YouTube Music auth file not found at {path}. "
                        "Create it with `ytmusicapi browser` (see README)."
                    )
                _client = RealYTM(str(path), delay=settings.ytm_request_delay)
        return _client


def set_ytm(client: YTMClient | None) -> None:
    """Used by tests."""
    global _client
    _client = client
