"""A v0.3 database (one YouTube Music match per entry) converts to per-provider matches."""

import json
import sqlite3
from pathlib import Path

from app import db, service

SCHEMA = (Path(__file__).parent / "legacy_v03_schema.sql").read_text(encoding="utf-8")
NOW = "2025-12-01 00:00:00"


def legacy_db(path, fake):
    ulcerate = fake.add_album("Ulcerate", "Cutting the Throat of God")
    deafheaven = fake.add_album("Deafheaven", "Lonely Power")
    gojira = fake.add_album("Gojira", "Fortitude")
    tracks = [t["videoId"] for t in fake.get_album(ulcerate)["tracks"]]
    fake.playlists["PL1"] = [{"videoId": v, "setVideoId": f"set-{v}"} for v in tracks]

    c = sqlite3.connect(path)
    c.executescript(SCHEMA)
    c.execute("INSERT INTO source VALUES (1, 'Decibel', NULL, NULL, ?)", (NOW,))
    c.execute("INSERT INTO bestof_list VALUES (1, 1, 'Top 40', 2025, 'https://x/top', 'PL1', NULL, ?)",
              (NOW,))
    cands = json.dumps([{"score": 70.0, "browse_id": deafheaven, "title": "Lonely Power",
                         "artist": "Deafheaven", "year": "2025", "type": "Album"}])
    rows = [
        # id, rank, artist, album, status, score, manual, browse_id, title, candidates, in_playlist
        (1, 1, "Ulcerate", "Cutting the Throat of God", "matched", 98.0, 0, ulcerate,
         "Cutting the Throat of God", "[]", 1),
        (2, 2, "Deafheaven", "Lonely People With Power", "ignored", 70.0, 0, deafheaven,
         "Lonely Power", cands, 0),
        (3, 3, "Gojira", "Fortitude", "kept", 99.0, 0, gojira, "Fortitude", "[]", 0),
        (4, 4, "Nobody", "Nothing", "pending", None, 0, None, None, "[]", 0),
    ]
    for (i, rank, artist, album, status, score, manual, bid, title, cand, in_pl) in rows:
        c.execute(
            "INSERT INTO entry VALUES (?, 1, ?, ?, ?, NULL, ?, ?, ?, ?, NULL, ?, ?, '2025', 'Album', "
            "?, ?, NULL, ?)",
            (i, rank, artist, album, status, score, manual, bid, title, artist if bid else None,
             cand, in_pl, NOW),
        )
    for pos, v in enumerate(tracks):
        c.execute("INSERT INTO entry_track VALUES (?, 1, ?, ?, ?)", (pos + 1, pos, v, f"set-{v}"))
    c.commit()
    c.close()
    return ulcerate


def test_v03_database_is_migrated(fake, tmp_path):
    path = tmp_path / "old.db"
    ulcerate = legacy_db(path, fake)
    db.set_engine(db.make_engine(f"sqlite:///{path}"))

    lst = service.get_list(1, provider="ytm")
    assert [e["status"] for e in lst["entries"]] == ["matched", "ignored", "kept", "pending"]
    assert [e["verdict"] for e in lst["entries"]] == [None, "ignored", "kept", None]
    assert lst["playlist_id"] == "PL1"
    assert lst["entries"][0]["in_playlist"] and lst["entries"][0]["match"]["id"] == ulcerate
    assert lst["entries"][1]["candidates"][0]["id"] == lst["entries"][1]["match"]["id"]

    # The ignored entry's 70-point guess stays a guess: un-ignoring makes it a manual accept.
    out = service.set_entry_status(2, "matched", provider="ytm")
    assert out["status"] == "matched" and out["manual_match"]

    # The migrated track rows still drive playlist edits.
    assert service.set_entry_status(1, "ignored", provider="ytm")["tracks_removed"] == 3
    assert fake.playlists["PL1"] == []

    # Running it again is a no-op.
    assert db.migrate_v03(db.get_engine()) is False
