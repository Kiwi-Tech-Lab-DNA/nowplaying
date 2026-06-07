#!/usr/bin/env python3
"""Tests for the pure paging + swipe-gesture helpers (no PIL/numpy/evdev needed).

np_pager windows np_idle's newest-first recent-plays entries into 9-cover pages and
classifies a touch's start->end delta into a swipe direction, so the daemon and
np_display agree on which page is showing and what a drag meant. Pure, so it's
testable off the Pi like np_idle / np_view / np_progress.
"""
import np_pager as p


# ---- page_count ----

def test_page_count_empty_is_one_page():
    assert p.page_count(0) == 1            # still a page 0 (the empty placeholder)


def test_page_count_partial_page_rounds_up():
    assert p.page_count(1) == 1
    assert p.page_count(9) == 1
    assert p.page_count(10) == 2
    assert p.page_count(90) == 10


# ---- clamp_page ----

def test_clamp_page_into_range():
    assert p.clamp_page(0, 90) == 0
    assert p.clamp_page(9, 90) == 9       # last of 10 pages
    assert p.clamp_page(99, 90) == 9      # past the end clamps to the last page
    assert p.clamp_page(-3, 90) == 0      # before the start clamps to 0


def test_clamp_page_shrinking_ring():
    # held page 4, but the ring shrank to one page's worth → snaps back to 0
    assert p.clamp_page(4, 5) == 0


# ---- page_slice ----

def test_page_slice_windows_nine_per_page():
    items = list(range(25))
    assert p.page_slice(items, 0) == list(range(0, 9))
    assert p.page_slice(items, 1) == list(range(9, 18))
    assert p.page_slice(items, 2) == list(range(18, 25))   # short tail, fewer items


def test_page_slice_out_of_range_clamps():
    items = list(range(25))               # 3 pages; page 9 clamps to the last
    assert p.page_slice(items, 9) == list(range(18, 25))


def test_page_slice_empty():
    assert p.page_slice([], 0) == []


# ---- step ----

def test_step_next_advances_one_page():
    assert p.step(0, "next", 90) == 1


def test_step_prev_goes_back_one_page():
    assert p.step(3, "prev", 90) == 2


def test_step_clamps_at_both_ends():
    assert p.step(9, "next", 90) == 9     # already on the last page → stays
    assert p.step(0, "prev", 90) == 0     # already on the first page → stays


# ---- gesture ----

def test_gesture_swipe_left_is_next():
    assert p.gesture(-120, 4) == "next"   # finger moved left → older covers


def test_gesture_swipe_right_is_prev():
    assert p.gesture(120, -4) == "prev"   # finger moved right → newer covers


def test_gesture_small_move_is_a_tap():
    assert p.gesture(-10, 2) is None      # under the threshold → tap, not a swipe


def test_gesture_mostly_vertical_is_a_tap():
    assert p.gesture(-80, -200) is None   # vertical dominates → not a page swipe


def test_gesture_zero_delta_is_a_tap():
    assert p.gesture(0, 0) is None        # a clean tap (down == up)


def test_gesture_threshold_boundary_counts():
    assert p.gesture(-p.SWIPE_MIN_DX, 0) == "next"   # exactly the threshold pages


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
