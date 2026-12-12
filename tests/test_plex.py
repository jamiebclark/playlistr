"""PlexProvider over a stub of the server calls (PlexServerAPI is a thin wrapper of plexapi)."""

import itertools
from dataclasses import replace
from types import SimpleNamespace

import pytest

from app import plex, providers, service
from app.plex import PlexError, PlexProvider, move_plan


class StubServer:
    """Mimics Plex: playlists hold rows with their own playlistItemIDs, moves go *after* a row."""

    machine_id = "mach1"

    def __init__(self, sections=("Music",)):
        self.sections = list(sections)
        self.library = []
        self.tracks = {}
        self.playlists = {}
        self._ids = itertools.count(100)

    def add_album(self, artist, title, n=3, year=2025, section="Music"):
        key = str(next(self._ids))
        self.library.append({"id": key, "title": title, "artists": [{"name": artist}],
                             "year": str(year), "type": "Album", "section": section})
        self.tracks[key] = [str(next(self._ids)) for _ in range(n)]
        return key

    def name(self):
        return "Basement"

    def music_sections(self, only=None):
        return [SimpleNamespace(title=t) for t in self.sections if not only or t.lower() in only]

    def albums(self, only=None):
        titles = {s.title for s in self.music_sections(only)}
        return [{k: v for k, v in a.items() if k != "section"}
                for a in self.library if a["section"] in titles]

    def album(self, album_id):
        a = next(a for a in self.library if a["id"] == album_id)
        return {**a, "track_ids": list(self.tracks[album_id])}

    def create(self, title, track_ids):
        pid = str(next(self._ids))
        self.playlists[pid] = []
        self.add(pid, track_ids)
        return pid

    def rows(self, pid):
        return [dict(r) for r in self.playlists[pid]]

    def add(self, pid, track_ids):  # Plex itself would happily add duplicates
        for t in track_ids:
            self.playlists[pid].append({"track_id": t, "item_id": f"i{next(self._ids)}"})

    def remove(self, pid, item_id):
        rows = self.playlists[pid]
        if not any(r["item_id"] == item_id for r in rows):
            raise PlexError("404 not found")
        rows[:] = [r for r in rows if r["item_id"] != item_id]

    def move(self, pid, item_id, after):
        rows = self.playlists[pid]
        row = next(r for r in rows if r["item_id"] == item_id)
        rows.remove(row)
        at = 0 if after is None else next(i for i, r in enumerate(rows) if r["item_id"] == after) + 1
        rows.insert(at, row)


@pytest.fixture
def server(fake):
    srv = StubServer()
    prov = PlexProvider()
    prov.connect("http://plex:32400/", "tok", api=srv)
    providers.set_provider("plex", prov)
    return srv


def test_connect_status_and_urls(server):
    st = service.plex_status()
    assert st == {"mode": "saved", "account": "Basement (Music)", "url": "http://plex:32400"}
    url = providers.get_provider("plex").album_url("123")
    assert url.startswith("https://app.plex.tv/desktop/#!/server/mach1/details")
    service.disconnect_plex()
    assert service.plex_status()["mode"] == "missing"


def test_connect_needs_a_music_library(fake):
    srv = StubServer()
    srv.sections = []
    with pytest.raises(PlexError, match="no music library"):
        PlexProvider().connect("http://plex", "tok", api=srv)
    with pytest.raises(PlexError, match="both"):
        PlexProvider().connect("http://plex", " ", api=srv)


def test_search_ranks_the_library_locally(server):
    server.add_album("Gojira", "Fortitude")
    server.add_album("Gojira", "Magma")
    server.add_album("Ulcerate", "Cutting the Throat of God")
    hits = providers.get_provider("plex").search_albums("Gojira Fortitude")
    assert [h["title"] for h in hits[:2]] == ["Fortitude", "Magma"]
    assert all(h["artists"][0]["name"] != "Ulcerate" for h in hits)


def test_full_flow_on_plex(server):
    server.add_album("Ulcerate", "Cutting the Throat of God")
    server.add_album("Gojira", "Fortitude", n=4)
    server.add_album("Spirit Adrift", "Ascension", n=2)
    lst = service.create_list("https://x/top", "Decibel", "Top", [
        {"rank": 1, "artist": "Ulcerate", "album": "Cutting the Throat of God"},
        {"rank": 2, "artist": "Gojira", "album": "Fortitude"},
        {"rank": 3, "artist": "Spirit Adrift", "album": "Ascension"},
        {"rank": 4, "artist": "Wayfarer", "album": "American Gothic"},
    ], provider="plex")
    report = service.match_list(lst["id"], provider="plex")
    assert [e["status"] for e in report["entries"]] == ["matched"] * 3 + ["no_match"]

    gojira = report["entries"][1]["id"]
    service.set_entry_status(gojira, "ignored", provider="plex")
    built = service.build_playlist(lst["id"], provider="plex")
    assert built["albums_added"] == 2 and "/playlist?key=%2Fplaylists%2F" in built["playlist_url"]
    pid = built["playlist_id"]

    service.set_entry_status(gojira, "matched", provider="plex")
    assert service.build_playlist(lst["id"], provider="plex")["errors"] == []
    owner = {t: a for a, ts in server.tracks.items() for t in ts}
    order = [owner[r["track_id"]] for r in server.playlists[pid]]
    ids = [a["id"] for a in server.library]
    assert order == [ids[0]] * 3 + [ids[1]] * 4 + [ids[2]] * 2

    # A row deleted by hand in Plex doesn't stop the rest from being removed.
    server.remove(pid, server.playlists[pid][3]["item_id"])
    assert service.set_entry_status(gojira, "ignored", provider="plex")["tracks_removed"] == 3
    assert [owner[r["track_id"]] for r in server.playlists[pid]] == [ids[0]] * 3 + [ids[2]] * 2


@pytest.mark.parametrize("order,ids,before,expected", [
    (["a", "b", "c", "x", "y"], ["x", "y"], "b", [("x", "a"), ("y", "x")]),
    (["b", "c", "x"], ["x"], "b", [("x", None)]),
])
def test_move_plan(order, ids, before, expected):
    assert move_plan(order, ids, before) == expected


def test_get_plex_honours_fake_flag(monkeypatch, fake):
    import dataclasses

    monkeypatch.setattr(plex, "settings", dataclasses.replace(plex.settings, plex_fake=True))
    plex._provider = None
    assert plex.get_plex().status()["mode"] == "fake"


def test_albums_load_right_after_boot(server, monkeypatch):
    """time.monotonic() counts from boot on Linux, so it can be below the cache lifetime."""
    monkeypatch.setattr(plex.time, "monotonic", lambda: 10.0)
    server.add_album("Gojira", "Fortitude")
    assert [a["title"] for a in providers.get_provider("plex").search_albums("Gojira")] == ["Fortitude"]


def test_choose_libraries(fake):
    srv = StubServer(sections=("Music - Glenna", "Music - Jamie"))
    srv.add_album("Gojira", "Fortitude", section="Music - Glenna")
    srv.add_album("Gojira", "Magma", section="Music - Jamie")
    prov = PlexProvider()
    prov.connect("http://plex", "tok", api=srv)
    providers.set_provider("plex", prov)
    assert service.plex_status()["account"] == "Basement (Music - Glenna, Music - Jamie)"
    assert service.plex_libraries() == [{"title": "Music - Glenna", "selected": True},
                                        {"title": "Music - Jamie", "selected": True}]
    assert {h["title"] for h in prov.search_albums("Gojira")} == {"Fortitude", "Magma"}

    st = service.set_plex_libraries(["Music - Jamie"])
    assert st["account"] == "Basement (Music - Jamie)"
    assert [lib["selected"] for lib in service.plex_libraries()] == [False, True]
    assert [h["title"] for h in prov.search_albums("Gojira")] == ["Magma"]  # cache was reset

    with pytest.raises(service.ServiceError, match="at least one"):
        service.set_plex_libraries([])
    with pytest.raises(service.ServiceError, match="No music library called music - bob"):
        service.set_plex_libraries(["Music - Bob"])

    # Reconnecting to the same server keeps the choice; another server's libraries drop it.
    prov.connect("http://plex", "tok", api=srv)
    assert service.plex_status()["account"] == "Basement (Music - Jamie)"
    prov.connect("http://other", "tok", api=StubServer(sections=("Tunes",)))
    assert service.plex_status()["account"] == "Basement (Tunes)"
    service.disconnect_plex()
    assert plex.get_setting(plex.LIBRARIES_KEY) is None


def test_plex_libraries_env_default(fake, monkeypatch):
    monkeypatch.setattr(plex, "settings", replace(plex.settings, plex_libraries=["music - jamie"]))
    prov = PlexProvider()
    prov.connect("http://plex", "tok", api=StubServer(sections=("Music - Glenna", "Music - Jamie")))
    providers.set_provider("plex", prov)
    assert service.plex_status()["account"] == "Basement (Music - Jamie)"


def test_setup_page_and_plex_libraries_form(server):
    from fastapi.testclient import TestClient

    from app.main import create_ui_app

    client = TestClient(create_ui_app())
    page = client.get("/setup").text
    assert "Basement (Music)" in page and 'href="/plex"' in page
    assert 'href="/setup">Setup</a>' in client.get("/").text
    assert 'name="titles" value="Music"' in client.get("/plex").text
    r = client.post("/plex/libraries", data={"titles": ["Music"]}, follow_redirects=False)
    assert r.status_code == 303 and "Searching" in r.headers["location"]
