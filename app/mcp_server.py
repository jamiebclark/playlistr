"""MCP tools for Claude. Thin adapter over service.py, like api.py and ui.py.

Claude does the fuzzy part (reading the article, extracting entries); these tools are
deterministic. Docstrings are what Claude reads, so they describe the workflow.
"""

from __future__ import annotations

import functools
import logging
from typing import Any, Literal, TypedDict
from urllib.parse import urlparse

import anyio
from fastmcp import FastMCP
from fastmcp.exceptions import ToolError
from fastmcp.server.middleware import AuthMiddleware
from fastmcp.utilities.authorization import AuthContext

from . import service
from .config import settings
from .service import ServiceError
from .ytm import YTMError

log = logging.getLogger(__name__)

INSTRUCTIONS = """\
Playlistr turns year-end "best of" album lists into YouTube Music playlists for previewing.

Typical flow when the user pastes a list URL:
1. Read the article yourself and extract every album as {rank, artist, album, year?}.
   Use the list's own ranking; for unranked lists number them in page order.
2. find_lists(source=...) first if you're not sure it was already imported (URLs are unique).
3. create_list(...) with all entries (or create with some and add_entries for the rest).
4. match_list(list_id). Show the user the needs_attention entries with their candidates;
   fix them with rematch_entry (a candidate's browse_id, or a better query) or
   set_entry_status(..., "ignored") to skip, or set_entry_status(..., "matched") to accept
   a needs_review guess as-is.
5. build_playlist(list_id) and give the user the playlist URL. Run it again after any
   later accepts; it only adds what's missing and puts albums in rank position.
6. While listening, the user says things like "ignore #14, keep #3": look up entry ids
   by rank in get_list, then set_entry_status (set_entries_status for several at once).
   Ignoring removes the album from the playlist.
Entry ids are not ranks; always map rank -> id via get_list/match_list output.
"""


class EntryIn(TypedDict, total=False):
    rank: int
    artist: str
    album: str
    year: int


async def _call(fn, *args: Any, **kwargs: Any) -> Any:
    try:
        return await anyio.to_thread.run_sync(functools.partial(fn, *args, **kwargs))
    except (ServiceError, YTMError) as exc:
        raise ToolError(str(exc)) from exc


def _compact(report: dict[str, Any]) -> dict[str, Any]:
    """Drop candidate lists from entries that don't need a decision, to keep replies small."""
    report = dict(report)
    report["entries"] = [
        e if e["status"] in ("needs_review", "no_match")
        else {k: v for k, v in e.items() if k != "candidates"}
        for e in report.get("entries", [])
    ]
    report.pop("needs_attention", None)  # same entries, already in full above
    return report


def allowlist_check(ctx: AuthContext) -> bool:
    """Only GitHub users listed in ALLOWED_GITHUB_USERS may use any tool."""
    token = ctx.token
    if token is None:
        return False
    login = str(token.claims.get("login") or "").lower()
    return bool(login) and login in settings.allowed_github_users


def _auth():
    if settings.mcp_auth == "none":
        log.warning(
            "!!! MCP_AUTH=none: the MCP endpoint has NO authentication and can edit your "
            "YouTube Music account. Only use this for local testing, never behind a public proxy."
        )
        return None, []
    if settings.mcp_auth != "github":
        raise RuntimeError(f"MCP_AUTH must be 'github' or 'none', not {settings.mcp_auth!r}")
    missing = [
        name for name, value in [
            ("PUBLIC_URL", settings.public_url),
            ("GITHUB_CLIENT_ID", settings.github_client_id),
            ("GITHUB_CLIENT_SECRET", settings.github_client_secret),
            ("JWT_SIGNING_KEY", settings.jwt_signing_key),
            ("ALLOWED_GITHUB_USERS", settings.allowed_github_users),
        ] if not value
    ]
    if missing:
        raise RuntimeError(f"MCP_AUTH=github needs: {', '.join(missing)}")
    host = urlparse(settings.public_url).hostname or ""
    if host == "example.com" or host.endswith(".example.com"):
        raise RuntimeError(
            f"PUBLIC_URL is still the placeholder {settings.public_url}; set it to the https URL "
            "your reverse proxy serves the MCP port on."
        )
    from fastmcp.server.auth.providers.github import GitHubProvider

    provider = GitHubProvider(
        client_id=settings.github_client_id,
        client_secret=settings.github_client_secret,
        base_url=settings.public_url,
        jwt_signing_key=settings.jwt_signing_key,
    )
    return provider, [AuthMiddleware(auth=allowlist_check)]


def create_mcp() -> FastMCP:
    auth, middleware = _auth()
    mcp = FastMCP("Playlistr", instructions=INSTRUCTIONS, auth=auth, middleware=middleware)

    @mcp.tool
    async def list_sources() -> list[dict[str, Any]]:
        """Every source (site) with its lists, years, entry counts by status, and kept_rate
        (kept / (kept + ignored)): how often that site surfaced albums the user liked."""
        return await _call(service.list_sources)

    @mcp.tool
    async def find_lists(source: str | None = None, year: int | None = None) -> list[dict[str, Any]]:
        """Summaries of imported lists (id, title, source, year, url, status counts, playlist URL).
        Filter by source name (case-insensitive) and/or year."""
        return await _call(service.find_lists, source=source, year=year)

    @mcp.tool
    async def get_list(list_id: int) -> dict[str, Any]:
        """A list with all its entries in rank order: id, rank, artist, album, status,
        match_score, the matched YouTube Music album, candidates, in_playlist."""
        return _compact(await _call(service.get_list, list_id))

    @mcp.tool
    async def create_list(
        url: str,
        source: str,
        title: str,
        entries: list[EntryIn],
        year: int | None = None,
        notes: str | None = None,
    ) -> dict[str, Any]:
        """Import a best-of list you extracted from an article.

        url: the article URL (must be unique; errors with the existing list_id if already imported).
        source: the publication, e.g. "MetalSucks", "Decibel", "Angry Metal Guy". Reuse the
            exact name of an existing source (see list_sources) so stats group correctly.
        title: the article's list title, e.g. "Top 25 Metal Albums of 2025".
        entries: [{rank, artist, album, year?}], artist and album exactly as printed.
        year: the year the list covers.
        Entries start as "pending"; call match_list next.
        """
        return _compact(await _call(service.create_list, url, source, title, list(entries),
                                    year=year, notes=notes))

    @mcp.tool
    async def add_entries(list_id: int, entries: list[EntryIn]) -> dict[str, Any]:
        """Append more entries to an existing list (for long lists extracted in chunks).
        Then call match_list; it only searches pending entries."""
        return _compact(await _call(service.add_entries, list_id, list(entries)))

    @mcp.tool
    async def match_list(list_id: int, rematch_all: bool = False) -> dict[str, Any]:
        """Search YouTube Music for each pending entry and score the results.

        Status after matching: matched (confident), needs_review (plausible, check the
        candidates), or no_match. needs_review/no_match entries include up to 5 candidates
        {score, browse_id, title, artist, year, type}. `errors` lists per-entry failures
        (those stay pending; just call again). rematch_all re-searches every entry that
        isn't manual, kept, ignored or already in the playlist. Takes ~1s per entry.
        """
        report = await _call(service.match_list, list_id, rematch_all=rematch_all)
        return _compact(report)

    @mcp.tool
    async def build_playlist(list_id: int, title: str | None = None) -> dict[str, Any]:
        """Create the list's private YouTube Music playlist if needed, then add every
        matched/kept album not yet in it, each placed in rank order. Safe to re-run:
        it only adds what's missing. Returns the playlist URL, counts and per-entry errors.
        title overrides the default "<source> – <list title>" (first build only)."""
        return await _call(service.build_playlist, list_id, title=title)

    @mcp.tool
    async def set_entry_status(
        entry_id: int, status: Literal["ignored", "kept", "matched"], note: str | None = None
    ) -> dict[str, Any]:
        """Record the user's verdict on an entry (by entry id, not rank).

        ignored: not interested; removes its tracks from the playlist.
        kept: the user liked it (a future Lidarr download candidate).
        matched: accept a needs_review guess as correct, or un-ignore. Run build_playlist
            afterwards to add it.
        """
        return await _call(service.set_entry_status, entry_id, status, note=note)

    @mcp.tool
    async def set_entries_status(
        entry_ids: list[int], status: Literal["ignored", "kept", "matched"],
        note: str | None = None,
    ) -> dict[str, Any]:
        """set_entry_status for many entries in one call ("keep all of these", "keep every
        album rated 4.5+", "ignore everything except #3"). Pick the entry ids yourself from
        get_list. An entry that fails (e.g. kept without a match) is listed in `errors` and
        doesn't stop the others.
        """
        return await _call(service.set_statuses, entry_ids, status, note=note)

    @mcp.tool
    async def rematch_entry(
        entry_id: int, browse_id: str | None = None, query: str | None = None
    ) -> dict[str, Any]:
        """Point an entry at a different YouTube Music album.

        browse_id: a candidate's browse_id (MPREb_...), used as-is and marked a manual match.
        query: a different search string when YTM's search missed it. Results are still scored
            against the entry's artist/album, so if those are misspelled, fix them with
            update_entry and re-run match_list instead.
        If the old album was in the playlist it's swapped in place.
        """
        return await _call(service.rematch_entry, entry_id, browse_id=browse_id, query=query)

    @mcp.tool
    async def update_entry(
        entry_id: int, artist: str | None = None, album: str | None = None, rank: int | None = None
    ) -> dict[str, Any]:
        """Fix an extraction mistake. Changing artist/album resets a not-yet-in-playlist entry
        to pending (run match_list again); for one already in the playlist use rematch_entry."""
        return await _call(service.update_entry, entry_id, artist=artist, album=album, rank=rank)

    @mcp.tool
    async def overlap(year: int | None = None, min_lists: int = 2) -> list[dict[str, Any]]:
        """Albums (confirmed matches) appearing on at least min_lists lists, most-listed first,
        with each list's source, rank and the user's status for it."""
        return await _call(service.overlap, year=year, min_lists=min_lists)

    return mcp
