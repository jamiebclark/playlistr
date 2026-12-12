"""Database tables.

source  1──* bestof_list 1──* entry 1──* entry_track

`entry.status` lifecycle:
    pending ─match─> matched | needs_review | no_match
    any ─user─> ignored (tracks removed from playlist) | kept (for Lidarr later)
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


# Statuses whose album belongs in the playlist.
PLAYLIST_STATUSES = {EntryStatus.matched, EntryStatus.kept}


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
    ytm_playlist_id: str | None = None
    notes: str | None = None
    created_at: datetime = Field(default_factory=utcnow)


class Entry(SQLModel, table=True):
    id: int | None = Field(default=None, primary_key=True)
    list_id: int = Field(foreign_key="bestof_list.id", index=True)
    rank: int | None = None
    artist: str
    album: str
    year_hint: int | None = None

    status: EntryStatus = Field(default=EntryStatus.pending, index=True)
    match_score: float | None = None
    manual_match: bool = False

    ytm_browse_id: str | None = None
    ytm_audio_playlist_id: str | None = None
    ytm_title: str | None = None
    ytm_artist: str | None = None
    ytm_year: str | None = None
    ytm_type: str | None = None
    # Top alternative search results, kept so a human (or Claude) can pick another.
    candidates: list[dict[str, Any]] = Field(default_factory=list, sa_column=Column(JSON))

    in_playlist: bool = False
    note: str | None = None
    updated_at: datetime = Field(default_factory=utcnow)


class EntryTrack(SQLModel, table=True):
    """One playlist row we added. set_video_id is what YTM needs to remove it."""

    __tablename__ = "entry_track"
    __table_args__ = (UniqueConstraint("entry_id", "video_id"),)

    id: int | None = Field(default=None, primary_key=True)
    entry_id: int = Field(foreign_key="entry.id", index=True)
    position: int
    video_id: str
    set_video_id: str | None = None


class AppSetting(SQLModel, table=True):
    """Key/value settings saved from the web UI (e.g. the YouTube Music login)."""

    __tablename__ = "app_setting"

    key: str = Field(primary_key=True)
    value: str
    updated_at: datetime = Field(default_factory=utcnow)
