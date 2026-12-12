"""One list on several providers: separate matches and playlists, shared verdicts."""

import pytest

from app import providers, service
from app.providers import FakeProvider
from app.service import ServiceError

URL = "https://www.decibelmagazine.com/top-40-2025"


@pytest.fixture
def spot(fake):
    p = FakeProvider("spotify", "Spotify")
    providers.set_provider("spotify", p)
    return p


@pytest.fixture
def plex(fake):
    p = FakeProvider("plex", "Plex")
    providers.set_provider("plex", p)
    return p


def entry(lst, rank):
    return next(e for e in lst["entries"] if e["rank"] == rank)


def albums_in(p, pid):
    """Album ids in playlist order, one per run of consecutive tracks."""
    owner = {t: a["id"] for a in p.catalog.values() for t in a["track_ids"]}
    out = []
    for row in p.playlists[pid]:
        if not out or out[-1] != owner[row["track_id"]]:
            out.append(owner[row["track_id"]])
    return out


def make_list(fake, spot, plex):
    for p in (spot, plex):
        p.add_album("Ulcerate", "Cutting the Throat of God")
        p.add_album("Gojira", "Fortitude")
    fake.add_album("Ulcerate", "Cutting the Throat of God")
    fake.add_album("Gojira", "Fortitude")
    spot.add_album("Spirit Adrift", "Ascension")  # not on Plex: not in the library
    return service.create_list(URL, "Decibel", "Top 40", [
        {"rank": 1, "artist": "Ulcerate", "album": "Cutting the Throat of God"},
        {"rank": 2, "artist": "Spirit Adrift", "album": "Ascension"},
        {"rank": 3, "artist": "Gojira", "album": "Fortitude"},
    ], year=2025)


def test_matches_and_playlists_are_per_provider(fake, spot, plex):
    lst = make_list(fake, spot, plex)
    on_spotify = service.match_list(lst["id"], provider="spotify")
    assert [e["status"] for e in on_spotify["entries"]] == ["matched"] * 3
    assert entry(on_spotify, 1)["match"]["id"].startswith("spotify-")
    # Matching on Spotify didn't touch the others.
    assert {e["status"] for e in service.get_list(lst["id"], provider="ytm")["entries"]} == {"pending"}

    on_plex = service.match_list(lst["id"], provider="plex")
    assert [e["status"] for e in on_plex["entries"]] == ["matched", "no_match", "matched"]

    built = service.build_playlist(lst["id"], provider="spotify")
    assert built["albums_added"] == 3 and built["provider"] == "spotify"
    pid = built["playlist_id"]
    assert albums_in(spot, pid) == ["spotify-album1", "spotify-album3", "spotify-album2"]

    built = service.build_playlist(lst["id"], provider="plex")
    assert built["albums_added"] == 2
    assert [p["provider"] for p in service.get_list(lst["id"])["playlists"]] == ["spotify", "plex"]
    assert service.build_playlist(lst["id"], provider="ytm")["hint"].startswith("nothing to add")


def test_ignore_removes_from_every_playlist_and_keep_is_shared(fake, spot, plex):
    lst = make_list(fake, spot, plex)
    for key in ("spotify", "plex"):
        service.match_list(lst["id"], provider=key)
        service.build_playlist(lst["id"], provider=key)
    e1 = entry(lst, 1)["id"]

    out = service.set_entry_status(e1, "ignored", provider="spotify")
    assert out["tracks_removed"] == 6  # 3 on Spotify + 3 on Plex
    for key, p in (("spotify", spot), ("plex", plex)):
        l = service.get_list(lst["id"], provider=key)
        assert entry(l, 1)["status"] == "ignored" and not entry(l, 1)["in_playlist"]
        assert len(albums_in(p, l["playlist_id"])) == (2 if key == "spotify" else 1)

    # Un-ignoring on Spotify puts it back there in rank position, and Plex on its next build.
    service.set_entry_status(e1, "matched", provider="spotify")
    service.build_playlist(lst["id"], provider="spotify")
    l = service.get_list(lst["id"], provider="spotify")
    assert albums_in(spot, l["playlist_id"])[0] == entry(l, 1)["match"]["id"]
    assert service.build_playlist(lst["id"], provider="plex")["albums_added"] == 1

    service.set_entry_status(e1, "kept", provider="plex")
    assert entry(service.get_list(lst["id"], provider="spotify"), 1)["status"] == "kept"
    assert [s["kept_rate"] for s in service.list_sources()] == [1.0]


def test_kept_with_a_guess_elsewhere_shows_the_guess(fake, spot):
    spot.add_album("Deafheaven", "Lonely Power")
    fake.add_album("Deafheaven", "Lonely People With Power")
    lst = service.create_list(URL, "D", "T", [
        {"rank": 1, "artist": "Deafheaven", "album": "Lonely People With Power"}])
    e = entry(service.match_list(lst["id"], provider="ytm"), 1)
    service.set_entry_status(e["id"], "kept", provider="ytm")
    on_spotify = entry(service.match_list(lst["id"], provider="spotify"), 1)
    assert on_spotify["status"] == "needs_review" and on_spotify["verdict"] == "kept"
    # A guess isn't added, even for a kept album, until it's accepted.
    assert service.build_playlist(lst["id"], provider="spotify")["albums_added"] == 0
    accepted = service.set_entry_status(e["id"], "matched", provider="spotify")
    assert accepted["manual_match"] and accepted["verdict"] is None


def test_rematch_keeps_the_verdict(fake, spot):
    a = spot.add_album("Gojira", "Fortitude")
    b = spot.add_album("Gojira", "Fortitude (Deluxe)")
    lst = service.create_list(URL, "D", "T", [{"rank": 1, "artist": "Gojira", "album": "Fortitude"}])
    e = entry(service.match_list(lst["id"], provider="spotify"), 1)
    assert e["match"]["id"] == a
    service.set_entry_status(e["id"], "kept", provider="spotify")
    out = service.rematch_entry(e["id"], album_id=b, provider="spotify")
    assert out["status"] == "kept" and out["match"]["id"] == b and out["manual_match"]


def test_update_entry_only_resets_matches_outside_playlists(fake, spot):
    fake.add_album("Gojira", "Fortitude")
    spot.add_album("Gojira", "Fortitude")
    lst = service.create_list(URL, "D", "T", [{"rank": 1, "artist": "Gojira", "album": "Fortitud"}])
    for key in ("ytm", "spotify"):
        service.match_list(lst["id"], provider=key)
    service.set_entry_status(entry(lst, 1)["id"], "matched", provider="ytm")
    service.build_playlist(lst["id"], provider="ytm")
    out = service.update_entry(entry(lst, 1)["id"], album="Fortitude", provider="spotify")
    assert out["status"] == "pending" and "rematch_entry" in out["hint"]
    assert entry(service.get_list(lst["id"], provider="ytm"), 1)["in_playlist"]


def test_provider_choice(fake, spot):
    with pytest.raises(ServiceError, match="unknown provider"):
        service.find_lists(provider="tidal")
    # YTM isn't connected in tests (the fake is swapped in directly), so Spotify is the default.
    assert providers.default_provider() == "spotify"
    assert [p["key"] for p in service.list_providers() if p["default"]] == ["spotify"]
    lst = service.create_list(URL, "D", "T", [{"rank": 1, "artist": "A", "album": "B"}])
    assert lst["provider"] == "spotify"


def test_fake_providers_cannot_be_connected(fake, spot):
    with pytest.raises(ServiceError, match="SPOTIFY_FAKE"):
        service.connect_spotify("?code=x&state=y")


def test_overlap_is_per_provider(fake, spot):
    a = spot.add_album("Gojira", "Fortitude")
    for url in (URL, URL + "/2"):
        lst = service.create_list(url, url[-2:], "T", [{"rank": 1, "artist": "Gojira", "album": "Fortitude"}])
        service.match_list(lst["id"], provider="spotify")
    assert [g["album_id"] for g in service.overlap(provider="spotify")] == [a]
    assert service.overlap(provider="ytm") == []
