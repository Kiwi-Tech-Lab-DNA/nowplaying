#!/usr/bin/env python3
"""Tests for the pure idle-mode helpers (no PIL/numpy/evdev needed).

remember() maintains the newest-first recent-plays ring the no-music mosaic
draws from; idle_level() is the synthetic 0..1 "breath" for the listening pulse.
Both live in np_idle precisely so they're testable off the Pi, like np_progress.
"""
import np_idle as i


def _info(title, artist="A"):
    return {"title": title, "artist": artist}


def _alb(title, album, artist="A"):
    return {"title": title, "artist": artist, "album": album}


def test_remember_appends_newest_first():
    recent = []
    i.remember(recent, _info("One"), object())
    i.remember(recent, _info("Two"), object())
    assert [r[0]["title"] for r in recent] == ["Two", "One"]


def test_remember_skips_missing_info_or_art():
    recent = []
    i.remember(recent, None, object())          # no info (placeholder round)
    i.remember(recent, _info("X"), None)         # real info but no cover art
    assert recent == []


def test_remember_dedupes_consecutive_same_track():
    recent = []
    i.remember(recent, _info("Loop", "B"), object())
    i.remember(recent, _info("Loop", "B"), object())   # same song, next identify
    assert len(recent) == 1


def test_remember_repeat_moves_to_top_no_duplicate():
    recent = []
    i.remember(recent, _info("A"), object())
    i.remember(recent, _info("B"), object())
    i.remember(recent, _info("A"), object())     # A came round again later
    assert [r[0]["title"] for r in recent] == ["A", "B"]   # moved, not duplicated


def test_remember_same_album_collapses_to_one_tile():
    recent = []
    i.remember(recent, _alb("Track 1", "Kind of Blue"), object())
    i.remember(recent, _alb("Track 2", "Kind of Blue"), object())  # same album
    assert len(recent) == 1
    assert recent[0][0]["title"] == "Track 1"    # keeps first-seen tile (stable cover)


def test_remember_album_returning_moves_to_top():
    recent = []
    i.remember(recent, _alb("a1", "X"), object())
    i.remember(recent, _alb("b1", "Y"), object())
    i.remember(recent, _alb("a2", "X"), object())  # another track off album X
    assert [r[0]["album"] for r in recent] == ["X", "Y"]   # one tile/album, X on top


def test_remember_singles_without_album_still_tile_separately():
    recent = []
    i.remember(recent, _info("Single 1"), object())
    i.remember(recent, _info("Single 2"), object())   # no album -> track identity
    assert len(recent) == 2


def test_remember_accumulates_heard_tracks_per_album():
    # several tracks off one album collapse to one tile but each is recorded on
    # the tile's 'heard' list, so the detail page can highlight all of them.
    recent = []
    i.remember(recent, _alb("Track 1", "Kind of Blue"), object())
    i.remember(recent, _alb("Track 2", "Kind of Blue"), object())
    i.remember(recent, _alb("Track 1", "Kind of Blue"), object())  # re-heard -> no dup
    heard = recent[0][0]["heard"]
    assert [h["title"] for h in heard] == ["Track 1", "Track 2"]    # both, once each


def test_remember_heard_dedupes_by_apple_id():
    recent = []
    a = {"title": "T", "artist": "A", "album": "Alb", "apple_id": "111"}
    b = {"title": "T (Remastered)", "artist": "A", "album": "Alb", "apple_id": "111"}
    i.remember(recent, a, object())
    i.remember(recent, b, object())                # same apple_id -> one heard entry
    assert len(recent[0][0]["heard"]) == 1


def test_remember_caps_to_cap():
    recent = []
    for n in range(20):
        i.remember(recent, _info(f"t{n}"), object(), cap=9)
    assert len(recent) == 9
    assert recent[0][0]["title"] == "t19"        # newest kept
    assert recent[-1][0]["title"] == "t11"       # oldest within the cap


def test_remember_default_cap_is_recent_max():
    recent = []
    for n in range(i.RECENT_MAX + 5):
        i.remember(recent, _info(f"t{n}"), object())
    assert len(recent) == i.RECENT_MAX


def test_idle_level_rest_is_half():
    assert i.idle_level(0, period=3) == 0.5


# ---- mosaic_arts(): drop the now-playing tile when its strip is shown ----

def test_mosaic_arts_returns_all_covers_without_info():
    recent = [(_alb("T1", "Alb1"), "art1"), (_alb("T2", "Alb2"), "art2")]
    assert i.mosaic_arts(recent) == ["art1", "art2"]


def test_mosaic_arts_drops_top_tile_when_it_is_the_now_track():
    # newest tile is the now-playing album → drop it so the strip doesn't dup it.
    recent = [(_alb("T1", "Alb1"), "art1"), (_alb("T2", "Alb2"), "art2")]
    assert i.mosaic_arts(recent, _alb("T1", "Alb1")) == ["art2"]


def test_mosaic_arts_keeps_all_when_now_track_not_on_top():
    # now-playing isn't the newest tile (shouldn't happen in practice, but the
    # guard is by album-key equality on recent[0] only) → mosaic unchanged.
    recent = [(_alb("T1", "Alb1"), "art1"), (_alb("T2", "Alb2"), "art2")]
    assert i.mosaic_arts(recent, _alb("T2", "Alb2")) == ["art1", "art2"]


def test_mosaic_arts_empty_ring():
    assert i.mosaic_arts([], _info("X")) == []


# ---- mosaic_entries(): the (info, art) pairs behind the mosaic, for tile taps ----

def test_mosaic_entries_match_arts_and_carry_info():
    # entries are the same length/order as arts (so a tapped tile N maps to the
    # album under it), but keep the info dict the detail page needs.
    recent = [(_alb("T1", "Alb1"), "art1"), (_alb("T2", "Alb2"), "art2")]
    entries = i.mosaic_entries(recent)
    assert [a for _, a in entries] == i.mosaic_arts(recent)
    assert entries[0][0]["title"] == "T1"


def test_mosaic_entries_drop_aligns_with_arts():
    # when the now-track's top tile is dropped, entries[N] still lines up with the
    # drawn arts[N] — so tile 0 resolves to the second album, not the hidden one.
    recent = [(_alb("T1", "Alb1"), "art1"), (_alb("T2", "Alb2"), "art2")]
    now = _alb("T1", "Alb1")
    entries = i.mosaic_entries(recent, now)
    assert [a for _, a in entries] == i.mosaic_arts(recent, now) == ["art2"]
    assert entries[0][0]["title"] == "T2"


def test_idle_level_swings_full_range():
    p = 4
    assert abs(i.idle_level(p / 4, period=p) - 1.0) < 1e-9     # quarter -> peak
    assert abs(i.idle_level(p * 3 / 4, period=p) - 0.0) < 1e-9  # 3/4 -> trough


def test_idle_level_always_within_unit_interval():
    for k in range(200):
        v = i.idle_level(k * 0.137, period=3)
        assert 0.0 <= v <= 1.0


if __name__ == "__main__":
    import sys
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
