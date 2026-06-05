#!/usr/bin/env python3
"""Pure timing/format helpers for the track-progress feature.

Deliberately dependency-free (no PIL/numpy/shazamio) so the math behind the
progress bar can be unit-tested on any machine and shared by both np_display
(rendering) and nowplaying (animation).
"""

# Plausible song length, in seconds. iTunes occasionally returns previews or
# bogus lengths; anything outside this band is treated as "unknown".
MIN_SECS, MAX_SECS = 30, 900


def fmt_time(secs):
    """Seconds -> 'm:ss' (rounded, never negative)."""
    s = max(0, round(secs or 0))
    return f"{s // 60}:{s % 60:02d}"


def live_position(offset, dur, elapsed):
    """Current playback position: where the match landed (offset) plus the
    wall-clock seconds since, capped at the track length and floored at 0."""
    return max(0.0, min((offset or 0) + (elapsed or 0), dur))


def clamp_duration(ms):
    """Track length in ms -> whole seconds, or None if missing/implausible."""
    if not isinstance(ms, (int, float)):
        return None
    secs = round(ms / 1000)
    return secs if MIN_SECS <= secs <= MAX_SECS else None
