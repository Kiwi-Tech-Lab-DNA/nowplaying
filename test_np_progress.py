#!/usr/bin/env python3
"""Tests for the pure timing/format helpers (no PIL/shazamio needed)."""
import np_progress as p


def test_fmt_time_basic():
    assert p.fmt_time(0) == "0:00"
    assert p.fmt_time(5) == "0:05"
    assert p.fmt_time(65) == "1:05"
    assert p.fmt_time(225) == "3:45"
    assert p.fmt_time(600) == "10:00"


def test_fmt_time_rounds_and_floors():
    assert p.fmt_time(64.4) == "1:04"
    assert p.fmt_time(64.6) == "1:05"
    assert p.fmt_time(-3) == "0:00"      # negatives never show


def test_live_position_advances_and_caps():
    assert p.live_position(10, 200, 5) == 15           # offset + elapsed
    assert p.live_position(195, 200, 30) == 200        # capped at duration
    assert p.live_position(0, 200, -1) == 0            # never negative


def test_clamp_duration_valid():
    assert p.clamp_duration(225000) == 225            # 3:45
    assert p.clamp_duration(30000) == 30              # lower bound inclusive
    assert p.clamp_duration(900000) == 900            # upper bound inclusive


def test_clamp_duration_rejects_implausible():
    assert p.clamp_duration(10000) is None            # too short (10s)
    assert p.clamp_duration(1_000_000) is None        # too long (>15m)
    assert p.clamp_duration(None) is None
    assert p.clamp_duration("nope") is None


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
