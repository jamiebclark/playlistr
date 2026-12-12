"""The JSON API and the HTML UI, both against FakeYTM."""

import pytest
from fastapi.testclient import TestClient

from app import service
from app.main import create_ui_app


@pytest.fixture
def client(fake):
    fake.add_album("Ulcerate", "Cutting the Throat of God")
    fake.add_album("Deafheaven", "Lonely Power")
    fake.add_album("Gojira", "Fortitude")
    return TestClient(create_ui_app())


BODY = {
    "url": "https://www.decibelmagazine.com/top-40-2025",
    "source": "Decibel",
    "title": "Top 40 of 2025",
    "year": 2025,
    "entries": [
        {"rank": 1, "artist": "Ulcerate", "album": "Cutting the Throat of God"},
        {"rank": 2, "artist": "Deafheaven", "album": "Lonely People With Power"},
        {"rank": 3, "artist": "Gojira", "album": "Fortitude"},
    ],
}


def test_api_flow(client):
    assert client.get("/api/health").json()["ok"]
    r = client.post("/api/lists", json=BODY)
    assert r.status_code == 201
    list_id = r.json()["id"]

    r = client.post(f"/api/lists/{list_id}/match")
    assert [e["status"] for e in r.json()["entries"]] == ["matched", "needs_review", "matched"]

    r = client.post(f"/api/lists/{list_id}/playlist")
    assert r.json()["albums_added"] == 2 and r.json()["playlist_url"]

    e2 = client.get(f"/api/lists/{list_id}").json()["entries"][1]
    r = client.post(f"/api/entries/{e2['id']}/status", json={"status": "kept"})
    assert r.status_code == 400 and "only a guess" in r.json()["error"]
    r = client.post(f"/api/entries/{e2['id']}/status", json={"status": "matched"})
    assert r.json()["hint"] == "run build_playlist to add it"
    client.post(f"/api/entries/{e2['id']}/status", json={"status": "kept"})
    assert client.post(f"/api/lists/{list_id}/playlist").json()["albums_added"] == 1

    assert client.get("/api/sources").json()[0]["kept_rate"] == 1.0
    assert len(client.get("/api/lists", params={"year": 2025}).json()) == 1


def test_api_errors(client):
    assert client.get("/api/lists/999").status_code == 404
    client.post("/api/lists", json=BODY)
    r = client.post("/api/lists", json=BODY)
    assert r.status_code == 400 and "list_id=1" in r.json()["error"]
    assert client.post("/api/entries/1/status", json={"status": "bogus"}).status_code == 400
    assert client.post("/api/lists", json={**BODY, "url": "x", "entries": [{"artist": "A"}]}).status_code == 422


def test_ui_pages(client):
    assert "No lists yet" in client.get("/").text
    assert client.get("/lists/new").status_code == 200

    r = client.post("/lists/new", data={
        "url": BODY["url"], "source": "Decibel", "title": "Top 40", "year": "2025",
        "entries_text": "1. Ulcerate - Cutting the Throat of God\n2. Gojira - Fortitude",
    }, follow_redirects=False)
    assert r.status_code == 303
    detail = r.headers["location"].split("?")[0]

    r = client.post(f"{detail}/match")
    assert "Searched 2: 2 matched" in r.text and "b-matched" in r.text
    r = client.post(f"{detail}/build")
    assert "Added 2 albums" in r.text and "music.youtube.com/playlist" in r.text

    for page in ("/", "/sources", "/overlap"):
        assert client.get(page).status_code == 200


def test_ui_form_error_keeps_input(client):
    r = client.post("/lists/new", data={
        "url": "u", "source": "S", "title": "T", "entries_text": "no separator here",
    })
    assert r.status_code == 400
    assert "expected &#39;Artist - Album&#39;" in r.text and "no separator here" in r.text


def test_ui_row_actions(client):
    lst = client.post("/api/lists", json=BODY).json()
    client.post(f"/api/lists/{lst['id']}/match")
    client.post(f"/api/lists/{lst['id']}/playlist")
    e1, e2, _ = client.get(f"/api/lists/{lst['id']}").json()["entries"]

    r = client.post(f"/entries/{e1['id']}/status", data={"status": "ignored"})
    assert r.text.startswith(f'<tr id="entry-{e1["id"]}" class="ignored"')
    assert "Removed 3 tracks" in r.text

    r = client.post(f"/entries/{e2['id']}/status", data={"status": "matched"})
    assert "Update the playlist to add it" in r.text

    r = client.post(f"/entries/{e2['id']}/edit", data={"rank": "abc"})
    assert "row-err" in r.text

    r = client.post(f"/entries/{e1['id']}/rematch", data={"album_id": "nope"})
    assert "row-err" in r.text and "no album nope" in r.text

    src = client.get("/api/sources").json()[0]
    r = client.post(f"/sources/{src['id']}", data={"notes": "solid", "domain": src["domain"]})
    assert "saved" in r.text and 'value="solid"' in r.text


def test_unwritable_data_dir_fails_clearly(tmp_path, monkeypatch):
    import dataclasses

    from app import main

    monkeypatch.setattr(main, "settings", dataclasses.replace(main.settings, data_dir=tmp_path))
    main.check_data_dir()  # writable: fine

    monkeypatch.setattr(main.os, "access", lambda *a: False)
    with pytest.raises(SystemExit, match="isn't writable"):
        main.check_data_dir()


def test_ui_bulk_status(client):
    lst = client.post("/api/lists", json=BODY).json()
    client.post(f"/lists/{lst['id']}/match")
    ids = [e["id"] for e in client.get(f"/api/lists/{lst['id']}").json()["entries"]]

    page = client.get(f"/lists/{lst['id']}").text
    assert 'id="bulk"' in page and page.count('name="entry_ids"') == 3

    r = client.post(f"/lists/{lst['id']}/status", data={"status": "kept", "entry_ids": ids[:2]},
                    follow_redirects=False)
    assert r.status_code == 303 and "Kept" in r.headers["location"]
    assert "%232%3A+its+match+is+only+a+guess" in r.headers["location"]  # "#2: ...", needs_review
    statuses = [e["status"] for e in client.get(f"/api/lists/{lst['id']}").json()["entries"]]
    assert statuses[:2] == ["kept", "needs_review"]

    r = client.post(f"/lists/{lst['id']}/status", data={"status": "kept"}, follow_redirects=False)
    assert "err=" in r.headers["location"]

    r = client.post("/api/entries/status", json={"entry_ids": [ids[2]], "status": "ignored"})
    assert r.json()["updated"][0]["id"] == ids[2]


def test_provider_pages_and_tabs(client):
    from app import providers
    from app.providers import FakeProvider

    spot = FakeProvider("spotify", "Spotify")
    spot.add_album("Gojira", "Fortitude")
    providers.set_provider("spotify", spot)

    assert "Not connected" in client.get("/plex").text
    r = client.post("/plex/connect", data={"url": "", "token": ""}, follow_redirects=True)
    assert "Enter both" in r.text
    assert "SPOTIFY_FAKE=1" in client.get("/spotify").text
    assert {p["key"]: p["connected"] for p in client.get("/api/providers").json()} == {
        "ytm": False, "spotify": True, "plex": False}

    lst = client.post("/api/lists", json=BODY).json()
    page = client.get(f"/lists/{lst['id']}?provider=spotify").text
    assert "Spotify match" in page and 'class="active">Spotify' in page
    assert '"provider": "spotify"' in page  # rows post back to the same provider

    r = client.post(f"/lists/{lst['id']}/match", data={"provider": "spotify"}, follow_redirects=False)
    assert "provider=spotify" in r.headers["location"]
    r = client.post(f"/lists/{lst['id']}/build", data={"provider": "spotify"}, follow_redirects=True)
    assert "Added 1 albums" in r.text and "Spotify playlist" in r.text
    e3 = client.get(f"/api/lists/{lst['id']}", params={"provider": "spotify"}).json()["entries"][2]
    r = client.post(f"/entries/{e3['id']}/status", data={"status": "ignored", "provider": "spotify"})
    assert "Removed 3 tracks" in r.text
    assert client.get("/api/lists/1", params={"provider": "tidal"}).status_code == 400


def test_row_hints_name_buttons_not_tools(client, fake):
    fake.add_album("Gojira", "Fortitude")
    lst = service.create_list("https://x/hints", "Decibel", "Hints",
                              [{"rank": 1, "artist": "Gojira", "album": "Fortitude"}])
    service.match_list(lst["id"])
    entry_id = service.get_list(lst["id"])["entries"][0]["id"]
    row = client.post(f"/entries/{entry_id}/status", data={"status": "kept"}).text
    assert "Update the playlist to add it" in row and "build_playlist" not in row
