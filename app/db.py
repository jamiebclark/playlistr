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

    SQLModel.metadata.create_all(engine)
    return engine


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
