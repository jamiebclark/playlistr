from app.matching import normalize, rank_candidates, score_candidate


def result(artist, title, year="2025", type_="Album", browse_id="b1"):
    return {
        "browseId": browse_id,
        "artists": [{"name": artist}],
        "title": title,
        "year": year,
        "type": type_,
    }


def test_normalize():
    assert normalize("The Ocean") == "ocean"
    assert normalize("Hushed & Grim") == "hushed and grim"
    assert normalize("Ænima") == "aenima"
    assert normalize("Mgła") == normalize("Mgla")
    assert normalize("Møl") == "mol"
    assert normalize("Blåkulla!") == "blakulla"
    assert normalize("Fortitude (Deluxe Edition)", strip_editions=True) == "fortitude"
    assert normalize("Void (Live)", strip_editions=True) == "void live"


def test_exact_match_scores_high():
    assert score_candidate("Gojira", "Fortitude", result("Gojira", "Fortitude")) >= 85


def test_same_title_wrong_artist_is_low():
    assert score_candidate("Gojira", "Ascension", result("Spirit Adrift", "Ascension")) < 60


def test_edition_suffix_does_not_hurt():
    assert score_candidate(
        "Gojira", "Fortitude", result("Gojira", "Fortitude (Deluxe Edition)")
    ) == score_candidate("Gojira", "Fortitude", result("Gojira", "Fortitude"))


def test_year_mismatch_penalizes():
    near = score_candidate("Gojira", "Fortitude", result("Gojira", "Fortitude", "2021"), 2021)
    far = score_candidate("Gojira", "Fortitude", result("Gojira", "Fortitude", "2016"), 2021)
    assert far < near


def test_multi_artist_joined_names():
    r = {"browseId": "b", "title": "Split", "artists": [{"name": "Panopticon"}, {"name": "Waldgefluster"}]}
    assert score_candidate("Panopticon & Waldgefluster", "Split", r) >= 85


def test_rank_candidates_dedupes_and_sorts():
    results = [
        result("Spirit Adrift", "Ascension", browse_id="x"),
        result("Gojira", "Ascension", browse_id="y"),
        result("Gojira", "Ascension", browse_id="y"),
    ]
    ranked = rank_candidates("Gojira", "Ascension", results)
    assert [r["browseId"] for _, r in ranked] == ["y", "x"]
