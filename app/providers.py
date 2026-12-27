"""The music services ("providers") behind one interface, so service.py doesn't care which.

Albums come back normalized:
    {"id", "title", "artists": [{"name"}], "year", "type"}  (+ "track_ids" from get_album)
which is also the shape matching.py scores.

Playlists are edited row by row. A row is {"track_id", "item_id"}: track_id is what was
added, item_id names that one row (YTM setVideoId, Plex playlistItemID, Spotify track URI).
Adding a track that's already in the playlist is skipped, so a track is in it at most once.
"""

from __future__ import annotations

import itertools
from typing import Any, Protocol

from . import ytm
from .errors import ProviderError


class Provider(Protocol):
    key: str
    label: str

    def status(self) -> dict[str, Any]:
        """{"mode": "missing" | "fake" | ..., "account": str | None, ...}; never the login."""

    def search_albums(self, query: str) -> list[dict[str, Any]]: ...
    def get_album(self, album_id: str) -> dict[str, Any]: ...
    def album_url(self, album_id: str) -> str | None: ...
    def playlist_url(self, playlist_id: str) -> str | None: ...

    def create_playlist(
        self, title: str, description: str, track_ids: list[str]
    ) -> tuple[str, dict[str, str | None]]:
        """Create a playlist holding track_ids (Plex can't create an empty one).
        Returns (playlist id, {track_id: item_id or None if not known yet})."""

    def add_tracks(self, playlist_id: str, track_ids: list[str]) -> dict[str, str | None]:
        """Append; returns {track_id: item_id}, without tracks skipped as already present."""

    def remove_tracks(self, playlist_id: str, rows: list[dict[str, str]]) -> None: ...
    def move_tracks(self, playlist_id: str, item_ids: list[str], before: str) -> None:
        """Move these rows, in this order, to just before the row `before`."""

    def playlist_rows(self, playlist_id: str) -> list[dict[str, str]]: ...

    def owns_playlist(self, playlist_id: str) -> bool:
        """Whether the connected account can still edit it. False after signing in to a
        different account, so the list gets a new playlist instead."""


def artist_names(album: dict[str, Any]) -> str:
    return ", ".join(a.get("name", "") for a in album.get("artists") or [])


# ---------------------------------------------------------------- YouTube Music


class YTMProvider:
    """Adapts ytm.py's client (real or FakeYTM) to the Provider interface."""

    key = "ytm"
    label = "YouTube Music"

    def __init__(self, privacy: str = "PRIVATE") -> None:
        self.privacy = privacy

    def status(self) -> dict[str, Any]:
        from . import service  # the login lives with the connect/disconnect logic

        return service.ytm_status()

    @staticmethod
    def _album(a: dict[str, Any], album_id: str | None = None) -> dict[str, Any]:
        return {
            "id": album_id or a.get("browseId"),
            "title": a.get("title"),
            "artists": a.get("artists") or [],
            "year": a.get("year"),
            "type": a.get("type"),
        }

    def search_albums(self, query: str) -> list[dict[str, Any]]:
        return [self._album(a) for a in ytm.get_ytm().search_albums(query)]

    def get_album(self, album_id: str) -> dict[str, Any]:
        a = ytm.get_ytm().get_album(album_id)
        return {**self._album(a, album_id), "track_ids": ytm.album_video_ids(a)}

    def album_url(self, album_id: str) -> str | None:
        return f"https://music.youtube.com/browse/{album_id}"

    def playlist_url(self, playlist_id: str) -> str | None:
        return f"https://music.youtube.com/playlist?list={playlist_id}"

    def create_playlist(self, title: str, description: str, track_ids: list[str]):
        pid = ytm.get_ytm().create_playlist(title, description, self.privacy)
        return pid, self.add_tracks(pid, track_ids)

    def add_tracks(self, playlist_id: str, track_ids: list[str]) -> dict[str, str | None]:
        return ytm.get_ytm().add_tracks(playlist_id, track_ids)

    def remove_tracks(self, playlist_id: str, rows: list[dict[str, str]]) -> None:
        ytm.get_ytm().remove_tracks(
            playlist_id, [{"videoId": r["track_id"], "setVideoId": r["item_id"]} for r in rows]
        )

    def move_tracks(self, playlist_id: str, item_ids: list[str], before: str) -> None:
        ytm.get_ytm().move_tracks(playlist_id, item_ids, before)

    def playlist_rows(self, playlist_id: str) -> list[dict[str, str]]:
        return [
            {"track_id": r["videoId"], "item_id": r["setVideoId"]}
            for r in ytm.get_ytm().playlist_rows(playlist_id)
        ]

    def owns_playlist(self, playlist_id: str) -> bool:
        return ytm.get_ytm().owns_playlist(playlist_id)


# ---------------------------------------------------------------- fake


class FakeError(ProviderError):
    pass


class FakeProvider:
    """In-memory provider for tests and for trying the UI (SPOTIFY_FAKE=1 / PLEX_FAKE=1)."""

    def __init__(self, key: str, label: str) -> None:
        self.key, self.label = key, label
        self.catalog: dict[str, dict[str, Any]] = {}
        self.playlists: dict[str, list[dict[str, str]]] = {}
        self._ids = itertools.count(1)

    @classmethod
    def demo(cls, key: str, label: str) -> FakeProvider:
        fake = cls(key, label)
        for artist, title, year in [
            ("Ulcerate", "Cutting the Throat of God", "2024"),
            ("Blood Incantation", "Absolute Elsewhere", "2024"),
            ("Deafheaven", "Lonely People With Power", "2025"),
            ("Gojira", "Fortitude", "2021"),
            ("Spirit Adrift", "Ascension", "2025"),
            ("Chat Pile", "Cool World", "2024"),
        ]:
            fake.add_album(artist, title, year, tracks=4)
        return fake

    def status(self) -> dict[str, Any]:
        return {"mode": "fake", "account": f"demo catalog ({self.key.upper()}_FAKE=1)"}

    def add_album(self, artist: str, title: str, year: str = "2025", tracks: int = 3) -> str:
        n = next(self._ids)
        album_id = f"{self.key}-album{n}"
        self.catalog[album_id] = {
            "id": album_id, "title": title, "artists": [{"name": artist}], "year": year,
            "type": "Album", "track_ids": [f"{self.key}-t{n}_{i}" for i in range(tracks)],
        }
        return album_id

    def search_albums(self, query: str) -> list[dict[str, Any]]:
        from .matching import normalize

        words = set(normalize(query).split())
        return [
            {k: v for k, v in a.items() if k != "track_ids"}
            for a in self.catalog.values()
            if words & set(normalize(f"{artist_names(a)} {a['title']}").split())
        ][:10]

    def get_album(self, album_id: str) -> dict[str, Any]:
        if album_id not in self.catalog:
            raise FakeError(f"no album {album_id}")
        return dict(self.catalog[album_id])

    def album_url(self, album_id: str) -> str | None:
        return None

    def playlist_url(self, playlist_id: str) -> str | None:
        return None

    def create_playlist(self, title: str, description: str, track_ids: list[str]):
        pid = f"{self.key}-pl{next(self._ids)}"
        self.playlists[pid] = []
        return pid, self.add_tracks(pid, track_ids)

    def add_tracks(self, playlist_id: str, track_ids: list[str]) -> dict[str, str | None]:
        rows = self.playlists[playlist_id]
        present = {r["track_id"] for r in rows}
        out: dict[str, str | None] = {}
        for t in track_ids:
            if t not in present:
                rows.append({"track_id": t, "item_id": f"row{next(self._ids)}"})
                out[t] = rows[-1]["item_id"]
        return out

    def remove_tracks(self, playlist_id: str, rows: list[dict[str, str]]) -> None:
        drop = {r["item_id"] for r in rows}
        self.playlists[playlist_id] = [
            r for r in self.playlists[playlist_id] if r["item_id"] not in drop
        ]

    def move_tracks(self, playlist_id: str, item_ids: list[str], before: str) -> None:
        rows = self.playlists[playlist_id]
        for item in item_ids:
            row = next(r for r in rows if r["item_id"] == item)
            rows.remove(row)
            rows.insert(next(i for i, r in enumerate(rows) if r["item_id"] == before), row)

    def playlist_rows(self, playlist_id: str) -> list[dict[str, str]]:
        return [dict(r) for r in self.playlists[playlist_id]]

    def owns_playlist(self, playlist_id: str) -> bool:
        return playlist_id in self.playlists


# ---------------------------------------------------------------- registry

ORDER = ["ytm", "spotify", "plex"]
LABELS = {"ytm": "YouTube Music", "spotify": "Spotify", "plex": "Plex"}

_overrides: dict[str, Provider] = {}


def get_provider(key: str) -> Provider:
    if key in _overrides:
        return _overrides[key]
    if key == "ytm":
        from .config import settings

        return YTMProvider(settings.playlist_privacy)
    if key == "spotify":
        from .spotify import get_spotify

        return get_spotify()
    if key == "plex":
        from .plex import get_plex

        return get_plex()
    raise KeyError(key)


def set_provider(key: str, provider: Provider | None) -> None:
    """Swap in a provider (tests); None goes back to the configured one."""
    if provider is None:
        _overrides.pop(key, None)
    else:
        _overrides[key] = provider


def statuses() -> list[dict[str, Any]]:
    """Every provider's connection status, in display order."""
    out = []
    for key in ORDER:
        try:
            st = get_provider(key).status()
        except ProviderError as exc:
            st = {"mode": "error", "account": None, "error": str(exc)}
        out.append({"key": key, "label": LABELS[key], "connected": st["mode"] != "missing", **st})
    return out


def default_provider() -> str:
    """DEFAULT_PROVIDER if set, else the first connected provider, else YouTube Music."""
    from .config import settings

    if settings.default_provider in ORDER:
        return settings.default_provider
    return next((s["key"] for s in statuses() if s["connected"]), "ytm")
