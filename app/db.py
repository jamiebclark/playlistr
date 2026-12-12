from __future__ import annotations

from collections.abc import Iterator
from contextlib import contextmanager

from sqlalchemy import event
from sqlalchemy.engine import Engine
from sqlmodel import Session, SQLModel, create_engine

from .config import settings
from .models import AppSetting, utcnow

_engine: Engine | None = None


def get_engine() -> Engine:
    global _engine
    if _engine is None:
        settings.data_dir.mkdir(parents=True, exist_ok=True)
        _engine = make_engine(f"sqlite:///{settings.db_path}")
    return _engine


def make_engine(url: str) -> Engine:
    engine = create_engine(url, connect_args={"check_same_thread": False})

    @event.listens_for(engine, "connect")
    def _pragmas(dbapi_conn, _):  # noqa: ANN001
        cur = dbapi_conn.cursor()
        cur.execute("PRAGMA journal_mode=WAL")
        cur.execute("PRAGMA foreign_keys=ON")
        cur.close()

    from . import models  # noqa: F401  (register tables)

    migrate_v03(engine)
    SQLModel.metadata.create_all(engine)
    return engine


# v0.3 kept one YouTube Music match on each entry and one playlist id on each list. These
# columns move into entry_match / list_playlist / entry_track under the provider "ytm".
_V03_ENTRY_COLUMNS = [
    "status", "match_score", "manual_match", "ytm_browse_id", "ytm_audio_playlist_id",
    "ytm_title", "ytm_artist", "ytm_year", "ytm_type", "candidates", "in_playlist",
]


def migrate_v03(engine: Engine) -> bool:
    """Convert a v0.3 database in one transaction. Returns whether there was anything to do."""
    from sqlalchemy.schema import CreateIndex, CreateTable

    from .models import EntryMatch, EntryTrack, ListPlaylist

    raw = engine.raw_connection()
    try:
        conn = raw.driver_connection
        cols = {r[1] for r in conn.execute("PRAGMA table_info(entry)")}
        if "ytm_browse_id" not in cols:
            return False
        conn.isolation_level = None  # pysqlite won't put DDL in a transaction otherwise
        conn.execute("BEGIN")
        try:
            conn.execute("ALTER TABLE entry_track RENAME TO entry_track_v03")
            conn.execute("DROP INDEX IF EXISTS ix_entry_track_entry_id")
            for model in (EntryMatch, ListPlaylist, EntryTrack):
                table = model.__table__
                conn.execute(str(CreateTable(table).compile(engine)))
                for index in table.indexes:
                    conn.execute(str(CreateIndex(index).compile(engine)))
            conn.execute("ALTER TABLE entry ADD COLUMN verdict VARCHAR(12)")
            conn.execute("CREATE INDEX ix_entry_verdict ON entry (verdict)")
            _copy_v03(conn)
            conn.execute("DROP TABLE entry_track_v03")
            conn.execute("DROP INDEX IF EXISTS ix_entry_status")
            for col in _V03_ENTRY_COLUMNS:
                conn.execute(f"ALTER TABLE entry DROP COLUMN {col}")
            conn.execute("ALTER TABLE bestof_list DROP COLUMN ytm_playlist_id")
            conn.execute("COMMIT")
        except BaseException:
            conn.execute("ROLLBACK")
            raise
        finally:
            conn.isolation_level = ""
    finally:
        raw.close()
    return True


def _copy_v03(conn) -> None:  # noqa: ANN001  (a sqlite3 connection)
    import json

    rows = conn.execute(
        "SELECT id, status, match_score, manual_match, ytm_browse_id, ytm_title, ytm_artist, "
        "ytm_year, ytm_type, candidates, in_playlist, updated_at FROM entry"
    ).fetchall()
    for (entry_id, status, score, manual, browse_id, title, artist, year, type_, cands,
         in_playlist, updated_at) in rows:
        verdict = status if status in ("ignored", "kept") else None
        if verdict:
            conn.execute("UPDATE entry SET verdict = ? WHERE id = ?", (verdict, entry_id))
        if status == "pending" or (verdict and not browse_id):
            continue  # nothing matched yet; a pending match is created when needed
        if status == "kept":
            match_status = "matched"  # keeping required a confirmed match
        elif status == "ignored":
            # Ignoring kept the match but not whether it was confirmed; a guess stays a guess.
            confirmed = manual or (score or 0) >= settings.auto_match_threshold
            match_status = "matched" if confirmed else "needs_review"
        else:
            match_status = status
        candidates = [
            {("id" if k == "browse_id" else k): v for k, v in c.items()}
            for c in (json.loads(cands) if cands else [])
        ]
        cur = conn.execute(
            "INSERT INTO entry_match (entry_id, provider, status, score, manual, album_id, title, "
            "artist, year, type, candidates, in_playlist, updated_at) "
            "VALUES (?, 'ytm', ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
            (entry_id, match_status, score, manual, browse_id, title, artist, year, type_,
             json.dumps(candidates), in_playlist, updated_at),
        )
        conn.execute(
            "INSERT INTO entry_track (match_id, position, track_id, item_id) "
            "SELECT ?, position, video_id, set_video_id FROM entry_track_v03 WHERE entry_id = ?",
            (cur.lastrowid, entry_id),
        )
    conn.execute(
        "INSERT INTO list_playlist (list_id, provider, playlist_id) "
        "SELECT id, 'ytm', ytm_playlist_id FROM bestof_list WHERE ytm_playlist_id IS NOT NULL"
    )


def set_engine(engine: Engine) -> None:
    """Used by tests."""
    global _engine
    _engine = engine


@contextmanager
def session_scope() -> Iterator[Session]:
    with Session(get_engine(), expire_on_commit=False) as session:
        yield session


def get_setting(key: str) -> AppSetting | None:
    with session_scope() as s:
        return s.get(AppSetting, key)


def set_setting(key: str, value: str) -> None:
    with session_scope() as s:
        row = s.get(AppSetting, key) or AppSetting(key=key, value=value)
        row.value, row.updated_at = value, utcnow()
        s.add(row)
        s.commit()


def delete_setting(key: str) -> None:
    with session_scope() as s:
        if row := s.get(AppSetting, key):
            s.delete(row)
            s.commit()
