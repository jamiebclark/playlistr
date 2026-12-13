"""Score YouTube Music album search results against an (artist, album) pair.

Scores are 0-100. Artist and title are scored separately with rapidfuzz, then
combined. A weak artist score caps the total: a perfect title by the wrong band
is the most common bad match for metal lists ("Ascension", "Void", ...).
"""

from __future__ import annotations

import re
import unicodedata
from typing import Any

from rapidfuzz import fuzz

_EDITION_RE = re.compile(
    r"[\(\[][^\)\]]*(deluxe|edition|remaster|bonus|expanded|anniversary|version|explicit)[^\)\]]*[\)\]]",
    re.IGNORECASE,
)
_PUNCT_RE = re.compile(r"[^\w\s]")
_WS_RE = re.compile(r"\s+")
# Letters NFKD leaves alone, common in band names (Mgła, Møl, Ænima).
_TRANSLIT = str.maketrans(
    {"ø": "o", "ł": "l", "đ": "d", "ð": "d", "þ": "th", "æ": "ae", "œ": "oe", "ß": "ss", "ı": "i"}
)


def normalize(text: str, *, strip_editions: bool = False) -> str:
    text = unicodedata.normalize("NFKD", text)
    text = "".join(c for c in text if not unicodedata.combining(c))
    text = text.lower().translate(_TRANSLIT).replace("&", " and ")
    if strip_editions:
        text = _EDITION_RE.sub(" ", text)
    text = _PUNCT_RE.sub(" ", text)
    text = _WS_RE.sub(" ", text).strip()
    if text.startswith("the "):
        text = text[4:]
    return text


def _sim(a: str, b: str) -> float:
    if not a or not b:
        return 0.0
    if a == b:
        return 100.0
    return max(fuzz.token_sort_ratio(a, b), fuzz.ratio(a, b))


def same_artist(a: str, b: str) -> bool:
    """Whether two artist names are the same artist, give or take spelling."""
    return _sim(normalize(a), normalize(b)) >= 90


def candidate_artist_names(result: dict[str, Any]) -> list[str]:
    names = [a.get("name", "") for a in (result.get("artists") or []) if a.get("name")]
    if len(names) > 1:
        names.append(" ".join(names))
    return names


def score_candidate(
    artist: str, album: str, result: dict[str, Any], year_hint: int | None = None
) -> float:
    want_artist = normalize(artist)
    want_album = normalize(album, strip_editions=True)

    artist_score = max(
        (_sim(want_artist, normalize(n)) for n in candidate_artist_names(result)), default=0.0
    )
    title_score = _sim(want_album, normalize(result.get("title") or "", strip_editions=True))

    score = 0.5 * artist_score + 0.5 * title_score
    if artist_score < 70:
        score = min(score, 50.0)
    if title_score < 60:
        score = min(score, 55.0)

    year = _parse_year(result.get("year"))
    if year_hint and year:
        if abs(year - year_hint) <= 1:
            score += 5
        else:
            score -= 10

    if (result.get("type") or "").lower() == "album":
        score += 1  # tie-breaker over singles/EPs with the same name

    return max(0.0, min(100.0, round(score, 1)))


def _parse_year(value: Any) -> int | None:
    if value is None:
        return None
    m = re.search(r"(19|20)\d{2}", str(value))
    return int(m.group(0)) if m else None


def rank_candidates(
    artist: str, album: str, results: list[dict[str, Any]], year_hint: int | None = None
) -> list[tuple[float, dict[str, Any]]]:
    seen: set[str] = set()
    scored: list[tuple[float, dict[str, Any]]] = []
    for r in results:
        bid = r.get("id")
        if not bid or bid in seen:
            continue
        seen.add(bid)
        scored.append((score_candidate(artist, album, r, year_hint), r))
    scored.sort(key=lambda t: t[0], reverse=True)
    return scored
