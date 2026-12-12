"""Server-rendered Jinja2 + HTMX pages. Thin adapter over service.py, like api.py.

Whole-page actions are plain form POSTs that redirect back (with ?msg= / ?err=).
Per-entry actions are HTMX requests that return the re-rendered table row.
"""

from __future__ import annotations

from pathlib import Path
from typing import Any
from urllib.parse import urlencode

from fastapi import APIRouter, Form, Request
from fastapi.responses import HTMLResponse, RedirectResponse
from fastapi.templating import Jinja2Templates

from . import service
from .service import ServiceError
from .ytm import YTMError

router = APIRouter()
templates = Jinja2Templates(directory=Path(__file__).parent / "templates")

STATUSES = ["pending", "matched", "needs_review", "no_match", "kept", "ignored"]


def _redirect(path: str, **params: Any) -> RedirectResponse:
    q = urlencode({k: v for k, v in params.items() if v})
    return RedirectResponse(f"{path}?{q}" if q else path, status_code=303)


def _summary(result: dict[str, Any], verb: str) -> tuple[str | None, str | None]:
    errors = result.get("errors") or []
    err = "; ".join(f"entry {e['entry_id']}: {e['error']}" for e in errors) or None
    return verb, err


def _opt_int(value: str | None) -> int | None:
    value = (value or "").strip()
    if not value:
        return None
    try:
        return int(value)
    except ValueError:
        raise ServiceError(f"{value!r} is not a number") from None


def _row(request: Request, entry: dict[str, Any], message: str | None = None,
         error: str | None = None) -> HTMLResponse:
    return templates.TemplateResponse(
        request, "_entry_row.html", {"e": entry, "message": message, "error": error}
    )


# ---------------------------------------------------------------- lists


@router.get("/", response_class=HTMLResponse)
def index(request: Request, source: str | None = None, year: str | None = None,
          msg: str | None = None, err: str | None = None):
    year_i = int(year) if year and year.isdigit() else None
    return templates.TemplateResponse(request, "index.html", {
        "lists": service.find_lists(source=source or None, year=year_i),
        "sources": service.list_sources(),
        "years": sorted({x["year"] for x in service.find_lists() if x["year"]}, reverse=True),
        "source": source or "", "year": year_i, "statuses": STATUSES,
        "msg": msg, "err": err,
    })


@router.get("/lists/new", response_class=HTMLResponse)
def new_list_form(request: Request):
    return templates.TemplateResponse(request, "new_list.html", {"form": {}, "err": None})


@router.post("/lists/new", response_class=HTMLResponse)
def new_list(request: Request, url: str = Form(...), source: str = Form(...),
             title: str = Form(...), year: str = Form(""), notes: str = Form(""),
             entries_text: str = Form("")):
    form = {"url": url, "source": source, "title": title, "year": year, "notes": notes,
            "entries_text": entries_text}
    try:
        lst = service.create_list(url, source, title, service.parse_entries_text(entries_text),
                                  year=_opt_int(year), notes=notes or None)
    except ServiceError as exc:
        return templates.TemplateResponse(
            request, "new_list.html", {"form": form, "err": str(exc)}, status_code=400
        )
    return _redirect(f"/lists/{lst['id']}", msg=f"Created with {len(lst['entries'])} entries")


@router.get("/lists/{list_id}", response_class=HTMLResponse)
def list_detail(request: Request, list_id: int, msg: str | None = None, err: str | None = None):
    return templates.TemplateResponse(request, "list.html", {
        "lst": service.get_list(list_id), "statuses": STATUSES, "msg": msg, "err": err,
    })


@router.post("/lists/{list_id}/match")
def match(list_id: int, rematch_all: str = Form("")):
    try:
        r = service.match_list(list_id, rematch_all=bool(rematch_all))
    except (ServiceError, YTMError) as exc:
        return _redirect(f"/lists/{list_id}", err=str(exc))
    msg, err = _summary(r, f"Matched {r['matched_now']}; "
                           f"{len(r['needs_attention'])} need attention")
    return _redirect(f"/lists/{list_id}", msg=msg, err=err)


@router.post("/lists/{list_id}/build")
def build(list_id: int):
    try:
        r = service.build_playlist(list_id)
    except (ServiceError, YTMError) as exc:
        return _redirect(f"/lists/{list_id}", err=str(exc))
    msg, err = _summary(r, f"Added {r['albums_added']} albums ({r['tracks_added']} tracks)")
    return _redirect(f"/lists/{list_id}", msg=msg, err=err)


@router.post("/lists/{list_id}/status")
def bulk_status(list_id: int, status: str = Form(...), entry_ids: list[int] = Form([])):
    try:
        r = service.set_statuses(entry_ids, status)
    except ServiceError as exc:
        return _redirect(f"/lists/{list_id}", err=str(exc))
    n = len(r["updated"])
    msg = f"{status.capitalize()}: {n} album{'' if n == 1 else 's'}"
    if r["tracks_removed"]:
        msg += f", {r['tracks_removed']} tracks removed from the playlist"
    if r.get("hint"):
        msg += ". Update the playlist to add the new ones"
    err = "; ".join(
        f"#{e['rank']}: {e['error']}" if e["rank"] is not None else f"entry {e['entry_id']}: {e['error']}"
        for e in r["errors"]
    ) or None
    return _redirect(f"/lists/{list_id}", msg=msg + ".", err=err)


@router.post("/lists/{list_id}/edit")
def edit_list(list_id: int, title: str = Form(...), year: str = Form(""), notes: str = Form("")):
    try:
        service.update_list(list_id, title=title, year=_opt_int(year), notes=notes)
    except ServiceError as exc:
        return _redirect(f"/lists/{list_id}", err=str(exc))
    return _redirect(f"/lists/{list_id}", msg="Saved")


@router.post("/lists/{list_id}/entries")
def add_entries(list_id: int, entries_text: str = Form(...)):
    try:
        lst = service.add_entries(list_id, service.parse_entries_text(entries_text))
    except ServiceError as exc:
        return _redirect(f"/lists/{list_id}", err=str(exc))
    return _redirect(f"/lists/{list_id}", msg=f"Now {len(lst['entries'])} entries")


@router.post("/lists/{list_id}/delete")
def delete_list(list_id: int):
    r = service.delete_list(list_id)
    note = " (the YouTube Music playlist was left in place)" if r["ytm_playlist_id_left_in_place"] else ""
    return _redirect("/", msg=f"Deleted list {list_id}{note}")


# ---------------------------------------------------------------- entries (HTMX rows)


def _entry_action(request: Request, entry_id: int, fn, *args, **kwargs) -> HTMLResponse:
    try:
        out = fn(*args, **kwargs)
    except (ServiceError, YTMError) as exc:
        return _row(request, service.get_entry(entry_id), error=str(exc))
    message = out.get("warning") or out.get("hint")
    if out.get("tracks_removed"):
        message = f"Removed {out['tracks_removed']} tracks from the playlist"
    return _row(request, service.get_entry(entry_id), message=message)


@router.post("/entries/{entry_id}/status", response_class=HTMLResponse)
def entry_status(request: Request, entry_id: int, status: str = Form(...)):
    return _entry_action(request, entry_id, service.set_entry_status, entry_id, status)


@router.post("/entries/{entry_id}/rematch", response_class=HTMLResponse)
def entry_rematch(request: Request, entry_id: int, browse_id: str = Form(""), query: str = Form("")):
    return _entry_action(request, entry_id, service.rematch_entry, entry_id,
                         browse_id=browse_id or None, query=query or None)


@router.post("/entries/{entry_id}/edit", response_class=HTMLResponse)
def entry_edit(request: Request, entry_id: int, artist: str = Form(""), album: str = Form(""),
               rank: str = Form("")):
    try:
        rank_i = _opt_int(rank)
    except ServiceError as exc:
        return _row(request, service.get_entry(entry_id), error=str(exc))
    return _entry_action(request, entry_id, service.update_entry, entry_id,
                         artist=artist or None, album=album or None, rank=rank_i)


# ---------------------------------------------------------------- sources, overlap


@router.get("/sources", response_class=HTMLResponse)
def sources(request: Request):
    return templates.TemplateResponse(request, "sources.html", {"sources": service.list_sources()})


@router.post("/sources/{source_id}", response_class=HTMLResponse)
def source_edit(request: Request, source_id: int, notes: str = Form(""), domain: str = Form("")):
    src = service.update_source(source_id, notes=notes, domain=domain or None)
    return templates.TemplateResponse(request, "_source_row.html", {"s": src, "saved": True})


@router.get("/overlap", response_class=HTMLResponse)
def overlap(request: Request, year: str | None = None, min_lists: int = 2):
    year_i = int(year) if year and year.isdigit() else None
    return templates.TemplateResponse(request, "overlap.html", {
        "rows": service.overlap(year=year_i, min_lists=min_lists),
        "year": year_i, "min_lists": min_lists,
    })


# ---------------------------------------------------------------- YouTube Music login


@router.get("/ytm", response_class=HTMLResponse)
def ytm_page(request: Request, msg: str | None = None, err: str | None = None):
    return templates.TemplateResponse(request, "ytm.html", {
        "status": service.ytm_status(), "msg": msg, "err": err,
    })


@router.post("/ytm/connect")
def ytm_connect(headers: str = Form("")):
    try:
        status = service.connect_ytm(headers)
    except ServiceError as exc:
        return _redirect("/ytm", err=str(exc))
    return _redirect("/ytm", msg=f"Connected as {status['account']}.")


@router.post("/ytm/disconnect")
def ytm_disconnect():
    service.disconnect_ytm()
    return _redirect("/ytm", msg="Disconnected.")
