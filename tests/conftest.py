import os
import tempfile

# Keep fastmcp's OAuth state out of the real home dir; must be set before fastmcp is imported.
os.environ["FASTMCP_HOME"] = tempfile.mkdtemp(prefix="playlistr-fastmcp-")

import pytest  # noqa: E402

from app import db, lidarr, plex, providers, spotify, ytm  # noqa: E402
from app.ytm import FakeYTM


@pytest.fixture
def fake(tmp_path):
    """Fresh SQLite file and an empty FakeYTM for each test."""
    db.set_engine(db.make_engine(f"sqlite:///{tmp_path / 'test.db'}"))
    client = FakeYTM()
    ytm.set_ytm(client)
    lidarr.set_lidarr(lidarr.Lidarr())
    spotify._provider = plex._provider = None
    yield client
    ytm.set_ytm(None)
    for key in providers.ORDER:
        providers.set_provider(key, None)
    spotify._provider = plex._provider = None
    db.set_engine(None)
