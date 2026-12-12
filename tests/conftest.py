import pytest

from app import db, ytm
from app.ytm import FakeYTM


@pytest.fixture
def fake(tmp_path):
    """Fresh SQLite file and an empty FakeYTM for each test."""
    db.set_engine(db.make_engine(f"sqlite:///{tmp_path / 'test.db'}"))
    client = FakeYTM()
    ytm.set_ytm(client)
    yield client
    ytm.set_ytm(None)
    db.set_engine(None)
