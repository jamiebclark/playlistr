"""JSON API under /api. Thin adapter over service.py: no logic here."""

from __future__ import annotations

from typing import Any

from fastapi import APIRouter, FastAPI, Request
from fastapi.responses import JSONResponse
from pydantic import BaseModel, Field

from . import service
from .errors import ProviderError
from .service import NotFound, ServiceError

router = APIRouter(prefix="/api")


def install_error_handlers(app: FastAPI) -> None:
    @app.exception_handler(NotFound)
    async def _not_found(_: Request, exc: NotFound) -> JSONResponse:
        return JSONResponse({"error": str(exc)}, status_code=404)

    @app.exception_handler(ServiceError)
    async def _bad_request(_: Request, exc: ServiceError) -> JSONResponse:
        return JSONResponse({"error": str(exc)}, status_code=400)

    @app.exception_handler(ProviderError)
    async def _provider(_: Request, exc: ProviderError) -> JSONResponse:
        return JSONResponse({"error": f"{exc.service}: {exc}"}, status_code=502)


class EntryIn(BaseModel):
    artist: str
    album: str
    rank: int | None = None
    year: int | None = None


class ListIn(BaseModel):
    url: str
    source: str
    title: str
    entries: list[EntryIn] = Field(default_factory=list)
    year: int | None = None
    notes: str | None = None


class ListPatch(BaseModel):
    title: str | None = None
    year: int | None = None
    notes: str | None = None


class SourcePatch(BaseModel):
    notes: str | None = None
    domain: str | None = None


class EntriesIn(BaseModel):
    entries: list[EntryIn]


class EntryPatch(BaseModel):
    artist: str | None = None
    album: str | None = None
    rank: int | None = None


class StatusIn(BaseModel):
    status: str
    note: str | None = None


class BulkStatusIn(BaseModel):
    entry_ids: list[int]
    status: str
    note: str | None = None


class RematchIn(BaseModel):
    album_id: str | None = None
    query: str | None = None


class BuildIn(BaseModel):
    title: str | None = None


class YTMConnectIn(BaseModel):
    headers: str = Field(description="Request headers copied from a logged-in music.youtube.com tab")


class PlexConnectIn(BaseModel):
    url: str
    token: str


class LidarrConnectIn(BaseModel):
    url: str
    api_key: str


class LidarrOptionsIn(BaseModel):
    root_folder: str
    quality_profile_id: int
    metadata_profile_id: int
    search: bool = True


class LidarrSendIn(BaseModel):
    entry_ids: list[int]


class LidarrPickIn(BaseModel):
    mbid: str = Field(description="A candidate's id: the MusicBrainz release group")


# Every endpoint that touches a music service takes ?provider=ytm|spotify|plex (default: the
# first connected one, or DEFAULT_PROVIDER).


def _dump(entries: list[EntryIn]) -> list[dict[str, Any]]:
    return [e.model_dump() for e in entries]


@router.get("/health")
def health() -> dict[str, Any]:
    return {"ok": True, **{p["key"]: p["mode"] for p in service.list_providers()},
            "lidarr": "saved" if service.lidarr_status()["connected"] else "missing"}


@router.get("/providers")
def list_providers() -> list[dict[str, Any]]:
    return service.list_providers()


@router.get("/sources")
def list_sources() -> list[dict[str, Any]]:
    return service.list_sources()


@router.patch("/sources/{source_id}")
def update_source(source_id: int, body: SourcePatch) -> dict[str, Any]:
    return service.update_source(source_id, notes=body.notes, domain=body.domain)


@router.get("/lists")
def find_lists(source: str | None = None, year: int | None = None,
               provider: str | None = None) -> list[dict[str, Any]]:
    return service.find_lists(source=source, year=year, provider=provider)


@router.post("/lists", status_code=201)
def create_list(body: ListIn, provider: str | None = None) -> dict[str, Any]:
    return service.create_list(
        body.url, body.source, body.title, _dump(body.entries), year=body.year, notes=body.notes,
        provider=provider,
    )


@router.get("/lists/{list_id}")
def get_list(list_id: int, provider: str | None = None) -> dict[str, Any]:
    return service.get_list(list_id, provider=provider)


@router.patch("/lists/{list_id}")
def update_list(list_id: int, body: ListPatch, provider: str | None = None) -> dict[str, Any]:
    return service.update_list(list_id, title=body.title, year=body.year, notes=body.notes,
                               provider=provider)


@router.delete("/lists/{list_id}")
def delete_list(list_id: int) -> dict[str, Any]:
    return service.delete_list(list_id)


@router.post("/lists/{list_id}/entries")
def add_entries(list_id: int, body: EntriesIn, provider: str | None = None) -> dict[str, Any]:
    return service.add_entries(list_id, _dump(body.entries), provider=provider)


@router.post("/lists/{list_id}/match")
def match_list(list_id: int, rematch_all: bool = False,
               provider: str | None = None) -> dict[str, Any]:
    return service.match_list(list_id, rematch_all=rematch_all, provider=provider)


@router.post("/lists/{list_id}/playlist")
def build_playlist(list_id: int, body: BuildIn | None = None,
                   provider: str | None = None) -> dict[str, Any]:
    return service.build_playlist(list_id, title=body.title if body else None, provider=provider)


@router.patch("/entries/{entry_id}")
def update_entry(entry_id: int, body: EntryPatch, provider: str | None = None) -> dict[str, Any]:
    return service.update_entry(entry_id, artist=body.artist, album=body.album, rank=body.rank,
                                provider=provider)


@router.post("/entries/{entry_id}/status")
def set_entry_status(entry_id: int, body: StatusIn, provider: str | None = None) -> dict[str, Any]:
    return service.set_entry_status(entry_id, body.status, note=body.note, provider=provider)


@router.post("/entries/status")
def set_statuses(body: BulkStatusIn, provider: str | None = None) -> dict[str, Any]:
    return service.set_statuses(body.entry_ids, body.status, note=body.note, provider=provider)


@router.post("/entries/{entry_id}/rematch")
def rematch_entry(entry_id: int, body: RematchIn, provider: str | None = None) -> dict[str, Any]:
    return service.rematch_entry(entry_id, album_id=body.album_id, query=body.query,
                                 provider=provider)


@router.get("/overlap")
def overlap(year: int | None = None, min_lists: int = 2,
            provider: str | None = None) -> list[dict[str, Any]]:
    return service.overlap(year=year, min_lists=min_lists, provider=provider)


@router.get("/ytm")
def ytm_status() -> dict[str, Any]:
    return service.ytm_status()


@router.put("/ytm")
def connect_ytm(body: YTMConnectIn) -> dict[str, Any]:
    return service.connect_ytm(body.headers)


@router.delete("/ytm")
def disconnect_ytm() -> dict[str, Any]:
    return service.disconnect_ytm()


@router.get("/spotify")
def spotify_status() -> dict[str, Any]:
    return service.spotify_status()


@router.delete("/spotify")
def disconnect_spotify() -> dict[str, Any]:
    return service.disconnect_spotify()


@router.get("/plex")
def plex_status() -> dict[str, Any]:
    return service.plex_status()


@router.put("/plex")
def connect_plex(body: PlexConnectIn) -> dict[str, Any]:
    return service.connect_plex(body.url, body.token)


@router.delete("/plex")
def disconnect_plex() -> dict[str, Any]:
    return service.disconnect_plex()


@router.get("/lidarr")
def lidarr_status() -> dict[str, Any]:
    return service.lidarr_status()


@router.put("/lidarr")
def connect_lidarr(body: LidarrConnectIn) -> dict[str, Any]:
    return service.connect_lidarr(body.url, body.api_key)


@router.delete("/lidarr")
def disconnect_lidarr() -> dict[str, Any]:
    return service.disconnect_lidarr()


@router.get("/lidarr/options")
def lidarr_options() -> dict[str, Any]:
    return service.lidarr_options()


@router.put("/lidarr/options")
def set_lidarr_options(body: LidarrOptionsIn) -> dict[str, Any]:
    return service.set_lidarr_options(body.root_folder, body.quality_profile_id,
                                      body.metadata_profile_id, body.search)


@router.post("/lists/{list_id}/lidarr")
def send_list_to_lidarr(list_id: int, retry: bool = False) -> dict[str, Any]:
    return service.send_to_lidarr(list_id=list_id, retry=retry)


@router.post("/entries/lidarr")
def send_entries_to_lidarr(body: LidarrSendIn) -> dict[str, Any]:
    return service.send_to_lidarr(entry_ids=body.entry_ids)


@router.post("/entries/{entry_id}/lidarr")
def pick_lidarr_album(entry_id: int, body: LidarrPickIn) -> dict[str, Any]:
    return service.pick_lidarr_album(entry_id, body.mbid)
