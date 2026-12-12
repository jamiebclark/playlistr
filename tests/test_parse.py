import pytest

from app.service import ServiceError, parse_entries_text


def test_parse_formats():
    text = """
1. Ulcerate - Cutting the Throat of God
2) Deafheaven – Lonely People With Power (2025)
#3 Panopticon — The Rime of Memory
Kvelertak - Endling
10. Blood Incantation - Absolute Elsewhere - Live at Roadburn
"""
    assert parse_entries_text(text) == [
        {"rank": 1, "artist": "Ulcerate", "album": "Cutting the Throat of God", "year": None},
        {"rank": 2, "artist": "Deafheaven", "album": "Lonely People With Power", "year": 2025},
        {"rank": 3, "artist": "Panopticon", "album": "The Rime of Memory", "year": None},
        {"rank": 4, "artist": "Kvelertak", "album": "Endling", "year": None},
        {"rank": 10, "artist": "Blood Incantation", "album": "Absolute Elsewhere - Live at Roadburn",
         "year": None},
    ]


def test_hyphenated_band_name_is_kept():
    [e] = parse_entries_text("1. Sólstafir - Hin helga kvöl")
    assert e["artist"] == "Sólstafir"
    [e] = parse_entries_text("1. Wolves in the Throne Room - Primordial Arcana")
    assert e["artist"] == "Wolves in the Throne Room"
    [e] = parse_entries_text("5. Year-Of-No-Light - Consolamentum")
    assert e["artist"] == "Year-Of-No-Light"


def test_parse_errors():
    with pytest.raises(ServiceError, match="line 2"):
        parse_entries_text("1. A - B\njust a title")
    with pytest.raises(ServiceError, match="no entries"):
        parse_entries_text("\n  \n")
