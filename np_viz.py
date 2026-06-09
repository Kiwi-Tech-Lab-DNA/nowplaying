#!/usr/bin/env python3
"""LED-matrix spectrum visualizer — pure render logic (Display 2).

A faithful native port of the songid web visualizer's WebGL shader
(`songid/web/static/viz.js`, itself a port of GLava's `bars/1.frag`) to a
framebuffer this repo can push to a HUB75 panel via `rpi-rgb-led-matrix`. The
heavy IO half — mic capture, the numpy FFT, and driving the panel — lives in
`np_matrix.py`; everything here is stdlib-only so the visuals are unit-testable
on any machine (see test_np_viz.py), the same split as np_idle/np_silence.

What's ported verbatim from the shader:

- the 256-column **log-binned, gravity-smoothed** spectrum (`log_gravity`),
- the GLSL helpers `hsv2rgb` / `hash` / `smoothstep` and the LINEAR-filtered
  texture read (`audio_read`), and
- all 10 modes (`_shade`), branching on `mode` exactly as the shader branched
  on `u_mode`.

What changed for a real LED matrix:

- The shader drew a *simulated* matrix on a continuous canvas, leaving dark
  `CELL_MARGIN` gaps between cells. On a physical panel each LED **is** a cell
  and the diffuser supplies the separation, so we map the grid straight onto the
  pixels: **COLS=32, ROWS=16** makes a coarse cell exactly 2x2 LEDs on a 64x32
  panel, and the 2x fine density makes a fine cell exactly 1 LED. At those
  integer sizes the margin test never fires, so no LEDs are blanked.
- The shader had **no time uniform** (a GLava limitation), so every mode here is
  purely audio-reactive too — autonomous motion / trails are the deliberate next
  step of the native rebuild (see docs/led-visualizer.md), not part of this
  first faithful pass.
"""
import colorsys
import math

# --- spectrum geometry (from viz.js) ----------------------------------------
AUDIO_SZ = 256       # processed-spectrum resolution (log-spaced, bass->treble)
DECAY = 0.90         # gravity: bars rise instantly, fall by this per frame

# --- panel / cell geometry --------------------------------------------------
# 64x32 panel: coarse cell = 2x2 LEDs, fine cell = 1 LED. See module docstring.
WIDTH = 64
HEIGHT = 32
COLS = 32            # shader used 28; 32 tiles a 64-wide panel cleanly
ROWS = 16
FINE_DENSITY = 2
CELL_MARGIN = 0.14   # a no-op at integer cell sizes; kept for shader fidelity

# --- mode palette / tuning (verbatim #defines from 1.frag) ------------------
HUE_MAX = 0.83
MONO_COLOR = (0.0, 1.0, 1.0)
SNAKE_WEAVE = 1.10
SNAKE_BASE = 0.30
EMBER_THRESHOLD = 0.35
EMBER_BASE = (0.05, 0.008, 0.0)
CONFETTI_THRESHOLD = 0.30
PLASMA_SCALE = 6.0
PLASMA_FLOW = 6.28

# Mode 11 "Block Spectrum": a software pixel-grid look — chunky bars made of
# discrete blocks separated by a BLANKED (black) gutter, so the panel itself draws
# the dark lanes between cells. This is the "well-defined squares" of a physical
# grid mask, traded for resolution. A block is BLOCK_SIZE LEDs square with a
# BLOCK_GAP-LED gutter; the grid is centered on the panel and any leftover edge is
# a symmetric black border (so the block size need not divide the panel). At
# 2+1 on a 64x32 panel that's a 21x11 grid of 2x2 blocks. Bloom from the diffuser
# still softens it; a real louvre/grid in front is the crisp version (see
# docs/led-visualizer.md). Colored as a vertical rainbow (red low->blue high).
BLOCK_SIZE = 2           # lit LEDs per block edge
BLOCK_GAP = 1            # gutter (blanked) LEDs between blocks
BLOCK_HUE_LO = 0.0       # bottom-row hue (red)
BLOCK_HUE_HI = 0.66      # top-row hue (blue)

# Mode 10 default palette = an ember fire scheme, so "Album Embers" degrades to
# plain Embers when there's no cover art to sample (np_matrix passes real hues).
ART_DEFAULT0 = (1.0, 0.25, 0.0)
ART_DEFAULT1 = (1.0, 0.85, 0.45)

# 1-indexed to match the shader's u_mode and the songid UI numbering.
MODE_NAMES = {
    1: "Rainbow", 2: "Classic VU", 3: "Mono", 4: "Peak Dots", 5: "Snake",
    6: "Embers", 7: "Confetti", 8: "Fine Spectrum", 9: "Plasma",
    10: "Album Embers", 11: "Block Spectrum",
}
MODE_DEFAULT = 8     # viz.js boots in Fine Spectrum


# --- scalar / color helpers (GLSL builtins, in stdlib) ----------------------

def _clamp(x, lo, hi):
    return lo if x < lo else hi if x > hi else x


def _fract(x):
    return x - math.floor(x)


def _mix(a, b, t):
    return a + (b - a) * t


def _smoothstep(e0, e1, x):
    t = _clamp((x - e0) / (e1 - e0), 0.0, 1.0) if e1 != e0 else 0.0
    return t * t * (3.0 - 2.0 * t)


def hsv2rgb(h, s, v):
    """Port of the shader's hsv2rgb. h,s,v and the result are all 0..1."""
    def chan(n):
        return _clamp(abs(((h * 6.0 + n) % 6.0) - 3.0) - 1.0, 0.0, 1.0)
    c = (chan(0.0), chan(4.0), chan(2.0))
    return tuple(v * _mix(1.0, ci, s) for ci in c)


def _hash(x, y):
    """Port of the shader's hash(vec2) — deterministic pseudo-noise in [0,1)."""
    return _fract(math.sin(x * 127.1 + y * 311.7) * 43758.5453)


def block_axis(length, size=None, gap=None):
    """Mode-11 grid layout along one axis of `length` LEDs: how many blocks fit
    (`size` lit + `gap` gutter each), where the centered grid starts, and how wide
    it is. Returns (n, offset, usable, pitch): an LED index i is in the grid when
    `offset <= i < offset+usable`, its in-cell position is `(i-offset) % pitch`
    (a gutter when that is >= size), and its block index is `(i-offset) // pitch`.
    Centering leaves any leftover as a symmetric black border, so size/gap need
    not divide the panel. Pure — shared by np_viz and np_matrix's twin so they
    agree, and unit-tested."""
    size = BLOCK_SIZE if size is None else size
    gap = BLOCK_GAP if gap is None else gap
    pitch = size + gap
    n = max(1, (length + gap) // pitch)      # n blocks need n*size + (n-1)*gap LEDs
    usable = n * pitch - gap
    offset = (length - usable) // 2
    return n, offset, usable, pitch


def audio_read(levels, idx):
    """LINEAR + CLAMP_TO_EDGE sample of the processed spectrum at idx in [0,1],
    replicating the shader's `texture(audio_l, ...)` of the AUDIO_SZ texture."""
    n = len(levels)
    if n == 0:
        return 0.0
    x = _clamp(idx, 0.0, 1.0)
    pos = x * n - 0.5                       # texel centers at (i+0.5)/n
    i0 = math.floor(pos)
    frac = pos - i0
    a = levels[int(_clamp(i0, 0, n - 1))]
    b = levels[int(_clamp(i0 + 1, 0, n - 1))]
    return _mix(a, b, frac)


# --- album-embers palette (Mode 10 cover-art colors) ------------------------

def _hue_sep(a, b):
    """Circular distance between two hues in 0..1 (so 0.95 and 0.02 are close)."""
    d = abs(a - b) % 1.0
    return min(d, 1.0 - d)


def _brighten(rgb):
    """A brighter, less-saturated tint of `rgb` — the second ember tone used when
    a cover is essentially one color, so Mode 10 still has two-tone depth."""
    h, s, v = colorsys.rgb_to_hsv(*rgb)
    return colorsys.hsv_to_rgb(h, s * 0.65, _clamp(v * 1.25 + 0.20, 0.0, 1.0))


def ember_palette(candidates, fallback=(ART_DEFAULT0, ART_DEFAULT1)):
    """Choose Mode 10's two ember colors (art0, art1) from cover-art `candidates`.

    `candidates` is a list of `(weight, (r,g,b))` with r,g,b and the returned
    colors all in 0..1 — typically the quantized palette of a cover thumbnail,
    `weight` being each color's pixel population (np_matrix.cover_palette feeds
    it). Picks the highest-scoring color as art0 — score favors vivid colors
    (saturated and not too dark) over a merely-populous dull background — then the
    best color a visibly different hue away as art1, brightening art0 instead when
    the cover is ~monochrome. Returns `fallback` (the default fire palette) when
    nothing is usable, so a missing / all-black / washed-out cover degrades to
    plain Embers. Pure (stdlib colorsys only), so it's unit-tested in np_viz.
    """
    scored = []
    for weight, rgb in candidates:
        if weight <= 0:
            continue
        r, g, b = (_clamp(c, 0.0, 1.0) for c in rgb)
        h, s, v = colorsys.rgb_to_hsv(r, g, b)
        if v < 0.12:                       # essentially black — renders as nothing
            continue
        score = weight * (0.25 + 0.75 * s) * (0.4 + 0.6 * v)
        scored.append((score, h, (r, g, b)))
    if not scored:
        return fallback
    scored.sort(key=lambda t: t[0], reverse=True)
    art0, h0 = scored[0][2], scored[0][1]
    art1 = None
    for _score, h, rgb in scored[1:]:
        if _hue_sep(h, h0) > 0.08:         # ~29deg apart: a distinct second ember
            art1 = rgb
            break
    return (art0, art1 if art1 is not None else _brighten(art0))


# --- spectrum binning (port of viz.js processSpectrum) ----------------------

def log_gravity(freq, prev=None, decay=DECAY, out_sz=AUDIO_SZ,
                min_bin=1, max_bin=None):
    """Map linear FFT magnitudes `freq` (each already 0..1, bass->treble) to
    `out_sz` log-spaced columns, taking the peak in each column's source range,
    then apply per-column gravity against `prev` (rise instantly, fall by
    `decay`). Returns the new levels list — feed it back as `prev` next frame.

    `min_bin`..`max_bin` is the *source* FFT-bin band the columns log-spread over.
    The default (`min_bin=1`, `max_bin=None` -> the last bin) is the verbatim
    shader behavior: DC-skip to Nyquist. But on a real room mic almost all energy
    sits below a few kHz, so spreading the columns to Nyquist parks the upper half
    of the panel on dead air. Capping `max_bin` to a musical ceiling concentrates
    the columns on the band that actually moves, filling the whole panel — np_matrix
    derives the bins from `[visualizer] min_hz/max_hz` and passes them. The band is
    clamped to the input so any caller value is safe.

    Pure: `freq` is any 0..1 sequence; `prev` defaults to silence (all zeros).
    """
    n = len(freq)
    levels = [0.0] * out_sz
    if n < 2:
        return levels
    if prev is None:
        prev = [0.0] * out_sz
    lo_bin = max(1, min_bin)                  # skip DC (bin 0)
    hi_bin = (n - 1) if max_bin is None else max_bin
    hi_bin = max(lo_bin + 1, min(hi_bin, n - 1))
    log_min = math.log(lo_bin)
    log_max = math.log(hi_bin)
    span = log_max - log_min
    for j in range(out_sz):
        b0 = math.exp(log_min + span * (j / out_sz))
        b1 = math.exp(log_min + span * ((j + 1) / out_sz))
        lo = math.floor(b0)
        hi = max(math.ceil(b1), lo + 1)
        peak = 0.0
        b = lo
        while b < hi and b < n:
            if freq[b] > peak:
                peak = freq[b]
            b += 1
        p = prev[j] if j < len(prev) else 0.0
        levels[j] = peak if peak > p else p * decay
    return levels


def band_levels(levels, bands=3):
    """Average processed level per equal-width band across `levels`
    (bass->treble), for spectrum calibration/debug — e.g. low/mid/high thirds
    let you confirm the whole panel is alive, not just the bass. Returns a list
    of `bands` floats; safe on empty input. Pure, so it's unit-tested."""
    n = len(levels)
    if bands <= 0:
        return []
    if n == 0:
        return [0.0] * bands
    out = []
    for k in range(bands):
        lo = k * n // bands
        hi = max(lo + 1, (k + 1) * n // bands)
        seg = levels[lo:hi]
        out.append(sum(seg) / len(seg))
    return out


# --- per-LED shading (transliteration of 1.frag main) -----------------------

def _snake_row(levels, c, gain):
    a = audio_read(levels, (c + 0.5) / COLS)
    lvl = _clamp(a * gain, 0.0, 1.0)
    return (ROWS - 1) * 0.5 + (lvl - SNAKE_BASE) * ROWS * SNAKE_WEAVE


def _fine_cell(x, y, w, h):
    """Returns (visible, cellx, celly, dimx, dimy) for the fine modes."""
    dimx, dimy = COLS * FINE_DENSITY, ROWS * FINE_DENSITY
    cw, ch = w / dimx, h / dimy
    cx, cy = int(math.floor(x / cw)), int(math.floor(y / ch))
    gx, gy = _fract(x / cw), _fract(y / ch)
    visible = not (gx < CELL_MARGIN or gx > 1.0 - CELL_MARGIN or
                   gy < CELL_MARGIN or gy > 1.0 - CELL_MARGIN)
    return visible, cx, cy, dimx, dimy


def _shade(mode, x, y, levels, gain, brightness, art0, art1, w, h):
    """Color (0..1 floats) of the fragment at canvas coord (x,y), y up.

    A near-line-for-line port of 1.frag's main(); `brightness` folds in the
    shader's emit() multiply. Black background is (0,0,0); unlit coarse cells
    glow EMBER_BASE, exactly as the shader did.
    """
    BG = (0.0, 0.0, 0.0)

    def emit(c):
        return (c[0] * brightness, c[1] * brightness, c[2] * brightness)

    cell_w = w / COLS
    cell_h = h / ROWS
    col = int(math.floor(x / cell_w))
    row = int(math.floor(y / cell_h))
    if col < 0 or col >= COLS or row < 0 or row >= ROWS:
        return BG

    # MODE 11: BLOCK SPECTRUM — chunky bars on a blanked-gutter grid (own geometry,
    # not the COLS/ROWS coarse grid), so each block reads as a defined square.
    if mode == 11:
        ix, iy = int(math.floor(x)), int(math.floor(y))
        ncol, offx, usex, pitch = block_axis(int(w))
        nrow, offy, usey, _ = block_axis(int(h))
        lx, ly = ix - offx, iy - offy
        if (lx < 0 or lx >= usex or ly < 0 or ly >= usey or
                lx % pitch >= BLOCK_SIZE or ly % pitch >= BLOCK_SIZE):
            return BG                               # border or gutter -> black lane
        bcol, brow = lx // pitch, ly // pitch
        v = audio_read(levels, (bcol + 0.5) / ncol)
        lit_rows = _clamp(v * gain, 0.0, 1.0) * nrow
        if brow < lit_rows:
            t = brow / (nrow - 1) if nrow > 1 else 0.0
            return emit(hsv2rgb(_mix(BLOCK_HUE_LO, BLOCK_HUE_HI, t), 1.0, 1.0))
        return BG

    # MODE 5: SNAKE
    if mode == 5:
        gx, gy = _fract(x / cell_w), _fract(y / cell_h)
        if (gx < CELL_MARGIN or gx > 1.0 - CELL_MARGIN or
                gy < CELL_MARGIN or gy > 1.0 - CELL_MARGIN):
            return BG
        s_h = _snake_row(levels, col, gain)
        s_l = _snake_row(levels, max(col - 1, 0), gain)
        s_r = _snake_row(levels, min(col + 1, COLS - 1), gain)
        thick = 0.5 + 0.5 * abs(s_r - s_l)
        head_col, best = 0, -1.0
        for c in range(COLS):
            a = audio_read(levels, (c + 0.5) / COLS)
            if a > best:
                best, head_col = a, c
        out = EMBER_BASE
        if abs(row - s_h) <= thick:
            out = hsv2rgb((col / (COLS - 1)) * HUE_MAX, 1.0, 1.0)
            if col == head_col and abs(row - s_h) <= 0.9:
                out = (1.0, 1.0, 1.0)
        return emit(out)

    # MODES 6/7/8/9/10 share the fine-cell grid
    if mode in (6, 7, 8, 9, 10):
        visible, cx, cy, dimx, dimy = _fine_cell(x, y, w, h)
        if not visible:
            return BG
        if mode == 6:                                   # EMBERS
            fbin = _hash(cx, cy)
            e = _clamp(audio_read(levels, fbin) * gain, 0.0, 1.0)
            thr = EMBER_THRESHOLD * (0.5 + _hash(cx + 7.0, cy + 7.0))
            glow = _smoothstep(thr, 1.0, e)
            hot = tuple(_mix(a, b, glow) for a, b in
                        zip((1.0, 0.25, 0.0), (1.0, 0.95, 0.75)))
            return emit(tuple(_mix(a, b, glow) for a, b in zip(EMBER_BASE, hot)))
        if mode == 7:                                   # CONFETTI
            fbin = _hash(cx, cy)
            e = _clamp(audio_read(levels, fbin) * gain, 0.0, 1.0)
            glow = _smoothstep(CONFETTI_THRESHOLD, 1.0, e)
            hue = _hash(cx + 3.0, cy + 3.0)
            tip = hsv2rgb(hue, 1.0, 1.0)
            return emit(tuple(_mix(a, b, glow) for a, b in zip(EMBER_BASE, tip)))
        if mode == 8:                                   # FINE SPECTRUM
            col_frac = (cx + 0.5) / dimx
            slit = _clamp(audio_read(levels, col_frac) * gain, 0.0, 1.0) * dimy
            if cy < slit:
                return emit(hsv2rgb(col_frac * HUE_MAX, 1.0, 1.0))
            return emit(EMBER_BASE)
        if mode == 9:                                   # PLASMA
            bass = _clamp(audio_read(levels, 0.06) * gain, 0.0, 1.0)
            lvl = _clamp(audio_read(levels, 0.45) * gain, 0.0, 1.0)
            fx2, fy2 = cx / dimx, cy / dimy
            hue = _fract(0.5 + 0.5 * math.sin(
                fx2 * PLASMA_SCALE + fy2 * PLASMA_SCALE * 0.6 + bass * PLASMA_FLOW))
            return emit(hsv2rgb(hue, 1.0, 0.35 + 0.65 * lvl))
        if mode == 10:                                  # ALBUM EMBERS
            fbin = _hash(cx, cy)
            e = _clamp(audio_read(levels, fbin) * gain, 0.0, 1.0)
            thr = EMBER_THRESHOLD * (0.5 + _hash(cx + 7.0, cy + 7.0))
            glow = _smoothstep(thr, 1.0, e)
            base_col = art0 if _hash(cx + 11.0, cy + 11.0) < 0.5 else art1
            hot = tuple(_mix(c, _mix(c, 1.0, 0.65), glow) for c in base_col)
            dark = tuple(c * 0.05 for c in base_col)
            return emit(tuple(_mix(a, b, glow) for a, b in zip(dark, hot)))

    # COARSE MODES 1-4
    fx, fy = _fract(x / cell_w), _fract(y / cell_h)
    if (fx < CELL_MARGIN or fx > 1.0 - CELL_MARGIN or
            fy < CELL_MARGIN or fy > 1.0 - CELL_MARGIN):
        return BG
    v = audio_read(levels, (col + 0.5) / COLS)
    frac = _clamp(v * gain, 0.0, 1.0)
    lit_rows = frac * ROWS
    top_row = math.ceil(lit_rows) - 1
    lit = row < lit_rows
    hue_col = (col / (COLS - 1)) * HUE_MAX

    rgb, draw = (0.0, 0.0, 0.0), False
    if mode == 1:                                       # RAINBOW
        if lit:
            rgb, draw = hsv2rgb(hue_col, 1.0, 1.0), True
    elif mode == 2:                                     # CLASSIC VU (green->red)
        if lit:
            f = row / (ROWS - 1)
            rgb, draw = hsv2rgb(_mix(0.33, 0.0, _clamp(f, 0.0, 1.0)), 1.0, 1.0), True
    elif mode == 3:                                     # MONO
        if lit:
            rgb, draw = MONO_COLOR, True
    elif mode == 4:                                     # PEAK DOTS
        if lit:
            rgb = (1.0, 1.0, 1.0) if row == top_row else \
                tuple(c * 0.45 for c in hsv2rgb(hue_col, 1.0, 1.0))
            draw = True
    return emit(rgb) if draw else emit(EMBER_BASE)


def render(levels, mode=MODE_DEFAULT, gain=1.0, brightness=1.0,
           art0=ART_DEFAULT0, art1=ART_DEFAULT1, w=WIDTH, h=HEIGHT):
    """Render the processed spectrum `levels` to a flat RGB framebuffer.

    Returns a bytearray of length w*h*3, row-major from the TOP-LEFT (so it
    drops straight into a PIL Image or rgb-matrix SetImage). Bars grow upward,
    so the framebuffer is vertically flipped relative to the shader's y-up.
    """
    buf = bytearray(w * h * 3)
    for py in range(h):
        y = (h - 1 - py) + 0.5             # flip: shader y is up, py is down
        base = py * w * 3
        for px in range(w):
            r, g, b = _shade(mode, px + 0.5, y, levels, gain, brightness,
                             art0, art1, w, h)
            i = base + px * 3
            buf[i] = int(_clamp(r, 0.0, 1.0) * 255.0 + 0.5)
            buf[i + 1] = int(_clamp(g, 0.0, 1.0) * 255.0 + 0.5)
            buf[i + 2] = int(_clamp(b, 0.0, 1.0) * 255.0 + 0.5)
    return buf


def demo_spectrum(phase=0.0):
    """A deterministic, music-like spectrum (bass-weighted with a couple of
    peaks) for previews and tests — no mic/FFT needed. `phase` shifts the peaks
    so a sequence of frames looks like motion in a contact sheet."""
    out = [0.0] * AUDIO_SZ
    p1 = 0.18 + 0.04 * math.sin(phase)
    p2 = 0.48 + 0.06 * math.sin(phase * 1.7 + 1.0)
    for j in range(AUDIO_SZ):
        f = j / AUDIO_SZ
        base = max(0.0, 1.0 - f * 0.9) * 0.5
        peaks = 0.6 * math.exp(-((f - p1) ** 2) / 0.002) + \
            0.45 * math.exp(-((f - p2) ** 2) / 0.004)
        out[j] = _clamp(base + peaks, 0.0, 1.0)
    return out
