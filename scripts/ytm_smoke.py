"""One-off check against a real YouTube Music account (SPEC §11's manual smoke test).

    uv run python scripts/ytm_smoke.py [path/to/browser.json] [--keep]

Without a path it uses the login saved on the web UI's YouTube Music page (or DATA_DIR/browser.json).

Creates a private playlist named "playlistr smoke test", runs the app's real flow on it
(match, build, late add into rank position, ignore, rematch) using a throwaway database,
prints what YTM actually returned, and deletes the playlist unless --keep is given.
"""

from __future__ import annotations

import json
import sys
import tempfile
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from sqlmodel import select  # noqa: E402

from app import db, service, ytm  # noqa: E402
from app.models import EntryMatch, EntryTrack  # noqa: E402

ALBUMS = [
    (1, "Gojira", "Fortitude"),
    (2, "Mastodon", "Hushed and Grim"),
    (3, "Deafheaven", "Infinite Granite"),
]
REMATCH_TO = "Gojira Magma"

failures: list[str] = []


def check(ok: bool, what: str) -> None:
    print(("  PASS " if ok else "  FAIL ") + what)
    if not ok:
        failures.append(what)


def album_order(client: ytm.RealYTM, pid: str, lst: dict) -> list[int | None]:
    """Ranks of the albums in playlist order, collapsing consecutive tracks."""
    owner = {}
    for e in service.get_list(lst["id"], provider="ytm")["entries"]:
        with db.session_scope() as s:
            for t in s.exec(
                select(EntryTrack).join(EntryMatch, EntryTrack.match_id == EntryMatch.id)
                .where(EntryMatch.entry_id == e["id"], EntryMatch.provider == "ytm")
            ).all():
                if t.item_id:
                    owner[t.item_id] = e["rank"]
    out: list[int | None] = []
    for row in client.playlist_rows(pid):
        r = owner.get(row["setVideoId"])
        if not out or out[-1] != r:
            out.append(r)
    return out


def main() -> int:
    args = [a for a in sys.argv[1:] if not a.startswith("--")]
    if "--help" in sys.argv:
        print(__doc__)
        return 2
    keep = "--keep" in sys.argv
    # Load the app's login before switching to the throwaway database below.
    client = ytm.RealYTM(args[0]) if args else ytm.get_ytm()
    if not isinstance(client, ytm.RealYTM):
        print("YTM_FAKE=1 is set; this script needs the real YouTube Music.")
        return 2
    print("Logged in as", client.account_name())
    ytm.set_ytm(client)
    db.set_engine(db.make_engine(f"sqlite:///{Path(tempfile.mkdtemp()) / 'smoke.db'}"))

    print("1. Raw add_playlist_items result shape")
    hits = client.search_albums(f"{ALBUMS[0][1]} {ALBUMS[0][2]}")
    check(bool(hits), f"search found {ALBUMS[0][1]} - {ALBUMS[0][2]}")
    if not hits:
        return 1
    vids = ytm.album_video_ids(client.get_album(hits[0]["browseId"]))[:2]
    probe = client.create_playlist("playlistr smoke test (probe)", "temporary", "PRIVATE")
    try:
        raw = client._yt.add_playlist_items(probe, vids, duplicates=True)
        print("  raw:", json.dumps(raw, indent=2)[:1500])
        results = raw.get("playlistEditResults") if isinstance(raw, dict) else None
        check(bool(results) and all(isinstance(r, dict) and r.get("setVideoId") for r in results),
              "playlistEditResults carry videoId + setVideoId (else the app falls back to get_playlist)")
    finally:
        if not keep:
            client._yt.delete_playlist(probe)

    print("2. App flow")
    lst = service.create_list(
        "https://example.invalid/playlistr-smoke", "Smoke", "playlistr smoke test",
        [{"rank": r, "artist": a, "album": t} for r, a, t in ALBUMS],
    )
    report = service.match_list(lst["id"], provider="ytm")
    for e in report["entries"]:
        print(f"  #{e['rank']} {e['artist']} - {e['album']}: {e['status']} {e['match_score']}"
              f" -> {(e['match'] or {}).get('title')} / {(e['match'] or {}).get('artist')}")
    check(not report["errors"], f"match errors: {report['errors']}")
    check(all(e["status"] == "matched" for e in report["entries"]), "all three auto-matched")

    # Hold #2 back so it's added late and has to be moved into place.
    service.set_entry_status(report["entries"][1]["id"], "ignored", provider="ytm")
    built = service.build_playlist(lst["id"], title="playlistr smoke test", provider="ytm")
    pid = built["playlist_id"]
    print("  playlist:", built["playlist_url"])
    check(not built["errors"], f"build errors: {built['errors']}")
    check(album_order(client, pid, lst) == [1, 3], "playlist holds #1, #3")

    service.set_entry_status(report["entries"][1]["id"], "matched", provider="ytm")
    late = service.build_playlist(lst["id"], provider="ytm")
    check(not late["errors"], f"late add errors: {late['errors']}")
    check(album_order(client, pid, lst) == [1, 2, 3], "late-added #2 moved between #1 and #3")

    out = service.set_entry_status(report["entries"][2]["id"], "ignored", provider="ytm")
    check(out["tracks_removed"] > 0 and album_order(client, pid, lst) == [1, 2],
          "ignoring #3 removed its tracks")

    current = (report["entries"][0]["match"] or {}).get("id")
    other = [h for h in client.search_albums(REMATCH_TO) if h.get("browseId") != current]
    check(bool(other), f"search found a different album for {REMATCH_TO!r}")
    if other:
        out = service.rematch_entry(report["entries"][0]["id"], album_id=other[0]["browseId"],
                                    provider="ytm")
        print(f"  rematch #1 -> {out['match']['title']}")
        check(out["tracks_removed"] > 0 and out["tracks_added"] > 0
              and album_order(client, pid, lst) == [1, 2], "rematched #1 swapped in place")

    again = service.build_playlist(lst["id"], provider="ytm")
    check(again["albums_added"] == 0, "re-running build adds nothing")

    if keep:
        print(f"\nKept playlist {built['playlist_url']}")
    else:
        client._yt.delete_playlist(pid)
        print("\nDeleted the test playlist.")
    print("ALL PASSED" if not failures else f"{len(failures)} FAILED")
    return 1 if failures else 0


if __name__ == "__main__":
    sys.exit(main())
