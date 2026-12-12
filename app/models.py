"""Database tables.

source  1──* bestof_list 1──* entry 1──* entry_match 1──* entry_track
                         1──* list_playlist   1──1 entry_lidarr

Each music service ("provider": ytm, spotify, plex) has its own match per entry and its own
playlist per list, so one list can be matched and built on several services independently.

`entry_match.status` lifecycle (per provider):
    pending ─match─> matched | needs_review | no_match
`entry.verdict` (the user's, shared by all providers):
    None | ignored (tracks removed from every playlist) | kept (can be sent to Lidarr)
The status shown for an entry on a provider combines the two (see service._display_status).
"""

from __future__ import annotations

from datetime import datetime, timezone
from enum import Enum
from typing import Any

from sqlalchemy import JSON, Column, UniqueConstraint
from sqlmodel import Field, SQLModel


def utcnow() -> datetime:
    return datetime.now(timezone.utc)


class EntryStatus(str, Enum):
    pending = "pending"
    matched = "matched"
    needs_review = "needs_review"
    no_match = "no_match"
    ignored = "ignored"
    kept = "kept"


# What entry_match.status can be; ignored/kept are verdicts on the entry.
MATCH_STATUSES = {EntryStatus.pending, EntryStatus.matched, EntryStatus.needs_review,
                  EntryStatus.no_match}
VERDICTS = {EntryStatus.ignored, EntryStatus.kept}


class Source(SQLModel, table=True):
    id: int | None = Field(default=None, primary_key=True)
    name: str = Field(index=True, unique=True)
    domain: str | None = None
    notes: str | None = None
    created_at: datetime = Field(default_factory=utcnow)


class BestOfList(SQLModel, table=True):
    __tablename__ = "bestof_list"

    id: int | None = Field(default=None, primary_key=True)
    source_id: int = Field(foreign_key="source.id", index=True)
    title: str
    year: int | None = Field(default=None, index=True)
    url: str = Field(unique=True)
    notes: str | None = None
    created_at: datetime = Field(default_factory=utcnow)


class Entry(SQLModel, table=True):
    id: int | None = Field(default=None, primary_key=True)
    list_id: int = Field(foreign_key="bestof_list.id", index=True)
    rank: int | None = None
    artist: str
    album: str
    year_hint: int | None = None

    verdict: EntryStatus | None = Field(default=None, index=True)
    note: str | None = None
    updated_at: datetime = Field(default_factory=utcnow)


class EntryMatch(SQLModel, table=True):
    """An entry's album on one provider."""

    __tablename__ = "entry_match"
    __table_args__ = (UniqueConstraint("entry_id", "provider"),)

    id: int | None = Field(default=None, primary_key=True)
    entry_id: int = Field(foreign_key="entry.id", index=True)
    provider: str

    status: EntryStatus = Field(default=EntryStatus.pending)
    score: float | None = None
    manual: bool = False

    album_id: str | None = None
    title: str | None = None
    artist: str | None = None
    year: str | None = None
    type: str | None = None
    # Top alternative search results, kept so a human (or Claude) can pick another.
    candidates: list[dict[str, Any]] = Field(default_factory=list, sa_column=Column(JSON))

    in_playlist: bool = False
    updated_at: datetime = Field(default_factory=utcnow)


class ListPlaylist(SQLModel, table=True):
    """A list's playlist on one provider."""

    __tablename__ = "list_playlist"
    __table_args__ = (UniqueConstraint("list_id", "provider"),)

    id: int | None = Field(default=None, primary_key=True)
    list_id: int = Field(foreign_key="bestof_list.id", index=True)
    provider: str
    playlist_id: str


class EntryTrack(SQLModel, table=True):
    """One playlist row we added for a match.

    item_id identifies the row itself (YTM setVideoId, Plex playlistItemID, the track URI on
    Spotify); it's what removing or moving the row needs.
    """

    __tablename__ = "entry_track"
    __table_args__ = (UniqueConstraint("match_id", "track_id"),)

    id: int | None = Field(default=None, primary_key=True)
    match_id: int = Field(foreign_key="entry_match.id", index=True)
    position: int
    track_id: str
    item_id: str | None = None


class LidarrStatus(str, Enum):
    added = "added"            # we added it to Lidarr
    in_lidarr = "in_lidarr"    # it was already there (now monitored)
    needs_review = "needs_review"  # plausible MusicBrainz albums found; pick one
    not_found = "not_found"    # nothing close on MusicBrainz
    error = "error"            # Lidarr refused or was unreachable; sending again retries


class EntryLidarr(SQLModel, table=True):
    """What happened when a kept entry was sent to Lidarr."""

    __tablename__ = "entry_lidarr"

    id: int | None = Field(default=None, primary_key=True)
    entry_id: int = Field(foreign_key="entry.id", unique=True)
    status: LidarrStatus
    score: float | None = None
    manual: bool = False
    mbid: str | None = None  # MusicBrainz release group (Lidarr's foreignAlbumId)
    lidarr_album_id: int | None = None
    title: str | None = None
    artist: str | None = None
    year: str | None = None
    candidates: list[dict[str, Any]] = Field(default_factory=list, sa_column=Column(JSON))
    message: str | None = None
    updated_at: datetime = Field(default_factory=utcnow)


class AppSetting(SQLModel, table=True):
    """Key/value settings saved from the web UI (e.g. the music service logins)."""

    __tablename__ = "app_setting"

    key: str = Field(primary_key=True)
    value: str
    updated_at: datetime = Field(default_factory=utcnow)
