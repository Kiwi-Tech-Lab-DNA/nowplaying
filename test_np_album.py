#!/usr/bin/env python3
"""Tests for np_album: parse an iTunes lookup into a tracklist, find the heard
track, and window a long list to fit the screen.

Synthesizes a realistic iTunes Lookup response in-process (the same shape the
keyless itunes.apple.com lookup returns), so the pure logic is checked without a
network call or a Pi — matching np_change/np_silence's in-process style.
"""
import sys

import np_album as na


def _itunes_lookup(n=13, collection_id=1440857781):
    """A collection lookup response: first result is the album, the rest are its
    tracks (deliberately out of order to prove the sort), each shaped like a real
    iTunes 'track' result. Track k has trackId collection_id+k."""
    results = [{
        "wrapperType": "collection",
        "collectionType": "Album",
        "collectionId": collection_id,
        "collectionName": "Random Access Memories",
        "artistName": "Daft Punk",
    }]
    titles = [
        "Give Life Back to Music", "The Game of Love", "Giorgio by Moroder",
        "Within", "Instant Crush (feat. Julian Casablancas)", "Lose Yourself to Dance",
        "Touch (feat. Paul Williams)", "Get Lucky (feat. Pharrell Williams & Nile Rodgers)",
        "Beyond", "Motherboard", "Fragments of Time", "Doin' It Right", "Contact",
    ][:n]
    rows = []
    for i, title in enumerate(titles):
        rows.append({
            "wrapperType": "track",
            "kind": "song",
            "trackId": collection_id + i + 1,
            "trackName": title,
            "collectionId": collection_id,
            "trackNumber": i + 1,
            "discNumber": 1,
            "trackTimeMillis": 200000 + i * 1000,
        })
    rows.reverse()                      # API order is not play order — force a sort
    return {"resultCount": len(rows) + 1, "results": results + rows}


# ---- parse_tracklist ----

def test_parse_keeps_only_tracks_in_play_order():
    tracks = na.parse_tracklist(_itunes_lookup(n=13))
    assert len(tracks) == 13                       # the collection row is dropped
    assert [t["num"] for t in tracks] == list(range(1, 14))   # sorted by number
    assert tracks[7]["title"].startswith("Get Lucky")
    assert tracks[0]["disc"] == 1 and tracks[0]["millis"] == 200000


def test_parse_multidisc_orders_by_disc_then_number():
    j = {"results": [
        {"wrapperType": "track", "trackName": "D2T1", "discNumber": 2,
         "trackNumber": 1, "trackId": 1},
        {"wrapperType": "track", "trackName": "D1T2", "discNumber": 1,
         "trackNumber": 2, "trackId": 2},
        {"wrapperType": "track", "trackName": "D1T1", "discNumber": 1,
         "trackNumber": 1, "trackId": 3},
    ]}
    assert [t["title"] for t in na.parse_tracklist(j)] == ["D1T1", "D1T2", "D2T1"]


def test_parse_empty_and_garbage():
    assert na.parse_tracklist(None) == []
    assert na.parse_tracklist({}) == []
    assert na.parse_tracklist({"results": []}) == []
    assert na.parse_tracklist({"results": [{"wrapperType": "collection"}]}) == []


def test_parse_missing_numbers_do_not_raise():
    j = {"results": [{"wrapperType": "track", "trackName": "X", "trackId": 9}]}
    out = na.parse_tracklist(j)
    assert out == [{"num": None, "disc": None, "title": "X", "millis": None,
                    "track_id": 9}]


# ---- collection_id ----

def test_collection_id():
    assert na.collection_id(_itunes_lookup(collection_id=42)) == 42
    assert na.collection_id({"results": []}) is None
    assert na.collection_id(None) is None
    # a single-song lookup result still carries the collectionId
    song = {"results": [{"wrapperType": "track", "collectionId": 7, "trackId": 1}]}
    assert na.collection_id(song) == 7


# ---- heard_index ----

def test_heard_index_by_track_id_beats_title():
    tracks = na.parse_tracklist(_itunes_lookup())
    # Get Lucky is track 8 (index 7); its trackId is collection_id+8 = 1440857789
    assert na.heard_index(tracks, "literally anything", 1440857789) == 7
    # id given as a string (Shazam apple_id is a str) still matches
    assert na.heard_index(tracks, "x", "1440857789") == 7


def test_heard_index_by_title_prefix_when_feat_differs():
    tracks = na.parse_tracklist(_itunes_lookup())
    # Shazam hands us the short title; iTunes has the '(feat. …)' suffix
    assert na.heard_index(tracks, "Get Lucky") == 7
    assert na.heard_index(tracks, "Within") == 3


def test_heard_index_no_match_returns_none():
    tracks = na.parse_tracklist(_itunes_lookup())
    assert na.heard_index(tracks, "Not On This Album") is None
    assert na.heard_index(tracks, None) is None
    assert na.heard_index([], "Get Lucky") is None
    # a wrong id with no title fallback is a miss, not a false hit
    assert na.heard_index(tracks, "", 99999999) is None


# ---- heard_indices: highlight every heard track, not just one ----

def test_heard_indices_collects_all_heard():
    tracks = na.parse_tracklist(_itunes_lookup())     # ids collection+1..13
    heard = [{"apple_id": 1440857789, "title": "x"},   # Get Lucky -> idx 7 (by id)
             {"apple_id": None, "title": "Within"},     # by title -> idx 3
             {"apple_id": 1440857783, "title": "y"}]    # The Game of Love -> idx 1
    assert na.heard_indices(tracks, heard) == [1, 3, 7]   # sorted, de-duped


def test_heard_indices_dedupes_and_skips_misses():
    tracks = na.parse_tracklist(_itunes_lookup())
    heard = [{"apple_id": None, "title": "Get Lucky"},        # idx 7
             {"apple_id": 1440857789, "title": "Get Lucky"},  # same track -> dup
             {"apple_id": None, "title": "Not On This Album"}]  # miss -> skipped
    assert na.heard_indices(tracks, heard) == [7]


def test_heard_indices_empty():
    tracks = na.parse_tracklist(_itunes_lookup())
    assert na.heard_indices(tracks, []) == []
    assert na.heard_indices(tracks, None) == []


# ---- tracklist_window ----

def test_window_no_truncation_shows_everything():
    assert na.tracklist_window(13, 7, 13) == (0, 13, 0)
    assert na.tracklist_window(5, None, 13) == (0, 5, 0)


def test_window_truncates_from_top_when_heard_fits():
    # heard near the top fits in the first max_rows rows -> window starts at 0
    start, end, more = na.tracklist_window(20, 2, 8)
    assert (start, end, more) == (0, 8, 12)
    assert start <= 2 < end                        # heard visible


def test_window_slides_to_keep_heard_visible():
    for heard in (10, 15, 19):
        start, end, more = na.tracklist_window(20, heard, 8)
        assert start <= heard < end, (heard, start, end)   # always visible
        assert end - start == 8                             # full window
        assert more == 20 - end


def test_window_heard_at_end_anchors_to_bottom():
    start, end, more = na.tracklist_window(20, 19, 8)
    assert (start, end, more) == (12, 20, 0)       # last 8 rows, nothing after


def test_window_no_heard_truncates_from_top():
    assert na.tracklist_window(20, None, 8) == (0, 8, 12)


def test_window_degenerate_inputs():
    assert na.tracklist_window(0, None, 8) == (0, 0, 0)
    assert na.tracklist_window(10, 3, 0) == (0, 0, 0)


if __name__ == "__main__":
    fns = [v for k, v in sorted(globals().items()) if k.startswith("test_")]
    failed = 0
    for fn in fns:
        try:
            fn()
            print(f"  ok  {fn.__name__}")
        except AssertionError as e:
            failed += 1
            print(f"FAIL  {fn.__name__}: {e}")
    print(f"\n{len(fns) - failed}/{len(fns)} passed")
    sys.exit(1 if failed else 0)
