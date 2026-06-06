#!/usr/bin/env python3
"""Tests for np_change: spectral-shape features + the change distance.

Synthesizes S16-LE PCM in-process (sine tones), so the feature/distance math is
checked without a mic or a Pi. Uses numpy (a project dep, present on dev + Pi),
unlike np_silence's stdlib-only RMS — an FFT needs it.

The two properties that make the detector safe live here as tests:
  * same song  -> distance ~ 0
  * a song getting louder/softer (same tone, bigger amplitude) -> distance ~ 0
    (scale-invariant: loudness is NOT a song change; only spectral shape is)
  * a different song (different tone) -> distance well over the change threshold
"""
import array
import math
import sys

import numpy as np

import np_change as nc


def _tone(freq, secs=0.7, amp=8000, rate=44100):
    """S16-LE mono PCM bytes of a sine at `freq` Hz, peak amplitude `amp`."""
    n = int(secs * rate)
    samples = [int(amp * math.sin(2 * math.pi * freq * i / rate)) for i in range(n)]
    a = array.array("h", samples)
    if sys.byteorder == "big":
        a.byteswap()
    return a.tobytes()


def test_features_shape_and_unit_norm():
    feat = nc.features(_tone(440))
    assert feat is not None
    assert feat.ndim == 1 and len(feat) >= 4
    assert abs(float(np.linalg.norm(feat)) - 1.0) < 1e-6   # L2-normalized


def test_same_tone_distance_near_zero():
    a = nc.features(_tone(440))
    b = nc.features(_tone(440))
    assert nc.distance(a, b) < 0.01


def test_different_tones_distance_large():
    low = nc.features(_tone(300))
    high = nc.features(_tone(6000))
    assert nc.distance(low, high) > nc.CHANGE_DELTA   # a real change clears the bar


def test_scale_invariance_loudness_is_not_change():
    quiet = nc.features(_tone(440, amp=2000))
    loud = nc.features(_tone(440, amp=16000))
    # Same song 8x louder must read as the *same* shape, not a change.
    assert nc.distance(quiet, loud) < 0.01


def test_empty_and_torn_return_none():
    assert nc.features(b"") is None
    assert nc.features(None) is None
    assert nc.features(b"\x01") is None       # one stray byte -> no whole samples


def test_silence_returns_none():
    # All-zero PCM has no spectral shape (and would divide by ~0) -> None, so the
    # change probe simply skips a silent window (the silence path owns stops).
    assert nc.features(b"\x00" * 4096) is None


def test_distance_with_none_is_zero():
    feat = nc.features(_tone(440))
    assert nc.distance(None, feat) == 0.0
    assert nc.distance(feat, None) == 0.0
    assert nc.distance(None, None) == 0.0


def test_is_change_threshold():
    assert not nc.is_change(0.0, threshold=0.15)
    assert not nc.is_change(0.15, threshold=0.15)   # boundary is NOT a change
    assert nc.is_change(0.1500001, threshold=0.15)
    assert nc.is_change(0.9, threshold=0.15)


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
