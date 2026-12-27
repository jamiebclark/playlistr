import pytest
from sqlmodel import select

from app import service
from app.db import session_scope
from app.models import EntryMatch, EntryTrack
from app.service import ServiceError
from app.ytm import YTMError

URL = "https://www.metalsucks.net/2025/12/best-of-2025"


def seed(fake):
    """Three albums on YTM, plus a near-miss for Deafheaven that should land in needs_review."""
    return {
        "ulcerate": fake.add_album("Ulcerate", "Cutting the Throat of God"),
        "deafheaven": fake.add_album("Deafheaven", "Lonely Power"),
        "gojira": fake.add_album("Gojira", "Fortitude"),
        "spirit": fake.add_album("Spirit Adrift", "Ascension"),
    }


def entries(*rows):
    return [{"rank": r, "artist": a, "album": t} for r, a, t in rows]


def playlist_albums(fake, pid):
    """Album browseIds in playlist order, one per run of consecutive tracks."""
    out = []
    for row in fake.playlists[pid]:
        bid = "MPREb_fake" + row["videoId"][1:].split("_")[0]
        if not out or out[-1] != bid:
            out.append(bid)
    return out


def tracks_of(entry_id, provider="ytm"):
    with session_scope() as s:
        return list(s.exec(
            select(EntryTrack).join(EntryMatch, EntryTrack.match_id == EntryMatch.id)
            .where(EntryMatch.entry_id == entry_id, EntryMatch.provider == provider)
        ).all())


def entry(lst, rank):
    return next(e for e in lst["entries"] if e["rank"] == rank)


def build_three(fake):
    ids = seed(fake)
    lst = service.create_list(
        URL, "MetalSucks", "Best of 2025",
        entries((1, "Ulcerate", "Cutting the Throat of God"), (2, "Gojira", "Fortitude"),
                (3, "Spirit Adrift", "Ascension")),
        year=2025,
    )
    service.match_list(lst["id"])
    service.build_playlist(lst["id"])
    return ids, service.get_list(lst["id"])


def test_create_match_build_in_rank_order(fake):
    ids, lst = build_three(fake)
    assert [e["status"] for e in lst["entries"]] == ["matched"] * 3
    assert playlist_albums(fake, lst["playlist_id"]) == [
        ids["ulcerate"], ids["gojira"], ids["spirit"]
    ]
    for e in lst["entries"]:
        assert e["in_playlist"]
        ts = tracks_of(e["id"])
        assert len(ts) == 3 and all(t.item_id for t in ts)


def test_build_is_idempotent(fake):
    _, lst = build_three(fake)
    before = list(fake.playlists[lst["playlist_id"]])
    again = service.build_playlist(lst["id"])
    assert again["albums_added"] == 0 and again["tracks_added"] == 0
    assert fake.playlists[lst["playlist_id"]] == before


def test_build_after_switching_accounts_makes_a_new_playlist(fake):
    ids, lst = build_three(fake)
    old = lst["playlist_id"]
    fake.account = "someone else"
    again = service.build_playlist(lst["id"])
    assert again["replaced_playlist_id"] == old
    assert again["playlist_id"] != old and again["albums_added"] == 3
    assert playlist_albums(fake, again["playlist_id"]) == [
        ids["ulcerate"], ids["gojira"], ids["spirit"]
    ]
    assert len(fake.playlists[old]) == 9  # the old account's playlist is left alone
    assert all(e["status"] == "matched" for e in service.get_list(lst["id"])["entries"])
    assert "replaced_playlist_id" not in service.build_playlist(lst["id"])


def test_duplicate_url_errors_with_existing_id(fake):
    _, lst = build_three(fake)
    with pytest.raises(ServiceError, match=f"list_id={lst['id']}"):
        service.create_list(URL, "MetalSucks", "again", entries((1, "A", "B")))


def test_bad_rank_is_a_service_error(fake):
    with pytest.raises(ServiceError, match="non-numeric"):
        service.create_list(URL, "X", "T", [{"rank": "1.", "artist": "A", "album": "B"}])


def test_ignore_removes_tracks(fake):
    ids, lst = build_three(fake)
    e = entry(lst, 2)
    out = service.set_entry_status(e["id"], "ignored")
    assert out["tracks_removed"] == 3 and not out["in_playlist"]
    assert playlist_albums(fake, lst["playlist_id"]) == [ids["ulcerate"], ids["spirit"]]
    assert tracks_of(e["id"]) == []
    # A rebuild must not bring it back.
    service.build_playlist(lst["id"])
    assert ids["gojira"] not in playlist_albums(fake, lst["playlist_id"])


def test_unignore_goes_back_in_rank_position(fake):
    ids, lst = build_three(fake)
    e = entry(lst, 2)
    service.set_entry_status(e["id"], "ignored")
    service.set_entry_status(e["id"], "matched")
    service.build_playlist(lst["id"])
    assert playlist_albums(fake, lst["playlist_id"]) == [
        ids["ulcerate"], ids["gojira"], ids["spirit"]
    ]


def test_rematch_swaps_tracks_in_place(fake):
    ids, lst = build_three(fake)
    other = fake.add_album("Gojira", "Magma", year="2016")
    out = service.rematch_entry(entry(lst, 2)["id"], album_id=other)
    assert out["tracks_removed"] == 3 and out["tracks_added"] == 3
    assert out["manual_match"] and out["status"] == "matched"
    assert playlist_albums(fake, lst["playlist_id"]) == [ids["ulcerate"], other, ids["spirit"]]


def test_late_approval_lands_in_rank_position(fake):
    ids = seed(fake)
    lst = service.create_list(
        URL, "MetalSucks", "Best of 2025",
        entries((1, "Ulcerate", "Cutting the Throat of God"),
                (2, "Deafheaven", "Lonely People With Power"), (3, "Gojira", "Fortitude")),
    )
    report = service.match_list(lst["id"])
    assert [e["rank"] for e in report["needs_attention"]] == [2]
    assert entry(report, 2)["status"] == "needs_review"

    service.build_playlist(lst["id"])
    pid = service.get_list(lst["id"])["playlist_id"]
    assert playlist_albums(fake, pid) == [ids["ulcerate"], ids["gojira"]]

    service.set_entry_status(entry(report, 2)["id"], "matched")
    result = service.build_playlist(lst["id"])
    assert result["errors"] == []
    assert playlist_albums(fake, pid) == [ids["ulcerate"], ids["deafheaven"], ids["gojira"]]


def test_reorder_failure_still_records_tracks(fake, monkeypatch):
    ids = seed(fake)
    lst = service.create_list(
        URL, "MetalSucks", "T",
        entries((1, "Deafheaven", "Lonely People With Power"), (2, "Gojira", "Fortitude")),
    )
    service.match_list(lst["id"])
    service.build_playlist(lst["id"])

    def boom(*a, **k):
        raise YTMError("move failed")

    monkeypatch.setattr(fake, "move_tracks", boom)
    e = entry(lst, 1)
    service.set_entry_status(e["id"], "matched")
    result = service.build_playlist(lst["id"])
    assert result["albums_added"] == 1
    assert "rank position" in result["errors"][0]["error"]
    assert all(t.item_id for t in tracks_of(e["id"]))
    # Since it's tracked, ignoring it still cleans it up.
    service.set_entry_status(e["id"], "ignored")
    pid = result["playlist_id"]
    assert playlist_albums(fake, pid) == [ids["gojira"]]


def test_missing_set_video_ids_are_looked_up(fake, monkeypatch):
    """ytmusicapi's add result shape is unverified; a None setVideoId falls back to the playlist."""
    real_add = fake.add_tracks
    monkeypatch.setattr(
        fake, "add_tracks", lambda pid, vids: {v: None for v in real_add(pid, vids)}
    )
    _, lst = build_three(fake)
    for e in lst["entries"]:
        assert all(t.item_id for t in tracks_of(e["id"]))
    service.set_entry_status(entry(lst, 1)["id"], "ignored")
    assert len(fake.playlists[lst["playlist_id"]]) == 6


def test_shared_track_is_not_removed_with_the_other_album(fake):
    a = fake.add_album("Panopticon", "Songs of Hiraeth")
    b = fake.add_album("Panopticon", "Split With Friends")
    shared = fake.get_album(a)["tracks"][0]
    fake.get_album(b)["tracks"].insert(0, dict(shared))
    lst = service.create_list(
        URL, "S", "T",
        entries((1, "Panopticon", "Songs of Hiraeth"), (2, "Panopticon", "Split With Friends")),
    )
    service.match_list(lst["id"])
    service.build_playlist(lst["id"])
    pid = service.get_list(lst["id"])["playlist_id"]

    service.set_entry_status(entry(lst, 2)["id"], "ignored")
    remaining = [r["videoId"] for r in fake.playlists[pid]]
    assert shared["videoId"] in remaining
    assert len(remaining) == 3


def test_ignore_after_tracks_were_removed_by_hand(fake):
    ids, lst = build_three(fake)
    pid = lst["playlist_id"]
    # The user deletes two of Gojira's three tracks in YouTube Music.
    gojira_vids = {t["videoId"] for t in fake.get_album(ids["gojira"])["tracks"]}
    gojira_rows = [r for r in fake.playlists[pid] if r["videoId"] in gojira_vids]
    fake.remove_tracks(pid, gojira_rows[:2])

    out = service.set_entry_status(entry(lst, 2)["id"], "ignored")
    assert out["tracks_removed"] == 1 and not out["in_playlist"]
    assert playlist_albums(fake, pid) == [ids["ulcerate"], ids["spirit"]]


def test_remove_failure_keeps_track_rows(fake, monkeypatch):
    _, lst = build_three(fake)
    e = entry(lst, 1)

    def boom(*a, **k):
        raise YTMError("remove failed")

    monkeypatch.setattr(fake, "remove_tracks", boom)
    with pytest.raises(YTMError):
        service.set_entry_status(e["id"], "ignored")
    assert service.get_list(lst["id"])["entries"][0]["in_playlist"]
    assert len(tracks_of(e["id"])) == 3


def test_match_errors_are_per_entry(fake, monkeypatch):
    seed(fake)
    real_search = fake.search_albums

    def flaky(query, limit=10):
        if "Gojira" in query:
            raise YTMError("rate limited")
        return real_search(query, limit)

    monkeypatch.setattr(fake, "search_albums", flaky)
    lst = service.create_list(
        URL, "S", "T", entries((1, "Ulcerate", "Cutting the Throat of God"), (2, "Gojira", "Fortitude"))
    )
    report = service.match_list(lst["id"])
    assert [x["entry_id"] for x in report["errors"]] == [entry(lst, 2)["id"]]
    assert entry(report, 1)["status"] == "matched"
    assert entry(report, 2)["status"] == "pending"


def test_update_entry(fake):
    _, lst = build_three(fake)
    in_pl = service.update_entry(entry(lst, 1)["id"], album="Cutting the Throat of Gods")
    assert in_pl["status"] == "matched" and "rematch_entry" in in_pl["hint"]

    new = service.add_entries(lst["id"], entries((4, "Wayfarer", "American Gothc")))
    e4 = entry(new, 4)
    service.match_list(lst["id"])
    fixed = service.update_entry(e4["id"], album="American Gothic")
    assert fixed["status"] == "pending"


def test_set_status_requires_match(fake):
    lst = service.create_list(URL, "S", "T", entries((1, "Nobody", "Nothing")))
    service.match_list(lst["id"])
    with pytest.raises(ServiceError, match="no YouTube Music match"):
        service.set_entry_status(entry(lst, 1)["id"], "kept")
    with pytest.raises(ServiceError):
        service.set_entry_status(entry(lst, 1)["id"], "pending")


def test_source_stats_and_overlap(fake):
    ids, lst = build_three(fake)
    service.set_entry_status(entry(lst, 1)["id"], "kept")
    service.set_entry_status(entry(lst, 2)["id"], "ignored")
    service.set_entry_status(entry(lst, 3)["id"], "ignored")

    other = service.create_list(
        "https://www.decibelmagazine.com/top-40-2025", "Decibel", "Top 40",
        entries((1, "Gojira", "Fortitude"), (2, "Ulcerate", "Cutting the Throat of God"),
                (3, "Mystery Band", "Ascension")), year=2025,
    )
    service.match_list(other["id"])

    stats = {s["name"]: s for s in service.list_sources()}
    assert stats["MetalSucks"]["kept_rate"] == 0.33
    assert stats["MetalSucks"]["domain"] == "www.metalsucks.net"
    assert stats["Decibel"]["kept_rate"] is None

    shared = {g["album_id"] for g in service.overlap(min_lists=2)}
    assert shared == {ids["ulcerate"], ids["gojira"]}
    assert [x["source"] for x in service.find_lists(source="decibel")] == ["Decibel"]


def test_bulk_status_keeps_and_ignores_with_per_entry_errors(fake):
    ids, lst = build_three(fake)
    e1, e2, e3 = (entry(lst, r) for r in (1, 2, 3))
    out = service.set_statuses([e1["id"], e3["id"], e1["id"]], "kept")
    assert [u["rank"] for u in out["updated"]] == [1, 3] and not out["errors"]
    assert [entry(service.get_list(lst["id"]), r)["status"] for r in (1, 2, 3)] == [
        "kept", "matched", "kept"]

    out = service.set_statuses([e2["id"], 99999], "ignored")
    assert out["tracks_removed"] == 3
    assert out["errors"] == [{"entry_id": 99999, "rank": None, "error": "entry 99999 not found"}]
    assert playlist_albums(fake, lst["playlist_id"]) == [ids["ulcerate"], ids["spirit"]]

    with pytest.raises(ServiceError, match="no entries"):
        service.set_statuses([], "kept")


def test_keep_refuses_an_unconfirmed_guess(fake):
    seed(fake)
    lst = service.create_list(URL, "MetalSucks", "Best", entries((1, "Deafheaven", "Lonely People With Power")))
    e = service.match_list(lst["id"])["entries"][0]
    assert e["status"] == "needs_review"
    out = service.set_statuses([e["id"]], "kept")
    assert not out["updated"] and out["errors"][0]["rank"] == 1
    assert "only a guess" in out["errors"][0]["error"]
    service.set_entry_status(e["id"], "matched")
    assert service.set_entry_status(e["id"], "kept")["status"] == "kept"
