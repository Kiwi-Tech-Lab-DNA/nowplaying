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
import sys

# Default RMS (0..32767 full-scale for S16) below which a sample counts as
# "silence". Calibrated on the BRIO: a stopped room reads ~150-275. Quiet
# *passages* of a playing song dip well below the average music level (a soft
# bridge in "Today" fell under the old 425 floor), so the floor sits just above
# the stopped-room ceiling — not in the middle of the gap — and leans on a long
# hold (below) to tell a brief quiet bridge from a real stop. This is the
# fallback default; the live daemon overrides it from config.toml
# [detection.silence] (see np_config). Mic gain varies per box — run
# `python3 np_silence.py` (prints live RMS for music vs quiet) and set config's
# silence rms just above the stopped-room level.
SILENCE_RMS = 300.0

SILENCE_SAMPLE_SECONDS = 0.7   # mic window per silence probe (short, cheap)
SILENCE_CHECK_SECONDS = 3      # how often the wait loop probes for silence
SILENCE_HOLD_SECONDS = 15      # sustained quiet before we call the song stopped.
                               # Long on purpose: a real stop is silent forever, a
                               # quiet passage is brief — time tells them apart far
                               # more reliably than level alone (a playing track's
                               # quietest dips measure ~270, indistinguishable from a
                               # stopped room ~150-275). Calibrated on "Today", whose
                               # soft verses stay quiet only ~6s at a time, so 15s
                               # keeps a ~2.5x margin against a false stop.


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


class SilenceGate:
    """Debounced is-silent flag driven by a stream of RMS levels.

    Flips to silent only after `needed` consecutive levels at/below `floor`
    (so one quiet window — a beat gap, a between-tracks pause — never trips it),
    and flips back the instant a level rises above the floor (sound resumes with
    no hold). Pure state machine, stdlib only, so the debounce is unit-tested
    without a mic.

    This is the per-window streaming form of the same idea the daemon's
    stopped-song path expresses with needed_samples()/is_silence() over 3s
    probes; the Display-2 visualizer feeds it one RMS per FFT window (sizing
    `needed` from the hold seconds and the window rate) to decide when the room
    has gone quiet enough to swap the spectrum for a clock.
    """

    def __init__(self, floor=SILENCE_RMS, needed=2):
        self.floor = floor
        self.needed = max(1, needed)
        self._quiet = 0
        self._silent = False

    def update(self, level):
        """Feed the next RMS `level`; return the current debounced is-silent."""
        if is_silence(level, self.floor):
            self._quiet = min(self._quiet + 1, self.needed)
            if self._quiet >= self.needed:
                self._silent = True
        else:
            self._quiet = 0
            self._silent = False
        return self._silent

    @property
    def silent(self):
        return self._silent


if __name__ == "__main__":
    # On-Pi calibration: print live RMS so config's silence rms can be set between a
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
