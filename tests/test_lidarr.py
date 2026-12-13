"""Sending kept albums to Lidarr, against a fake Lidarr behind httpx.MockTransport."""

import itertools
import json

import httpx
import pytest
from fastapi.testclient import TestClient
from sqlmodel import select

from app import lidarr, service
from app.db import session_scope
from app.lidarr import LidarrAPI
from app.main import create_ui_app
from app.models import Entry, EntryLidarr, EntryStatus
from app.service import ServiceError

KEY = "secret"


class FakeLidarr:
    """Just enough of Lidarr's v1 API: a MusicBrainz "catalog" to look up, and a library."""

    def __init__(self):
        self.catalog = []
        self.library = {}  # foreignAlbumId -> album
        self.posted = []
        self.monitored = []
        self.commands = []
        self.requests = []  # paths, to check what's cached
        self.queue = []  # download queue items
        self._ids = itertools.count(1)
        self._artist_ids = {}

    def mb(self, artist, title, year=2025, in_library=False, monitored=False, files=0):
        fid = f"mb-{next(self._ids)}"
        album = {"foreignAlbumId": fid, "title": title, "releaseDate": f"{year}-03-01T00:00:00Z",
                 "albumType": "Album", "artist": {"artistName": artist, "foreignArtistId": f"art-{artist}"}}
        self.catalog.append(album)
        if in_library:
            self.library[fid] = {**album, "id": next(self._ids), "monitored": monitored,
                                 "statistics": {"trackFileCount": files, "trackCount": 10}}
        return fid

    def handler(self, request: httpx.Request) -> httpx.Response:
        if request.headers.get("X-Api-Key") != KEY:
            return httpx.Response(401)
        path, q = request.url.path.removeprefix("/api/v1"), request.url.params
        self.requests.append(path)
        if path == "/system/status":
            return httpx.Response(200, json={"version": "2.9.6"})
        if path == "/rootfolder":
            return httpx.Response(200, json=[{"id": 1, "path": "/music", "defaultQualityProfileId": 2,
                                              "defaultMetadataProfileId": 1}])
        if path == "/qualityprofile":
            return httpx.Response(200, json=[{"id": 1, "name": "Any"}, {"id": 2, "name": "Lossless"}])
        if path == "/metadataprofile":
            return httpx.Response(200, json=[{"id": 1, "name": "Standard"}])
        if path == "/album/lookup":
            term = q["term"].lower()
            if term.startswith("lidarr:"):
                hits = [a for a in self.catalog if a["foreignAlbumId"] == term[7:]]
            else:
                words = {w for w in term.split() if len(w) > 3}
                hits = [a for a in self.catalog
                        if words & set(f"{a['title']} {a['artist']['artistName']}".lower().split())]
            return httpx.Response(200, json=hits)
        if path == "/artist":
            names = dict.fromkeys(a["artist"]["artistName"] for a in self.library.values())
            return httpx.Response(200, json=[{"id": self.artist_id(n), "artistName": n} for n in names])
        if path == "/album" and request.method == "GET" and "artistId" in q:
            return httpx.Response(200, json=[
                a for a in self.library.values()
                if self.artist_id(a["artist"]["artistName"]) == int(q["artistId"])])
        if path == "/queue/details":
            return httpx.Response(200, json=self.queue)
        if path.startswith("/album/") and path[7:].isdigit():
            found = [a for a in self.library.values() if a["id"] == int(path[7:])]
            return httpx.Response(200, json=found[0]) if found else httpx.Response(404)
        if path == "/album" and request.method == "GET":
            found = self.library.get(q["foreignAlbumId"])
            return httpx.Response(200, json=[found] if found else [])
        if path == "/album" and request.method == "POST":
            body = json.loads(request.content)
            self.posted.append(body)
            added = {**body, "id": next(self._ids), "statistics": {"trackFileCount": 0, "trackCount": 10}}
            self.library[body["foreignAlbumId"]] = added
            return httpx.Response(201, json=added)
        if path == "/album/monitor":
            self.monitored.append(json.loads(request.content))
            return httpx.Response(202, json=[])
        if path == "/command":
            self.commands.append(json.loads(request.content))
            return httpx.Response(201, json={"id": 1})
        return httpx.Response(404, json={"message": "NotFound"})

    def artist_id(self, name):
        return self._artist_ids.setdefault(name, 100 + len(self._artist_ids))

    def api(self, key=KEY):
        return LidarrAPI("http://lidarr:8686", key, transport=httpx.MockTransport(self.handler))


@pytest.fixture
def lid(fake):
    server = FakeLidarr()
    lidarr.get_lidarr().connect("lidarr:8686/", KEY, api=server.api())
    return server


def kept_list(rows, keep):
    """A list of (artist, album) rows; the ranks in `keep` are marked kept."""
    lst = service.create_list("https://x/best", "Decibel", "Best",
                              [{"rank": i, "artist": a, "album": t} for i, (a, t) in enumerate(rows, 1)])
    with session_scope() as s:
        for e in s.exec(select(Entry).where(Entry.list_id == lst["id"])).all():
            if e.rank in keep:
                e.verdict = EntryStatus.kept
                s.add(e)
        s.commit()
    return lst["id"], {e["rank"]: e["id"] for e in service.get_list(lst["id"])["entries"]}


ROWS = [("Gojira", "Fortitude"), ("Deafheaven", "Lonely People with Power"),
        ("Obscure Band", "Basement Demo"), ("Ulcerate", "Cutting the Throat of God"),
        ("Spirit Adrift", "Ascension")]


def test_connect(fake):
    server = FakeLidarr()
    with pytest.raises(lidarr.LidarrError, match="API key"):
        lidarr.get_lidarr().connect("http://lidarr:8686", "wrong", api=server.api("wrong"))
    with pytest.raises(ServiceError, match="both"):
        service.connect_lidarr("http://lidarr:8686", " ")
    lidarr.get_lidarr().connect("lidarr:8686/", KEY, api=server.api())
    st = service.lidarr_status()
    assert st == {"connected": True, "url": "http://lidarr:8686", "account": "Lidarr 2.9.6",
                  "root_folder": "/music", "quality_profile_id": 2, "metadata_profile_id": 1,
                  "search": True}
    service.set_lidarr_options("/music", 1, 1, False)
    assert service.lidarr_status()["quality_profile_id"] == 1
    with pytest.raises(ServiceError, match="root folder"):
        service.set_lidarr_options("/nope", 1, 1, True)
    service.disconnect_lidarr()
    assert service.lidarr_status() == {"connected": False, "url": None, "account": None}
    with pytest.raises(ServiceError, match="isn't connected"):
        service.send_to_lidarr(list_id=1)


def test_send_kept_albums(lid):
    gojira = lid.mb("Gojira", "Fortitude", 2021)
    lid.mb("Deafheaven", "Lonely Power")
    ulcerate = lid.mb("Ulcerate", "Cutting the Throat of God", 2024, in_library=True)
    list_id, ids = kept_list(ROWS, keep={1, 2, 3, 4})

    r = service.send_to_lidarr(list_id=list_id)
    assert [e["rank"] for e in r["added"]] == [1]
    assert [e["rank"] for e in r["in_lidarr"]] == [4]
    assert {e["rank"]: e["lidarr"]["status"] for e in r["needs_attention"]} == {
        2: "needs_review", 3: "not_found"}
    assert r["errors"] == [] and r["skipped"] == 0

    body = lid.posted[0]  # only Gojira was added; #5 isn't kept
    assert len(lid.posted) == 1 and body["foreignAlbumId"] == gojira
    assert body["monitored"] is True and body["addOptions"] == {"searchForNewAlbum": True}
    assert body["artist"]["rootFolderPath"] == "/music"
    assert body["artist"]["qualityProfileId"] == 2 and body["artist"]["metadataProfileId"] == 1
    assert body["artist"]["addOptions"]["monitor"] == "none"
    # Ulcerate was already in Lidarr, unmonitored: monitored and searched for, not re-added.
    lib_id = lid.library[ulcerate]["id"]
    assert lid.monitored == [{"albumIds": [lib_id], "monitored": True}]
    assert lid.commands == [{"name": "AlbumSearch", "albumIds": [lib_id]}]

    entries = {e["rank"]: e for e in service.get_list(list_id)["entries"]}
    assert entries[1]["lidarr"]["url"] == f"http://lidarr:8686/album/{gojira}"
    assert entries[2]["lidarr"]["candidates"][0]["title"] == "Lonely Power"
    assert entries[5]["lidarr"] is None

    # Sending again only reports what still needs a choice.
    again = service.send_to_lidarr(list_id=list_id)
    assert again["added"] == [] and again["skipped"] == 4 and len(again["needs_attention"]) == 2
    assert len(lid.posted) == 1

    # The album turns up on MusicBrainz: retry finds it.
    lid.mb("Obscure Band", "Basement Demo")
    retried = service.send_to_lidarr(list_id=list_id, retry=True)
    assert [e["rank"] for e in retried["added"]] == [3]


def test_existing_albums_say_what_is_downloaded(lid):
    lid.mb("Gojira", "Fortitude", in_library=True, monitored=True, files=10)
    partial = lid.mb("Deafheaven", "Lonely People with Power", in_library=True, files=4)
    lid.mb("Ulcerate", "Cutting the Throat of God", in_library=True)
    list_id, ids = kept_list(ROWS, keep={1, 2, 4})
    r = service.send_to_lidarr(list_id=list_id)
    assert {e["rank"]: e["lidarr"]["message"] for e in r["in_lidarr"]} == {
        1: "already downloaded",
        2: "partly downloaded (4 of 10 tracks); searching",
        4: "in Lidarr but not downloaded yet; searching"}
    # A complete album is left alone; the others are searched for.
    assert len(lid.commands) == 2 and lid.commands[0]["albumIds"] == [lid.library[partial]["id"]]


def test_send_one_album_from_its_row(lid):
    lid.mb("Gojira", "Fortitude")
    list_id, ids = kept_list(ROWS, keep={1, 2})
    client = TestClient(create_ui_app())
    page = client.get(f"/lists/{list_id}").text
    assert page.count(">Send to Lidarr</button>") == 2  # kept rows only
    row = client.post(f"/entries/{ids[1]}/lidarr").text
    assert "Sent to Lidarr" in row and ">Send to Lidarr</button>" not in row
    assert [b["foreignAlbumId"] for b in lid.posted] == [lid.catalog[0]["foreignAlbumId"]]
    row = client.post(f"/entries/{ids[3]}/lidarr").text
    assert "only kept albums" in row


def test_library_check_reads_what_lidarr_has(lid):
    lid.mb("Gojira", "Fortitude", in_library=True, monitored=True, files=10)
    lid.mb("Deafheaven", "Lonely People with Power", in_library=True, monitored=True, files=4)
    lid.mb("Ulcerate", "Cutting the Throat of God", in_library=True)
    lid.mb("Ulcerate", "Stare Into Death and Be Still", in_library=True, files=10)
    list_id, ids = kept_list(ROWS, keep={1, 5})
    lib = {rank: service.lidarr_library(ids[rank]) for rank in ids}
    assert lib[1]["state"] == "downloaded" and lib[1]["kept"] is True
    assert lib[1]["url"] == f"http://lidarr:8686/album/{lid.catalog[0]['foreignAlbumId']}"
    assert (lib[2]["state"], lib[2]["files"], lib[2]["tracks"]) == ("partial", 4, 10)
    assert (lib[4]["state"], lib[4]["monitored"]) == ("not_downloaded", False)
    assert (lib[3]["state"], lib[3]["kept"]) == ("absent", False)  # artist not in Lidarr
    assert (lib[5]["state"], lib[5]["kept"]) == ("absent", True)
    # Read-only, and the artist list was read once for all five.
    assert lid.posted == lid.monitored == lid.commands == []
    assert lid.requests.count("/artist") == 1

    client = TestClient(create_ui_app())
    page = client.get(f"/lists/{list_id}").text
    assert f'hx-get="/entries/{ids[1]}/lidarr-library"' in page
    line = client.get(f"/entries/{ids[1]}/lidarr-library").text
    assert "in Lidarr</a> ·" in line and "downloaded" in line
    assert f'id="lidarr-send-{ids[1]}" hx-swap-oob="true"' in line  # hides its Send button
    assert "4 of 10 tracks" in client.get(f"/entries/{ids[2]}/lidarr-library").text
    assert "not in Lidarr" in client.get(f"/entries/{ids[5]}/lidarr-library").text
    assert client.get(f"/entries/{ids[3]}/lidarr-library").text.strip() == ""


def test_following_a_sent_album(lid, monkeypatch):
    fid = lid.mb("Gojira", "Fortitude")
    list_id, ids = kept_list(ROWS, keep={1})
    service.send_to_lidarr(entry_ids=[ids[1]])
    album = lid.library[fid]
    client = TestClient(create_ui_app())

    def line():
        lidarr.get_lidarr().forget_library()
        return client.get(f"/entries/{ids[1]}/lidarr-library?poll=1").text

    # Just sent, nothing grabbed yet: searching, and the line asks again.
    assert service.lidarr_library(ids[1])["state"] == "searching"
    assert "searching" in line() and 'hx-trigger="load delay:15s"' in line()

    lid.queue = [{"albumId": album["id"], "status": "downloading", "trackedDownloadStatus": "ok",
                  "trackedDownloadState": "downloading", "size": 400, "sizeleft": 100}]
    assert "downloading 75%" in line() and "delay:15s" in line()
    lid.queue[0].update(status="completed", trackedDownloadState="importPending")
    assert "importing" in line() and "delay:15s" in line()
    lid.queue[0].update(trackedDownloadState="importBlocked", trackedDownloadStatus="warning",
                        statusMessages=[{"title": "x", "messages": ["No files found are eligible for import"]}])
    failed = line()
    assert "download failed: No files found are eligible for import" in failed
    assert "delay:15s" not in failed and "lidarr-error" in failed  # stops asking

    lid.queue = []
    album["statistics"] = {"trackFileCount": 10, "trackCount": 10}
    done = line()
    assert "in Lidarr</a> · downloaded" in done and "delay:15s" not in done
    assert "lidarr-send" not in done  # a sent row has no Send button to hide

    # Long after sending with nothing found: no more polling.
    album["statistics"] = {"trackFileCount": 0, "trackCount": 10}
    monkeypatch.setattr(service, "SEARCH_GRACE", service.timedelta(0))
    stale = line()
    assert "not downloaded" in stale and "delay:15s" not in stale

    # The list page loads every sent row's line.
    assert f'hx-get="/entries/{ids[1]}/lidarr-library"' in client.get(f"/lists/{list_id}").text


def test_library_check_when_lidarr_is_down(lid, monkeypatch):
    list_id, ids = kept_list(ROWS, keep={1})
    lid.requests.clear()
    monkeypatch.setattr(lid, "handler", lambda req: lid.requests.append(1) or httpx.Response(503))
    lidarr.get_lidarr()._api = lid.api()
    client = TestClient(create_ui_app())
    assert "couldn't check" in client.get(f"/entries/{ids[1]}/lidarr-library").text
    assert "couldn't check" in client.get(f"/entries/{ids[2]}/lidarr-library").text
    assert lid.requests == [1]  # the failure is remembered, not retried per row
    assert client.get(f"/lists/{list_id}").status_code == 200


def test_library_check_needs_lidarr(fake):
    list_id, ids = kept_list(ROWS, keep={1})
    assert service.lidarr_library(ids[1]) is None
    assert "lidarr-library" not in TestClient(create_ui_app()).get(f"/lists/{list_id}").text


def test_pick_a_candidate(lid):
    lonely = lid.mb("Deafheaven", "Lonely Power")
    list_id, ids = kept_list(ROWS, keep={2})
    service.send_to_lidarr(list_id=list_id)
    out = service.pick_lidarr_album(ids[2], lonely)
    assert out["lidarr"]["status"] == "added" and out["lidarr"]["manual"] is True
    assert lid.posted[-1]["foreignAlbumId"] == lonely
    with pytest.raises(ServiceError, match="keep it first"):
        service.pick_lidarr_album(ids[1], lonely)
    with pytest.raises(ServiceError, match="can't find"):
        service.pick_lidarr_album(ids[2], "mb-404")


def test_only_kept_entries_are_sent(lid):
    lid.mb("Gojira", "Fortitude")
    list_id, ids = kept_list(ROWS, keep=set())
    r = service.send_to_lidarr(entry_ids=[ids[1]])
    assert r["errors"] == [{"entry_id": ids[1], "rank": 1, "error": "only kept albums are sent to Lidarr"}]
    assert service.send_to_lidarr(list_id=list_id)["hint"] == "no kept albums in this list yet"
    assert lid.posted == []


def test_lidarr_failure_is_recorded_and_retried(lid, monkeypatch):
    lid.mb("Gojira", "Fortitude")
    list_id, ids = kept_list(ROWS, keep={1})
    monkeypatch.setattr(lid, "handler", lambda req: httpx.Response(500, json={"message": "disk full"}))
    lidarr.get_lidarr()._api = lid.api()
    r = service.send_to_lidarr(list_id=list_id)
    assert r["errors"][0]["error"] == "Lidarr said 500: disk full"
    monkeypatch.undo()
    lidarr.get_lidarr()._api = lid.api()
    assert [e["rank"] for e in service.send_to_lidarr(list_id=list_id)["added"]] == [1]


def test_delete_list_removes_lidarr_records(lid):
    lid.mb("Gojira", "Fortitude")
    list_id, _ = kept_list(ROWS, keep={1})
    service.send_to_lidarr(list_id=list_id)
    service.delete_list(list_id)
    with session_scope() as s:
        assert s.exec(select(EntryLidarr)).all() == []


def test_web_ui(lid):
    lonely = lid.mb("Deafheaven", "Lonely Power")
    lid.mb("Gojira", "Fortitude")
    list_id, ids = kept_list(ROWS, keep={1, 2})
    client = TestClient(create_ui_app())
    assert "Lidarr 2.9.6" in client.get("/setup").text
    page = client.get("/lidarr").text
    assert '<option value="2" selected>Lossless</option>' in page
    assert "Send kept to Lidarr" in client.get(f"/lists/{list_id}").text

    r = client.post(f"/lists/{list_id}/lidarr", follow_redirects=False)
    assert r.status_code == 303 and "1+added+to+Lidarr" in r.headers["location"]
    page = client.get(f"/lists/{list_id}").text
    assert "Lidarr: pick album" in page and "in Lidarr" in page

    row = client.post(f"/entries/{ids[2]}/lidarr", data={"mbid": lonely}).text
    assert "Sent to Lidarr" in row and "in Lidarr" in row

    r = client.post("/lidarr/options", data={"root_folder": "/music", "quality_profile_id": "1",
                                             "metadata_profile_id": "1"}, follow_redirects=False)
    assert "Saved" in r.headers["location"] and service.lidarr_status()["search"] is False
    assert client.get("/api/health").json()["lidarr"] == "saved"
