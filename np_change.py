#!/usr/bin/env python3
"""Spectral-shape change detection: did the room's audio become a *different*
song mid-stream, with no silent gap between tracks?

Why this exists: a song caught early with a known duration parks the identify
loop on a long `max(dur - pos, …)` wait (nowplaying.py), so when track A
crossfades straight into track B the panel keeps showing A — its bar advancing on
a synthetic estimate — until A's remaining length elapses (minutes). Silence
detection (np_silence) can't see this: A->B has no quiet gap. This module gives
the cheap, local signal that fires a fresh identify the moment the audio's
spectral *shape* jumps, reusing the same 0.7s mic probe the silence check already
takes (one arecord, two analyses).

It does NOT decide what the new song is — it only says "re-identify now"; the
identify either returns a genuinely new track (the card swaps) or the same one (a
harmless no-op that also re-syncs the progress bar). So a false positive costs a
single shazamio call and zero visible glitch — unlike a silence false positive,
which would wrongly stop a playing song. That asymmetry is the whole reason this
can lean toward firing: we tune the threshold to never *miss* a real change and
accept the occasional extra identify on a dramatic in-song dynamic shift.

Pure (given numpy): turns raw PCM bytes into a feature vector and a yes/no — the
mic read lives in recognizer. numpy is a project dep (np_display uses it) present
on dev + Pi, so this is unit-testable off-hardware like np_silence.

Scale invariance is deliberate: the PCM is normalized to unit RMS before the FFT,
so a song merely getting louder or softer is the *same* shape (distance ~0), not
a change. Only a shift in spectral *content* (timbre) moves the vector.
"""
import math
import sys

import numpy as np

_PCM_RATE = 44100

# Default cosine distance (0=identical shape, ->1=unrelated) above which two
# probes count as a different song, and default consecutive over-threshold probes
# before we act (>=2 so one transient can't trip a swap). These are the fallback
# defaults; the live daemon overrides them from config.toml [detection.change]
# (see np_config). Tune there, not here — calibrate by skipping A->B mid-song and
# watching the distance jump in journalctl with debug.change = true.
CHANGE_DELTA = 0.18
CHANGE_NEEDED = 2

# Log-spaced band edges (Hz) for the coarse spectral envelope. 8 bands from the
# musical low end to where most spectral energy lives — fine enough to separate
# two songs' timbres, coarse enough to ignore pitch wobble within one.
_BAND_EDGES = np.logspace(math.log10(60.0), math.log10(16000.0), 9)

# Below this unit-scale RMS a window is effectively silent: no spectral shape to
# compare (and normalizing would blow up), so features() returns None and the
# change probe skips it. Real stops are the silence path's job, not this one.
_MIN_RMS = 1.0


def _decode(data):
    """S16-LE mono bytes -> float64 numpy array, or None if there are no whole
    samples (empty/None input, or a single torn trailing byte)."""
    if not data:
        return None
    if len(data) % 2:
        data = data[:-1]
    if not data:
        return None
    x = np.frombuffer(data, dtype="<i2").astype(np.float64)
    return x if x.size else None


def features(data, rate=_PCM_RATE):
    """Spectral-shape feature vector for one PCM window, or None.

    None for empty/torn/near-silent input (the caller then skips the change check
    for that probe — never raises into the render loop). Otherwise: remove DC,
    normalize to unit RMS (so loudness drops out), Hann-window, rFFT, sum power
    into log-spaced bands, log-compress, and L2-normalize. The result lives on the
    unit sphere, so distance() is a pure measure of spectral *shape*.
    """
    x = _decode(data)
    if x is None:
        return None
    x = x - x.mean()
    rms = math.sqrt(float(np.mean(x * x)))
    if rms < _MIN_RMS:                      # silent window -> no shape to compare
        return None
    x = x / rms                             # unit RMS: loudness is not a change
    mag = np.abs(np.fft.rfft(x * np.hanning(x.size)))
    freqs = np.fft.rfftfreq(x.size, 1.0 / rate)
    power = mag * mag
    bands = np.empty(len(_BAND_EDGES) - 1)
    for i in range(len(bands)):
        sel = (freqs >= _BAND_EDGES[i]) & (freqs < _BAND_EDGES[i + 1])
        bands[i] = power[sel].sum()
    feat = np.log1p(bands)
    norm = float(np.linalg.norm(feat))
    if norm == 0.0:
        return None
    return feat / norm


def distance(a, b):
    """Cosine distance between two feature vectors: 0.0 identical shape, growing
    toward 1.0 as they diverge. Either being None -> 0.0 (nothing to compare, so
    never report a change). Clamped to [0, 2] against float noise."""
    if a is None or b is None:
        return 0.0
    d = 1.0 - float(np.dot(a, b))           # both unit-norm -> dot is cosine
    return max(0.0, min(2.0, d))


def is_change(dist, threshold=CHANGE_DELTA):
    """True when a distance is strictly past the change `threshold` (boundary is
    not a change, mirroring np_silence.is_silence's inclusive-quiet convention)."""
    return dist > threshold


if __name__ == "__main__":
    # On-Pi calibration: print the live spectral distance of each probe against a
    # fixed reference taken at startup. Let a song play (distance stays low), then
    # skip to another track (distance should jump) to pick config's change delta.
    import recognizer
    secs = float(sys.argv[1]) if len(sys.argv) > 1 else 0.7
    print(f"sampling every {secs}s (delta={CHANGE_DELTA}); Ctrl-C to stop",
          file=sys.stderr)
    ref = None
    try:
        while True:
            feat = features(recognizer.capture_pcm(secs))
            if ref is None:
                ref = feat
                print("reference captured" if ref is not None else "  (silent)")
                continue
            dist = distance(ref, feat)
            tag = "CHANGE" if is_change(dist) else "  same"
            print(f"{tag}  dist={dist:6.3f}")
    except KeyboardInterrupt:
        pass
