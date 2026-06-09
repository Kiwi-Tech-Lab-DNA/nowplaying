#!/usr/bin/env python3
"""Tests for np_silence: RMS math + the silence-hold debounce.

Pure (stdlib only) — no mic, no Pi. PCM is synthesized in-process so the RMS of
known signals is checked against hand-computed values.
"""
import math

import np_silence as ns


def _pcm(samples):
    """Pack signed ints into S16-LE bytes (matches arecord -f S16_LE output)."""
    import array
    a = array.array("h", samples)
    if __import__("sys").byteorder == "big":
        a.byteswap()
    return a.tobytes()


def test_rms_of_silence_is_zero():
    assert ns.rms_s16le(_pcm([0] * 100)) == 0.0


def test_rms_empty_and_none_are_zero():
    assert ns.rms_s16le(b"") == 0.0
    assert ns.rms_s16le(None) == 0.0


def test_rms_constant_signal():
    # RMS of a constant amplitude is that amplitude.
    assert abs(ns.rms_s16le(_pcm([1000] * 50)) - 1000.0) < 1e-6


def test_rms_known_mixed_values():
    # rms([3, -4]) = sqrt((9 + 16)/2) = sqrt(12.5)
    assert abs(ns.rms_s16le(_pcm([3, -4])) - math.sqrt(12.5)) < 1e-6


def test_rms_tolerates_torn_trailing_byte():
    # 2 whole samples + 1 stray byte: stray dropped, not a crash.
    data = _pcm([1000, 1000]) + b"\x01"
    assert abs(ns.rms_s16le(data) - 1000.0) < 1e-6


def test_rms_single_torn_byte_is_zero():
    assert ns.rms_s16le(b"\x01") == 0.0


def test_is_silence_threshold():
    assert ns.is_silence(0.0, floor=350)
    assert ns.is_silence(350.0, floor=350)        # boundary counts as silent
    assert not ns.is_silence(350.1, floor=350)
    assert not ns.is_silence(8000.0, floor=350)


def test_needed_samples_rounds_up_to_cover_hold():
    # 9s of hold at a 3s cadence -> 3 probes.
    assert ns.needed_samples(sample_seconds=3, hold_seconds=9) == 3
    # 10s hold at 3s cadence rounds up to 4.
    assert ns.needed_samples(sample_seconds=3, hold_seconds=10) == 4


def test_needed_samples_floor_of_two():
    # One probe can never trip a stop, even if hold <= one cadence.
    assert ns.needed_samples(sample_seconds=3, hold_seconds=3) == 2
    assert ns.needed_samples(sample_seconds=10, hold_seconds=1) == 2
    assert ns.needed_samples(sample_seconds=0, hold_seconds=9) == 2


def test_gate_needs_consecutive_quiets_to_go_silent():
    g = ns.SilenceGate(floor=300, needed=3)
    assert not g.update(10.0)      # 1 quiet
    assert not g.update(10.0)      # 2 quiet
    assert g.update(10.0)          # 3rd consecutive quiet -> silent
    assert g.silent


def test_gate_one_loud_window_resets_the_count():
    g = ns.SilenceGate(floor=300, needed=3)
    g.update(10.0)
    g.update(10.0)
    assert not g.update(5000.0)    # loud -> count resets, not silent
    assert not g.update(10.0)      # counting starts over: 1
    assert not g.update(10.0)      # 2
    assert g.update(10.0)          # 3 -> silent again


def test_gate_un_silences_instantly_on_first_loud():
    g = ns.SilenceGate(floor=300, needed=2)
    g.update(10.0)
    assert g.update(10.0)          # silent
    assert not g.update(5000.0)    # one loud window flips it back immediately
    assert not g.silent


def test_gate_floor_is_inclusive():
    # A level exactly at the floor counts as quiet (matches is_silence).
    g = ns.SilenceGate(floor=300, needed=1)
    assert g.update(300.0)
    assert not g.update(300.1)


def test_gate_needed_clamped_to_at_least_one():
    g = ns.SilenceGate(floor=300, needed=0)
    assert g.update(10.0)          # needed coerced to 1 -> silent on first quiet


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
