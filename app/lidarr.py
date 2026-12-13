"""Lidarr: hands kept albums to Lidarr so it downloads them.

Lidarr isn't a Provider (it makes no playlists). It finds albums on MusicBrainz through its own
lookup, and adding one also adds its artist (unmonitored apart from that album) if needed.
Albums that aren't on MusicBrainz, common for small-label releases, can't be added at all.
"""

from __future__ import annotations

import json
import threading
import time
from typing import Any

import httpx

from .db import delete_setting, get_setting, set_setting
from .errors import ProviderError

AUTH_KEY = "lidarr"  # {url, api_key, root_folder, quality_profile_id, metadata_profile_id, search}
ACCOUNT_KEY = "lidarr_account"
LIBRARY_TIMEOUT = 8  # seconds; reading the library shouldn't hold up a list page
LIBRARY_CACHE_SECONDS = 300
QUEUE_CACHE_SECONDS = 10  # the download queue changes quickly; rows poll it every 15 s


class LidarrError(ProviderError):
    service = "Lidarr"


class LidarrAPI:
    """The few Lidarr v1 API calls we need."""

    def __init__(self, url: str, api_key: str, transport: httpx.BaseTransport | None = None):
        self.url = url
        self._client = httpx.Client(base_url=f"{url}/api/v1", headers={"X-Api-Key": api_key},
                                    timeout=30, transport=transport)

    def _req(self, method: str, path: str, **kwargs: Any) -> Any:
        try:
            r = self._client.request(method, path, **kwargs)
        except httpx.HTTPError as exc:
            raise LidarrError(f"Couldn't reach Lidarr at {self.url}: {exc}") from exc
        if r.status_code == 401:
            raise LidarrError("Lidarr rejected the API key (Settings → General → API Key).")
        if r.status_code >= 400:
            raise LidarrError(f"Lidarr said {r.status_code}: {_error_text(r)}")
        return r.json() if r.content else None

    def system_status(self) -> dict[str, Any]:
        out = self._req("GET", "/system/status")
        if not isinstance(out, dict) or "version" not in out:
            raise LidarrError(f"{self.url} doesn't look like Lidarr.")
        return out

    def root_folders(self) -> list[dict[str, Any]]:
        return self._req("GET", "/rootfolder")

    def quality_profiles(self) -> list[dict[str, Any]]:
        return self._req("GET", "/qualityprofile")

    def metadata_profiles(self) -> list[dict[str, Any]]:
        return self._req("GET", "/metadataprofile")

    def lookup(self, term: str) -> list[dict[str, Any]]:
        """Albums matching `term` (or "lidarr:<release group MBID>"), as Lidarr returns them."""
        return self._req("GET", "/album/lookup", params={"term": term}) or []

    def existing(self, mbid: str) -> dict[str, Any] | None:
        out = self._req("GET", "/album", params={"foreignAlbumId": mbid}) or []
        return out[0] if out else None

    def add(self, album: dict[str, Any]) -> dict[str, Any]:
        return self._req("POST", "/album", json=album)

    def artists(self) -> list[dict[str, Any]]:
        """Every artist in the library (one row each; far smaller than every album)."""
        return self._req("GET", "/artist", timeout=LIBRARY_TIMEOUT) or []

    def artist_albums(self, artist_id: int) -> list[dict[str, Any]]:
        return self._req("GET", "/album", params={"artistId": artist_id},
                         timeout=LIBRARY_TIMEOUT) or []

    def album(self, album_id: int) -> dict[str, Any]:
        return self._req("GET", f"/album/{album_id}", timeout=LIBRARY_TIMEOUT)

    def queue(self) -> list[dict[str, Any]]:
        """Everything Lidarr is downloading or importing (unpaged)."""
        return self._req("GET", "/queue/details", timeout=LIBRARY_TIMEOUT) or []

    def monitor(self, album_id: int) -> None:
        self._req("PUT", "/album/monitor", json={"albumIds": [album_id], "monitored": True})

    def search(self, album_id: int) -> None:
        self._req("POST", "/command", json={"name": "AlbumSearch", "albumIds": [album_id]})


def _error_text(r: httpx.Response) -> str:
    try:
        body = r.json()
    except ValueError:
        return r.text[:200]
    if isinstance(body, list):  # validation errors
        return "; ".join(str(e.get("errorMessage", e)) for e in body)
    return str(body.get("message") or body) if isinstance(body, dict) else str(body)


def candidate(album: dict[str, Any]) -> dict[str, Any]:
    """A lookup result in the shape matching.score_candidate expects."""
    artist = album.get("artist") or {}
    return {
        "id": album.get("foreignAlbumId"),
        "title": album.get("title"),
        "artists": [{"name": artist.get("artistName") or ""}],
        "year": (album.get("releaseDate") or "")[:4] or None,
        "type": album.get("albumType"),
    }


class Lidarr:
    """The saved connection and options, and adding albums with them."""

    def __init__(self) -> None:
        self._api: Any = None
        self._lock = threading.Lock()
        self._cache: dict[Any, tuple[float, Any]] = {}  # key -> (when, value or LidarrError)
        self._cache_lock = threading.Lock()

    @staticmethod
    def config() -> dict[str, Any] | None:
        saved = get_setting(AUTH_KEY)
        return json.loads(saved.value) if saved else None

    def status(self) -> dict[str, Any]:
        cfg = self.config()
        if not cfg:
            return {"connected": False, "url": None, "account": None}
        account = get_setting(ACCOUNT_KEY)
        return {
            "connected": True, "url": cfg["url"], "account": account.value if account else None,
            "root_folder": cfg.get("root_folder"),
            "quality_profile_id": cfg.get("quality_profile_id"),
            "metadata_profile_id": cfg.get("metadata_profile_id"),
            "search": cfg.get("search", True),
        }

    def connect(self, url: str, api_key: str, api: Any = None) -> str:
        """Check the server, pick default options, then save. Returns a description."""
        url, api_key = url.strip().rstrip("/"), api_key.strip()
        if not url or not api_key:
            raise LidarrError("Enter both the Lidarr URL and its API key.")
        if "://" not in url:
            url = f"http://{url}"
        api = api or LidarrAPI(url, api_key)
        version = api.system_status()["version"]
        folders = api.root_folders()
        if not folders:
            raise LidarrError("Lidarr has no root folder yet; add one under Settings → Media Management.")
        folder = folders[0]
        quality = folder.get("defaultQualityProfileId") or api.quality_profiles()[0]["id"]
        metadata = folder.get("defaultMetadataProfileId") or api.metadata_profiles()[0]["id"]
        account = f"Lidarr {version}"
        set_setting(AUTH_KEY, json.dumps({
            "url": url, "api_key": api_key, "root_folder": folder["path"],
            "quality_profile_id": quality, "metadata_profile_id": metadata, "search": True,
        }))
        set_setting(ACCOUNT_KEY, account)
        with self._lock:
            self._api = api
        self.forget_library()
        return account

    def disconnect(self) -> None:
        delete_setting(AUTH_KEY)
        delete_setting(ACCOUNT_KEY)
        with self._lock:
            self._api = None
        self.forget_library()

    def api(self) -> Any:
        with self._lock:
            if self._api is None:
                cfg = self.config()
                if not cfg:
                    raise LidarrError("Lidarr isn't connected. Connect it on the web UI's Setup page.")
                self._api = LidarrAPI(cfg["url"], cfg["api_key"])
            return self._api

    def options(self) -> dict[str, Any]:
        """What can be chosen for new albums: root folders and profiles."""
        api = self.api()
        return {
            "root_folders": [f["path"] for f in api.root_folders()],
            "quality_profiles": [{"id": p["id"], "name": p["name"]} for p in api.quality_profiles()],
            "metadata_profiles": [{"id": p["id"], "name": p["name"]} for p in api.metadata_profiles()],
        }

    def set_options(self, root_folder: str, quality_profile_id: int, metadata_profile_id: int,
                    search: bool) -> None:
        cfg = self.config()
        if not cfg:
            raise LidarrError("Lidarr isn't connected.")
        opts = self.options()
        if root_folder not in opts["root_folders"]:
            raise LidarrError(f"Lidarr has no root folder {root_folder}.")
        if quality_profile_id not in {p["id"] for p in opts["quality_profiles"]}:
            raise LidarrError("Unknown quality profile.")
        if metadata_profile_id not in {p["id"] for p in opts["metadata_profiles"]}:
            raise LidarrError("Unknown metadata profile.")
        cfg.update(root_folder=root_folder, quality_profile_id=quality_profile_id,
                   metadata_profile_id=metadata_profile_id, search=search)
        set_setting(AUTH_KEY, json.dumps(cfg))

    def lookup(self, term: str) -> list[dict[str, Any]]:
        return self.api().lookup(term)

    def add(self, album: dict[str, Any]) -> tuple[str, int | None, str | None]:
        """Add a lookup result to Lidarr, monitored, searching for it if so configured.
        Returns ("added" | "existed", Lidarr's album id, a note on what an existing album
        already has on disk)."""
        cfg = self.config() or {}
        api = self.api()
        search = cfg.get("search", True)
        if found := api.existing(album["foreignAlbumId"]):
            if not found.get("monitored"):
                api.monitor(found["id"])
            stats = found.get("statistics") or {}
            files, tracks = stats.get("trackFileCount") or 0, stats.get("trackCount") or 0
            if files and files >= tracks:
                return "existed", found["id"], "already downloaded"
            if search:
                api.search(found["id"])
            if files:
                note = f"partly downloaded ({files} of {tracks} tracks)"
            else:
                note = "in Lidarr but not downloaded yet"
            return "existed", found["id"], note + ("; searching" if search else "")
        artist = dict(album.get("artist") or {})
        artist.update(
            qualityProfileId=cfg["quality_profile_id"], metadataProfileId=cfg["metadata_profile_id"],
            rootFolderPath=cfg["root_folder"], monitored=True, monitorNewItems="none",
            addOptions={"monitor": "none", "searchForMissingAlbums": False},
        )
        body = {**album, "artist": artist, "monitored": True,
                "addOptions": {"searchForNewAlbum": search}}
        added = api.add(body)
        self.forget_library()
        return "added", (added or {}).get("id"), None

    # Reading the library, read-only, to show what Lidarr already has. Answers (and failures,
    # so an unreachable Lidarr isn't waited on once per row) are kept for a few minutes.

    def _cached(self, key: Any, fetch, seconds: float = LIBRARY_CACHE_SECONDS) -> Any:
        with self._cache_lock:
            hit = self._cache.get(key)
            if not hit or time.monotonic() - hit[0] > seconds:
                try:
                    value = fetch()
                except LidarrError as exc:
                    value = exc
                hit = self._cache[key] = (time.monotonic(), value)
        if isinstance(hit[1], LidarrError):
            raise hit[1]
        return hit[1]

    def library_artists(self) -> list[dict[str, Any]]:
        return self._cached("artists", lambda: self.api().artists())

    def library_albums(self, artist_id: int) -> list[dict[str, Any]]:
        return self._cached(("albums", artist_id), lambda: self.api().artist_albums(artist_id))

    def album(self, album_id: int) -> dict[str, Any]:
        """One album, fresh (for following a download)."""
        return self.api().album(album_id)

    def queue(self) -> list[dict[str, Any]]:
        return self._cached("queue", lambda: self.api().queue(), QUEUE_CACHE_SECONDS)

    def forget_library(self) -> None:
        with self._cache_lock:
            self._cache.clear()

    def album_url(self, mbid: str | None) -> str | None:
        cfg = self.config()
        return f"{cfg['url']}/album/{mbid}" if cfg and mbid else None


_lidarr = Lidarr()


def get_lidarr() -> Lidarr:
    return _lidarr


def set_lidarr(lidarr: Lidarr) -> None:
    """For tests."""
    global _lidarr
    _lidarr = lidarr
