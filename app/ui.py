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
from .errors import ProviderError
from .service import ServiceError

router = APIRouter()
templates = Jinja2Templates(directory=Path(__file__).parent / "templates")

STATUSES = ["pending", "matched", "needs_review", "no_match", "kept", "ignored"]
PROVIDER_LABELS = {"ytm": "YouTube Music", "spotify": "Spotify", "plex": "Plex"}


def _redirect(path: str, **params: Any) -> RedirectResponse:
    q = urlencode({k: v for k, v in params.items() if v})
    return RedirectResponse(f"{path}?{q}" if q else path, status_code=303)


def _summary(result: dict[str, Any], verb: str) -> tuple[str | None, str | None]:
    errors = result.get("errors") or []
    err = "; ".join(f"entry {e['entry_id']}: {e['error']}" for e in errors) or None
    return verb, err


# Service hints name the MCP tools; on a page, name the button instead.
_UI_WORDS = {
    "run build_playlist to add it": "Update the playlist to add it",
    "call rematch_entry if it's the wrong album": "pick another under other matches if it's wrong",
}


def _for_people(text: str | None) -> str | None:
    for tool, words in _UI_WORDS.items():
        text = text.replace(tool, words) if text else text
    return text[:1].upper() + text[1:] if text else text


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
    return templates.TemplateResponse(request, "_entry_row.html", {
        "e": entry, "provider": entry["provider"], "message": message, "error": error,
        "provider_label": PROVIDER_LABELS[entry["provider"]], "lidarr": service.lidarr_status(),
    })


def _redirect_list(list_id: int, provider: str | None, **params: Any) -> RedirectResponse:
    return _redirect(f"/lists/{list_id}", provider=provider or None, **params)


# ---------------------------------------------------------------- lists


@router.get("/", response_class=HTMLResponse)
def index(request: Request, source: str | None = None, year: str | None = None,
          msg: str | None = None, err: str | None = None):
    year_i = int(year) if year and year.isdigit() else None
    return templates.TemplateResponse(request, "index.html", {
        "lists": service.find_lists(source=source or None, year=year_i),
        "providers": service.list_providers(),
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
def list_detail(request: Request, list_id: int, provider: str | None = None,
                msg: str | None = None, err: str | None = None):
    lst = service.get_list(list_id, provider=provider or None)
    return templates.TemplateResponse(request, "list.html", {
        "lst": lst, "statuses": STATUSES, "msg": msg, "err": err,
        "provider": lst["provider"], "provider_label": lst["provider_label"],
        "providers": service.list_providers(), "lidarr": service.lidarr_status(),
    })


@router.post("/lists/{list_id}/match")
def match(list_id: int, rematch_all: str = Form(""), provider: str = Form("")):
    try:
        r = service.match_list(list_id, rematch_all=bool(rematch_all), provider=provider or None)
    except (ServiceError, ProviderError) as exc:
        return _redirect_list(list_id, provider, err=str(exc))
    msg, err = _summary(r, _match_message(r))
    return _redirect_list(list_id, provider, msg=msg, err=err)


def _match_message(r: dict[str, Any]) -> str:
    """e.g. "Searched 6: 4 matched, 1 to review, 1 not found"."""
    if not r["matched_now"]:
        return "Nothing was waiting to be matched"
    counts = r["counts"]
    parts = [f"{counts.get('matched', 0) + counts.get('kept', 0)} matched"]
    if counts.get("needs_review"):
        parts.append(f"{counts['needs_review']} to review")
    if counts.get("no_match"):
        parts.append(f"{counts['no_match']} "
                     + ("not in library" if r.get("provider") == "plex" else "not found"))
    return f"Searched {r['matched_now']}: " + ", ".join(parts)


@router.post("/lists/{list_id}/build")
def build(list_id: int, provider: str = Form("")):
    try:
        r = service.build_playlist(list_id, provider=provider or None)
    except (ServiceError, ProviderError) as exc:
        return _redirect_list(list_id, provider, err=str(exc))
    msg, err = _summary(r, r.get("hint") or
                        f"Added {r['albums_added']} albums ({r['tracks_added']} tracks)")
    return _redirect_list(list_id, provider, msg=msg, err=err)


@router.post("/lists/{list_id}/lidarr")
def send_to_lidarr(list_id: int, retry: str = Form(""), provider: str = Form("")):
    try:
        r = service.send_to_lidarr(list_id=list_id, retry=bool(retry))
    except ServiceError as exc:
        return _redirect_list(list_id, provider, err=str(exc))
    if r.get("hint"):
        return _redirect_list(list_id, provider, msg=r["hint"].capitalize())
    parts = [f"{len(r['added'])} added to Lidarr"]
    if r["in_lidarr"]:
        parts.append(f"{len(r['in_lidarr'])} already there")
    if r["needs_attention"]:
        n = len(r["needs_attention"])
        parts.append(f"{n} need{'s' if n == 1 else ''} a choice (see “Lidarr album” in the row)")
    if r["skipped"] and not r["needs_attention"]:
        parts.append(f"{r['skipped']} sent before")
    err = "; ".join(f"#{e['rank']}: {e['error']}" for e in r["errors"]) or None
    return _redirect_list(list_id, provider, msg=", ".join(parts), err=err)


@router.post("/lists/{list_id}/status")
def bulk_status(list_id: int, status: str = Form(...), entry_ids: list[int] = Form([]),
                provider: str = Form("")):
    try:
        r = service.set_statuses(entry_ids, status, provider=provider or None)
    except ServiceError as exc:
        return _redirect_list(list_id, provider, err=str(exc))
    n = len(r["updated"])
    msg = f"{status.capitalize()}: {n} album{'' if n == 1 else 's'}"
    if r["tracks_removed"]:
        msg += f", {r['tracks_removed']} tracks removed from playlists"
    if r.get("hint"):
        msg += ". Update the playlist to add the new ones"
    err = "; ".join(
        f"#{e['rank']}: {e['error']}" if e["rank"] is not None else f"entry {e['entry_id']}: {e['error']}"
        for e in r["errors"]
    ) or None
    return _redirect_list(list_id, provider, msg=msg + ".", err=err)


@router.post("/lists/{list_id}/edit")
def edit_list(list_id: int, title: str = Form(...), year: str = Form(""), notes: str = Form(""),
              provider: str = Form("")):
    try:
        service.update_list(list_id, title=title, year=_opt_int(year), notes=notes)
    except ServiceError as exc:
        return _redirect_list(list_id, provider, err=str(exc))
    return _redirect_list(list_id, provider, msg="Saved")


@router.post("/lists/{list_id}/entries")
def add_entries(list_id: int, entries_text: str = Form(...), provider: str = Form("")):
    try:
        lst = service.add_entries(list_id, service.parse_entries_text(entries_text),
                                  provider=provider or None)
    except ServiceError as exc:
        return _redirect_list(list_id, provider, err=str(exc))
    return _redirect_list(list_id, provider, msg=f"Now {len(lst['entries'])} entries")


@router.post("/lists/{list_id}/delete")
def delete_list(list_id: int):
    r = service.delete_list(list_id)
    left = ", ".join(p["label"] for p in r["playlists_left_in_place"])
    note = f" (its playlists were left in place: {left})" if left else ""
    return _redirect("/", msg=f"Deleted list {list_id}{note}")


# ---------------------------------------------------------------- entries (HTMX rows)


def _entry_action(request: Request, entry_id: int, provider: str, fn, *args,
                  **kwargs) -> HTMLResponse:
    provider = provider or None
    try:
        out = fn(*args, provider=provider, **kwargs)
    except (ServiceError, ProviderError) as exc:
        return _row(request, service.get_entry(entry_id, provider=provider), error=str(exc))
    message = _for_people(out.get("warning") or out.get("hint"))
    if out.get("tracks_removed"):
        message = f"Removed {out['tracks_removed']} tracks from playlists"
    return _row(request, service.get_entry(entry_id, provider=provider), message=message)


@router.post("/entries/{entry_id}/status", response_class=HTMLResponse)
def entry_status(request: Request, entry_id: int, status: str = Form(...),
                 provider: str = Form("")):
    return _entry_action(request, entry_id, provider, service.set_entry_status, entry_id, status)


@router.post("/entries/{entry_id}/rematch", response_class=HTMLResponse)
def entry_rematch(request: Request, entry_id: int, album_id: str = Form(""),
                  query: str = Form(""), provider: str = Form("")):
    return _entry_action(request, entry_id, provider, service.rematch_entry, entry_id,
                         album_id=album_id.strip() or None, query=query or None)


@router.post("/entries/{entry_id}/lidarr", response_class=HTMLResponse)
def entry_lidarr(request: Request, entry_id: int, mbid: str = Form(""), provider: str = Form("")):
    """Send one kept entry: as the given candidate, or by looking it up again."""
    message = error = None
    try:
        if mbid.strip():
            service.pick_lidarr_album(entry_id, mbid)
            message = "Sent to Lidarr"
        else:
            r = service.send_to_lidarr(entry_ids=[entry_id])
            if r["errors"]:
                error = r["errors"][0]["error"]
            elif r["added"]:
                message = "Sent to Lidarr"
            elif r["in_lidarr"]:
                message = "Already in Lidarr"
            elif r["needs_attention"]:
                message = "Lidarr needs a choice (see “Lidarr album”)"
    except ServiceError as exc:
        error = str(exc)
    return _row(request, service.get_entry(entry_id, provider=provider or None),
                message=message, error=error)


@router.get("/entries/{entry_id}/lidarr-library", response_class=HTMLResponse)
def entry_lidarr_library(request: Request, entry_id: int, poll: str = ""):
    """The row's Lidarr line, filled in after the page loads; it asks again while the
    album is being searched for, downloaded or imported."""
    try:
        lib = service.lidarr_library(entry_id, poll=bool(poll))
    except ServiceError as exc:
        lib = {"state": "unknown", "error": str(exc), "sent": False, "kept": False}
    return templates.TemplateResponse(request, "_lidarr_library.html", {
        "entry_id": entry_id, "lib": lib})


@router.post("/entries/{entry_id}/edit", response_class=HTMLResponse)
def entry_edit(request: Request, entry_id: int, artist: str = Form(""), album: str = Form(""),
               rank: str = Form(""), provider: str = Form("")):
    try:
        rank_i = _opt_int(rank)
    except ServiceError as exc:
        return _row(request, service.get_entry(entry_id, provider=provider or None), error=str(exc))
    return _entry_action(request, entry_id, provider, service.update_entry, entry_id,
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
def overlap(request: Request, year: str | None = None, min_lists: int = 2,
            provider: str | None = None):
    year_i = int(year) if year and year.isdigit() else None
    provs = service.list_providers()
    provider = provider or next(p["key"] for p in provs if p["default"])
    return templates.TemplateResponse(request, "overlap.html", {
        "rows": service.overlap(year=year_i, min_lists=min_lists, provider=provider),
        "year": year_i, "min_lists": min_lists, "provider": provider, "providers": provs,
    })


# ---------------------------------------------------------------- setup


@router.get("/setup", response_class=HTMLResponse)
def setup_page(request: Request):
    return templates.TemplateResponse(request, "setup.html", {
        "providers": service.list_providers(), "lidarr": service.lidarr_status(),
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


# ---------------------------------------------------------------- Spotify login


@router.get("/spotify", response_class=HTMLResponse)
def spotify_page(request: Request, msg: str | None = None, err: str | None = None):
    return templates.TemplateResponse(request, "spotify.html", {
        "status": service.spotify_status(), "msg": msg, "err": err,
    })


@router.post("/spotify/login")
def spotify_login(client_id: str = Form("")):
    try:
        url = service.spotify_login_url(client_id)
    except ServiceError as exc:
        return _redirect("/spotify", err=str(exc))
    return RedirectResponse(url, status_code=303)


@router.get("/spotify/callback")
def spotify_callback(request: Request):
    """Used when the UI is open at the redirect URI's address (127.0.0.1 on the same machine)."""
    return _spotify_finish(request.url.query)


@router.post("/spotify/connect")
def spotify_connect(callback: str = Form("")):
    return _spotify_finish(callback)


def _spotify_finish(callback: str) -> RedirectResponse:
    try:
        status = service.connect_spotify(callback)
    except ServiceError as exc:
        return _redirect("/spotify", err=str(exc))
    return _redirect("/spotify", msg=f"Connected as {status['account']}.")


@router.post("/spotify/disconnect")
def spotify_disconnect():
    try:
        service.disconnect_spotify()
    except ServiceError as exc:
        return _redirect("/spotify", err=str(exc))
    return _redirect("/spotify", msg="Disconnected.")


# ---------------------------------------------------------------- Plex login


@router.get("/plex", response_class=HTMLResponse)
def plex_page(request: Request, msg: str | None = None, err: str | None = None):
    status = service.plex_status()
    libraries, lib_err = [], None
    if status["mode"] in ("saved", "env"):
        try:
            libraries = service.plex_libraries()
        except ServiceError as exc:
            lib_err = str(exc)
    return templates.TemplateResponse(request, "plex.html", {
        "status": status, "libraries": libraries, "lib_err": lib_err, "msg": msg, "err": err,
    })


@router.post("/plex/libraries")
def plex_libraries(titles: list[str] = Form([])):
    try:
        status = service.set_plex_libraries(titles)
    except ServiceError as exc:
        return _redirect("/plex", err=str(exc))
    return _redirect("/plex", msg=f"Searching {status['account']}.")


@router.post("/plex/connect")
def plex_connect(url: str = Form(""), token: str = Form("")):
    try:
        status = service.connect_plex(url, token)
    except ServiceError as exc:
        return _redirect("/plex", err=str(exc))
    return _redirect("/plex", msg=f"Connected to {status['account']}.")


@router.post("/plex/disconnect")
def plex_disconnect():
    try:
        service.disconnect_plex()
    except ServiceError as exc:
        return _redirect("/plex", err=str(exc))
    return _redirect("/plex", msg="Disconnected.")


# ---------------------------------------------------------------- Lidarr


@router.get("/lidarr", response_class=HTMLResponse)
def lidarr_page(request: Request, msg: str | None = None, err: str | None = None):
    status = service.lidarr_status()
    options, opt_err = None, None
    if status["connected"]:
        try:
            options = service.lidarr_options()
        except ServiceError as exc:
            opt_err = str(exc)
    return templates.TemplateResponse(request, "lidarr.html", {
        "status": status, "options": options, "opt_err": opt_err, "msg": msg, "err": err,
    })


@router.post("/lidarr/connect")
def lidarr_connect(url: str = Form(""), api_key: str = Form("")):
    try:
        status = service.connect_lidarr(url, api_key)
    except ServiceError as exc:
        return _redirect("/lidarr", err=str(exc))
    return _redirect("/lidarr", msg=f"Connected to {status['account']}.")


@router.post("/lidarr/disconnect")
def lidarr_disconnect():
    service.disconnect_lidarr()
    return _redirect("/lidarr", msg="Disconnected.")


@router.post("/lidarr/options")
def lidarr_options(root_folder: str = Form(""), quality_profile_id: str = Form(""),
                   metadata_profile_id: str = Form(""), search: str = Form("")):
    try:
        service.set_lidarr_options(root_folder, _opt_int(quality_profile_id) or 0,
                                   _opt_int(metadata_profile_id) or 0, bool(search))
    except ServiceError as exc:
        return _redirect("/lidarr", err=str(exc))
    return _redirect("/lidarr", msg="Saved.")
