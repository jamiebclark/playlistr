"""Business logic shared by the web UI, the JSON API and the MCP tools.

Every public function returns plain JSON-serializable dicts so all three
front ends present the same data.

Functions that touch a music service take `provider` ("ytm", "spotify" or "plex"); None means
the default one (providers.default_provider). Matches, playlists and in_playlist are per
provider; the user's kept/ignored verdict is per entry and applies to all of them.
"""

from __future__ import annotations

import re
import threading
from datetime import timedelta, timezone
from typing import Any
from urllib.parse import urlparse

from sqlalchemy.orm import object_session
from sqlmodel import Session, col, func, select

from . import db, lidarr, providers
from .config import settings
from .db import session_scope
from .errors import ProviderError
from .lidarr import LidarrError
from .matching import rank_candidates, same_artist
from .models import (
    BestOfList,
    Entry,
    EntryLidarr,
    EntryMatch,
    EntryStatus,
    LidarrStatus,
    EntryTrack,
    ListPlaylist,
    Source,
    utcnow,
)
from .providers import Provider, artist_names
from .ytm import (
    ACCOUNT_KEY,
    AUTH_KEY,
    RealYTM,
    YTMError,
    browser_auth_from_headers,
    set_ytm,
)

# One playlist mutation at a time; YTM ordering gets weird with concurrent edits.
_playlist_lock = threading.Lock()


class ServiceError(ValueError):
    pass


class NotFound(ServiceError):
    pass


# ---------------------------------------------------------------- providers


def _provider(key: str | None) -> Provider:
    key = (key or providers.default_provider()).strip().lower()
    if key not in providers.ORDER:
        raise ServiceError(f"unknown provider {key!r}; use one of: {', '.join(providers.ORDER)}")
    return providers.get_provider(key)


def _url(fn, item_id: str | None) -> str | None:
    """A provider link, or None when it can't be made (e.g. Plex is unreachable)."""
    if not item_id:
        return None
    try:
        return fn(item_id)
    except ProviderError:
        return None


def list_providers() -> list[dict[str, Any]]:
    """Connection status of every provider, and which one is the default."""
    default = providers.default_provider()
    return [{**p, "default": p["key"] == default} for p in providers.statuses()]


def _match(s: Session, e: Entry, key: str, create: bool = True) -> EntryMatch | None:
    m = s.exec(
        select(EntryMatch).where(EntryMatch.entry_id == e.id, EntryMatch.provider == key)
    ).first()
    if m is None and create:
        m = EntryMatch(entry_id=e.id, provider=key)
        s.add(m)
        s.flush()
    return m


def _matches(s: Session, entry_ids: list[int], key: str) -> dict[int, EntryMatch]:
    if not entry_ids:
        return {}
    rows = s.exec(
        select(EntryMatch).where(col(EntryMatch.entry_id).in_(entry_ids), EntryMatch.provider == key)
    ).all()
    return {m.entry_id: m for m in rows}


def _display_status(e: Entry, m: EntryMatch | None) -> EntryStatus:
    """ignored and kept are the user's; otherwise it's how matching went on this provider.
    A kept entry whose match here isn't confirmed shows that match's status instead."""
    status = m.status if m else EntryStatus.pending
    if e.verdict == EntryStatus.ignored:
        return EntryStatus.ignored
    if e.verdict == EntryStatus.kept and status == EntryStatus.matched:
        return EntryStatus.kept
    return status


def _belongs_in_playlist(e: Entry, m: EntryMatch | None) -> bool:
    return bool(m and m.album_id and m.status == EntryStatus.matched
                and e.verdict != EntryStatus.ignored)


def _playlist(s: Session, list_id: int, key: str) -> ListPlaylist | None:
    return s.exec(
        select(ListPlaylist).where(ListPlaylist.list_id == list_id, ListPlaylist.provider == key)
    ).first()


# ---------------------------------------------------------------- serializers


def _entry_dict(e: Entry, m: EntryMatch | None, prov: Provider,
                lidarr_rec: EntryLidarr | None | bool = False) -> dict[str, Any]:
    """lidarr_rec: the entry's Lidarr record if already loaded (None: it has none)."""
    m = m or EntryMatch(entry_id=e.id, provider=prov.key)
    if lidarr_rec is False:
        s = object_session(e)
        lidarr_rec = _lidarr_record(s, e.id) if s else None
    return {
        "id": e.id,
        "rank": e.rank,
        "artist": e.artist,
        "album": e.album,
        "year_hint": e.year_hint,
        "status": _display_status(e, m).value,
        "verdict": e.verdict.value if e.verdict else None,
        "provider": prov.key,
        "match_score": m.score,
        "manual_match": m.manual,
        "match": None
        if not m.album_id
        else {
            "id": m.album_id,
            "title": m.title,
            "artist": m.artist,
            "year": m.year,
            "type": m.type,
            "url": _url(prov.album_url, m.album_id),
        },
        "candidates": [{**c, "url": _url(prov.album_url, c.get("id"))} for c in m.candidates or []],
        "in_playlist": m.in_playlist,
        "note": e.note,
        "lidarr": _lidarr_dict(lidarr_rec) if lidarr_rec else None,
    }


def _playlists(s: Session, list_id: int) -> list[dict[str, Any]]:
    out = []
    for pl in s.exec(select(ListPlaylist).where(ListPlaylist.list_id == list_id)).all():
        prov = providers.get_provider(pl.provider)
        out.append({"provider": pl.provider, "label": prov.label, "playlist_id": pl.playlist_id,
                    "url": _url(prov.playlist_url, pl.playlist_id)})
    out.sort(key=lambda p: providers.ORDER.index(p["provider"]))
    return out


def _list_dict(s: Session, lst: BestOfList, source: Source, prov: Provider,
               entries: list[Entry] | None = None) -> dict[str, Any]:
    playlists = _playlists(s, lst.id)
    mine = next((p for p in playlists if p["provider"] == prov.key), None)
    d: dict[str, Any] = {
        "id": lst.id,
        "title": lst.title,
        "year": lst.year,
        "url": lst.url,
        "source": source.name,
        "source_id": source.id,
        "provider": prov.key,
        "provider_label": prov.label,
        "playlist_id": mine["playlist_id"] if mine else None,
        "playlist_url": mine["url"] if mine else None,
        "playlists": playlists,
        "notes": lst.notes,
        "created_at": lst.created_at.isoformat(),
    }
    if entries is not None:
        matches = _matches(s, [e.id for e in entries], prov.key)
        counts: dict[str, int] = {}
        for e in entries:
            st = _display_status(e, matches.get(e.id)).value
            counts[st] = counts.get(st, 0) + 1
        d["counts"] = counts
        recs = {r.entry_id: r for r in s.exec(select(EntryLidarr).where(
            col(EntryLidarr.entry_id).in_([e.id for e in entries]))).all()}
        d["entries"] = [_entry_dict(e, matches.get(e.id), prov, recs.get(e.id))
                        for e in sorted(entries, key=_entry_order)]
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
            total = 0
            if ids:
                for verdict, n in s.exec(
                    select(Entry.verdict, func.count())
                    .where(col(Entry.list_id).in_(ids))
                    .group_by(Entry.verdict)
                ).all():
                    total += n
                    if verdict:
                        counts[verdict.value] = n
            judged = counts.get("kept", 0) + counts.get("ignored", 0)
            rows.append(
                {
                    "id": src.id,
                    "name": src.name,
                    "domain": src.domain,
                    "notes": src.notes,
                    "lists": len(lists),
                    "years": sorted({l.year for l in lists if l.year}),
                    "entries": total,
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
    provider: str | None = None,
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
    return get_list(list_id, provider=provider)


def add_entries(list_id: int, entries: list[dict[str, Any]],
                provider: str | None = None) -> dict[str, Any]:
    cleaned = _clean_entries(entries)
    with session_scope() as s:
        if not s.get(BestOfList, list_id):
            raise NotFound(f"list {list_id} not found")
        for c in cleaned:
            s.add(Entry(list_id=list_id, **c))
        s.commit()
    return get_list(list_id, provider=provider)


def get_list(list_id: int, provider: str | None = None) -> dict[str, Any]:
    prov = _provider(provider)
    with session_scope() as s:
        lst = s.get(BestOfList, list_id)
        if not lst:
            raise NotFound(f"list {list_id} not found")
        src = s.get(Source, lst.source_id)
        entries = s.exec(select(Entry).where(Entry.list_id == list_id)).all()
        return _list_dict(s, lst, src, prov, list(entries))


def get_entry(entry_id: int, provider: str | None = None) -> dict[str, Any]:
    prov = _provider(provider)
    with session_scope() as s:
        e = s.get(Entry, entry_id)
        if not e:
            raise NotFound(f"entry {entry_id} not found")
        out = _entry_dict(e, _match(s, e, prov.key, create=False), prov)
        out["list_id"] = e.list_id
        return out


def find_lists(source: str | None = None, year: int | None = None,
               provider: str | None = None) -> list[dict[str, Any]]:
    prov = _provider(provider)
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
            d = _list_dict(s, lst, src, prov, list(entries))
            d.pop("entries")
            d["entry_count"] = len(entries)
            out.append(d)
        return out


def update_list(list_id: int, title: str | None = None, year: int | None = None,
                notes: str | None = None, provider: str | None = None) -> dict[str, Any]:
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
    return get_list(list_id, provider=provider)


def delete_list(list_id: int) -> dict[str, Any]:
    """Removes the list from the database. Its playlists are left alone."""
    with session_scope() as s:
        lst = s.get(BestOfList, list_id)
        if not lst:
            raise NotFound(f"list {list_id} not found")
        left = _playlists(s, list_id)
        entry_ids = [e.id for e in s.exec(select(Entry).where(Entry.list_id == list_id)).all()]
        match_ids = [m.id for m in s.exec(
            select(EntryMatch).where(col(EntryMatch.entry_id).in_(entry_ids))).all()]
        for t in s.exec(select(EntryTrack).where(col(EntryTrack.match_id).in_(match_ids))).all():
            s.delete(t)
        for m in s.exec(select(EntryMatch).where(col(EntryMatch.id).in_(match_ids))).all():
            s.delete(m)
        for r in s.exec(select(EntryLidarr).where(col(EntryLidarr.entry_id).in_(entry_ids))).all():
            s.delete(r)
        for e in s.exec(select(Entry).where(Entry.list_id == list_id)).all():
            s.delete(e)
        for pl in s.exec(select(ListPlaylist).where(ListPlaylist.list_id == list_id)).all():
            s.delete(pl)
        s.flush()
        s.delete(lst)
        s.commit()
        return {"deleted": list_id, "playlists_left_in_place": left}


# ---------------------------------------------------------------- matching


def _apply_candidate(m: EntryMatch, score: float, cand: dict[str, Any]) -> None:
    m.score = score
    m.album_id = cand.get("id")
    m.title = cand.get("title")
    m.artist = artist_names(cand)
    m.year = str(cand.get("year")) if cand.get("year") else None
    m.type = cand.get("type")


def _summarize_candidate(score: float, c: dict[str, Any]) -> dict[str, Any]:
    return {
        "score": score,
        "id": c.get("id"),
        "title": c.get("title"),
        "artist": artist_names(c),
        "year": c.get("year"),
        "type": c.get("type"),
    }


def _search_and_score(prov: Provider, e: Entry, query: str | None = None) -> list[tuple[float, dict]]:
    results = prov.search_albums(query or f"{e.artist} {e.album}")
    ranked = rank_candidates(e.artist, e.album, results, e.year_hint)
    if not query and (not ranked or ranked[0][0] < settings.auto_match_threshold):
        # Second try with the title alone: helps with odd band-name spellings.
        more = prov.search_albums(e.album)
        ranked = rank_candidates(e.artist, e.album, results + more, e.year_hint)
    return ranked


def _status_for(score: float) -> EntryStatus:
    if score >= settings.auto_match_threshold:
        return EntryStatus.matched
    if score >= settings.review_threshold:
        return EntryStatus.needs_review
    return EntryStatus.no_match


def match_list(list_id: int, rematch_all: bool = False, provider: str | None = None) -> dict[str, Any]:
    """Search the provider for each pending entry (or all non-manual, unjudged ones not in the
    playlist if rematch_all). Ignored entries are skipped."""
    prov = _provider(provider)
    with session_scope() as s:
        if not s.get(BestOfList, list_id):
            raise NotFound(f"list {list_id} not found")
        entries = s.exec(select(Entry).where(Entry.list_id == list_id)).all()
        todo = []
        for e in sorted(entries, key=_entry_order):
            if e.verdict == EntryStatus.ignored:
                continue
            m = _match(s, e, prov.key)
            if m.status == EntryStatus.pending or (
                rematch_all and not m.manual and e.verdict is None and not m.in_playlist
            ):
                todo.append((e, m))
        s.commit()
        errors = []
        for e, m in todo:
            try:
                ranked = _search_and_score(prov, e)
            except Exception as exc:  # keep going; report per-entry
                errors.append({"entry_id": e.id, "error": str(exc)})
                continue
            m.candidates = [_summarize_candidate(sc, c) for sc, c in ranked[:5]]
            if ranked:
                score, best = ranked[0]
                _apply_candidate(m, score, best)
                m.status = _status_for(score)
            else:
                m.score = None
                m.status = EntryStatus.no_match
            m.updated_at = e.updated_at = utcnow()
            s.add(m)
            s.add(e)
            s.commit()
    report = get_list(list_id, provider=prov.key)
    report["matched_now"] = len(todo) - len(errors)
    report["errors"] = errors
    report["needs_attention"] = [
        x for x in report["entries"] if x["status"] in ("needs_review", "no_match")
    ]
    return report


# ---------------------------------------------------------------- playlist ops


def _owned_item_ids(s: Session, list_id: int, key: str, exclude_match_id: int) -> set[str]:
    """Playlist rows already claimed by other entries of this list on this provider."""
    rows = s.exec(
        select(EntryTrack.item_id)
        .join(EntryMatch, EntryTrack.match_id == EntryMatch.id)
        .join(Entry, EntryMatch.entry_id == Entry.id)
        .where(Entry.list_id == list_id, EntryMatch.provider == key,
               EntryMatch.id != exclude_match_id, col(EntryTrack.item_id).is_not(None))
    ).all()
    return set(rows)


def _resolve_item_ids(s: Session, prov: Provider, pl: ListPlaylist, m: EntryMatch,
                      list_id: int, tracks: list[EntryTrack]) -> None:
    """Fill missing row ids from the live playlist, never taking a row another entry owns.

    A track still unresolved afterwards isn't in the playlist under this entry (it was skipped
    as a duplicate of another entry's track, or removed by hand), so it's left as None.
    """
    missing = [t for t in tracks if t.item_id is None]
    if not missing:
        return
    taken = _owned_item_ids(s, list_id, prov.key, m.id) | {t.item_id for t in tracks if t.item_id}
    free: dict[str, list[str]] = {}
    for row in prov.playlist_rows(pl.playlist_id):
        if row["item_id"] not in taken:
            free.setdefault(row["track_id"], []).append(row["item_id"])
    for t in missing:
        if free.get(t.track_id):
            t.item_id = free[t.track_id].pop(0)
            s.add(t)


def _remove_match_tracks(s: Session, e: Entry, m: EntryMatch) -> int:
    tracks = list(s.exec(select(EntryTrack).where(EntryTrack.match_id == m.id)).all())
    pl = _playlist(s, e.list_id, m.provider)
    if not tracks or not pl:
        m.in_playlist = False
        s.add(m)
        return 0
    prov = providers.get_provider(m.provider)
    _resolve_item_ids(s, prov, pl, m, e.list_id, tracks)
    removable = [{"track_id": t.track_id, "item_id": t.item_id} for t in tracks if t.item_id]
    try:
        prov.remove_tracks(pl.playlist_id, removable)
    except ProviderError:
        # Probably a stale row (removed by hand). Retry with the rows still there;
        # if this raises too, the track rows stay so a later retry can find them.
        live = {r["item_id"] for r in prov.playlist_rows(pl.playlist_id)}
        removable = [r for r in removable if r["item_id"] in live]
        prov.remove_tracks(pl.playlist_id, removable)
    for t in tracks:
        s.delete(t)
    m.in_playlist = False
    s.add(m)
    return len(removable)


def _successor_item_id(s: Session, e: Entry, key: str) -> str | None:
    """First playlist row of the next-ranked entry already in this provider's playlist."""
    later = [
        (x, m) for x, m in s.exec(
            select(Entry, EntryMatch)
            .join(EntryMatch, EntryMatch.entry_id == Entry.id)
            .where(Entry.list_id == e.list_id, Entry.id != e.id, EntryMatch.provider == key,
                   EntryMatch.in_playlist == True)  # noqa: E712
        ).all()
        if _entry_order(x) > _entry_order(e)
    ]
    for _, m in sorted(later, key=lambda xm: _entry_order(xm[0])):
        item = s.exec(
            select(EntryTrack.item_id)
            .where(EntryTrack.match_id == m.id, col(EntryTrack.item_id).is_not(None))
            .order_by(EntryTrack.position)
        ).first()
        if item:
            return item
    return None


def _add_match_tracks(s: Session, prov: Provider, lst: BestOfList, e: Entry, m: EntryMatch,
                      title: str | None = None) -> tuple[int, str | None]:
    """Add the entry's album, then move it into rank position. Creates the playlist with this
    album if the list has none on this provider yet.

    Returns (tracks added, warning). Track rows are recorded as soon as the add is accepted,
    so a failure in the later lookup or reorder never leaves untracked tracks behind.
    """
    album = prov.get_album(m.album_id)
    track_ids = album["track_ids"]
    if not track_ids:
        raise ServiceError(f"{prov.label} album {m.album_id} has no playable tracks")
    pl = _playlist(s, lst.id, prov.key)
    successor = None
    if pl is None:
        src = s.get(Source, lst.source_id)
        pid, mapping = prov.create_playlist(
            title or f"{src.name} – {lst.title}", f"Generated from {lst.url}", track_ids
        )
        pl = ListPlaylist(list_id=lst.id, provider=prov.key, playlist_id=pid)
        s.add(pl)
    else:
        successor = _successor_item_id(s, e, prov.key)
        mapping = prov.add_tracks(pl.playlist_id, track_ids)
    tracks = [
        EntryTrack(match_id=m.id, position=pos, track_id=t, item_id=mapping.get(t))
        for pos, t in enumerate(track_ids)
    ]
    for t in tracks:
        s.add(t)
    m.in_playlist = True
    s.add(m)
    s.commit()

    try:
        _resolve_item_ids(s, prov, pl, m, lst.id, tracks)
        s.commit()
        if successor:
            prov.move_tracks(pl.playlist_id, [t.item_id for t in tracks if t.item_id], successor)
    except Exception as exc:  # the album is in; only its position may be off
        return len(track_ids), f"added, but could not move into rank position: {exc}"
    return len(track_ids), None


def _forget_playlist(s: Session, pl: ListPlaylist, matches: dict[int, EntryMatch]) -> None:
    """Drop the list's playlist on this provider, as if it was never built. Matches stay."""
    for m in matches.values():
        for t in s.exec(select(EntryTrack).where(EntryTrack.match_id == m.id)).all():
            s.delete(t)
        m.in_playlist = False
        s.add(m)
    s.delete(pl)
    s.commit()


def build_playlist(list_id: int, title: str | None = None,
                   provider: str | None = None) -> dict[str, Any]:
    """Add every matched/kept album not yet in the provider's playlist, in rank order.
    The playlist is created along with the first album, or again if the connected account
    doesn't own the old one (it was built while signed in to another account)."""
    prov = _provider(provider)
    with _playlist_lock, session_scope() as s:
        lst = s.get(BestOfList, list_id)
        if not lst:
            raise NotFound(f"list {list_id} not found")
        entries = s.exec(select(Entry).where(Entry.list_id == list_id)).all()
        matches = _matches(s, [e.id for e in entries], prov.key)
        replaced = None
        if (pl := _playlist(s, list_id, prov.key)) and not prov.owns_playlist(pl.playlist_id):
            replaced = pl.playlist_id
            _forget_playlist(s, pl, matches)
        added, tracks, errors = [], 0, []
        for e in sorted(entries, key=_entry_order):
            m = matches.get(e.id)
            if not _belongs_in_playlist(e, m) or m.in_playlist:
                continue
            try:
                n, warning = _add_match_tracks(s, prov, lst, e, m, title)
                tracks += n
                added.append(e.id)
                if warning:
                    errors.append({"entry_id": e.id, "error": warning})
            except Exception as exc:
                s.rollback()
                errors.append({"entry_id": e.id, "error": str(exc)})
            m.updated_at = e.updated_at = utcnow()
            s.add(m)
            s.add(e)
            s.commit()
    result = get_list(list_id, provider=prov.key)
    result.pop("entries")
    result.update({"albums_added": len(added), "tracks_added": tracks, "errors": errors})
    if replaced:
        result["replaced_playlist_id"] = replaced
    if not result["playlist_id"]:
        result["hint"] = "nothing to add yet: no entry has a confirmed match on " + prov.label
    return result


def set_entry_status(entry_id: int, status: str, note: str | None = None,
                     provider: str | None = None) -> dict[str, Any]:
    """User verdicts: ignored (removes it from every playlist), kept, or matched (accept the
    provider's guess / un-ignore / un-keep)."""
    try:
        new = EntryStatus(status)
    except ValueError:
        raise ServiceError(f"unknown status {status!r}") from None
    if new not in (EntryStatus.ignored, EntryStatus.kept, EntryStatus.matched):
        raise ServiceError("status must be one of: ignored, kept, matched")
    prov = _provider(provider)
    with _playlist_lock, session_scope() as s:
        e = s.get(Entry, entry_id)
        if not e:
            raise NotFound(f"entry {entry_id} not found")
        m = _match(s, e, prov.key)
        if new in (EntryStatus.kept, EntryStatus.matched) and not m.album_id:
            raise ServiceError(f"entry has no {prov.label} match; use rematch_entry first")
        if new == EntryStatus.kept and m.status != EntryStatus.matched:
            # Keeping would silently confirm a guess nobody checked.
            raise ServiceError("its match is only a guess; accept it (matched) or rematch first")
        removed = 0
        if new == EntryStatus.ignored:
            others = s.exec(select(EntryMatch).where(EntryMatch.entry_id == e.id,
                                                     EntryMatch.in_playlist == True)).all()  # noqa: E712
            for other in others:
                removed += _remove_match_tracks(s, e, other)
            e.verdict = EntryStatus.ignored
        elif new == EntryStatus.kept:
            e.verdict = EntryStatus.kept
        else:
            e.verdict = None
            if m.status != EntryStatus.matched:
                m.manual = m.manual or m.score is None or m.score < settings.auto_match_threshold
            m.status = EntryStatus.matched
        if note is not None:
            e.note = note
        e.updated_at = m.updated_at = utcnow()
        s.add(e)
        s.add(m)
        s.commit()
        out = _entry_dict(e, m, prov)
    out["tracks_removed"] = removed
    if out["status"] in ("matched", "kept") and not out["in_playlist"]:
        out["hint"] = "run build_playlist to add it"
    return out


def set_statuses(entry_ids: list[int], status: str, note: str | None = None,
                 provider: str | None = None) -> dict[str, Any]:
    """set_entry_status for several entries; one failing doesn't stop the rest."""
    if not entry_ids:
        raise ServiceError("no entries selected")
    updated: list[dict[str, Any]] = []
    errors: list[dict[str, Any]] = []
    for entry_id in dict.fromkeys(entry_ids):  # de-dupe, keep order
        try:
            updated.append(set_entry_status(entry_id, status, note, provider=provider))
        except (ServiceError, ProviderError) as exc:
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


def rematch_entry(entry_id: int, album_id: str | None = None, query: str | None = None,
                  provider: str | None = None) -> dict:
    """Point an entry at a different album on the provider, by album_id or by a new search.

    If the old album was in the playlist its tracks are removed and the new one is added.
    The user's kept/ignored verdict is left as it is.
    """
    if not album_id and not query:
        raise ServiceError("give album_id or query")
    prov = _provider(provider)
    with _playlist_lock, session_scope() as s:
        e = s.get(Entry, entry_id)
        if not e:
            raise NotFound(f"entry {entry_id} not found")
        lst = s.get(BestOfList, e.list_id)
        m = _match(s, e, prov.key)
        was_in_playlist = m.in_playlist

        if album_id:
            _apply_candidate(m, 100.0, prov.get_album(album_id))
            m.album_id = album_id
            m.status = EntryStatus.matched
            m.manual = True
        else:
            ranked = _search_and_score(prov, e, query=query)
            m.candidates = [_summarize_candidate(sc, c) for sc, c in ranked[:5]]
            if not ranked:
                m.status = EntryStatus.no_match
            else:
                score, best = ranked[0]
                _apply_candidate(m, score, best)
                m.status = _status_for(score)
                m.manual = False

        removed = added = 0
        warning = None
        if was_in_playlist:
            removed = _remove_match_tracks(s, e, m)
            if _belongs_in_playlist(e, m):
                added, warning = _add_match_tracks(s, prov, lst, e, m)
        e.updated_at = m.updated_at = utcnow()
        s.add(e)
        s.add(m)
        s.commit()
        out = _entry_dict(e, m, prov)
    out.update({"tracks_removed": removed, "tracks_added": added})
    if warning:
        out["warning"] = warning
    elif out["status"] in ("matched", "kept") and not out["in_playlist"]:
        out["hint"] = "run build_playlist to add it"
    return out


def update_entry(entry_id: int, artist: str | None = None, album: str | None = None,
                 rank: int | None = None, provider: str | None = None) -> dict[str, Any]:
    """Fix a typo in what was extracted. Changed text resets matches not in a playlist to pending."""
    prov = _provider(provider)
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
        matches = s.exec(select(EntryMatch).where(EntryMatch.entry_id == e.id)).all()
        if changed:
            for m in matches:
                if not m.in_playlist:
                    m.status, m.manual = EntryStatus.pending, False
                    s.add(m)
        e.updated_at = utcnow()
        s.add(e)
        s.commit()
        out = _entry_dict(e, next((m for m in matches if m.provider == prov.key), None), prov)
        in_any_playlist = any(m.in_playlist for m in matches)
    if changed and in_any_playlist:
        out["hint"] = (
            "text updated, but the album already in the playlist was kept; "
            "call rematch_entry if it's the wrong album"
        )
    elif rank is not None and in_any_playlist:
        out["hint"] = "rank updated; the playlist order is not changed"
    return out


def overlap(year: int | None = None, min_lists: int = 2,
            provider: str | None = None) -> list[dict[str, Any]]:
    """Albums appearing on several lists (by the provider's album id), most-listed first."""
    prov = _provider(provider)
    with session_scope() as s:
        q = (
            select(Entry, EntryMatch, BestOfList, Source)
            .join(EntryMatch, EntryMatch.entry_id == Entry.id)
            .join(BestOfList, Entry.list_id == BestOfList.id)
            .join(Source, BestOfList.source_id == Source.id)
            .where(EntryMatch.provider == prov.key, col(EntryMatch.album_id).is_not(None))
            # Only confirmed matches; needs_review / no_match still carry their best guess.
            .where(EntryMatch.status == EntryStatus.matched)
        )
        if year:
            q = q.where(BestOfList.year == year)
        groups: dict[str, dict[str, Any]] = {}
        for e, m, lst, src in s.exec(q).all():
            g = groups.setdefault(
                m.album_id,
                {"artist": m.artist or e.artist, "album": m.title or e.album,
                 "album_id": m.album_id, "url": _url(prov.album_url, m.album_id), "lists": []},
            )
            g["lists"].append({"list_id": lst.id, "source": src.name, "rank": e.rank,
                               "status": _display_status(e, m).value})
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


# ---------------------------------------------------------------- Spotify login


def _real(key: str) -> Any:
    prov = providers.get_provider(key)
    if not hasattr(prov, "connect"):
        raise ServiceError(f"{key.upper()}_FAKE=1 is set, so the real {prov.label} isn't used.")
    return prov


def spotify_status() -> dict[str, Any]:
    return providers.get_provider("spotify").status()


def spotify_login_url(client_id: str | None = None) -> str:
    """Start a Spotify login; returns the Spotify page to send the user to."""
    from .spotify import SpotifyError, begin_login

    _real("spotify")
    try:
        return begin_login(client_id or settings.spotify_client_id,
                           settings.resolved_spotify_redirect_uri)
    except SpotifyError as exc:
        raise ServiceError(str(exc)) from exc


def connect_spotify(callback: str) -> dict[str, Any]:
    """Finish a login with the address Spotify redirected to (or its query string)."""
    from .spotify import SpotifyError, finish_login

    prov = _real("spotify")
    try:
        prov.connect(finish_login(callback))
    except SpotifyError as exc:
        raise ServiceError(str(exc)) from exc
    return spotify_status()


def disconnect_spotify() -> dict[str, Any]:
    _real("spotify").disconnect()
    return spotify_status()


# ---------------------------------------------------------------- Plex login


def plex_status() -> dict[str, Any]:
    return providers.get_provider("plex").status()


def connect_plex(url: str, token: str) -> dict[str, Any]:
    from .plex import PlexError

    prov = _real("plex")
    try:
        prov.connect(url, token)
    except PlexError as exc:
        raise ServiceError(str(exc)) from exc
    return plex_status()


def disconnect_plex() -> dict[str, Any]:
    _real("plex").disconnect()
    return plex_status()


def plex_libraries() -> list[dict[str, Any]]:
    """The server's music libraries, each with whether it's searched. Asks the server."""
    from .plex import PlexError

    try:
        return _real("plex").libraries()
    except PlexError as exc:
        raise ServiceError(str(exc)) from exc


def set_plex_libraries(titles: list[str]) -> dict[str, Any]:
    """Search only these music libraries from the next match on."""
    from .plex import PlexError

    try:
        _real("plex").set_libraries(titles)
    except PlexError as exc:
        raise ServiceError(str(exc)) from exc
    return plex_status()


# ---------------------------------------------------------------- Lidarr

# One Lidarr send at a time, so two clicks can't add the same album twice.
_lidarr_lock = threading.Lock()


def _lidarr_record(s: Session, entry_id: int) -> EntryLidarr | None:
    return s.exec(select(EntryLidarr).where(EntryLidarr.entry_id == entry_id)).first()


def _lidarr_dict(r: EntryLidarr) -> dict[str, Any]:
    url = lidarr.get_lidarr().album_url
    out: dict[str, Any] = {
        "status": r.status.value, "score": r.score, "manual": r.manual, "mbid": r.mbid,
        "title": r.title, "artist": r.artist, "year": r.year, "url": url(r.mbid),
        "message": r.message,
    }
    if r.status in (LidarrStatus.needs_review, LidarrStatus.not_found):
        out["candidates"] = [{**c, "url": url(c.get("id"))} for c in r.candidates or []]
    return out


def _lidarr_call(fn, *args: Any, **kwargs: Any) -> Any:
    try:
        return fn(*args, **kwargs)
    except LidarrError as exc:
        raise ServiceError(str(exc)) from exc


def lidarr_status() -> dict[str, Any]:
    return lidarr.get_lidarr().status()


def connect_lidarr(url: str, api_key: str) -> dict[str, Any]:
    _lidarr_call(lidarr.get_lidarr().connect, url, api_key)
    return lidarr_status()


def disconnect_lidarr() -> dict[str, Any]:
    lidarr.get_lidarr().disconnect()
    return lidarr_status()


def lidarr_options() -> dict[str, Any]:
    """Root folders and profiles Lidarr offers for new albums. Asks Lidarr."""
    return _lidarr_call(lidarr.get_lidarr().options)


def set_lidarr_options(root_folder: str, quality_profile_id: int, metadata_profile_id: int,
                       search: bool = True) -> dict[str, Any]:
    _lidarr_call(lidarr.get_lidarr().set_options, root_folder, quality_profile_id,
                 metadata_profile_id, search)
    return lidarr_status()


def _lidarr_add(r: EntryLidarr, album: dict[str, Any], score: float) -> None:
    how, album_id, note = lidarr.get_lidarr().add(album)
    cand = lidarr.candidate(album)
    r.status = LidarrStatus.added if how == "added" else LidarrStatus.in_lidarr
    r.score, r.mbid, r.lidarr_album_id = score, cand["id"], album_id
    r.title, r.artist, r.year = cand["title"], artist_names(cand), cand["year"]
    r.candidates, r.message = [], note


def _lidarr_ranked(e: Entry, raw: dict[str, dict[str, Any]]) -> list[tuple[float, dict]]:
    return _lidarr_ranked_by(e.artist, e.album, e.year_hint, raw)


def _lidarr_ranked_by(artist: str, album: str, year: int | None,
                      raw: dict[str, dict[str, Any]]) -> list[tuple[float, dict]]:
    return rank_candidates(artist, album, [lidarr.candidate(a) for a in raw.values()], year)


def _lidarr_resolve(r: EntryLidarr, e: Entry) -> None:
    """Look the entry up in Lidarr and add it if the best result is a confident match."""
    lid = lidarr.get_lidarr()
    raw = {a.get("foreignAlbumId"): a for a in lid.lookup(f"{e.artist} {e.album}")}
    ranked = _lidarr_ranked(e, raw)
    if not ranked or ranked[0][0] < settings.auto_match_threshold:
        # Second try with the title alone, as for the music services.
        raw.update({a.get("foreignAlbumId"): a for a in lid.lookup(e.album)})
        ranked = _lidarr_ranked(e, raw)
    if ranked and ranked[0][0] >= settings.auto_match_threshold:
        _lidarr_add(r, raw[ranked[0][1]["id"]], ranked[0][0])
        return
    r.status = (LidarrStatus.needs_review if ranked and ranked[0][0] >= settings.review_threshold
                else LidarrStatus.not_found)
    r.score = ranked[0][0] if ranked else None
    r.mbid = r.title = r.artist = r.year = None
    r.candidates = [_summarize_candidate(sc, c) for sc, c in ranked[:5]]
    r.message = None


def _lidarr_summary(e: Entry, r: EntryLidarr) -> dict[str, Any]:
    return {"id": e.id, "rank": e.rank, "artist": e.artist, "album": e.album,
            "lidarr": _lidarr_dict(r)}


SEARCH_GRACE = timedelta(minutes=2)  # how long a just-sent album shows "searching"
_QUEUE_FAILED = {"importblocked", "importfailed", "failedpending", "failed"}
_QUEUE_IMPORTING = {"importpending", "importing"}


def lidarr_library(entry_id: int, poll: bool = False) -> dict[str, Any] | None:
    """What Lidarr has of an entry's album and how its download is going, read-only.

    None if Lidarr isn't connected. Otherwise {"state", "kept", "sent", "poll", ...}:
    state is "downloaded", "partial" (some tracks), "downloading" (with "percent"),
    "importing", "searching" (sent in the last two minutes, nothing found yet), "failed"
    (with "message"), "not_downloaded", "absent" (not in Lidarr) or "unknown" (Lidarr
    couldn't be read; "error" says why). poll is true while it's worth checking again soon.
    A sent album is read by its Lidarr id; otherwise only the matching artists' albums
    are read (cached), and re-read fresh when poll is set.
    """
    lid = lidarr.get_lidarr()
    if not lid.config():
        return None
    with session_scope() as s:
        e = s.get(Entry, entry_id)
        if not e:
            raise NotFound(f"entry {entry_id} not found")
        artist, album, year = e.artist, e.album, e.year_hint
        kept = e.verdict == EntryStatus.kept
        r = _lidarr_record(s, e.id)
        sent = bool(r and r.status in (LidarrStatus.added, LidarrStatus.in_lidarr))
        album_id = r.lidarr_album_id if sent else None
        sent_at = r.updated_at.replace(tzinfo=r.updated_at.tzinfo or timezone.utc) if sent else None
    out: dict[str, Any] = {"kept": kept, "sent": sent, "poll": False}
    try:
        found = lid.album(album_id) if album_id else _lidarr_library_match(
            lid, artist, album, year, fresh=poll)
        if not found:
            return {**out, "state": "absent"}
        queue = [q for q in lid.queue() if q.get("albumId") == found.get("id")]
    except LidarrError as exc:
        return {**out, "state": "unknown", "error": str(exc)}
    stats = found.get("statistics") or {}
    files, tracks = stats.get("trackFileCount") or 0, stats.get("trackCount") or 0
    out.update(title=found.get("title"), files=files, tracks=tracks,
               monitored=bool(found.get("monitored")),
               url=lid.album_url(found.get("foreignAlbumId")))
    if files and files >= tracks:
        return {**out, "state": "downloaded"}
    if queue:
        return {**out, **_lidarr_queue_state(queue[0])}
    if files:
        return {**out, "state": "partial"}
    searching = (sent and (lid.config() or {}).get("search", True)
                 and utcnow() - sent_at < SEARCH_GRACE)
    return {**out, "state": "searching" if searching else "not_downloaded", "poll": searching}


def _lidarr_library_match(lid: Any, artist: str, album: str, year: int | None,
                          fresh: bool) -> dict[str, Any] | None:
    raw: dict[str, dict[str, Any]] = {}
    for a in lid.library_artists():
        if same_artist(a.get("artistName") or "", artist):
            for al in lid.library_albums(a["id"]):
                raw[al.get("foreignAlbumId")] = {**al, "artist": a}
    ranked = _lidarr_ranked_by(artist, album, year, raw)
    if not ranked or ranked[0][0] < settings.auto_match_threshold:
        return None
    found = raw[ranked[0][1]["id"]]
    return lid.album(found["id"]) if fresh else found


def _lidarr_queue_state(q: dict[str, Any]) -> dict[str, Any]:
    """A download queue item as a row state."""
    tracked = (q.get("trackedDownloadState") or "").lower()
    status = (q.get("status") or "").lower()
    message = q.get("errorMessage") or next(
        (m for sm in q.get("statusMessages") or [] for m in sm.get("messages") or []), None)
    if status == "failed" or tracked in _QUEUE_FAILED:
        return {"state": "failed", "message": message}
    if status == "completed" or tracked in _QUEUE_IMPORTING:
        return {"state": "importing", "poll": True}
    size, left = q.get("size") or 0, q.get("sizeleft") or 0
    warning = message if (q.get("trackedDownloadStatus") or "").lower() == "warning" else None
    return {"state": "downloading", "percent": round(100 * (size - left) / size) if size else None,
            "message": warning, "poll": True}


def send_to_lidarr(list_id: int | None = None, entry_ids: list[int] | None = None,
                   retry: bool = False) -> dict[str, Any]:
    """Send kept entries to Lidarr: every kept entry of a list, or the given entries.

    A confident MusicBrainz match is added (monitored, and searched for if so configured);
    otherwise the entry is left needs_review (pick a candidate with pick_lidarr_album) or
    not_found. Entries already sent are skipped. needs_review / not_found entries of a list
    are only looked up again with retry=True; named entry_ids always are.
    """
    if (list_id is None) == (entry_ids is None):
        raise ServiceError("give either list_id or entry_ids")
    _lidarr_call(lidarr.get_lidarr().api)
    out: dict[str, Any] = {"added": [], "in_lidarr": [], "needs_attention": [], "errors": [],
                           "skipped": 0}
    with _lidarr_lock, session_scope() as s:
        if list_id is not None:
            if not s.get(BestOfList, list_id):
                raise NotFound(f"list {list_id} not found")
            entries = list(s.exec(select(Entry).where(Entry.list_id == list_id,
                                                      Entry.verdict == EntryStatus.kept)).all())
        else:
            entries = []
            for i in dict.fromkeys(entry_ids or []):
                e = s.get(Entry, i)
                if not e:
                    out["errors"].append({"entry_id": i, "rank": None, "error": "not found"})
                elif e.verdict != EntryStatus.kept:
                    out["errors"].append({"entry_id": i, "rank": e.rank,
                                          "error": "only kept albums are sent to Lidarr"})
                else:
                    entries.append(e)
        for e in sorted(entries, key=_entry_order):
            r = _lidarr_record(s, e.id)
            if r and r.status in (LidarrStatus.added, LidarrStatus.in_lidarr):
                out["skipped"] += 1
                continue
            if r and r.status != LidarrStatus.error and list_id is not None and not retry:
                out["skipped"] += 1
                out["needs_attention"].append(_lidarr_summary(e, r))
                continue
            r = r or EntryLidarr(entry_id=e.id, status=LidarrStatus.error)
            r.manual = False
            try:
                _lidarr_resolve(r, e)
            except LidarrError as exc:
                r.status, r.message = LidarrStatus.error, str(exc)
            r.updated_at = utcnow()
            s.add(r)
            s.commit()  # keep each result even if a later one fails
            summary = _lidarr_summary(e, r)
            if r.status == LidarrStatus.error:
                out["errors"].append({"entry_id": e.id, "rank": e.rank, "error": r.message})
            elif r.status in (LidarrStatus.added, LidarrStatus.in_lidarr):
                out[r.status.value].append(summary)
            else:
                out["needs_attention"].append(summary)
    if not entries and list_id is not None:
        out["hint"] = "no kept albums in this list yet"
    return out


def pick_lidarr_album(entry_id: int, mbid: str) -> dict[str, Any]:
    """Send a kept entry to Lidarr as this MusicBrainz release group (a candidate's id)."""
    mbid = mbid.strip()
    if not mbid:
        raise ServiceError("give the album's MusicBrainz id")
    lid = lidarr.get_lidarr()
    with _lidarr_lock, session_scope() as s:
        e = s.get(Entry, entry_id)
        if not e:
            raise NotFound(f"entry {entry_id} not found")
        if e.verdict != EntryStatus.kept:
            raise ServiceError("only kept albums are sent to Lidarr; keep it first")
        found = [a for a in _lidarr_call(lid.lookup, f"lidarr:{mbid}")
                 if a.get("foreignAlbumId") == mbid]
        if not found:
            raise ServiceError(f"Lidarr can't find the MusicBrainz release group {mbid}")
        r = _lidarr_record(s, e.id) or EntryLidarr(entry_id=e.id, status=LidarrStatus.error)
        score = _lidarr_ranked(e, {mbid: found[0]})[0][0]
        _lidarr_call(_lidarr_add, r, found[0], score)
        r.manual, r.updated_at = True, utcnow()
        s.add(r)
        s.commit()
        return _lidarr_summary(e, r)
