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
from .errors import ProviderError
from .service import ServiceError

log = logging.getLogger(__name__)

INSTRUCTIONS = """\
Playlistr turns year-end "best of" album lists into playlists for previewing, on YouTube Music,
Spotify and/or Plex (the user's own library). Each of those is a "provider".

Typical flow when the user pastes a list URL:
1. Read the article yourself and extract every album as {rank, artist, album, year?}.
   Use the list's own ranking; for unranked lists number them in page order.
2. find_lists(source=...) first if you're not sure it was already imported (URLs are unique).
3. create_list(...) with all entries (or create with some and add_entries for the rest).
4. match_list(list_id). Show the user the needs_attention entries with their candidates;
   fix them with rematch_entry (a candidate's id, or a better query) or
   set_entry_status(..., "ignored") to skip, or set_entry_status(..., "matched") to accept
   a needs_review guess as-is.
5. build_playlist(list_id) and give the user the playlist URL. Run it again after any
   later accepts; it only adds what's missing and puts albums in rank position.
6. While listening, the user says things like "ignore #14, keep #3": look up entry ids
   by rank in get_list, then set_entry_status (set_entries_status for several at once).
   Ignoring removes the album from every provider's playlist.
Entry ids are not ranks; always map rank -> id via get_list/match_list output.

Providers: tools that search or build take `provider` ("ytm", "spotify", "plex"); leave it out
to use the default (list_providers shows which are connected and the default). Matches and
playlists are separate per provider: matching on Spotify doesn't touch the YouTube Music match.
"kept" and "ignored" are the user's verdict on the album and apply to every provider.
On Plex, no_match means the album isn't in the user's library.

Lidarr (optional, see lidarr_status): send_to_lidarr hands kept albums to Lidarr to download.
Each entry's `lidarr` shows what happened; for needs_review ones show the user the candidates
and use pick_lidarr_album. not_found usually means the album isn't on MusicBrainz yet.
"""


class EntryIn(TypedDict, total=False):
    rank: int
    artist: str
    album: str
    year: int


async def _call(fn, *args: Any, **kwargs: Any) -> Any:
    try:
        return await anyio.to_thread.run_sync(functools.partial(fn, *args, **kwargs))
    except (ServiceError, ProviderError) as exc:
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
            "music service accounts. Only use this for local testing, never behind a public proxy."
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
    async def list_providers() -> list[dict[str, Any]]:
        """The music services (ytm, spotify, plex): whether each is connected, its account,
        and which one is the default when a tool's `provider` is left out."""
        return await _call(service.list_providers)

    @mcp.tool
    async def list_sources() -> list[dict[str, Any]]:
        """Every source (site) with its lists, years, entry counts by status, and kept_rate
        (kept / (kept + ignored)): how often that site surfaced albums the user liked."""
        return await _call(service.list_sources)

    @mcp.tool
    async def find_lists(source: str | None = None, year: int | None = None,
                         provider: str | None = None) -> list[dict[str, Any]]:
        """Summaries of imported lists (id, title, source, year, url, status counts on
        `provider`, and every provider's playlist URL). Filter by source name
        (case-insensitive) and/or year."""
        return await _call(service.find_lists, source=source, year=year, provider=provider)

    @mcp.tool
    async def get_list(list_id: int, provider: str | None = None) -> dict[str, Any]:
        """A list with all its entries in rank order: id, rank, artist, album, status,
        verdict, match_score, the matched album on `provider`, candidates, in_playlist."""
        return _compact(await _call(service.get_list, list_id, provider=provider))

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
    async def match_list(list_id: int, rematch_all: bool = False,
                         provider: str | None = None) -> dict[str, Any]:
        """Search the provider for each pending entry and score the results.

        Status after matching: matched (confident), needs_review (plausible, check the
        candidates), or no_match. needs_review/no_match entries include up to 5 candidates
        {score, id, title, artist, year, type, url}. `errors` lists per-entry failures
        (those stay pending; just call again). rematch_all re-searches every entry that
        isn't manual, kept, ignored or already in the playlist. Ignored entries are skipped.
        Takes ~1s per entry.
        """
        report = await _call(service.match_list, list_id, rematch_all=rematch_all,
                             provider=provider)
        return _compact(report)

    @mcp.tool
    async def build_playlist(list_id: int, title: str | None = None,
                             provider: str | None = None) -> dict[str, Any]:
        """Add every matched/kept album not yet in the list's playlist on `provider`, each
        placed in rank order; the playlist (private unless configured otherwise) is created
        with the first album. Safe to re-run: it only adds what's missing. Returns the
        playlist URL, counts and per-entry errors. title overrides the default
        "<source> – <list title>" (first build only)."""
        return await _call(service.build_playlist, list_id, title=title, provider=provider)

    @mcp.tool
    async def set_entry_status(
        entry_id: int, status: Literal["ignored", "kept", "matched"], note: str | None = None,
        provider: str | None = None,
    ) -> dict[str, Any]:
        """Record the user's verdict on an entry (by entry id, not rank).

        ignored: not interested; removes its tracks from every provider's playlist.
        kept: the user liked it (can then be sent to Lidarr). Needs a confirmed
            match on `provider`.
        matched: accept the needs_review guess on `provider` as correct, or un-ignore /
            un-keep. Run build_playlist afterwards to add it.
        """
        return await _call(service.set_entry_status, entry_id, status, note=note,
                           provider=provider)

    @mcp.tool
    async def set_entries_status(
        entry_ids: list[int], status: Literal["ignored", "kept", "matched"],
        note: str | None = None, provider: str | None = None,
    ) -> dict[str, Any]:
        """set_entry_status for many entries in one call ("keep all of these", "keep every
        album rated 4.5+", "ignore everything except #3"). Pick the entry ids yourself from
        get_list. An entry that fails (e.g. kept without a match) is listed in `errors` and
        doesn't stop the others.
        """
        return await _call(service.set_statuses, entry_ids, status, note=note,
                           provider=provider)

    @mcp.tool
    async def rematch_entry(
        entry_id: int, album_id: str | None = None, query: str | None = None,
        provider: str | None = None,
    ) -> dict[str, Any]:
        """Point an entry at a different album on `provider`.

        album_id: a candidate's id, used as-is and marked a manual match.
        query: a different search string when the search missed it. Results are still scored
            against the entry's artist/album, so if those are misspelled, fix them with
            update_entry and re-run match_list instead.
        If the old album was in the playlist it's swapped in place.
        """
        return await _call(service.rematch_entry, entry_id, album_id=album_id, query=query,
                           provider=provider)

    @mcp.tool
    async def update_entry(
        entry_id: int, artist: str | None = None, album: str | None = None, rank: int | None = None
    ) -> dict[str, Any]:
        """Fix an extraction mistake. Changing artist/album resets its matches that aren't in
        a playlist to pending (run match_list again); for one already in a playlist use
        rematch_entry."""
        return await _call(service.update_entry, entry_id, artist=artist, album=album, rank=rank)

    @mcp.tool
    async def overlap(year: int | None = None, min_lists: int = 2,
                      provider: str | None = None) -> list[dict[str, Any]]:
        """Albums (confirmed matches on `provider`) appearing on at least min_lists lists,
        most-listed first, with each list's source, rank and the user's status for it."""
        return await _call(service.overlap, year=year, min_lists=min_lists, provider=provider)

    @mcp.tool
    async def lidarr_status() -> dict[str, Any]:
        """Whether Lidarr is connected, and the root folder and profiles new albums get."""
        return await _call(service.lidarr_status)

    @mcp.tool
    async def send_to_lidarr(list_id: int | None = None, entry_ids: list[int] | None = None,
                             retry: bool = False) -> dict[str, Any]:
        """Send kept albums to Lidarr to download: every kept entry of list_id, or the given
        entry_ids (which must be kept). Each is looked up on MusicBrainz through Lidarr; a
        confident match is added (monitored, and searched for unless that's turned off).

        Returns added, in_lidarr (already there), needs_attention (needs_review: pick one of
        the candidates with pick_lidarr_album; not_found: nothing close on MusicBrainz) and
        errors. Already-sent entries are skipped; retry=True looks needs_review/not_found
        entries of the list up again.
        """
        return await _call(service.send_to_lidarr, list_id=list_id, entry_ids=entry_ids,
                           retry=retry)

    @mcp.tool
    async def pick_lidarr_album(entry_id: int, mbid: str) -> dict[str, Any]:
        """Send a kept entry to Lidarr as a specific album: mbid is a Lidarr candidate's id
        (a MusicBrainz release group id)."""
        return await _call(service.pick_lidarr_album, entry_id, mbid)

    return mcp
