#!/usr/bin/env python3
"""LED-matrix spectrum visualizer — heavy IO half (Display 2).

mic (arecord) -> numpy FFT -> np_viz (pure render) -> HUB75 panel via
hzeller `rpi-rgb-led-matrix`. This is the quarantined-IO counterpart to the
pure, unit-tested np_viz: numpy, the rgbmatrix C-extension, PIL, and ALSA all
live here, so np_viz stays runnable on any machine (the same split as
np_display vs np_progress).

Like recognizer's lazy shazamio import, numpy and rgbmatrix are imported only
when actually used, so this module (and its NP_PNG preview) imports fine on a
host that has neither.

Run:
    python3 np_matrix.py                       # drive the panel from the mic
    NP_PNG=/tmp/viz.png python3 np_matrix.py    # off-Pi: contact sheet of all
                                                # 10 modes from a demo spectrum
    NP_VIZ_MODE=6 NP_PNG=/tmp/viz.png python3 np_matrix.py   # just one mode

The FFT half mirrors the browser AnalyserNode the songid visualizer used: a
Blackman window, magnitude normalised by FFT size, EMA-smoothed by
`smoothing`, then dB-scaled between `min_db`/`max_db` to the 0..1 the shader's
texture carried — so np_viz sees the same spectrum shape it did in the browser.
"""
import json
import os
import subprocess
import sys
import threading
import time

import np_clock
import np_config
import np_control
import np_lyrics
import np_silence
import np_viz

FFT_SIZE = 2048          # matches viz.js; 44.1k/2048 -> ~21Hz bins, 1024 of them
SAMPLE_RATE = 44100


def hz_to_bin(hz):
    """FFT bin index nearest `hz` at our FFT_SIZE/SAMPLE_RATE (~21.5 Hz/bin)."""
    return int(round(hz * FFT_SIZE / SAMPLE_RATE))


# --- spectrum: mic -> 0..1 per-FFT-bin magnitudes (numpy) -------------------

class Spectrum:
    """Streams raw mono PCM from the mic and turns each FFT_SIZE window into a
    0..1 magnitude array shaped like the browser's getByteFrequencyData."""

    def __init__(self, mic, smoothing=0.6, min_db=-100.0, max_db=-30.0, tilt=0.0):
        import numpy as np                       # lazy: host preview needs none
        self.np = np
        self.window = np.blackman(FFT_SIZE)
        self.smoothing = smoothing
        self.min_db, self.max_db = min_db, max_db
        self.smooth = np.zeros(FFT_SIZE // 2 + 1)
        # Spectral tilt: a per-bin magnitude multiplier of +`tilt` dB/octave above
        # 1 kHz (and -tilt below). Music rolls off toward the treble, so even within
        # a capped band the bass dominates; a positive tilt lifts mids/highs onto
        # the panel. 0 = flat (no tilt), the default — tune max_hz first, then this.
        if tilt:
            freqs = np.arange(FFT_SIZE // 2 + 1) * (SAMPLE_RATE / FFT_SIZE)
            octaves = np.log2(np.maximum(freqs, 1.0) / 1000.0)
            self.tilt_gain = 10.0 ** (tilt * octaves / 20.0)
        else:
            self.tilt_gain = None
        # Persistent arecord reading raw little-endian S16 mono to stdout.
        self.proc = subprocess.Popen(
            ["arecord", "-D", mic, "-t", "raw", "-f", "S16_LE",
             "-r", str(SAMPLE_RATE), "-c", "1", "-q"],
            stdout=subprocess.PIPE)
        self._bytes_per_frame = FFT_SIZE * 2     # 16-bit mono
        # RMS (0..32767 S16 full-scale) of the most recent window, for the
        # silence gate that swaps the panel to a clock when the room goes quiet.
        # Same scale as np_silence.rms_s16le so the same config floor applies.
        self.last_rms = 0.0

    def read(self):
        """Next spectrum as a python list of 0..1 magnitudes (bass->treble),
        or None if the mic stream ended."""
        np = self.np
        raw = self.proc.stdout.read(self._bytes_per_frame)
        if len(raw) < self._bytes_per_frame:
            return None
        samples = np.frombuffer(raw, dtype="<i2").astype(np.float32) / 32768.0
        self.last_rms = float(np.sqrt(np.mean(samples * samples))) * 32768.0
        mag = np.abs(np.fft.rfft(samples * self.window)) / FFT_SIZE
        if self.tilt_gain is not None:           # lift mids/highs onto the panel
            mag = mag * self.tilt_gain
        # EMA smoothing in the magnitude domain, like AnalyserNode.
        self.smooth = self.smoothing * self.smooth + (1.0 - self.smoothing) * mag
        with np.errstate(divide="ignore"):
            db = 20.0 * np.log10(self.smooth + 1e-12)
        norm = np.clip((db - self.min_db) / (self.max_db - self.min_db), 0.0, 1.0)
        return norm.tolist()

    def close(self):
        try:
            self.proc.terminate()
        except Exception:
            pass


# --- capture thread: drain the mic regardless of render speed ---------------

class SpectrumReader(threading.Thread):
    """Pumps the mic on its own thread so the render loop never gates capture.

    `arecord` streams PCM at a fixed rate; one FFT_SIZE window is ~46 ms
    (2048/44.1 kHz). If the render loop read the mic inline (as it used to) and a
    frame took longer than that to draw, arecord's buffer overflowed -> repeated
    `overrun!!!` and jumpy output. This thread does nothing but read()+bin into a
    "latest levels" slot at the audio cadence, so the pipe is always drained; the
    render loop samples the slot at its own pace (dropping/repeating frames as
    needed) and overruns can't happen however slow a frame is.

    Gravity lives here too (log_gravity is per-read state): keeping it on the
    audio cadence means bar fall-off stays correct regardless of render FPS.
    """

    def __init__(self, spec, min_bin=1, max_bin=None, debug=False, gate=None):
        super().__init__(daemon=True)
        self.spec = spec
        self.min_bin, self.max_bin = min_bin, max_bin
        self.debug = debug
        # Optional silence gate (np_silence.SilenceGate): fed one RMS per window,
        # it debounces sustained quiet so the render loop can show a clock. None
        # leaves `silent` permanently False (clock feature off).
        self.gate = gate
        self._lock = threading.Lock()
        self._levels = [0.0] * np_viz.AUDIO_SZ
        self._silent = False
        self._ended = False
        self._stop = False
        self._next_dbg = 0.0
        self._rms_max = 0.0      # peak RMS since the last debug print (clock calib)

    def run(self):
        levels = [0.0] * np_viz.AUDIO_SZ
        # The finally guarantees _ended is set however this thread exits — without
        # it an unexpected exception (e.g. an OSError off the mic pipe) would kill
        # the thread silently and the render loop would paint the last levels
        # forever, instead of seeing `ended` and exiting for systemd to restart.
        try:
            while not self._stop:
                freq = self.spec.read()
                if freq is None:                   # mic stream ended/closed
                    return
                levels = np_viz.log_gravity(freq, prev=levels,
                                            min_bin=self.min_bin, max_bin=self.max_bin)
                silent = self.gate.update(self.spec.last_rms) if self.gate else False
                with self._lock:
                    self._levels = levels
                    self._silent = silent
                if self.debug:
                    self._rms_max = max(self._rms_max, self.spec.last_rms)
                    self._log_bands(levels)
        finally:
            with self._lock:
                self._ended = True

    def _log_bands(self, levels):
        """Throttled calibration print (NP_VIZ_DEBUG / [visualizer] debug), watched
        in `journalctl -u nowplaying-viz`:
        - `rms`/`rmsmax` are the current and last-second-peak mic RMS the idle-clock
          gate sees. In a QUIET room, set [visualizer] clock_rms just above `rmsmax`
          (the gate resets on any single window over the floor, so it's the peak —
          not the average — that must clear it); `silent=True` means the clock is up.
        - `low`/`mid`/`high` are the spectrum bands: while music plays, if `high`
          stays near 0 the upper panel is dead — lower max_hz or raise tilt."""
        now = time.monotonic()
        if now < self._next_dbg:
            return
        self._next_dbg = now + 1.0
        lo, mid, hi = np_viz.band_levels(levels)
        floor = self.gate.floor if self.gate else None
        silent = self.gate.silent if self.gate else False
        print(f"viz: rms={self.spec.last_rms:6.0f} rmsmax={self._rms_max:6.0f} "
              f"floor={floor} silent={silent} | low={lo:.2f} mid={mid:.2f} "
              f"high={hi:.2f} peak={max(levels):.2f}")
        self._rms_max = 0.0

    def snapshot(self):
        """(latest levels, stream_ended bool, room_silent bool) for the render
        loop — `room_silent` is the debounced gate state (False if no gate)."""
        with self._lock:
            return self._levels, self._ended, self._silent

    def close(self):
        self._stop = True
        self.spec.close()


# --- vectorized renderer: numpy twin of np_viz.render -----------------------

def _vfract(np, x):
    return x - np.floor(x)


def _vhash(np, x, y):
    return _vfract(np, np.sin(x * 127.1 + y * 311.7) * 43758.5453)


def _vsmoothstep(np, e0, e1, x):
    t = np.clip((x - e0) / (e1 - e0), 0.0, 1.0)
    return t * t * (3.0 - 2.0 * t)


def _vhsv2rgb(np, h, s, v):
    """Vectorized np_viz.hsv2rgb; h may be an array, s/v scalar or array."""
    def chan(n):
        return np.clip(np.abs(((h * 6.0 + n) % 6.0) - 3.0) - 1.0, 0.0, 1.0)
    c = (chan(0.0), chan(4.0), chan(2.0))
    return tuple(v * (1.0 + (ci - 1.0) * s) for ci in c)


def _vaudio_read(np, lv, idx):
    """Vectorized np_viz.audio_read: LINEAR + CLAMP_TO_EDGE sample of lv at idx
    (idx an array in [0,1]); lv is the 1-D processed-spectrum array."""
    n = lv.shape[0]
    if n == 0:
        return np.zeros_like(np.asarray(idx, dtype=float))
    x = np.clip(idx, 0.0, 1.0)
    pos = x * n - 0.5                              # texel centers at (i+0.5)/n
    i0 = np.floor(pos)
    frac = pos - i0
    i0i = i0.astype(np.intp)
    a = lv[np.clip(i0i, 0, n - 1)]
    b = lv[np.clip(i0i + 1, 0, n - 1)]
    return a + (b - a) * frac


def _vseg_dist(np, px, py, ax, ay, bx, by):
    """Vectorized np_viz._seg_dist: distance from each pixel (px,py arrays) to the
    segment (ax,ay)-(bx,by) (scalar endpoints). Same clamped-projection formula as
    the scalar reference, so the wireframe twin matches byte-for-byte."""
    vx, vy = bx - ax, by - ay
    vv = vx * vx + vy * vy
    if vv == 0.0:
        tt = np.zeros_like(px)
    else:
        tt = np.clip((px - ax) * vx + (py - ay) * vy, 0.0, vv) / vv
    qx, qy = ax + tt * vx, ay + tt * vy
    return np.sqrt((px - qx) ** 2 + (py - qy) ** 2)


class _NumpyMath(np_viz.FieldMath):
    """numpy backend for np_viz's field modes (16-35) — the vectorized twin of
    np_viz._ScalarMath. The FieldMath-derived ops (fract/clamp/smoothstep/segdist…)
    are shared; only the primitives below are rebound to whole-array numpy calls.
    So np_viz._field_color renders a full frame in array ops yet stays byte-matched
    to the per-LED scalar reference (test_np_matrix_viz pins it), with the mode's
    visual math living in exactly one place (np_viz)."""

    def __init__(self, np):
        self.np = np

    def sin(self, x):
        return self.np.sin(x)

    def cos(self, x):
        return self.np.cos(x)

    def sqrt(self, x):
        return self.np.sqrt(x)

    def floor(self, x):
        return self.np.floor(x)

    def exp(self, x):
        return self.np.exp(x)

    def abs(self, x):
        return self.np.abs(x)

    def atan2(self, y, x):
        return self.np.arctan2(y, x)

    def minimum(self, a, b):
        return self.np.minimum(a, b)

    def maximum(self, a, b):
        return self.np.maximum(a, b)

    def where(self, c, a, b):
        return self.np.where(c, a, b)

    def hsv(self, h, s, v):
        return _vhsv2rgb(self.np, h, s, v)

    def hash(self, x, y):
        return _vhash(self.np, x, y)

    def audio_read(self, lv, idx):
        return _vaudio_read(self.np, lv, idx)


class VizRenderer:
    """Vectorized numpy twin of np_viz.render for the live-panel hot path.

    np_viz.render loops over every LED in pure Python — fine on a host, too slow
    on a Pi 3 at panel resolution (2048 LEDs x trig/frame). This computes the
    whole w*h*3 frame with numpy array ops, matching np_viz byte-for-byte (modulo
    +-1/255 float rounding). np_viz stays the stdlib-only *reference* the tests
    pin (test_np_viz.py); this is the parallel fast path the perf handoff asked
    for, and equivalence is checked in test_np_matrix_viz.py.

    mode/gain/brightness/art are fixed for a run, so every audio-independent grid
    (cell indices, masks, per-cell hashes, hues) is precomputed once in __init__
    and only the audio-reactive arithmetic runs per frame.
    """

    def __init__(self, mode, gain=1.0, brightness=1.0,
                 art0=np_viz.ART_DEFAULT0, art1=np_viz.ART_DEFAULT1,
                 w=np_viz.WIDTH, h=np_viz.HEIGHT, nstars=np_viz.NSTARS):
        import numpy as np                          # lazy: host preview needs none
        self.np = np
        self.mode = mode
        self.gain = gain
        self.brightness = brightness
        self.art0, self.art1 = art0, art1
        self.w, self.h = w, h
        self.nstars = nstars                        # mode-15 Warp field size (config)
        self._fieldM = _NumpyMath(np)               # numpy backend for modes 16-35
        self._precompute()

    def _precompute(self):
        np = self.np
        v = np_viz
        w, h = self.w, self.h
        COLS, ROWS, FD, M = v.COLS, v.ROWS, v.FINE_DENSITY, v.CELL_MARGIN

        PX, PY = np.meshgrid(np.arange(w), np.arange(h))   # each (h, w)
        X = PX + 0.5
        Y = (h - 1 - PY) + 0.5                             # flip: shader y is up
        self.X, self.Y = X, Y                              # shape modes 12-14 sample these

        cell_w, cell_h = w / COLS, h / ROWS
        self.col = np.floor(X / cell_w).astype(np.intp)
        self.row = np.floor(Y / cell_h).astype(np.intp)
        self.in_range = ((self.col >= 0) & (self.col < COLS) &
                         (self.row >= 0) & (self.row < ROWS))

        fx, fy = _vfract(np, X / cell_w), _vfract(np, Y / cell_h)
        # coarse modes 1-4 and snake (mode 5) share this cell-margin test
        self.cell_margin = ((fx < M) | (fx > 1.0 - M) |
                            (fy < M) | (fy > 1.0 - M))
        self.hue_col = (self.col / (COLS - 1)) * v.HUE_MAX
        self.coarse_idx = (self.col + 0.5) / COLS

        # fine-cell grid (modes 6-10)
        dimx, dimy = COLS * FD, ROWS * FD
        cw, ch = w / dimx, h / dimy
        self.dimx, self.dimy = dimx, dimy
        self.cx = np.floor(X / cw).astype(np.intp)
        self.cy = np.floor(Y / ch).astype(np.intp)
        gx, gy = _vfract(np, X / cw), _vfract(np, Y / ch)
        self.fine_visible = ~((gx < M) | (gx > 1.0 - M) |
                              (gy < M) | (gy > 1.0 - M))

        # mode 11 block grid (blanked-gutter chunky bars; own centered geometry,
        # via np_viz.block_axis so the twin matches the reference exactly)
        ncol, offx, usex, pitch = v.block_axis(w)
        nrow, offy, usey, _ = v.block_axis(h)
        ix = np.floor(X).astype(np.intp)
        iy = np.floor(Y).astype(np.intp)
        lx, ly = ix - offx, iy - offy
        border = (lx < 0) | (lx >= usex) | (ly < 0) | (ly >= usey)
        gutter = (lx % pitch >= v.BLOCK_SIZE) | (ly % pitch >= v.BLOCK_SIZE)
        self.blk_black = border | gutter
        self.blk_ncol, self.blk_nrow = ncol, nrow
        self.blk_brow = np.clip(ly, 0, None) // pitch      # garbage where black-masked
        self.blk_idx = (np.clip(lx, 0, None) // pitch + 0.5) / ncol
        bt = (self.blk_brow / (nrow - 1)) if nrow > 1 else \
            np.zeros_like(self.blk_brow, dtype=float)
        bhue = v.BLOCK_HUE_LO + (v.BLOCK_HUE_HI - v.BLOCK_HUE_LO) * bt
        self.blk_cr, self.blk_cg, self.blk_cb = _vhsv2rgb(np, bhue, 1.0, 1.0)

        # shared all-False mask for the full-panel modes (12-35) — they own every
        # pixel, so `black` never varies; one precomputed array beats a fresh
        # np.zeros per frame in the hot loop.
        self.no_black = np.zeros((h, w), dtype=bool)

        # per-cell static noise/hue used by the fine + snake modes
        cx, cy = self.cx, self.cy
        self.fbin = _vhash(np, cx, cy)
        self.thr = v.EMBER_THRESHOLD * (0.5 + _vhash(np, cx + 7.0, cy + 7.0))
        self.confetti_hue = _vhash(np, cx + 3.0, cy + 3.0)
        self.art_pick = _vhash(np, cx + 11.0, cy + 11.0) < 0.5
        self.col_frac = (cx + 0.5) / dimx
        self.fx2, self.fy2 = cx / dimx, cy / dimy

    def render(self, levels, t=0.0):
        """levels -> packed RGB bytes (w*h*3, row-major top-left), like
        np_viz.render but returning `bytes` ready for Image.frombytes. `t` (seconds)
        drives the time-based shape modes 12-14; ignored by the audio-only modes."""
        np = self.np
        v = np_viz
        g, mode, h, w = self.gain, self.mode, self.h, self.w
        ROWS = v.ROWS
        # the full-panel modes (12-35) take `levels` raw; only the per-cell
        # spectrum modes (1-11) sample the asarray copy, so skip it for the rest
        full_panel = (mode in v.SHAPE_MODES or mode == v.STAR_MODE
                      or mode in v.FIELD_MODES)
        lv = None if full_panel else np.asarray(levels, dtype=float)

        if mode in v.SHAPE_MODES:                           # SCROLLING SHAPES 12-14
            R, G, B = self._render_shapes(np, v, levels, t)
            black = self.no_black                           # shapes own the whole panel

        elif mode == v.STAR_MODE:                           # WARP starfield (15)
            R, G, B = self._render_stars(np, v, levels, t)
            black = self.no_black                           # stars own the whole panel

        elif mode in v.FIELD_MODES:                         # AMBIANCE FIELD (16-35)
            R, G, B = self._render_field(np, v, levels, t)
            black = self.no_black                           # the field owns the whole panel

        elif mode in (1, 2, 3, 4):                          # COARSE BARS
            val = np.clip(_vaudio_read(np, lv, self.coarse_idx) * g, 0.0, 1.0)
            lit_rows = val * ROWS
            lit = self.row < lit_rows
            if mode == 1:                                   # RAINBOW
                cr, cg, cb = _vhsv2rgb(np, self.hue_col, 1.0, 1.0)
            elif mode == 2:                                 # CLASSIC VU
                f = np.clip(self.row / (ROWS - 1), 0.0, 1.0)
                cr, cg, cb = _vhsv2rgb(np, 0.33 + (0.0 - 0.33) * f, 1.0, 1.0)
            elif mode == 3:                                 # MONO
                cr, cg, cb = v.MONO_COLOR
            else:                                           # PEAK DOTS
                top = self.row == (np.ceil(lit_rows) - 1)
                hr, hg, hb = _vhsv2rgb(np, self.hue_col, 1.0, 1.0)
                cr = np.where(top, 1.0, hr * 0.45)
                cg = np.where(top, 1.0, hg * 0.45)
                cb = np.where(top, 1.0, hb * 0.45)
            R, G, B = self._with_base(np, lit, cr, cg, cb, v.EMBER_BASE)
            black = self.cell_margin | ~self.in_range

        elif mode == 5:                                     # SNAKE
            COLS = v.COLS
            sa = _vaudio_read(np, lv, (np.arange(COLS) + 0.5) / COLS)
            slvl = np.clip(sa * g, 0.0, 1.0)
            s_col = (ROWS - 1) * 0.5 + (slvl - v.SNAKE_BASE) * ROWS * v.SNAKE_WEAVE
            col = self.col
            s_h = s_col[col]
            thick = 0.5 + 0.5 * np.abs(s_col[np.minimum(col + 1, COLS - 1)] -
                                       s_col[np.maximum(col - 1, 0)])
            dist = np.abs(self.row - s_h)
            on = dist <= thick
            head_col = int(np.argmax(sa))
            cr, cg, cb = _vhsv2rgb(np, (col / (COLS - 1)) * v.HUE_MAX, 1.0, 1.0)
            R, G, B = self._with_base(np, on, cr, cg, cb, v.EMBER_BASE)
            head = on & (col == head_col) & (dist <= 0.9)
            R, G, B = (np.where(head, 1.0, R), np.where(head, 1.0, G),
                       np.where(head, 1.0, B))
            black = self.cell_margin | ~self.in_range

        elif mode == 11:                                    # BLOCK SPECTRUM
            val = np.clip(_vaudio_read(np, lv, self.blk_idx) * g, 0.0, 1.0)
            lit = self.blk_brow < (val * self.blk_nrow)
            R = np.where(lit, self.blk_cr, 0.0)
            G = np.where(lit, self.blk_cg, 0.0)
            B = np.where(lit, self.blk_cb, 0.0)
            black = self.blk_black | ~self.in_range

        else:                                               # FINE CELLS 6-10
            if mode == 6:                                   # EMBERS
                e = np.clip(_vaudio_read(np, lv, self.fbin) * g, 0.0, 1.0)
                glow = _vsmoothstep(np, self.thr, 1.0, e)
                hot = ((1.0, 0.25, 0.0), (1.0, 0.95, 0.75))
                hr, hg, hb = (a + (b - a) * glow for a, b in zip(*hot))
                R, G, B = (eb + (hc - eb) * glow for eb, hc in
                           zip(v.EMBER_BASE, (hr, hg, hb)))
            elif mode == 7:                                 # CONFETTI
                e = np.clip(_vaudio_read(np, lv, self.fbin) * g, 0.0, 1.0)
                glow = _vsmoothstep(np, v.CONFETTI_THRESHOLD, 1.0, e)
                tr, tg, tb = _vhsv2rgb(np, self.confetti_hue, 1.0, 1.0)
                R, G, B = (eb + (tc - eb) * glow for eb, tc in
                           zip(v.EMBER_BASE, (tr, tg, tb)))
            elif mode == 8:                                 # FINE SPECTRUM
                slit = np.clip(_vaudio_read(np, lv, self.col_frac) * g,
                               0.0, 1.0) * self.dimy
                hr, hg, hb = _vhsv2rgb(np, self.col_frac * v.HUE_MAX, 1.0, 1.0)
                on = self.cy < slit
                R = np.where(on, hr, v.EMBER_BASE[0])
                G = np.where(on, hg, v.EMBER_BASE[1])
                B = np.where(on, hb, v.EMBER_BASE[2])
            elif mode == 9:                                 # PLASMA
                bass = max(0.0, min(1.0, v.audio_read(levels, 0.06) * g))
                lvl = max(0.0, min(1.0, v.audio_read(levels, 0.45) * g))
                hue = _vfract(np, 0.5 + 0.5 * np.sin(
                    self.fx2 * v.PLASMA_SCALE +
                    self.fy2 * v.PLASMA_SCALE * 0.6 + bass * v.PLASMA_FLOW))
                R, G, B = _vhsv2rgb(np, hue, 1.0, 0.35 + 0.65 * lvl)
            else:                                           # 10: ALBUM EMBERS
                e = np.clip(_vaudio_read(np, lv, self.fbin) * g, 0.0, 1.0)
                glow = _vsmoothstep(np, self.thr, 1.0, e)
                R = self._ember_chan(np, glow, self.art0[0], self.art1[0])
                G = self._ember_chan(np, glow, self.art0[1], self.art1[1])
                B = self._ember_chan(np, glow, self.art0[2], self.art1[2])
            black = ~self.fine_visible | ~self.in_range

        R = np.where(black, 0.0, R)
        G = np.where(black, 0.0, G)
        B = np.where(black, 0.0, B)
        frame = np.stack(np.broadcast_arrays(R, G, B), axis=-1) * self.brightness
        return (np.clip(frame, 0.0, 1.0) * 255.0 + 0.5).astype(np.uint8).tobytes()

    def _render_shapes(self, np, v, levels, t):
        """Vectorized twin of np_viz's modes 12-14. The whole shape FIELD (centers,
        radii, colors, rotations, projected wire segments) comes from the shared,
        pure np_viz._shapes — identical Python floats here and in the reference — so
        only the per-pixel compositing is vectorized, and the two match byte-for-byte.
        Slots are sorted far->near; the loop order is fixed so additive float rounding
        agrees with the scalar reference (do NOT reduce over a slot axis)."""
        mode, X, Y = self.mode, self.X, self.Y
        shapes = v._shapes(mode, t, levels, self.gain)
        R = np.zeros_like(X)
        G = np.zeros_like(X)
        B = np.zeros_like(X)
        SLOPE, COS30 = 0.5773502691896257, 0.8660254037844386
        for s in shapes:
            if s.val <= 0.0 or s.r <= 0.0:
                continue
            dx, dy = X - s.cx, Y - s.cy
            if mode == 13:                                  # DRIFT CUBES — painter's
                ax = np.abs(dx)
                edge = s.r - SLOPE * ax
                inside = (ax <= s.r * COS30) & (dy <= edge) & (dy >= -edge)
                top = inside & (dy >= SLOPE * ax)
                fb = np.where(top, v.CUBE_FACES[0],
                              np.where(dx > 0.0, v.CUBE_FACES[2], v.CUBE_FACES[1])) * s.val
                R = np.where(inside, fb * s.col[0], R)      # near (drawn last) wins
                G = np.where(inside, fb * s.col[1], G)
                B = np.where(inside, fb * s.col[2], B)
                continue
            if mode == 12:                                  # GLOW DRIFT — soft blobs
                dr = np.sqrt(dx * dx + dy * dy) / s.r
                wgt = s.val * _vsmoothstep(np, 1.0, 0.0, dr)
            else:                                           # 14 WIRE SPIN — lines
                best = None
                for e in s.segs:
                    d = _vseg_dist(np, dx, dy, *e)
                    best = d if best is None else np.minimum(best, d)
                wgt = s.val * _vsmoothstep(np, v.WIRE_LINE, 0.0, best)
            R = R + wgt * s.col[0]
            G = G + wgt * s.col[1]
            B = B + wgt * s.col[2]
        return R, G, B

    def _render_field(self, np, v, levels, t):
        """Vectorized twin of np_viz's ambiance modes 16-35. There's no per-mode
        code here at all: the visual math lives once in np_viz._field_color, written
        branchlessly against a math backend (np_viz.FieldMath). We hand it the numpy
        backend (self._fieldM) and the precomputed X/Y meshgrid, so the whole frame
        is array ops while the per-LED scalar reference runs the identical source —
        byte-matched by construction (test_np_matrix_viz pins it)."""
        sc = v._field_scalars(levels, self.gain)            # same scalars as the reference
        lv = np.asarray(levels, dtype=float)                # for the per-pixel spectrum modes
        return v._field_color(self._fieldM, self.mode, self.X, self.Y, t, sc, lv)

    def _render_stars(self, np, v, levels, t):
        """Vectorized twin of np_viz's mode 15 (Warp). The whole starfield (head/tail
        endpoints, brightness, cover color) comes from the shared, pure np_viz._stars
        — identical Python floats here and in the reference — so only the per-pixel
        segment distance is vectorized, and the two match byte-for-byte. Stars are
        soft additive segments summed in the fixed far->near order (do NOT reduce over
        a star axis) so float rounding agrees with the scalar reference."""
        X, Y = self.X, self.Y
        stars = v._stars(t, levels, self.gain, self.art0, self.art1, self.nstars)
        R = np.zeros_like(X)
        G = np.zeros_like(X)
        B = np.zeros_like(X)
        for s in stars:
            if s.val <= 0.0:
                continue
            d = _vseg_dist(np, X, Y, s.tx, s.ty, s.hx, s.hy)
            wgt = s.val * _vsmoothstep(np, v.STAR_WIDTH, 0.0, d)
            R = R + wgt * s.col[0]
            G = G + wgt * s.col[1]
            B = B + wgt * s.col[2]
        return R, G, B

    @staticmethod
    def _with_base(np, mask, cr, cg, cb, base):
        """Lit pixels take (cr,cg,cb); the rest glow `base` (EMBER_BASE)."""
        return (np.where(mask, cr, base[0]),
                np.where(mask, cg, base[1]),
                np.where(mask, cb, base[2]))

    def _ember_chan(self, np, glow, a0, a1):
        """Mode 10 one-channel ember: pick art color per cell, glow to hot tip."""
        base = np.where(self.art_pick, a0, a1)
        hot = base + (base + (1.0 - base) * 0.65 - base) * glow   # mix(c, mix(c,1,.65), glow)
        dark = base * 0.05
        return dark + (hot - dark) * glow


# --- Mode 10 "Album Embers": colors from the now-playing cover --------------

# Mirrors np_store's on-disk contract (its MANIFEST), read directly rather than
# importing np_store — that module pulls in PIL at import time, which np_matrix
# keeps lazy so its host preview / equivalence tests run without PIL.
_MANIFEST = "recent.json"


def _cover_state_dir():
    """Read-only resolver for the recent-plays dir the recognizer daemon wrote.

    We can't just call np_store.state_dir(): the daemon runs as a different user,
    so its `~` (and dir creation) differs from the root visualizer's. Instead we
    mirror np_store's candidate order — NP_STATE_DIR, then the /data carve-out (a
    hardened field unit, shared across users), then the XDG dir (the viz unit pins
    HOME to the appliance user so this matches the daemon off-/data) — and return
    the first that actually holds a manifest. None if nothing's been saved yet."""
    env = os.environ.get("NP_STATE_DIR")
    cands = [env] if env else []
    cands += ["/data/now-playing",
              os.path.expanduser("~/.local/share/nowplaying")]
    for d in cands:
        if d and os.path.exists(os.path.join(d, _MANIFEST)):
            return d
    return None


def _newest_cover(state_dir):
    """(path, cover_filename) of the manifest's newest cover (= current track),
    or None if the manifest is empty/unreadable or its cover file is missing."""
    try:
        with open(os.path.join(state_dir, _MANIFEST)) as f:
            items = json.load(f).get("items") or []
    except (OSError, ValueError):
        return None
    cover = items[0].get("cover") if items else None
    if not cover:
        return None
    path = os.path.join(state_dir, cover)
    return (path, cover) if os.path.exists(path) else None


def cover_palette(path):
    """(art0, art1) ember colors for the cover JPEG at `path`.

    Quantizes a small copy of the cover to a handful of dominant colors and lets
    the pure np_viz.ember_palette pick the two vivid, well-separated ones (the
    decision/math lives there, unit-tested; the PIL work lives here)."""
    from PIL import Image
    img = Image.open(path)
    img.load()
    img = img.convert("RGB")
    img.thumbnail((64, 64))
    q = img.quantize(colors=8, method=Image.Quantize.MEDIANCUT)
    pal = q.getpalette() or []
    candidates = []
    for count, idx in (q.getcolors() or []):
        rgb = tuple(c / 255.0 for c in pal[idx * 3:idx * 3 + 3])
        if len(rgb) == 3:
            candidates.append((count, rgb))
    return np_viz.ember_palette(candidates)


class CoverPalette:
    """Keeps Mode 10's ember colors in step with the now-playing track's cover.

    The recognizer daemon mirrors its recent-plays ring to disk (np_store); the
    newest entry is the current track. This polls that manifest — throttled, since
    the track turns over on the order of minutes, not frames — and when the newest
    cover changes, extracts two colors and pushes them onto the live renderer
    (whose art0/art1 are read per frame, so no re-precompute is needed). All
    best-effort: a missing state dir or unreadable cover just leaves the previous
    palette (initially np_viz's default fire embers) untouched."""

    POLL_SECONDS = 2.0

    def __init__(self, renderer):
        self.renderer = renderer
        self._last_cover = None
        self._next_poll = 0.0

    def maybe_update(self, now):
        if now < self._next_poll:
            return
        self._next_poll = now + self.POLL_SECONDS
        d = _cover_state_dir()
        found = _newest_cover(d) if d else None
        if not found or found[1] == self._last_cover:
            return
        path, cover = found
        try:
            self.renderer.art0, self.renderer.art1 = cover_palette(path)
        except Exception as e:                  # unreadable/corrupt cover -> keep last
            print("album embers: palette read failed:", e)
            return
        self._last_cover = cover
        print(f"album embers: {cover} -> {self.renderer.art0}, {self.renderer.art1}")


# --- live runtime controls: mode / brightness / mic-sensitivity -------------

def _control_state_dir():
    """Where to read the daemon's viz control file (np_control): NP_STATE_DIR, then
    the /data carve-out, then the XDG dir — the first that *exists*. Mirrors
    _cover_state_dir's candidate order (and the daemon's np_store.state_dir, which
    creates the XDG dir), but keyed on the directory existing rather than a
    manifest, since the control file may not be written until the user first taps.
    Re-resolved each poll, so it picks up the dir the moment the daemon makes it."""
    env = os.environ.get("NP_STATE_DIR")
    cands = [env] if env else []
    cands += ["/data/now-playing",
              os.path.expanduser("~/.local/share/nowplaying")]
    for d in cands:
        if d and os.path.isdir(d):
            return d
    return None


class VizControls:
    """Applies the daemon's live mode/brightness/sensitivity changes to the running
    panel, the read-side twin of nowplaying's controls page.

    The daemon (Display 1's touch UI) writes an np_control file; this polls it —
    throttled, but faster than CoverPalette since it's reacting to a human tap — and
    on a change applies it the cheapest way:
    - gain / brightness: set on the live renderer (it reads both per frame), instant;
    - mode: rebuild the VizRenderer (it only re-precomputes static grids) and
      attach a fresh Mode-10 CoverPalette or drop it.
    maybe_apply returns the (possibly new) renderer + cover so the loop swaps them.
    `forced_mode` (NP_VIZ_MODE) pins the mode so a manual/debug run ignores the file."""

    POLL_SECONDS = 0.4

    def __init__(self, state, w, h, forced_mode=None, nstars=np_viz.NSTARS,
                 lyrics_fallback=np_viz.MODE_DEFAULT):
        self.applied = dict(state)
        self.w, self.h = w, h
        self.forced_mode = forced_mode
        self.nstars = nstars                       # config-only; preserved on rebuild
        self.lyrics_fallback = lyrics_fallback     # spectrum shown when no lyrics
        self._next_poll = 0.0

    def render_mode(self, mode):
        """The mode the VizRenderer is actually built for. LYRICS_MODE has no
        spectrum of its own, so the renderer is built for the lyrics fallback
        (shown when the track has no synced lyrics); every other mode is itself."""
        return self.lyrics_fallback if mode == np_control.LYRICS_MODE else mode

    def maybe_apply(self, now, renderer, cover):
        if now < self._next_poll:
            return renderer, cover
        self._next_poll = now + self.POLL_SECONDS
        new = np_control.load(_control_state_dir(), self.applied)
        if self.forced_mode is not None:
            new = dict(new, mode=self.forced_mode)
        if new == self.applied:
            return renderer, cover
        renderer.gain = new["gain"]                # read per frame → instant
        renderer.brightness = new["brightness"]
        rmode = self.render_mode(new["mode"])
        if rmode != renderer.mode:                 # selected mode changed the render
            renderer = VizRenderer(rmode, gain=new["gain"],
                                   brightness=new["brightness"], w=self.w, h=self.h,
                                   nstars=self.nstars)
            # modes that color from the now-playing cover (Album Embers + Warp —
            # both read art0/art1 per frame) get the palette poller; others drop it
            cover = CoverPalette(renderer) if rmode in (10, np_viz.STAR_MODE) else None
            print(f"viz controls: mode -> {new['mode']} "
                  f"({np_control.mode_name(new['mode'])})")
        else:
            print(f"viz controls: gain={new['gain']} brightness={new['brightness']}")
        self.applied = new
        return renderer, cover


# --- idle clock: what the panel shows when the room is silent ---------------

class ClockFace:
    """Renders Display 2's idle clock and caches the frame, re-rendering only when
    the shown face actually changes — the minute ticking over or the colon
    blinking. So the clock costs at most one pure-Python np_clock render per
    second (a static bitmap), never the per-frame cost the spectrum pays.

    `brightness` is read live (off the renderer) so the panel-wide software dim
    still applies, and is folded into the cache key so a brightness change while
    the clock shows takes effect on the next frame."""

    def __init__(self, w, h, fmt24=False, blink=True):
        self.w, self.h = w, h
        self.fmt24, self.blink = fmt24, blink
        self._key = None
        self._img = None

    def image(self, lt, brightness):
        """PIL image of the clock for the localtime struct `lt`, dimmed by
        `brightness` (0..1). `lt` carries the wall clock; this stays render-only."""
        from PIL import Image
        text = np_clock.clock_text(lt.tm_hour, lt.tm_min, fmt24=self.fmt24)
        colon_on = (lt.tm_sec % 2 == 0) if self.blink else True
        key = (text, colon_on, round(brightness, 3))
        if key != self._key:
            buf = np_clock.render(text, w=self.w, h=self.h,
                                  colon_on=colon_on, brightness=brightness)
            self._img = Image.frombytes("RGB", (self.w, self.h), bytes(buf))
            self._key = key
        return self._img


# --- lyrics: one word at a time, synced to the song (np_control.LYRICS_MODE) -

class LyricsFace:
    """Renders Display 2's one-word lyrics mode, the read-side of the daemon's
    lyrics-sync file (np_lyrics.save_sync on the main Pi → LAN sync → here).

    Mirrors ClockFace/CoverPalette: it polls the sync file (throttled — the file
    changes per identify, not per frame), and on a new track rebuilds the
    per-word timeline (np_lyrics.word_timeline). The file's `pos` is the true
    track position at write time, so on every fresh `pos` we re-anchor a local
    monotonic clock — between writes the current position is extrapolated on the
    panel's own clock (so word timing can't drift over a long song, and a re-
    identify of the same song silently corrects any error).

    frame() returns a PIL image: the current word (cached on (word, brightness),
    so a held word costs ~0/frame like ClockFace), or — during a long gap between
    sung lines (intro, instrumental break, outro) — an animated "Lyric Ribbon"
    instead of black (a flowing neon waveform whose swing + glow react to the
    music). Returns None only when the track has NO synced lyrics at all, so the
    loop falls back to the spectrum."""

    POLL_SECONDS = 0.3

    def __init__(self, w, h, show_pos=False):
        self.w, self.h = w, h
        self.show_pos = show_pos     # overlay the believed song position (debug)
        self._next_poll = 0.0
        self._song = None            # (title, artist) of the loaded timeline
        self._lrc = None             # raw LRC of the loaded timeline (lyrics can
                                     # arrive AFTER the track, via a bg fetch)
        self._last_write = None      # (pos, written) last seen (re-anchor key —
                                     # `written` alone distinguishes a re-identify
                                     # that landed on the same offset)
        self._timeline = []
        self._starts = []            # timeline start times, built once per track,
                                     # so word_at doesn't rebuild a 500-entry list
                                     # every frame
        self._anchor_pos = None      # track position at the last fresh write…
        self._anchor_mono = 0.0      # …and the panel-monotonic time we saw it
        self._key = None             # render cache key (word, brightness)
        self._img = None

    @staticmethod
    def _write_age(payload):
        """Seconds since the daemon wrote this payload, per its `written` wall
        clock — the LAN-sync + poll latency the anchor must add back, or words
        permanently lag by ~the sync interval. Clamped to [0, 30] so a skewed
        wall clock between the two Pis degrades to the old (uncompensated)
        behavior instead of throwing the words far off; 0 when `written` is
        absent (an old-format file)."""
        written = payload.get("written")
        if not isinstance(written, (int, float)):
            return 0.0
        return min(max(time.time() - written, 0.0), 30.0)

    def _poll(self, now):
        if now < self._next_poll:
            return
        self._next_poll = now + self.POLL_SECONDS
        payload = np_lyrics.load_sync(_control_state_dir())
        if not payload:
            return
        song = (payload.get("title"), payload.get("artist"))
        lrc = payload.get("lyrics") or ""
        pos = payload.get("pos")
        anchor = None if pos is None else pos + self._write_age(payload)
        write_key = (pos, payload.get("written"))
        if song != self._song or lrc != self._lrc:   # new track, or lyrics just
            self._song, self._lrc = song, lrc        # arrived for the same track →
            self._timeline = np_lyrics.build_timeline(  # (re)build the word timeline
                lrc, duration=payload.get("duration"))  # (yrc word-level or LRC)
            self._starts = [e[0] for e in self._timeline]
            self._anchor_pos, self._anchor_mono = anchor, now
        elif write_key != self._last_write:     # same track re-identified → resync
            self._anchor_pos, self._anchor_mono = anchor, now
        self._last_write = write_key

    def frame(self, now, levels, t, brightness):
        """PIL image for the lyrics face, or None when the track has no synced
        lyrics (caller shows the spectrum). A current word renders as that word
        (each in its own vivid hashed color); a long gap between sung lines renders
        the animated Lyric Ribbon (driven by `levels` + elapsed time `t`) instead
        of black. `brightness` dims to match the panel-wide software brightness."""
        from PIL import Image
        self._poll(now)
        if not self._timeline:
            return None                          # no lyrics → spectrum fallback
        pos = None if self._anchor_pos is None else \
            self._anchor_pos + (now - self._anchor_mono)
        word = np_lyrics.word_at(self._timeline, pos, starts=self._starts)
        if not word:                             # gap between lines → ribbon, not black
            img = self._ribbon(levels, t, brightness)
        else:
            key = (word, round(brightness, 3))
            if key != self._key:
                # each word gets its own vivid, deterministic color (hash → hue)
                buf = np_lyrics.render(word, w=self.w, h=self.h,
                                       color=np_lyrics.word_color(word),
                                       brightness=brightness)
                self._img = Image.frombytes("RGB", (self.w, self.h), bytes(buf))
                self._key = key
            img = self._img
        return self._stamp_pos(img, pos) if self.show_pos else img

    def _stamp_pos(self, img, pos):
        """Overlay the panel's believed song position (M:SS) tiny + dim in the
        bottom-right corner — a debug aid to confirm the panel's clock matches the
        main Pi / the song. Draws onto a copy (word frames are cached)."""
        secs = max(0, int(pos)) if pos is not None else 0
        text = "%d:%02d" % (secs // 60, secs % 60)
        glyphs = [np_lyrics.FONT[c] for c in text if c in np_lyrics.FONT]
        tw = sum(len(g[0]) for g in glyphs) + max(0, len(glyphs) - 1)
        img = img.copy()
        px = img.load()
        cx = self.w - tw - 1
        y0 = self.h - np_lyrics.GLYPH_H - 1
        for g in glyphs:
            gw = len(g[0])
            for ry in range(np_lyrics.GLYPH_H):
                row = g[ry]
                for rx in range(gw):
                    if row[rx] == "1":
                        x, y = cx + rx, y0 + ry
                        if 0 <= x < self.w and 0 <= y < self.h:
                            px[x, y] = (80, 80, 80)
            cx += gw + 1
        return img

    def _ribbon(self, levels, t, brightness):
        """The gap visualization: a flowing neon waveform ('Lyric Ribbon'). A soft
        glowing horizontal ribbon whose vertical swing + brightness pulse with the
        music (bass-weighted spectrum energy), with a rainbow hue streaming along
        it and drifting over time. Vectorized numpy (cheap at 64x32, animated every
        frame) — distinct from every spectrum mode, so the gaps feel alive."""
        import numpy as np
        from PIL import Image
        w, h = self.w, self.h
        lv = np.asarray(levels, dtype=float)
        amp = float(np.clip(lv[:max(1, lv.size // 3)].mean(), 0.0, 1.0)) if lv.size else 0.0
        x = np.arange(w)
        ph = t * 1.6
        wave = np.sin(x * 0.20 + ph) + 0.5 * np.sin(x * 0.075 - ph * 0.7)
        swing = (0.10 + 0.80 * amp) * (h * 0.5)        # audio drives the amplitude
        yc = (h - 1) / 2.0 + swing * wave / 1.5        # ribbon center per column (w,)
        Y = np.arange(h)[:, None]
        glow = np.clip(1.0 - np.abs(Y - yc[None, :]) / 2.3, 0.0, 1.0) ** 1.6   # (h,w)
        hue = ((x / float(w)) * 0.85 + t * 0.07) % 1.0                          # (w,)
        R, G, B = _vhsv2rgb(np, hue[None, :], 1.0, 1.0)                         # (1,w) each
        bri = brightness * (0.55 + 0.45 * amp)         # the whole ribbon pulses too
        frame = np.stack([np.broadcast_to(c, (h, w)) * glow for c in (R, G, B)],
                         axis=-1) * bri
        buf = (np.clip(frame, 0.0, 1.0) * 255.0 + 0.5).astype(np.uint8).tobytes()
        return Image.frombytes("RGB", (w, h), buf)


# --- config -----------------------------------------------------------------

def _lyrics_fallback(m):
    """A valid spectrum mode for the lyrics-mode no-lyrics fallback: the config
    value if it's a real viz render mode, else the viz default (a clock/lyrics
    value would make the fallback un-renderable)."""
    m = int(m)
    return m if m in np_viz.MODE_NAMES else np_viz.MODE_DEFAULT


def _cfg():
    """Visualizer settings from config.toml [visualizer], with np_viz defaults."""
    g = lambda *p, **k: np_config.get("visualizer", *p, **k)
    return dict(
        mode=int(os.environ.get("NP_VIZ_MODE", g("mode", default=np_viz.MODE_DEFAULT))),
        gain=float(g("gain", default=1.0)),
        brightness=float(g("brightness", default=1.0)),
        fps=float(g("fps", default=30.0)),
        # Spectrum band the panel's columns log-spread over + dB window + tilt; see
        # Spectrum/log_gravity. min_hz=0 -> bin 1; max_hz=0 -> Nyquist (legacy).
        min_hz=float(g("min_hz", default=0.0)),
        max_hz=float(g("max_hz", default=8000.0)),
        tilt=float(g("tilt", default=0.0)),
        # Mode 15 (Warp) starfield size. Clamped >=0; more stars = a denser, busier
        # field but a heavier per-frame numpy pass (capture is decoupled, so a slow
        # frame just drops, never overruns the mic — but don't go wild on a Pi 3).
        stars=max(0, int(g("stars", default=np_viz.NSTARS))),
        min_db=float(g("min_db", default=-100.0)),
        max_db=float(g("max_db", default=-30.0)),
        smoothing=float(g("smoothing", default=0.6)),
        debug=bool(os.environ.get("NP_VIZ_DEBUG") or g("debug", default=False)),
        # Idle clock: when the room is quiet the spectrum only shows mic noise, so
        # swap in a clock after `clock_hold_seconds` of sustained sub-floor RMS.
        clock=bool(g("clock", default=True)),
        clock_24h=bool(g("clock_24h", default=False)),
        clock_blink=bool(g("clock_blink", default=True)),
        clock_rms=float(g("clock_rms", default=np_silence.SILENCE_RMS)),
        clock_hold=float(g("clock_hold_seconds", default=15.0)),
        # Lyrics mode (np_control.LYRICS_MODE): which spectrum mode to show when
        # the now-playing track has NO synced lyrics. Must be a real viz mode
        # (1..N) — a clock/lyrics value falls back to the viz default.
        lyrics_fallback=_lyrics_fallback(g("lyrics_fallback_mode",
                                           default=np_viz.MODE_DEFAULT)),
        # Overlay the panel's believed song position (M:SS) on the lyrics face — a
        # debug aid to confirm the panel's clock tracks the main Pi / the song.
        lyrics_debug=bool(os.environ.get("NP_LYRICS_DEBUG")
                          or g("lyrics_debug", default=False)),
        rows=int(g("rows", default=np_viz.HEIGHT)),
        cols=int(g("cols", default=np_viz.WIDTH)),
        chain=int(g("chain", default=1)),
        parallel=int(g("parallel", default=1)),
        mapping=g("gpio_mapping", default="adafruit-hat"),
        rotate=int(os.environ.get("NP_VIZ_ROTATE", g("rotate", default=0))),
        slowdown=int(g("slowdown_gpio", default=2)),
        pwm_bits=int(g("pwm_bits", default=11)),
        hw_brightness=int(g("hw_brightness", default=70)),
        limit_refresh=int(g("limit_refresh_hz", default=0)),
        drop_privileges=bool(g("drop_privileges", default=False)),
    )


# --- off-Pi preview: contact sheet of all modes -----------------------------

def _png_preview(path):
    """Render every mode (or just NP_VIZ_MODE) from a demo spectrum to a single
    labelled PNG — the off-Pi visual check, mirroring np_display's NP_PNG path.
    Needs only PIL + np_viz (no numpy, no mic, no matrix)."""
    from PIL import Image, ImageDraw
    cfg = _cfg()
    levels = np_viz.log_gravity(
        [v for v in np_viz.demo_spectrum()], out_sz=np_viz.AUDIO_SZ)
    modes = [cfg["mode"]] if "NP_VIZ_MODE" in os.environ else list(np_viz.MODE_NAMES)
    # the clock + lyrics faces have no spectrum tile (preview them on their own:
    # python3 np_clock.py / python3 np_lyrics.py WORD)
    modes = [m for m in modes if m not in (np_control.CLOCK_MODE, np_control.LYRICS_MODE)]
    if not modes:                                              # NP_VIZ_MODE=0 / Lyrics
        print("clock/lyrics modes have no spectrum preview — see np_clock.py / np_lyrics.py")
        return
    scale, pad, label_h = 6, 8, 14
    cw, ch = np_viz.WIDTH * scale, np_viz.HEIGHT * scale
    ncol = 2 if len(modes) > 1 else 1
    nrow = (len(modes) + ncol - 1) // ncol
    sheet = Image.new("RGB", (ncol * (cw + pad) + pad,
                              nrow * (ch + label_h + pad) + pad), (20, 20, 20))
    draw = ImageDraw.Draw(sheet)
    for i, m in enumerate(modes):
        buf = np_viz.render(levels, mode=m, gain=cfg["gain"],
                            brightness=cfg["brightness"])
        tile = Image.frombytes("RGB", (np_viz.WIDTH, np_viz.HEIGHT), bytes(buf))
        tile = tile.resize((cw, ch), Image.NEAREST)
        c, r = i % ncol, i // ncol
        x = pad + c * (cw + pad)
        y = pad + r * (ch + label_h + pad)
        draw.text((x, y), f"{m}: {np_viz.MODE_NAMES[m]}", fill=(200, 200, 200))
        sheet.paste(tile, (x, y + label_h))
    sheet.save(path)
    print(f"wrote {path} ({len(modes)} mode(s))")


# --- live: drive the panel --------------------------------------------------

def _run_panel():
    from rgbmatrix import RGBMatrix, RGBMatrixOptions
    from PIL import Image
    cfg = _cfg()
    opts = RGBMatrixOptions()
    opts.rows, opts.cols = cfg["rows"], cfg["cols"]
    opts.chain_length, opts.parallel = cfg["chain"], cfg["parallel"]
    opts.hardware_mapping = cfg["mapping"]
    # Panel orientation, done in the matrix lib's pixel mapper (not by rotating our
    # frame). 180 flips the panel for an upside-down mount and keeps 64x32 as-is;
    # 90/270 would swap the visible geometry to 32x64 and aren't wired up here.
    if cfg["rotate"]:
        opts.pixel_mapper_config = f"Rotate:{cfg['rotate']}"
    opts.gpio_slowdown = cfg["slowdown"]
    opts.pwm_bits = cfg["pwm_bits"]
    opts.brightness = cfg["hw_brightness"]
    # Pin a constant refresh rate (0 = unlimited). Our Python load varies frame to
    # frame, which makes an unlimited refresh fluctuate and show as flickering
    # horizontal bands; a fixed rate the panel can always hit removes that. The
    # hzeller C demo holds ~190Hz at our settings, so any cap below that is safe.
    opts.limit_refresh_rate_hz = cfg["limit_refresh"]
    opts.show_refresh_rate = 1 if os.environ.get("NP_VIZ_SHOW_REFRESH") else 0
    # rgb-matrix drops root to user `daemon` after GPIO init by default. That
    # would leave our post-init arecord (and Mode 10's art-file reads) running as
    # `daemon`, which isn't in the audio group — the mic open then fails with
    # "Cannot get card index". Keep privileges; this is a dedicated appliance proc.
    opts.drop_privileges = 1 if cfg["drop_privileges"] else 0
    matrix = RGBMatrix(options=opts)
    canvas = matrix.CreateFrameCanvas()

    mic = np_config.get("audio", "mic", default="plughw:CARD=Device,DEV=0")
    # Concentrate the panel's columns on the musically-active band: cap the upper
    # FFT bin at max_hz (0 -> Nyquist), floor at min_hz, and lift the treble with
    # a per-bin tilt. Real room music has almost no energy above a few kHz, so the
    # uncapped legacy band left the upper panel dead — see the handoff / docs.
    max_bin = hz_to_bin(cfg["max_hz"]) if cfg["max_hz"] else None
    min_bin = max(1, hz_to_bin(cfg["min_hz"]))
    spec = Spectrum(mic, smoothing=cfg["smoothing"],
                    min_db=cfg["min_db"], max_db=cfg["max_db"], tilt=cfg["tilt"])
    # Silence gate for the idle clock: one RMS per FFT window (~46 ms), going
    # quiet only after clock_hold_seconds of sustained sub-floor level and back
    # to the spectrum the instant sound returns. Disabled (no gate) when the
    # clock is turned off, so `silent` stays False and the spectrum always shows.
    # Clock face for Display 2. It shows when the user selects the "Clock" mode
    # (np_control.CLOCK_MODE) from Display 1's controls page, OR — while a spectrum
    # mode is active — once the room holds quiet (the silence gate below). Always
    # built (a cheap cached bitmap) since the clock mode is always selectable; the
    # gate is built only when clock-on-silence is enabled ([visualizer] clock).
    clockface = ClockFace(cfg["cols"], cfg["rows"],
                          fmt24=cfg["clock_24h"], blink=cfg["clock_blink"])
    gate = None
    if cfg["clock"]:
        window_s = FFT_SIZE / SAMPLE_RATE
        needed = np_silence.needed_samples(sample_seconds=window_s,
                                           hold_seconds=cfg["clock_hold"])
        gate = np_silence.SilenceGate(floor=cfg["clock_rms"], needed=needed)
    reader = SpectrumReader(spec, min_bin=min_bin, max_bin=max_bin,
                            debug=cfg["debug"], gate=gate)
    reader.start()
    # Seed mode/gain/brightness from the daemon's live control file (persisted across
    # reboot), falling back to config.toml's [visualizer] defaults. NP_VIZ_MODE still
    # pins the mode (env beats file beats config) and disables runtime mode switching,
    # keeping the manual/debug single-mode run intact.
    forced_mode = cfg["mode"] if "NP_VIZ_MODE" in os.environ else None
    fallback = np_control.clamp_state({"mode": cfg["mode"], "gain": cfg["gain"],
                                       "brightness": cfg["brightness"]})
    state = np_control.load(_control_state_dir(), fallback)
    if forced_mode is not None:
        state = dict(state, mode=forced_mode)
    controls = VizControls(state, w=cfg["cols"], h=cfg["rows"],
                           forced_mode=forced_mode, nstars=cfg["stars"],
                           lyrics_fallback=cfg["lyrics_fallback"])
    # The renderer is built for the *render* mode: LYRICS_MODE has no spectrum of
    # its own, so it builds the lyrics fallback (shown when a track has no lyrics).
    render_mode = controls.render_mode(state["mode"])
    renderer = VizRenderer(render_mode, gain=state["gain"],
                           brightness=state["brightness"],
                           w=cfg["cols"], h=cfg["rows"], nstars=cfg["stars"])
    # Modes 10 (Album Embers) + 15 (Warp) color from the now-playing cover — both
    # read art0/art1 per frame; every other mode skips the palette poller.
    cover = CoverPalette(renderer) if render_mode in (10, np_viz.STAR_MODE) else None
    # Display 2's lyrics face: one word at a time, synced to the song (a separate
    # Pi's daemon writes the sync file; the LAN sync mirrors it here).
    lyricsface = LyricsFace(cfg["cols"], cfg["rows"], show_pos=cfg["lyrics_debug"])
    frame_dt = 1.0 / max(cfg["fps"], 1.0)
    start = time.monotonic()                   # t=0 for the time-driven shape modes
    print(f"visualizer up: mode {state['mode']} ({np_control.mode_name(state['mode'])}), "
          f"gain={state['gain']} brightness={state['brightness']}, "
          f"{cfg['cols']}x{cfg['rows']} via {cfg['mapping']}")
    try:
        while True:
            t0 = time.monotonic()
            renderer, cover = controls.maybe_apply(t0, renderer, cover)
            if cover:
                cover.maybe_update(t0)
            levels, ended, silent = reader.snapshot()
            if ended:                              # mic stream gone
                break
            selected = controls.applied["mode"]    # selected mode (renderer.mode may
                                                   # be the lyrics fallback spectrum)
            # The silence gate outranks every face, lyrics included: a room that
            # has held quiet for clock_hold_seconds has no music for words to sync
            # to (stale lyrics would keep extrapolating; the no-lyrics fallback
            # would just twitch on the noise floor). A quiet passage inside a song
            # can't trip this — the gate needs ~15s of sustained sub-floor level.
            if selected == np_control.CLOCK_MODE or silent:     # clock face:
                img = clockface.image(time.localtime(), renderer.brightness)  # selected, or silence-gated
            elif selected == np_control.LYRICS_MODE:        # one-word lyrics face…
                img = lyricsface.frame(t0, levels, t0 - start, renderer.brightness)
                if img is None:                             # …no lyrics → spectrum
                    img = Image.frombytes("RGB", (cfg["cols"], cfg["rows"]),
                                          renderer.render(levels, t0 - start))
            else:
                img = Image.frombytes("RGB", (cfg["cols"], cfg["rows"]),
                                      renderer.render(levels, t0 - start))
            canvas.SetImage(img)
            canvas = matrix.SwapOnVSync(canvas)
            time.sleep(max(0.0, frame_dt - (time.monotonic() - t0)))
    finally:
        reader.close()


def main():
    png = os.environ.get("NP_PNG")
    if png:
        _png_preview(png)
    else:
        _run_panel()


if __name__ == "__main__":
    sys.exit(main())
