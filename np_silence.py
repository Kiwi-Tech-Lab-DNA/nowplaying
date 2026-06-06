#!/usr/bin/env python3
"""Pure helpers for silence-triggered stopped-song detection.

Dependency-free (stdlib only) like np_progress/np_idle, so the RMS math and the
"have we heard enough quiet to call it stopped" debounce can be unit-tested on
any machine. The actual mic read lives in recognizer (the audio/IO module); this
module only turns raw PCM bytes into a level and a yes/no decision.

Why silence at all: a song caught early with a known duration parks the loop on
a long `max(dur - pos, …)` wait (nowplaying.py), so a track that actually stops
keeps showing as playing for minutes. Sustained room silence is the one cheap,
speech-proof signal that the music specifically *stopped* (a talking head is not
silent — so this never reintroduces treating speech as music; idle still flips on
recognition misses, not on silence). When the room goes quiet long enough the
daemon stops advancing the bar and re-identifies early.
"""
import array
import math
import os
import sys

# RMS (0..32767 full-scale for S16) below which a sample counts as "silence".
# Calibrated on the BRIO: a stopped room reads ~150-275, the quietest music ~560+
# (typical music 800-1880), so 425 sits centred in that gap. Mic gain varies per
# box, so it stays env-overridable — run `python3 np_silence.py` on a box (prints
# live RMS for music vs quiet) and set NP_SILENCE_RMS between the two.
SILENCE_RMS = float(os.environ.get("NP_SILENCE_RMS", "425"))

SILENCE_SAMPLE_SECONDS = 0.7   # mic window per silence probe (short, cheap)
SILENCE_CHECK_SECONDS = 3      # how often the wait loop probes for silence
SILENCE_HOLD_SECONDS = 9       # sustained quiet before we call the song stopped


def rms_s16le(data):
    """Root-mean-square amplitude of signed 16-bit little-endian mono PCM.

    0.0 for empty/None input. A trailing odd byte (a torn final sample from a
    cut-short capture) is dropped rather than raising — this is best-effort
    plumbing that must never throw into the render loop.
    """
    if not data:
        return 0.0
    if len(data) % 2:
        data = data[:-1]
        if not data:
            return 0.0
    samples = array.array("h")
    samples.frombytes(data)
    if sys.byteorder == "big":           # interpret bytes as little-endian
        samples.byteswap()
    acc = 0
    for s in samples:
        acc += s * s
    return math.sqrt(acc / len(samples))


def is_silence(level, floor=SILENCE_RMS):
    """True when an RMS `level` is at or below the silence `floor`."""
    return level <= floor


def needed_samples(sample_seconds=SILENCE_CHECK_SECONDS,
                   hold_seconds=SILENCE_HOLD_SECONDS):
    """How many consecutive silent probes constitute `hold_seconds` of quiet.

    At least 2, so a single low sample (a between-tracks gap, a quiet beat) can
    never trip a stop on its own — sustained silence is the whole point.
    """
    if sample_seconds <= 0:
        return 2
    return max(2, math.ceil(hold_seconds / sample_seconds))


if __name__ == "__main__":
    # On-Pi calibration: print live RMS so NP_SILENCE_RMS can be set between a
    # measured "music playing" level and a "room quiet" level.
    import recognizer
    secs = float(sys.argv[1]) if len(sys.argv) > 1 else SILENCE_SAMPLE_SECONDS
    print(f"sampling RMS every {secs}s (floor={SILENCE_RMS}); Ctrl-C to stop",
          file=sys.stderr)
    try:
        while True:
            level = rms_s16le(recognizer.capture_pcm(secs))
            tag = "  quiet" if is_silence(level) else "MUSIC"
            print(f"{tag}  rms={level:8.1f}")
    except KeyboardInterrupt:
        pass
