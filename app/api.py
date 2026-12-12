"""JSON API under /api. Thin adapter over service.py: no logic here."""

from __future__ import annotations

from typing import Any

from fastapi import APIRouter, FastAPI, Request
from fastapi.responses import JSONResponse
from pydantic import BaseModel, Field

from . import service
from .service import NotFound, ServiceError
from .ytm import YTMError

router = APIRouter(prefix="/api")


def install_error_handlers(app: FastAPI) -> None:
    @app.exception_handler(NotFound)
    async def _not_found(_: Request, exc: NotFound) -> JSONResponse:
        return JSONResponse({"error": str(exc)}, status_code=404)

    @app.exception_handler(ServiceError)
    async def _bad_request(_: Request, exc: ServiceError) -> JSONResponse:
        return JSONResponse({"error": str(exc)}, status_code=400)

    @app.exception_handler(YTMError)
    async def _ytm(_: Request, exc: YTMError) -> JSONResponse:
        return JSONResponse({"error": f"YouTube Music: {exc}"}, status_code=502)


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
    browse_id: str | None = None
    query: str | None = None


class BuildIn(BaseModel):
    title: str | None = None


class YTMConnectIn(BaseModel):
    headers: str = Field(description="Request headers copied from a logged-in music.youtube.com tab")


def _dump(entries: list[EntryIn]) -> list[dict[str, Any]]:
    return [e.model_dump() for e in entries]


@router.get("/health")
def health() -> dict[str, Any]:
    return {
        "ok": True,
        "ytm": service.ytm_status()["mode"],
    }


@router.get("/sources")
def list_sources() -> list[dict[str, Any]]:
    return service.list_sources()


@router.patch("/sources/{source_id}")
def update_source(source_id: int, body: SourcePatch) -> dict[str, Any]:
    return service.update_source(source_id, notes=body.notes, domain=body.domain)


@router.get("/lists")
def find_lists(source: str | None = None, year: int | None = None) -> list[dict[str, Any]]:
    return service.find_lists(source=source, year=year)


@router.post("/lists", status_code=201)
def create_list(body: ListIn) -> dict[str, Any]:
    return service.create_list(
        body.url, body.source, body.title, _dump(body.entries), year=body.year, notes=body.notes
    )


@router.get("/lists/{list_id}")
def get_list(list_id: int) -> dict[str, Any]:
    return service.get_list(list_id)


@router.patch("/lists/{list_id}")
def update_list(list_id: int, body: ListPatch) -> dict[str, Any]:
    return service.update_list(list_id, title=body.title, year=body.year, notes=body.notes)


@router.delete("/lists/{list_id}")
def delete_list(list_id: int) -> dict[str, Any]:
    return service.delete_list(list_id)


@router.post("/lists/{list_id}/entries")
def add_entries(list_id: int, body: EntriesIn) -> dict[str, Any]:
    return service.add_entries(list_id, _dump(body.entries))


@router.post("/lists/{list_id}/match")
def match_list(list_id: int, rematch_all: bool = False) -> dict[str, Any]:
    return service.match_list(list_id, rematch_all=rematch_all)


@router.post("/lists/{list_id}/playlist")
def build_playlist(list_id: int, body: BuildIn | None = None) -> dict[str, Any]:
    return service.build_playlist(list_id, title=body.title if body else None)


@router.patch("/entries/{entry_id}")
def update_entry(entry_id: int, body: EntryPatch) -> dict[str, Any]:
    return service.update_entry(entry_id, artist=body.artist, album=body.album, rank=body.rank)


@router.post("/entries/{entry_id}/status")
def set_entry_status(entry_id: int, body: StatusIn) -> dict[str, Any]:
    return service.set_entry_status(entry_id, body.status, note=body.note)


@router.post("/entries/status")
def set_statuses(body: BulkStatusIn) -> dict[str, Any]:
    return service.set_statuses(body.entry_ids, body.status, note=body.note)


@router.post("/entries/{entry_id}/rematch")
def rematch_entry(entry_id: int, body: RematchIn) -> dict[str, Any]:
    return service.rematch_entry(entry_id, browse_id=body.browse_id, query=body.query)


@router.get("/overlap")
def overlap(year: int | None = None, min_lists: int = 2) -> list[dict[str, Any]]:
    return service.overlap(year=year, min_lists=min_lists)


@router.get("/ytm")
def ytm_status() -> dict[str, Any]:
    return service.ytm_status()


@router.put("/ytm")
def connect_ytm(body: YTMConnectIn) -> dict[str, Any]:
    return service.connect_ytm(body.headers)


@router.delete("/ytm")
def disconnect_ytm() -> dict[str, Any]:
    return service.disconnect_ytm()
