"""Business logic shared by the web UI, the JSON API and the MCP tools.

Every public function returns plain JSON-serializable dicts so all three
front ends present the same data.
"""

from __future__ import annotations

import re
import threading
from typing import Any
from urllib.parse import urlparse

from sqlmodel import Session, col, func, select

from . import db
from .config import settings
from .db import session_scope
from .matching import rank_candidates
from .models import (
    PLAYLIST_STATUSES,
    BestOfList,
    Entry,
    EntryStatus,
    EntryTrack,
    Source,
    utcnow,
)
from .ytm import (
    ACCOUNT_KEY,
    AUTH_KEY,
    RealYTM,
    YTMError,
    album_video_ids,
    browser_auth_from_headers,
    get_ytm,
    set_ytm,
)

# One playlist mutation at a time; YTM ordering gets weird with concurrent edits.
_playlist_lock = threading.Lock()


class ServiceError(ValueError):
    pass


class NotFound(ServiceError):
    pass


# ---------------------------------------------------------------- serializers


def _entry_dict(e: Entry) -> dict[str, Any]:
    return {
        "id": e.id,
        "rank": e.rank,
        "artist": e.artist,
        "album": e.album,
        "year_hint": e.year_hint,
        "status": e.status.value,
        "match_score": e.match_score,
        "manual_match": e.manual_match,
        "ytm": None
        if not e.ytm_browse_id
        else {
            "browse_id": e.ytm_browse_id,
            "title": e.ytm_title,
            "artist": e.ytm_artist,
            "year": e.ytm_year,
            "type": e.ytm_type,
            "url": f"https://music.youtube.com/browse/{e.ytm_browse_id}",
        },
        "candidates": e.candidates or [],
        "in_playlist": e.in_playlist,
        "note": e.note,
    }


def _list_dict(lst: BestOfList, source: Source, entries: list[Entry] | None = None) -> dict[str, Any]:
    d: dict[str, Any] = {
        "id": lst.id,
        "title": lst.title,
        "year": lst.year,
        "url": lst.url,
        "source": source.name,
        "source_id": source.id,
        "ytm_playlist_id": lst.ytm_playlist_id,
        "ytm_playlist_url": f"https://music.youtube.com/playlist?list={lst.ytm_playlist_id}"
        if lst.ytm_playlist_id
        else None,
        "notes": lst.notes,
        "created_at": lst.created_at.isoformat(),
    }
    if entries is not None:
        counts: dict[str, int] = {}
        for e in entries:
            counts[e.status.value] = counts.get(e.status.value, 0) + 1
        d["counts"] = counts
        d["entries"] = [_entry_dict(e) for e in sorted(entries, key=_entry_order)]
    return d


def _entry_order(e: Entry) -> tuple[int, int]:
    return (e.rank if e.rank is not None else 10_000, e.id or 0)


# ---------------------------------------------------------------- sources


def _get_or_create_source(s: Session, name: str, domain: str | None) -> Source:
    src = s.exec(select(Source).where(func.lower(Source.name) == name.strip().lower())).first()
    if src:
        if domain and not src.domain:
            src.domain = domain
            s.add(src)
        return src
    src = Source(name=name.strip(), domain=domain)
    s.add(src)
    s.flush()
    return src


def list_sources() -> list[dict[str, Any]]:
    """Per-source stats. kept_rate = kept / (kept + ignored): how often you liked what it surfaced."""
    with session_scope() as s:
        rows = []
        for src in s.exec(select(Source).order_by(Source.name)).all():
            lists = s.exec(select(BestOfList).where(BestOfList.source_id == src.id)).all()
            ids = [l.id for l in lists]
            counts: dict[str, int] = {}
            if ids:
                for status, n in s.exec(
                    select(Entry.status, func.count())
                    .where(col(Entry.list_id).in_(ids))
                    .group_by(Entry.status)
                ).all():
                    counts[status.value] = n
            judged = counts.get("kept", 0) + counts.get("ignored", 0)
            rows.append(
                {
                    "id": src.id,
                    "name": src.name,
                    "domain": src.domain,
                    "notes": src.notes,
                    "lists": len(lists),
                    "years": sorted({l.year for l in lists if l.year}),
                    "entries": sum(counts.values()),
                    "counts": counts,
                    "kept_rate": round(counts.get("kept", 0) / judged, 2) if judged else None,
                }
            )
        return rows


def update_source(source_id: int, notes: str | None = None, domain: str | None = None) -> dict:
    with session_scope() as s:
        src = s.get(Source, source_id)
        if not src:
            raise NotFound(f"source {source_id} not found")
        if notes is not None:
            src.notes = notes
        if domain is not None:
            src.domain = domain
        s.add(src)
        s.commit()
    return next(x for x in list_sources() if x["id"] == source_id)


# ---------------------------------------------------------------- lists


def _clean_entries(entries: list[dict[str, Any]]) -> list[dict[str, Any]]:
    out = []
    for i, raw in enumerate(entries):
        artist = str(raw.get("artist") or "").strip()
        album = str(raw.get("album") or "").strip()
        if not artist or not album:
            raise ServiceError(f"entry #{i + 1} needs both artist and album: {raw}")
        rank = raw.get("rank")
        year = raw.get("year") or raw.get("year_hint")
        try:
            out.append(
                {
                    "artist": artist,
                    "album": album,
                    "rank": int(rank) if rank not in (None, "") else None,
                    "year_hint": int(year) if year not in (None, "") else None,
                }
            )
        except (TypeError, ValueError):
            raise ServiceError(f"entry #{i + 1} has a non-numeric rank or year: {raw}") from None
    return out


_LINE_RE = re.compile(r"^\s*(?:#?(?P<rank>\d+)\s*[.):-]?\s+)?(?P<rest>.+?)\s*$")
_SEP_RE = re.compile(r"\s+[-–—]\s+")
_YEAR_SUFFIX_RE = re.compile(r"\s*[\(\[]((?:19|20)\d{2})[\)\]]\s*$")


def parse_entries_text(text: str) -> list[dict[str, Any]]:
    """Parse `rank. Artist - Album` lines (rank and a trailing `(year)` optional).

    Splits on the first ` - ` / en dash / em dash, so album titles may contain dashes.
    Lines without a rank are numbered after the highest rank seen so far.
    """
    out: list[dict[str, Any]] = []
    last_rank = 0
    for n, line in enumerate(text.splitlines(), 1):
        if not line.strip():
            continue
        m = _LINE_RE.match(line)
        parts = _SEP_RE.split(m.group("rest"), maxsplit=1)
        if len(parts) != 2:
            raise ServiceError(f"line {n}: expected 'Artist - Album', got {line.strip()!r}")
        artist, album = parts
        year = None
        if ym := _YEAR_SUFFIX_RE.search(album):
            year, album = int(ym.group(1)), album[: ym.start()]
        rank = int(m.group("rank")) if m.group("rank") else last_rank + 1
        last_rank = max(last_rank, rank)
        out.append({"rank": rank, "artist": artist.strip(), "album": album.strip(), "year": year})
    if not out:
        raise ServiceError("no entries found")
    return out


def create_list(
    url: str,
    source: str,
    title: str,
    entries: list[dict[str, Any]],
    year: int | None = None,
    notes: str | None = None,
) -> dict[str, Any]:
    url = url.strip()
    if not url:
        raise ServiceError("url is required")
    cleaned = _clean_entries(entries)
    with session_scope() as s:
        if s.exec(select(BestOfList).where(BestOfList.url == url)).first():
            existing = s.exec(select(BestOfList).where(BestOfList.url == url)).one()
            raise ServiceError(
                f"a list for this URL already exists (list_id={existing.id}); "
                "use add_entries to append to it"
            )
        domain = urlparse(url).hostname
        src = _get_or_create_source(s, source, domain)
        lst = BestOfList(source_id=src.id, title=title.strip(), year=year, url=url, notes=notes)
        s.add(lst)
        s.flush()
        for c in cleaned:
            s.add(Entry(list_id=lst.id, **c))
        s.commit()
        list_id = lst.id
    return get_list(list_id)


def add_entries(list_id: int, entries: list[dict[str, Any]]) -> dict[str, Any]:
    cleaned = _clean_entries(entries)
    with session_scope() as s:
        if not s.get(BestOfList, list_id):
            raise NotFound(f"list {list_id} not found")
        for c in cleaned:
            s.add(Entry(list_id=list_id, **c))
        s.commit()
    return get_list(list_id)


def get_list(list_id: int) -> dict[str, Any]:
    with session_scope() as s:
        lst = s.get(BestOfList, list_id)
        if not lst:
            raise NotFound(f"list {list_id} not found")
        src = s.get(Source, lst.source_id)
        entries = s.exec(select(Entry).where(Entry.list_id == list_id)).all()
        return _list_dict(lst, src, list(entries))


def get_entry(entry_id: int) -> dict[str, Any]:
    with session_scope() as s:
        e = s.get(Entry, entry_id)
        if not e:
            raise NotFound(f"entry {entry_id} not found")
        out = _entry_dict(e)
        out["list_id"] = e.list_id
        return out


def find_lists(source: str | None = None, year: int | None = None) -> list[dict[str, Any]]:
    with session_scope() as s:
        q = select(BestOfList, Source).join(Source).order_by(
            col(BestOfList.year).desc(), Source.name
        )
        if source:
            q = q.where(func.lower(Source.name) == source.lower())
        if year:
            q = q.where(BestOfList.year == year)
        out = []
        for lst, src in s.exec(q).all():
            entries = s.exec(select(Entry).where(Entry.list_id == lst.id)).all()
            d = _list_dict(lst, src, list(entries))
            d.pop("entries")
            d["entry_count"] = len(entries)
            out.append(d)
        return out


def update_list(list_id: int, title: str | None = None, year: int | None = None,
                notes: str | None = None) -> dict[str, Any]:
    with session_scope() as s:
        lst = s.get(BestOfList, list_id)
        if not lst:
            raise NotFound(f"list {list_id} not found")
        if title is not None:
            lst.title = title
        if year is not None:
            lst.year = year
        if notes is not None:
            lst.notes = notes
        s.add(lst)
        s.commit()
    return get_list(list_id)


def delete_list(list_id: int) -> dict[str, Any]:
    """Removes the list from the database. The YTM playlist is left alone."""
    with session_scope() as s:
        lst = s.get(BestOfList, list_id)
        if not lst:
            raise NotFound(f"list {list_id} not found")
        entry_ids = [e.id for e in s.exec(select(Entry).where(Entry.list_id == list_id)).all()]
        for t in s.exec(select(EntryTrack).where(col(EntryTrack.entry_id).in_(entry_ids))).all():
            s.delete(t)
        for e in s.exec(select(Entry).where(Entry.list_id == list_id)).all():
            s.delete(e)
        s.delete(lst)
        s.commit()
        return {"deleted": list_id, "ytm_playlist_id_left_in_place": lst.ytm_playlist_id}


# ---------------------------------------------------------------- matching


def _apply_candidate(e: Entry, score: float, cand: dict[str, Any]) -> None:
    e.match_score = score
    e.ytm_browse_id = cand.get("browseId")
    e.ytm_audio_playlist_id = cand.get("audioPlaylistId") or cand.get("playlistId")
    e.ytm_title = cand.get("title")
    e.ytm_artist = ", ".join(a.get("name", "") for a in cand.get("artists") or [])
    e.ytm_year = str(cand.get("year")) if cand.get("year") else None
    e.ytm_type = cand.get("type")


def _summarize_candidate(score: float, c: dict[str, Any]) -> dict[str, Any]:
    return {
        "score": score,
        "browse_id": c.get("browseId"),
        "title": c.get("title"),
        "artist": ", ".join(a.get("name", "") for a in c.get("artists") or []),
        "year": c.get("year"),
        "type": c.get("type"),
    }


def _search_and_score(e: Entry, query: str | None = None) -> list[tuple[float, dict]]:
    ytm = get_ytm()
    results = ytm.search_albums(query or f"{e.artist} {e.album}")
    ranked = rank_candidates(e.artist, e.album, results, e.year_hint)
    if not query and (not ranked or ranked[0][0] < settings.auto_match_threshold):
        # Second try with the title alone: helps with odd band-name spellings.
        more = ytm.search_albums(e.album)
        ranked = rank_candidates(e.artist, e.album, results + more, e.year_hint)
    return ranked


def _status_for(score: float) -> EntryStatus:
    if score >= settings.auto_match_threshold:
        return EntryStatus.matched
    if score >= settings.review_threshold:
        return EntryStatus.needs_review
    return EntryStatus.no_match


def match_list(list_id: int, rematch_all: bool = False) -> dict[str, Any]:
    """Search YTM for each pending entry (or all non-manual, non-ignored ones if rematch_all)."""
    with session_scope() as s:
        if not s.get(BestOfList, list_id):
            raise NotFound(f"list {list_id} not found")
        q = select(Entry).where(Entry.list_id == list_id)
        entries = s.exec(q).all()
        todo = [
            e for e in entries
            if e.status == EntryStatus.pending
            or (rematch_all and not e.manual_match
                and e.status not in (EntryStatus.ignored, EntryStatus.kept)
                and not e.in_playlist)
        ]
        errors = []
        for e in sorted(todo, key=_entry_order):
            try:
                ranked = _search_and_score(e)
            except Exception as exc:  # keep going; report per-entry
                errors.append({"entry_id": e.id, "error": str(exc)})
                continue
            e.candidates = [_summarize_candidate(sc, c) for sc, c in ranked[:5]]
            if ranked:
                score, best = ranked[0]
                _apply_candidate(e, score, best)
                e.status = _status_for(score)
            else:
                e.match_score = None
                e.status = EntryStatus.no_match
            e.updated_at = utcnow()
            s.add(e)
            s.commit()
    report = get_list(list_id)
    report["matched_now"] = len(todo) - len(errors)
    report["errors"] = errors
    report["needs_attention"] = [
        x for x in report["entries"] if x["status"] in ("needs_review", "no_match")
    ]
    return report


# ---------------------------------------------------------------- playlist ops


def _owned_set_video_ids(s: Session, lst: BestOfList, exclude_entry_id: int) -> set[str]:
    """setVideoIds already claimed by other entries of this list."""
    rows = s.exec(
        select(EntryTrack.set_video_id)
        .join(Entry)
        .where(Entry.list_id == lst.id, Entry.id != exclude_entry_id,
               col(EntryTrack.set_video_id).is_not(None))
    ).all()
    return set(rows)


def _resolve_set_video_ids(s: Session, lst: BestOfList, e: Entry, tracks: list[EntryTrack]) -> None:
    """Fill missing setVideoIds from the live playlist, never taking a row another entry owns.

    A track still unresolved afterwards isn't in the playlist under this entry (YTM skipped it
    as a duplicate of another entry's track, or it was removed by hand), so it's left as None.
    """
    missing = [t for t in tracks if t.set_video_id is None]
    if not missing:
        return
    taken = _owned_set_video_ids(s, lst, e.id) | {t.set_video_id for t in tracks if t.set_video_id}
    free: dict[str, list[str]] = {}
    for row in get_ytm().playlist_rows(lst.ytm_playlist_id):
        if row["setVideoId"] not in taken:
            free.setdefault(row["videoId"], []).append(row["setVideoId"])
    for t in missing:
        if free.get(t.video_id):
            t.set_video_id = free[t.video_id].pop(0)
            s.add(t)


def _remove_entry_tracks(s: Session, lst: BestOfList, e: Entry) -> int:
    tracks = list(s.exec(select(EntryTrack).where(EntryTrack.entry_id == e.id)).all())
    if not tracks or not lst.ytm_playlist_id:
        e.in_playlist = False
        return 0
    _resolve_set_video_ids(s, lst, e, tracks)
    removable = [
        {"videoId": t.video_id, "setVideoId": t.set_video_id} for t in tracks if t.set_video_id
    ]
    ytm = get_ytm()
    try:
        ytm.remove_tracks(lst.ytm_playlist_id, removable)
    except YTMError:
        # Probably a stale row (removed by hand in YTM). Retry with the rows still there;
        # if this raises too, the track rows stay so a later retry can find them.
        live = {r["setVideoId"] for r in ytm.playlist_rows(lst.ytm_playlist_id)}
        removable = [r for r in removable if r["setVideoId"] in live]
        ytm.remove_tracks(lst.ytm_playlist_id, removable)
    for t in tracks:
        s.delete(t)
    e.in_playlist = False
    return len(removable)


def _successor_set_video_id(s: Session, lst: BestOfList, e: Entry) -> str | None:
    """First playlist row of the next-ranked entry already in the playlist, if any."""
    later = [
        x for x in s.exec(
            select(Entry).where(
                Entry.list_id == lst.id, Entry.in_playlist == True, Entry.id != e.id  # noqa: E712
            )
        ).all()
        if _entry_order(x) > _entry_order(e)
    ]
    for nxt in sorted(later, key=_entry_order):
        sid = s.exec(
            select(EntryTrack.set_video_id)
            .where(EntryTrack.entry_id == nxt.id, col(EntryTrack.set_video_id).is_not(None))
            .order_by(EntryTrack.position)
        ).first()
        if sid:
            return sid
    return None


def _add_entry_tracks(s: Session, lst: BestOfList, e: Entry) -> tuple[int, str | None]:
    """Append the entry's album, then move it into rank position.

    Returns (tracks added, warning). Track rows are recorded as soon as YTM accepts the add,
    so a failure in the later lookup or reorder never leaves untracked tracks behind.
    """
    ytm = get_ytm()
    album = ytm.get_album(e.ytm_browse_id)
    video_ids = album_video_ids(album)
    if album.get("audioPlaylistId"):
        e.ytm_audio_playlist_id = album["audioPlaylistId"]
    if not video_ids:
        raise YTMError(f"album {e.ytm_browse_id} has no playable tracks")
    successor = _successor_set_video_id(s, lst, e)

    mapping = ytm.add_tracks(lst.ytm_playlist_id, video_ids)
    tracks = [
        EntryTrack(entry_id=e.id, position=pos, video_id=vid, set_video_id=mapping.get(vid))
        for pos, vid in enumerate(video_ids)
    ]
    for t in tracks:
        s.add(t)
    e.in_playlist = True
    s.add(e)
    s.commit()

    try:
        _resolve_set_video_ids(s, lst, e, tracks)
        s.commit()
        if successor:
            ytm.move_tracks(
                lst.ytm_playlist_id, [t.set_video_id for t in tracks if t.set_video_id], successor
            )
    except Exception as exc:  # the album is in; only its position may be off
        return len(video_ids), f"added, but could not move into rank position: {exc}"
    return len(video_ids), None


def build_playlist(list_id: int, title: str | None = None) -> dict[str, Any]:
    """Create the playlist if needed, then add every matched/kept album not yet in it, in rank order."""
    with _playlist_lock, session_scope() as s:
        lst = s.get(BestOfList, list_id)
        if not lst:
            raise NotFound(f"list {list_id} not found")
        src = s.get(Source, lst.source_id)
        ytm = get_ytm()
        if not lst.ytm_playlist_id:
            name = title or f"{src.name} – {lst.title}"
            desc = f"Generated from {lst.url}"
            lst.ytm_playlist_id = ytm.create_playlist(name, desc, settings.playlist_privacy)
            s.add(lst)
            s.commit()
        entries = s.exec(select(Entry).where(Entry.list_id == list_id)).all()
        added, tracks, errors = [], 0, []
        for e in sorted(entries, key=_entry_order):
            if e.status not in PLAYLIST_STATUSES or e.in_playlist or not e.ytm_browse_id:
                continue
            try:
                n, warning = _add_entry_tracks(s, lst, e)
                tracks += n
                added.append(e.id)
                if warning:
                    errors.append({"entry_id": e.id, "error": warning})
            except Exception as exc:
                errors.append({"entry_id": e.id, "error": str(exc)})
            e.updated_at = utcnow()
            s.add(e)
            s.commit()
    result = get_list(list_id)
    result.pop("entries")
    result.update({"albums_added": len(added), "tracks_added": tracks, "errors": errors})
    return result


def set_entry_status(entry_id: int, status: str, note: str | None = None) -> dict[str, Any]:
    """User verdicts: ignored (removes from playlist), kept, or matched (accept / un-ignore)."""
    try:
        new = EntryStatus(status)
    except ValueError:
        raise ServiceError(f"unknown status {status!r}") from None
    if new not in (EntryStatus.ignored, EntryStatus.kept, EntryStatus.matched):
        raise ServiceError("status must be one of: ignored, kept, matched")
    with _playlist_lock, session_scope() as s:
        e = s.get(Entry, entry_id)
        if not e:
            raise NotFound(f"entry {entry_id} not found")
        lst = s.get(BestOfList, e.list_id)
        if new in (EntryStatus.kept, EntryStatus.matched) and not e.ytm_browse_id:
            raise ServiceError("entry has no YTM match; use rematch_entry first")
        if new == EntryStatus.kept and e.status in (EntryStatus.needs_review, EntryStatus.no_match):
            # Keeping would silently confirm a guess nobody checked.
            raise ServiceError("its match is only a guess; accept it (matched) or rematch first")
        removed = 0
        if new == EntryStatus.ignored and e.in_playlist:
            removed = _remove_entry_tracks(s, lst, e)
        e.status = new
        if new == EntryStatus.matched:
            e.manual_match = e.manual_match or e.match_score is None or (
                e.match_score < settings.auto_match_threshold
            )
        if note is not None:
            e.note = note
        e.updated_at = utcnow()
        s.add(e)
        s.commit()
        out = _entry_dict(e)
    out["tracks_removed"] = removed
    if new in PLAYLIST_STATUSES and not out["in_playlist"]:
        out["hint"] = "run build_playlist to add it"
    return out


def set_statuses(entry_ids: list[int], status: str, note: str | None = None) -> dict[str, Any]:
    """set_entry_status for several entries; one failing doesn't stop the rest."""
    if not entry_ids:
        raise ServiceError("no entries selected")
    updated: list[dict[str, Any]] = []
    errors: list[dict[str, Any]] = []
    for entry_id in dict.fromkeys(entry_ids):  # de-dupe, keep order
        try:
            updated.append(set_entry_status(entry_id, status, note))
        except (ServiceError, YTMError) as exc:
            with session_scope() as s:
                e = s.get(Entry, entry_id)
            errors.append({"entry_id": entry_id, "rank": e.rank if e else None, "error": str(exc)})
    out: dict[str, Any] = {
        "status": status,
        "updated": [{"id": e["id"], "rank": e["rank"], "artist": e["artist"], "album": e["album"]}
                    for e in updated],
        "tracks_removed": sum(e["tracks_removed"] for e in updated),
        "errors": errors,
    }
    if any("hint" in e for e in updated):
        out["hint"] = "run build_playlist to add the ones not in the playlist yet"
    return out


def rematch_entry(entry_id: int, browse_id: str | None = None, query: str | None = None) -> dict:
    """Point an entry at a different YTM album, by browse_id or by a new search query.

    If the old album was in the playlist its tracks are removed and the new one is added.
    """
    if not browse_id and not query:
        raise ServiceError("give browse_id or query")
    with _playlist_lock, session_scope() as s:
        e = s.get(Entry, entry_id)
        if not e:
            raise NotFound(f"entry {entry_id} not found")
        lst = s.get(BestOfList, e.list_id)
        was_in_playlist = e.in_playlist
        ytm = get_ytm()

        if browse_id:
            album = ytm.get_album(browse_id)
            cand = {**album, "browseId": browse_id}
            _apply_candidate(e, 100.0, cand)
            e.status = EntryStatus.matched
            e.manual_match = True
        else:
            ranked = _search_and_score(e, query=query)
            e.candidates = [_summarize_candidate(sc, c) for sc, c in ranked[:5]]
            if not ranked:
                e.status = EntryStatus.no_match
            else:
                score, best = ranked[0]
                _apply_candidate(e, score, best)
                e.status = _status_for(score)
                e.manual_match = False

        removed = added = 0
        warning = None
        if was_in_playlist:
            removed = _remove_entry_tracks(s, lst, e)
            if e.status in PLAYLIST_STATUSES and lst.ytm_playlist_id:
                added, warning = _add_entry_tracks(s, lst, e)
        e.updated_at = utcnow()
        s.add(e)
        s.commit()
        out = _entry_dict(e)
    out.update({"tracks_removed": removed, "tracks_added": added})
    if warning:
        out["warning"] = warning
    elif out["status"] in ("matched", "kept") and not out["in_playlist"]:
        out["hint"] = "run build_playlist to add it"
    return out


def update_entry(entry_id: int, artist: str | None = None, album: str | None = None,
                 rank: int | None = None) -> dict[str, Any]:
    """Fix a typo in what was extracted. Resets the entry to pending if text changed."""
    with session_scope() as s:
        e = s.get(Entry, entry_id)
        if not e:
            raise NotFound(f"entry {entry_id} not found")
        changed = False
        if artist and artist != e.artist:
            e.artist, changed = artist, True
        if album and album != e.album:
            e.album, changed = album, True
        if rank is not None:
            e.rank = rank
        if changed and not e.in_playlist:
            e.status = EntryStatus.pending
            e.manual_match = False
        e.updated_at = utcnow()
        s.add(e)
        s.commit()
        out = _entry_dict(e)
    if changed and out["in_playlist"]:
        out["hint"] = (
            "text updated, but the album already in the playlist was kept; "
            "call rematch_entry if it's the wrong album"
        )
    elif rank is not None and out["in_playlist"]:
        out["hint"] = "rank updated; the playlist order is not changed"
    return out


def overlap(year: int | None = None, min_lists: int = 2) -> list[dict[str, Any]]:
    """Albums appearing on several lists (by YTM album id), most-listed first."""
    with session_scope() as s:
        q = (
            select(Entry, BestOfList, Source)
            .join(BestOfList, Entry.list_id == BestOfList.id)
            .join(Source, BestOfList.source_id == Source.id)
            .where(col(Entry.ytm_browse_id).is_not(None))
            # Only confirmed matches; needs_review / no_match still carry their best guess.
            .where(col(Entry.status).in_(
                [EntryStatus.matched, EntryStatus.kept, EntryStatus.ignored]
            ))
        )
        if year:
            q = q.where(BestOfList.year == year)
        groups: dict[str, dict[str, Any]] = {}
        for e, lst, src in s.exec(q).all():
            g = groups.setdefault(
                e.ytm_browse_id,
                {"artist": e.ytm_artist or e.artist, "album": e.ytm_title or e.album,
                 "browse_id": e.ytm_browse_id, "lists": []},
            )
            g["lists"].append({"list_id": lst.id, "source": src.name, "rank": e.rank,
                               "status": e.status.value})
        rows = [g for g in groups.values() if len(g["lists"]) >= min_lists]
        rows.sort(key=lambda g: len(g["lists"]), reverse=True)
        return rows


# ---------------------------------------------------------------- YouTube Music login


def ytm_status() -> dict[str, Any]:
    """Where the YouTube Music login comes from. Never includes the login itself.

    `file` is the browser.json fallback, if there is one.
    """
    path = settings.resolved_ytm_auth_file
    out: dict[str, Any] = {"mode": "missing", "account": None, "saved_at": None,
                           "file": str(path) if path.exists() else None}
    if settings.ytm_fake:
        out.update(mode="fake", account="demo catalog (YTM_FAKE=1)")
    elif saved := db.get_setting(AUTH_KEY):
        account = db.get_setting(ACCOUNT_KEY)
        out.update(mode="saved", account=account.value if account else None,
                   saved_at=saved.updated_at.isoformat())
    elif out["file"]:
        out["mode"] = "file"
    return out


def connect_ytm(headers_raw: str) -> dict[str, Any]:
    """Check pasted request headers against YouTube Music, then save and start using them."""
    if settings.ytm_fake:
        raise ServiceError("YTM_FAKE=1 is set, so the real YouTube Music isn't used.")
    try:
        auth = browser_auth_from_headers(headers_raw)
        client = RealYTM(auth, delay=settings.ytm_request_delay)
        account = client.account_name()
    except YTMError as exc:  # bad paste or rejected login: the user's input, not an outage
        raise ServiceError(str(exc)) from exc
    db.set_setting(AUTH_KEY, auth)
    db.set_setting(ACCOUNT_KEY, account)
    set_ytm(client)
    return ytm_status()


def disconnect_ytm() -> dict[str, Any]:
    """Forget the saved login (a browser.json file, if any, is used again)."""
    db.delete_setting(AUTH_KEY)
    db.delete_setting(ACCOUNT_KEY)
    set_ytm(None)
    return ytm_status()
