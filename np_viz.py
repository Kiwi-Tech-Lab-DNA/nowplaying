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
- The shader had **no time uniform** (a GLava limitation), so the ported modes
  (1-11) are purely audio-reactive — given the same spectrum they draw the same
  frame.

Native modes 12-14 ("scrolling shapes") are the **autonomous-motion** step that
GLava couldn't do and that motivated the native rebuild (see docs/led-visualizer.md):
a field of pseudo-3D shapes drifting right->left over time. Time enters as an explicit
`t` argument to `render` (never hidden state), so those modes stay a *pure function of
(levels, t)* — deterministic, twin-syncable, and unit-testable like everything else.
"""
import collections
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

# Modes 12-14 "scrolling shapes": the first TIME-driven modes (everything 1-11 is
# a pure function of the spectrum alone — see the module docstring). A field of
# pseudo-3D shapes drifts right->left across the panel, pulsing/tinting/thinning to
# the room audio. The geometry per frame is still a *pure function of (levels, t)* —
# time is an explicit input, never hidden state — so the numpy twin stays in lockstep
# and the math is unit-testable. See `_shapes` / `_shape_pixel`.
NSHAPES = 12             # fixed pool of drifting shape "slots"
SHAPE_MARGIN = 12.0      # px of off-screen runway each side (shapes glide in/out)
SHAPE_MIN_R = 2.5        # half-size of the farthest (smallest) shape, in LEDs
SHAPE_MAX_R = 8.5        # half-size of the nearest (largest) shape
SHAPE_SLOW = 5.0         # scroll speed (px/s) of the farthest shape (parallax: slow)
SHAPE_FAST = 22.0        # scroll speed of the nearest shape (parallax: fast)
SHAPE_PULSE = 0.55       # bass adds up to this *fraction* to each shape's radius
SHAPE_SAT = 0.85         # neon-ish color saturation for the shapes
SHAPE_TINT = 0.18        # how far a shape's spectrum sample shifts its hue (0..1)
SHAPE_ROT_SPEED = 0.9    # wireframe spin (rad/s) added to each shape's base angle
BASS_IDX = 0.05          # spectrum sample position feeding the bass size/brightness pulse
BROAD_IDX = 0.30         # spectrum sample position feeding the density "energy"
DENSITY_FADE = 0.14      # smoothstep width of a shape's audio activation (no hard pop)
CUBE_FACES = (1.0, 0.62, 0.40)   # mode 13 top / left / right face brightness
WIRE_LINE = 1.3          # mode 14 line half-thickness (LEDs) before the soft falloff

# Mode 15 "Warp": a radial starfield — streaks emanating from a center vanishing
# point and accelerating outward (the eye reads radial motion as 3D depth, which
# is what makes it cinematic on a tiny panel). Like 12-14 it is TIME-driven and a
# pure function of (levels, t): each star's z-progress is a *constant* hash-seeded
# speed * t (NOT an audio-integrated velocity — that would need history and break
# purity), and audio only modulates instantaneous attributes — bass stretches the
# streaks (warp pull) and lifts brightness, broadband energy gates field density.
# Stars are colored from the now-playing cover via the same (art0, art1) palette
# Mode 10 uses (so it degrades to the default fire embers with no cover), drawn as
# soft radial segments reusing the Mode-14 seg-distance compositor. See `_stars`.
NSTARS = 28              # fixed pool of warp streaks
STAR_REACH = 42.0        # screen radius (px from center) a star reaches before wrapping
STAR_CURVE = 2.2         # >1: stars accelerate outward (the perspective-warp feel)
STAR_SLOW = 0.05         # z-cycles/sec of the slowest (far) star — parallax floor
STAR_FAST = 0.22         # z-cycles/sec of the nearest (fast) star — parallax ceiling
STAR_WIDTH = 1.1         # streak half-thickness (LEDs) before the soft falloff
STAR_LEN_BASE = 1.5      # streak length at zero bass (px) — a near-point at the core
STAR_LEN_BASS = 7.0      # extra streak length at full bass (px) — the warp stretch
STAR_DIM = 0.15          # brightness floor at the center; ramps to 1.0 at the edge
STAR_BRIGHT_BASE = 0.6   # field brightness at zero bass (bass lifts it to 1.0)

# 1-indexed to match the shader's u_mode and the songid UI numbering.
MODE_NAMES = {
    1: "Rainbow", 2: "Classic VU", 3: "Mono", 4: "Peak Dots", 5: "Snake",
    6: "Embers", 7: "Confetti", 8: "Fine Spectrum", 9: "Plasma",
    10: "Album Embers", 11: "Block Spectrum",
    12: "Glow Drift", 13: "Drift Cubes", 14: "Wire Spin", 15: "Warp",
}
MODE_DEFAULT = 8     # viz.js boots in Fine Spectrum
SHAPE_MODES = (12, 13, 14)       # the time-driven scrolling-shape family
STAR_MODE = 15                   # the time-driven radial warp starfield (cover-colored)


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


# --- scrolling-shape family (modes 12-14): the time-driven modes ------------
# All three share ONE field of drifting "slots". `_shapes` turns (t, levels, gain)
# into a list of ready-to-draw Shape records; `_shape_pixel` composites that list
# at one fragment. Both are PURE (a function of (levels, t) only) and are called
# identically by np_viz.render and np_matrix.VizRenderer, so the per-shape scalars
# (center, radius, color, rotation, projected wire segments) are byte-identical in
# the reference and its numpy twin — only the per-pixel arithmetic differs (a scalar
# here, a numpy array there). That's the same trick Plasma uses (np_matrix computes
# its bass/lvl as scalars). Slots are sorted far->near so the opaque cubes (mode 13)
# composite by the painter's algorithm with a stable order and no per-frame argsort.
Shape = collections.namedtuple("Shape", "cx cy r val hue col rot depth segs")


def _wire_segments(rot, r):
    """The 6 projected edges of a regular tetrahedron of radius `r`, spun by `rot`
    (a fixed tilt + a Y-rotation), as ((ax,ay,bx,by), ...). Orthographic — z is
    dropped after rotation. Pure scalar math (math.sin/cos), so the reference and
    the numpy twin get identical endpoints; the per-pixel distance is all that's
    vectorized. A tetrahedron (6 edges), not a cube (12), so it doesn't alias to
    mush at <=16px behind the diffuser (see docs/led-visualizer.md)."""
    s = r / math.sqrt(3.0)
    verts = ((1.0, 1.0, 1.0), (1.0, -1.0, -1.0), (-1.0, 1.0, -1.0), (-1.0, -1.0, 1.0))
    cy_, sy_ = math.cos(rot), math.sin(rot)
    ct, st = math.cos(0.5), math.sin(0.5)          # fixed X tilt for a 3D read
    proj = []
    for vx, vy, vz in verts:
        x0, y0, z0 = vx * s, vy * s, vz * s
        xr = x0 * cy_ + z0 * sy_                    # rotate about Y
        zr = -x0 * sy_ + z0 * cy_
        yr = y0 * ct - zr * st                      # tilt about X; z dropped
        proj.append((xr, yr))
    edges = ((0, 1), (0, 2), (0, 3), (1, 2), (1, 3), (2, 3))
    return tuple((proj[a][0], proj[a][1], proj[b][0], proj[b][1]) for a, b in edges)


def _shapes(mode, t, levels, gain):
    """The drifting shape field at time `t` for `levels`/`gain` — a list of `Shape`
    records sorted far->near. Pure and deterministic: every slot attribute comes from
    `_hash(k, c)` (so "random" placement is reproducible and twin-safe), and audio
    only modulates it via the *current* spectrum (no history) — bass (`BASS_IDX`)
    pulses radius + brightness, a per-slot spectrum sample tints the hue, and a slot
    fades in by `_smoothstep` as the broadband level (`BROAD_IDX`) clears its hashed
    activation threshold (louder room -> denser field). Shapes scroll right->left and
    wrap; every wrap term is non-negative so the `% travel` matches Python and numpy."""
    bass = _clamp(audio_read(levels, BASS_IDX) * gain, 0.0, 1.0)
    energy = _clamp(audio_read(levels, BROAD_IDX) * gain, 0.0, 1.0)
    travel = WIDTH + 2.0 * SHAPE_MARGIN
    bright = 0.55 + 0.45 * bass
    shapes = []
    for k in range(NSHAPES):
        fk = float(k)
        depth = _hash(fk, 1.0)
        r = _mix(SHAPE_MIN_R, SHAPE_MAX_R, depth) * (1.0 + SHAPE_PULSE * bass)
        speed = _mix(SHAPE_SLOW, SHAPE_FAST, depth)
        cy = _hash(fk, 2.0) * HEIGHT
        cx = (WIDTH + SHAPE_MARGIN) - ((speed * t + _hash(fk, 4.0) * travel) % travel)
        act = _hash(fk, 5.0)
        vis = _smoothstep(act, act + DENSITY_FADE, energy)
        samp = _clamp(audio_read(levels, _hash(fk, 7.0)) * gain, 0.0, 1.0)
        hue = _fract(_hash(fk, 3.0) + SHAPE_TINT * samp)
        rot = _hash(fk, 6.0) * (2.0 * math.pi) + t * SHAPE_ROT_SPEED
        segs = _wire_segments(rot, r) if mode == 14 else ()
        shapes.append(Shape(cx, cy, r, vis * bright, hue,
                            hsv2rgb(hue, SHAPE_SAT, 1.0), rot, depth, segs))
    shapes.sort(key=lambda s: s.depth)             # far->near; stable, ties keep k order
    return shapes


def _cube_face(dx, dy, r):
    """Which isometric-cube face (0 top / 1 left / 2 right) covers the fragment
    offset (dx,dy) from a cube of half-size `r`, or -1 if outside. The cube projects
    to a flat-topped... pointy-top hexagon (vertical L/R edges); the slope 1/sqrt3 is
    scale-free. A handful of half-planes, so it vectorizes; assignment priority is
    top -> right -> left to match the twin's chained np.where exactly."""
    SLOPE = 0.5773502691896257                     # tan(30deg) = 1/sqrt(3)
    ax = dx if dx >= 0.0 else -dx
    wh = r * 0.8660254037844386                    # cos(30deg)
    edge = r - SLOPE * ax                          # upper/lower slanted bound
    if ax > wh or dy > edge or dy < -edge:
        return -1                                  # outside the hexagon
    if dy >= SLOPE * ax:
        return 0                                   # top face (above both diagonals)
    return 2 if dx > 0.0 else 1                    # lower-right vs lower-left face


def _seg_dist(px, py, ax, ay, bx, by):
    """Distance from (px,py) to segment (ax,ay)-(bx,by) — the standard clamped
    projection, matched by the numpy twin elementwise."""
    vx, vy = bx - ax, by - ay
    vv = vx * vx + vy * vy
    tt = 0.0 if vv == 0.0 else _clamp((px - ax) * vx + (py - ay) * vy, 0.0, vv) / vv
    qx, qy = ax + tt * vx, ay + tt * vy
    return math.sqrt((px - qx) ** 2 + (py - qy) ** 2)


def _shape_pixel(mode, x, y, shapes):
    """Composite the shape field at fragment (x,y) into a raw (r,g,b) (pre-brightness).
    Blobs/wires (12/14) accumulate additively in the fixed far->near slot order (so
    float-add rounding matches the twin); cubes (13) overwrite (painter's, near last
    wins). Skips a slot whose audio brightness has faded to 0."""
    if mode == 13:                                  # DRIFT CUBES — opaque iso solids
        out = (0.0, 0.0, 0.0)
        for s in shapes:
            if s.val <= 0.0 or s.r <= 0.0:
                continue
            face = _cube_face(x - s.cx, y - s.cy, s.r)
            if face >= 0:
                b = CUBE_FACES[face] * s.val
                out = (b * s.col[0], b * s.col[1], b * s.col[2])
        return out
    racc = gacc = bacc = 0.0
    for s in shapes:
        if s.val <= 0.0 or s.r <= 0.0:
            continue
        if mode == 12:                              # GLOW DRIFT — soft additive blobs
            dx, dy = x - s.cx, y - s.cy
            w = s.val * _smoothstep(1.0, 0.0, math.sqrt(dx * dx + dy * dy) / s.r)
        else:                                       # 14 WIRE SPIN — additive lines
            best = min(_seg_dist(x - s.cx, y - s.cy, *e) for e in s.segs)
            w = s.val * _smoothstep(WIRE_LINE, 0.0, best)
        racc += w * s.col[0]
        gacc += w * s.col[1]
        bacc += w * s.col[2]
    return (racc, gacc, bacc)


# --- warp starfield (mode 15): the other time-driven mode --------------------
# Same pure-field trick as `_shapes`: `_stars` turns (t, levels, gain, art0, art1)
# into a list of ready-to-draw Star segments (head/tail in canvas coords, audio
# brightness, cover color); `_star_pixel` composites that list at one fragment.
# Both are PURE and called identically by np_viz.render and np_matrix.VizRenderer,
# so the per-star scalars are byte-identical and only the per-pixel seg-distance is
# vectorized — exactly like Wire Spin (mode 14), which this reuses `_seg_dist` for.
Star = collections.namedtuple("Star", "z hx hy tx ty val col")


def _stars(t, levels, gain, art0, art1, nstars=NSTARS):
    """The warp starfield at time `t` for `levels`/`gain`, colored by (art0, art1).

    A list of `Star` records sorted far->near. Each star streaks outward from the
    panel center along a fixed hashed angle; its position is `STAR_REACH * z**CURVE`
    where `z = fract(speed*t + phase)` rides a *constant* hashed speed (parallax) —
    so motion is a pure function of t, never an audio-integrated velocity. Audio only
    modulates the instant: bass lengthens the streak + lifts brightness, a star fades
    in by `_smoothstep` as the broadband level clears its hashed threshold (louder
    room -> denser field), and the per-star color is one of the two cover embers.
    """
    bass = _clamp(audio_read(levels, BASS_IDX) * gain, 0.0, 1.0)
    energy = _clamp(audio_read(levels, BROAD_IDX) * gain, 0.0, 1.0)
    bright = STAR_BRIGHT_BASE + (1.0 - STAR_BRIGHT_BASE) * bass
    length = STAR_LEN_BASE + STAR_LEN_BASS * bass
    cx, cy = WIDTH * 0.5, HEIGHT * 0.5
    stars = []
    for k in range(nstars):
        fk = float(k)
        theta = _hash(fk, 1.0) * (2.0 * math.pi)
        speed = _mix(STAR_SLOW, STAR_FAST, _hash(fk, 2.0))
        z = _fract(speed * t + _hash(fk, 3.0))
        r_head = STAR_REACH * (z ** STAR_CURVE)
        r_tail = max(r_head - length, 0.0)
        dx, dy = math.cos(theta), math.sin(theta)
        act = _hash(fk, 5.0)
        vis = _smoothstep(act, act + DENSITY_FADE, energy)
        val = vis * bright * (STAR_DIM + (1.0 - STAR_DIM) * z)
        col = art0 if _hash(fk, 8.0) < 0.5 else art1
        stars.append(Star(z, cx + dx * r_head, cy + dy * r_head,
                          cx + dx * r_tail, cy + dy * r_tail, val, col))
    stars.sort(key=lambda s: s.z)              # far->near; stable, ties keep k order
    return stars


def _star_pixel(x, y, stars):
    """Composite the warp starfield at fragment (x,y) into a raw (r,g,b). Each star
    is an additive soft segment (cover-colored), summed in the fixed far->near order
    so float-add rounding matches the numpy twin. Skips a star faded to 0."""
    racc = gacc = bacc = 0.0
    for s in stars:
        if s.val <= 0.0:
            continue
        w = s.val * _smoothstep(STAR_WIDTH, 0.0,
                                _seg_dist(x, y, s.tx, s.ty, s.hx, s.hy))
        racc += w * s.col[0]
        gacc += w * s.col[1]
        bacc += w * s.col[2]
    return (racc, gacc, bacc)


# --- field modes (16-35): the "ambiance" family ------------------------------
# Twenty smooth, full-panel, time-driven shader-style modes (kaleidoscopes,
# tunnels, auroras, lava lamps, plasma, synthwave, ripples, …). They share a
# single trick that keeps the pure reference and the numpy twin in byte-lockstep
# with ZERO duplicated visual code: each mode is written ONCE as a *branchless*
# function of an abstract math object `M`. np_viz drives it with a scalar M
# (stdlib `math`, looping per-LED — the reference the tests pin); np_matrix drives
# the SAME function with a numpy M (whole-array ops — the fast panel path). Only
# the sin/cos/sqrt backend differs (math vs numpy, agreeing to ~1e-13), so the two
# frames match to within the ±1/255 the equivalence test allows. See FieldMath.
#
# Because there is no Python `if` on pixel coordinates (numpy can't branch per
# element), every spatial choice goes through `M.where(cond, a, b)` — which is a
# scalar ternary in the reference and `np.where` in the twin — and every divisor is
# floored away from zero, so the unselected branch stays finite and identical too.

class FieldMath:
    """Backend-agnostic math used by the field modes (16-35). Subclasses bind the
    primitives (`sin`, `where`, `hsv`, …) to either stdlib `math` (the scalar
    reference, _ScalarMath here) or numpy (the vectorized twin, np_matrix._NumpyMath);
    the derived ops below are written once and work in both worlds, which is what
    lets every mode be authored a single time and still match byte-for-byte."""
    pi = math.pi

    def fract(self, x):
        return x - self.floor(x)

    def clamp(self, x, lo, hi):
        return self.minimum(self.maximum(x, lo), hi)

    def mix(self, a, b, t):
        return a + (b - a) * t

    def smoothstep(self, e0, e1, x):
        # Guard the e0 == e1 degenerate case the same way in both backends —
        # without it the scalar reference raises ZeroDivisionError where numpy
        # would return inf, the exact asymmetry FieldMath exists to prevent.
        # `where` keeps it branchless so array-valued edges work too; a non-zero
        # span is passed through bit-identically.
        span = e1 - e0
        span = span + self.where(span == 0.0, 1e-12, 0.0)
        t = self.clamp((x - e0) / span, 0.0, 1.0)
        return t * t * (3.0 - 2.0 * t)

    def length(self, x, y):
        return self.sqrt(x * x + y * y)

    def segdist(self, px, py, ax, ay, bx, by):
        """Distance from (px,py) to segment (ax,ay)-(bx,by); endpoints scalar, the
        point may be an array. The denominator is floored so a zero-length segment
        is finite and identical in both backends."""
        vx, vy = bx - ax, by - ay
        vv = self.maximum(vx * vx + vy * vy, 1e-9)
        tt = self.clamp(((px - ax) * vx + (py - ay) * vy) / vv, 0.0, 1.0)
        return self.length(px - (ax + tt * vx), py - (ay + tt * vy))


class _ScalarMath(FieldMath):
    """Scalar backend (stdlib math) — the per-LED reference the tests pin."""
    sin = staticmethod(math.sin)
    cos = staticmethod(math.cos)
    sqrt = staticmethod(math.sqrt)
    floor = staticmethod(math.floor)
    exp = staticmethod(math.exp)

    def abs(self, x):
        return x if x >= 0.0 else -x

    def atan2(self, y, x):
        return math.atan2(y, x)

    def minimum(self, a, b):
        return a if a < b else b

    def maximum(self, a, b):
        return a if a > b else b

    def where(self, c, a, b):
        return a if c else b

    def hsv(self, h, s, v):
        return hsv2rgb(h, s, v)

    def hash(self, x, y):
        return _hash(x, y)

    def audio_read(self, lv, idx):
        return audio_read(lv, idx)


_SCALAR_M = _ScalarMath()

FieldSc = collections.namedtuple("FieldSc", "bass low mid treble energy")


def _field_scalars(levels, gain):
    """The handful of audio scalars every field mode reacts to, sampled ONCE per
    frame (not per pixel): bass / low / mid / treble taps plus a broadband energy.
    Computed from the same pure audio_read in both the reference and the twin, so
    they're byte-identical there and the only per-pixel difference is the math
    backend. All clamped 0..1 after `gain`."""
    g = gain
    bass = _clamp(audio_read(levels, 0.02) * g, 0.0, 1.0)
    low = _clamp(audio_read(levels, 0.10) * g, 0.0, 1.0)
    mid = _clamp(audio_read(levels, 0.35) * g, 0.0, 1.0)
    treble = _clamp(audio_read(levels, 0.68) * g, 0.0, 1.0)
    energy = _clamp((audio_read(levels, 0.05) + audio_read(levels, 0.20) +
                     audio_read(levels, 0.40) + audio_read(levels, 0.60))
                    * 0.25 * g, 0.0, 1.0)
    return FieldSc(bass, low, mid, treble, energy)


# Field-mode numbers (16-35). Kept as one tuple so np_control's selectable range,
# the renderers, and the tests all agree on which modes use the field pipeline.
FIELD_MODE_NAMES = {
    16: "Kaleidoscope", 17: "Tunnel", 18: "Ripples", 19: "Aurora",
    20: "Lava Lamp", 21: "Spiral", 22: "Sunburst", 23: "Oscilloscope",
    24: "Moire", 25: "Wormhole", 26: "Plasma Storm", 27: "Starlit",
    28: "Color Rain", 29: "Pulse Rings", 30: "Vortex", 31: "Mandala",
    32: "Checker Warp", 33: "Synthwave", 34: "Comets", 35: "Mirror Bars",
}
FIELD_MODES = tuple(sorted(FIELD_MODE_NAMES))
MODE_NAMES.update(FIELD_MODE_NAMES)          # 16-35 join the selectable mode table
TWO_PI = 2.0 * math.pi


def _field_color(M, mode, x, y, t, sc, levels):
    """The 20 ambiance modes, authored once for both backends (see FieldMath).

    `x,y` are canvas coords (y up), scalar in the reference / arrays in the twin;
    `sc` is the per-frame FieldSc; `levels` is the spectrum (only the spectrum
    modes 22/23/35 sample it per pixel, via M.audio_read). Returns a raw (r,g,b)
    tuple (0..1-ish, clamped by the caller). Pure and branchless."""
    bass, low, mid, treble, energy = sc.bass, sc.low, sc.mid, sc.treble, sc.energy
    cx, cy = WIDTH * 0.5, HEIGHT * 0.5            # panel center (32, 16)
    dx, dy = (x - cx) / 16.0, (y - cy) / 16.0     # normalized: |dx|<=2, |dy|<=1
    r = M.length(dx, dy)
    ang = M.atan2(dy, dx)
    a01 = ang / TWO_PI + 0.5                       # angle in 0..1

    if mode == 16:                                 # KALEIDOSCOPE
        seg = 6.0
        wedge = M.abs(M.fract(a01 * seg) - 0.5) * 2.0      # mirrored wedge 0..1
        v1 = M.sin(r * 9.0 - t * 2.0 + bass * 6.0)
        v2 = M.sin(wedge * 16.0 + t * 1.3)
        inten = M.clamp((0.5 + 0.5 * v1) * (0.5 + 0.5 * v2) *
                        (0.35 + 0.85 * energy), 0.0, 1.0)
        hue = M.fract(wedge * 0.5 + r * 0.22 + t * 0.04)
        return M.hsv(hue, 0.9, inten)

    if mode == 17:                                 # TUNNEL
        rr = r + 0.15
        v = M.fract(0.5 / rr + t * 0.7)            # rings rushing inward
        shade = 0.30 + 0.70 * v                    # far rings dim, near bright
        hue = M.fract(v + a01 * 0.4 + t * 0.05)
        bright = M.clamp(shade * (0.45 + 0.7 * energy), 0.0, 1.0)
        return M.hsv(hue, 0.85, bright)

    if mode == 18:                                 # RIPPLES (water)
        wave = M.sin(r * 13.0 - t * 4.0)
        wave2 = M.sin(r * 6.0 - t * 2.0 + bass * 5.0)
        inten = M.clamp((0.5 + 0.5 * wave) * (0.4 + 0.95 * energy) +
                        0.12 * (0.5 + 0.5 * wave2), 0.0, 1.0)
        hue = M.fract(0.55 + r * 0.08 - t * 0.03 + bass * 0.12)   # cyan/blue
        return M.hsv(hue, 0.7, inten)

    if mode == 19:                                 # AURORA (vertical curtains)
        yn = y / (HEIGHT - 1.0)
        flow = M.sin(x * 0.20 + t * 0.6) + M.sin(x * 0.07 - t * 0.35)
        center = 0.5 + 0.18 * flow + 0.16 * mid * M.sin(x * 0.42 + t * 1.3)
        d = yn - center
        band = M.exp(-(d * d) / 0.02)
        rays = 0.6 + 0.4 * M.sin(x * 1.7 + t * 0.9)
        inten = M.clamp((0.45 + 0.8 * energy) * band * rays, 0.0, 1.0)
        hue = M.fract(0.34 + 0.18 * M.sin(x * 0.1 + t * 0.2) + yn * 0.18)
        return M.hsv(hue, 0.8, inten)

    if mode == 20:                                 # LAVA LAMP (metaballs)
        f = 0.0
        for k in range(5):
            fk = float(k)
            bx = cx + 22.0 * M.sin(t * 0.3 + fk * 1.7)
            by = cy + 12.0 * M.sin(t * 0.21 + fk * 2.3 + 1.0)
            f = f + 26.0 / ((x - bx) ** 2 + (y - by) ** 2 + 12.0)
        blob = M.smoothstep(0.8, 1.5, f * (0.7 + 0.7 * bass))
        hue = M.fract(0.02 + 0.10 * f + t * 0.02)              # red->orange->yellow
        return M.hsv(hue, 0.85, M.clamp(blob * (0.5 + 0.6 * energy) + 0.04, 0.0, 1.0))

    if mode == 21:                                 # SPIRAL (galaxy arms)
        spiral = 0.5 + 0.5 * M.sin(ang * 2.0 - r * 5.0 + t * 1.5 + bass * 3.0)
        inten = M.clamp(spiral * spiral * (0.4 + 0.95 * energy), 0.0, 1.0)
        hue = M.fract(a01 + r * 0.1 + t * 0.05)
        core = M.exp(-(r * r) / 0.06)                          # bright galactic core
        rgb = M.hsv(hue, 0.85, inten)
        return (rgb[0] + core, rgb[1] + core * 0.9, rgb[2] + core)

    if mode == 22:                                 # SUNBURST (radial spectrum)
        idx = M.abs(a01 * 2.0 - 1.0)               # angle -> spectrum index (mirrored)
        amp = M.clamp(M.audio_read(levels, idx), 0.0, 1.0)
        reach = 0.15 + amp * 1.7
        lit = M.smoothstep(0.0, 0.14, reach - r)
        tip = M.smoothstep(0.13, 0.0, M.abs(r - reach)) * amp
        hue = M.fract(idx * 0.66 + t * 0.05)
        rgb = M.hsv(hue, 1.0, lit * (0.45 + 0.55 * amp))
        return (rgb[0] + tip, rgb[1] + tip, rgb[2] + tip)

    if mode == 23:                                 # OSCILLOSCOPE (neon waveform)
        amp = 0.2 + 0.8 * M.clamp(M.audio_read(levels, M.fract(x / WIDTH)), 0.0, 1.0)
        carrier = M.sin(x * 0.5 + t * 5.0)
        yc = cy + carrier * amp * (HEIGHT * 0.45)
        glow = M.clamp(1.0 - M.abs(y - yc) / 2.2, 0.0, 1.0)
        glow = glow * glow
        hue = M.fract(x / WIDTH * 0.7 + t * 0.1)
        return M.hsv(hue, 0.9, glow * (0.55 + 0.6 * energy))

    if mode == 24:                                 # MOIRE (interference)
        off = 10.0 * M.sin(t * 0.4)
        r1 = M.length(x - (cx - off), y - cy)
        r2 = M.length(x - (cx + off), y - cy)
        w = M.sin(r1 * 1.2 - t * 2.0) + M.sin(r2 * 1.2 + t * 2.0)
        s = 0.5 + 0.25 * w
        inten = M.clamp(s * s * (0.4 + 0.95 * energy), 0.0, 1.0)
        hue = M.fract(0.6 + 0.1 * w + t * 0.05 + bass * 0.12)
        return M.hsv(hue, 0.8, inten)

    if mode == 25:                                 # WORMHOLE (spiral tunnel)
        v = M.fract(0.6 / (r + 0.2) + t * 0.5)
        swirl = 0.5 + 0.5 * M.sin(ang * 4.0 + 8.0 / (r + 0.2) - t * 2.0)
        hue = M.fract(v + swirl * 0.2 + t * 0.05)
        bright = M.clamp(swirl * (0.35 + 0.65 * v) * (0.5 + 0.7 * energy), 0.0, 1.0)
        return M.hsv(hue, 0.85, bright)

    if mode == 26:                                 # PLASMA STORM (multi-octave)
        px, py = x / WIDTH, y / HEIGHT
        v = M.sin(px * 9.0 + t)
        v = v + M.sin(px * 7.0 + py * 5.0 + t * 1.3)
        v = v + M.sin(M.length(px - 0.5, py - 0.5) * 16.0 - t * 2.0 + bass * 5.0)
        v = v + M.sin(py * 8.0 - t * 0.7)
        v = v * 0.25
        hue = M.fract(0.5 + 0.5 * v + t * 0.03 + mid * 0.2)
        val = M.clamp((0.5 + 0.5 * M.sin(v * 3.14159 + bass * 3.0)) *
                      (0.55 + 0.6 * energy), 0.0, 1.0)
        return M.hsv(hue, 0.9, val)

    if mode == 27:                                 # STARLIT (twinkle field)
        ix, iy = M.floor(x), M.floor(y)
        hv = M.hash(ix, iy)
        thr = 0.93 - 0.12 * energy                 # louder room -> more stars
        starness = M.smoothstep(thr, thr + 0.03, hv)
        phase = M.hash(ix + 3.0, iy + 7.0) * TWO_PI
        twinkle = 0.4 + 0.6 * (0.5 + 0.5 * M.sin(t * 3.0 + phase))
        hue = M.fract(0.55 + 0.35 * M.hash(ix + 5.0, iy + 1.0))   # blue-white
        bri = M.clamp(starness * twinkle * (0.5 + 0.7 * energy), 0.0, 1.0)
        return M.hsv(hue, 0.55, bri)

    if mode == 28:                                 # COLOR RAIN (falling streaks)
        col = M.floor(x)
        sp = 0.5 + M.hash(col, 1.0) * 1.6
        fallpos = M.fract(t * sp * 0.20 + M.hash(col, 9.0)) * 1.3
        yt = y / HEIGHT
        head = 1.0 - fallpos                       # head travels top -> bottom
        dist = head - yt                           # >0 below head = the trail
        trail = M.smoothstep(0.0, 1.0, 1.0 - dist / 0.45) * M.where(dist >= 0.0, 1.0, 0.0)
        hue = M.fract(M.hash(col, 3.0))
        bri = M.clamp(trail * (0.4 + 0.8 * energy), 0.0, 1.0)
        whead = M.smoothstep(0.06, 0.0, M.abs(dist)) * 0.8
        rgb = M.hsv(hue, 0.85, bri)
        return (rgb[0] + whead, rgb[1] + whead, rgb[2] + whead)

    if mode == 29:                                 # PULSE RINGS (expanding on beat)
        total = 0.0
        for k in range(3):
            rk = M.fract(t * 0.4 - float(k) * 0.333) * 2.3
            total = total + (M.smoothstep(0.13, 0.0, M.abs(r - rk)) *
                             (1.0 - rk / 2.3))
        inten = M.clamp(total * (0.45 + 1.1 * bass + 0.3 * energy), 0.0, 1.0)
        hue = M.fract(0.6 + r * 0.15 + t * 0.1)
        return M.hsv(hue, 0.8, inten)

    if mode == 30:                                 # VORTEX (swirl)
        a = ang + 2.5 / (r + 0.4) + t * 1.2
        spokes = 0.5 + 0.5 * M.sin(a * 5.0)
        rings = 0.5 + 0.5 * M.sin(r * 8.0 - t * 2.0)
        inten = M.clamp(spokes * (0.4 + 0.7 * rings) * (0.4 + 0.95 * energy), 0.0, 1.0)
        hue = M.fract(a / TWO_PI * 0.2 + r * 0.1 + t * 0.05 + bass * 0.1)
        return M.hsv(hue, 0.9, inten)

    if mode == 31:                                 # MANDALA (high symmetry lace)
        wedge = M.abs(M.fract(a01 * 12.0) - 0.5) * 2.0
        petal = 0.5 + 0.5 * M.sin(r * 9.0 - t * 1.5)
        lace = 0.5 + 0.5 * M.sin(wedge * 8.0 + r * 4.0)
        ring = 0.5 + 0.5 * M.sin(r * 16.0 - t + bass * 4.0)
        inten = M.clamp(petal * lace * (0.5 + 0.7 * ring) *
                        (0.4 + 0.85 * energy), 0.0, 1.0)
        hue = M.fract(r * 0.25 + wedge * 0.15 + t * 0.03)
        return M.hsv(hue, 0.9, inten)

    if mode == 32:                                 # CHECKER WARP
        scale = 4.0 * (1.0 - 0.3 * bass)
        wx = x + 4.0 * M.sin(y * 0.2 + t)
        wy = y + 4.0 * M.sin(x * 0.2 - t)
        cxi, cyi = M.floor(wx / scale), M.floor(wy / scale)
        p = cxi + cyi
        parity = p - 2.0 * M.floor(p * 0.5)        # p mod 2 (0 or 1)
        hue = M.fract(cxi * 0.13 + cyi * 0.07 + t * 0.05)
        bright = M.clamp((0.25 + 0.75 * parity) * (0.4 + 0.9 * energy), 0.0, 1.0)
        return M.hsv(hue, 0.85, bright)

    if mode == 33:                                 # SYNTHWAVE (neon grid + sun)
        is_ground = y < cy
        # ground: receding neon grid below the horizon
        dh = M.maximum(cy - y, 0.0) + 1.0
        persp = 8.0 / dh
        scroll = t * 1.5 * (1.0 + bass)
        fh = M.fract(persp * 1.5 - scroll)
        hl = M.smoothstep(0.09, 0.0, M.minimum(fh, 1.0 - fh))
        fv = M.fract((x - cx) * persp * 0.07)
        vl = M.smoothstep(0.09, 0.0, M.minimum(fv, 1.0 - fv))
        grid = M.maximum(hl, vl) * (0.5 + 0.7 * energy)
        gr = M.hsv(M.fract(0.83 + dh * 0.01 + t * 0.02), 0.9, M.clamp(grid, 0.0, 1.0))
        # sky: a banded synthwave sun
        sy = cy + 8.0
        sr = M.length(x - cx, y - sy)
        body = M.smoothstep(11.0 + 2.0 * bass, 9.0 + 2.0 * bass, sr)
        stripe = M.smoothstep(0.5, 0.2, M.abs(M.fract(y * 0.5) - 0.5))
        sun = body * M.maximum(stripe, M.where(y - sy > 0.0, 1.0, 0.0))
        shue = M.fract(0.95 - (y - sy) * 0.02)     # pink top -> orange bottom
        sc_ = M.hsv(shue, 0.95, M.clamp(sun, 0.0, 1.0))
        sky = M.hsv(0.78, 0.7, 0.04 + 0.06 * (y / HEIGHT))   # faint purple sky
        skyR = M.maximum(sc_[0], sky[0])
        skyG = M.maximum(sc_[1], sky[1])
        skyB = M.maximum(sc_[2], sky[2])
        return (M.where(is_ground, gr[0], skyR),
                M.where(is_ground, gr[1], skyG),
                M.where(is_ground, gr[2], skyB))

    if mode == 34:                                 # COMETS (orbiting + trails)
        accR = accG = accB = 0.0
        for k in range(6):
            fk = float(k)
            angk = t * (0.5 + 0.18 * fk) + fk * 1.7
            orx, ory = 8.0 + fk * 3.0, 6.0 + fk * 2.0
            hx, hy = cx + M.cos(angk) * orx, cy + M.sin(angk) * ory
            L = 4.0 + 7.0 * bass
            tx, ty = hx + M.sin(angk) * L, hy - M.cos(angk) * L   # tail trails behind
            d = M.segdist(x, y, tx, ty, hx, hy)
            glow = M.smoothstep(1.6, 0.0, d)
            head = M.smoothstep(2.2, 0.0, M.length(x - hx, y - hy))
            hue = M.fract(fk / 6.0 + t * 0.05)
            ck = M.hsv(hue, 0.85, 1.0)
            w = glow * 0.55 + head
            accR = accR + w * ck[0]
            accG = accG + w * ck[1]
            accB = accB + w * ck[2]
        bri = 0.5 + 0.7 * energy
        return (accR * bri, accG * bri, accB * bri)

    # mode == 35:                                  MIRROR BARS (mirrored EQ)
    colx = M.fract(x / WIDTH)
    amp = M.clamp(M.audio_read(levels, colx), 0.0, 1.0)
    d = M.abs(y - cy) / (HEIGHT * 0.5)             # 0 center .. 1 edge
    lit = M.smoothstep(0.0, 0.06, amp - d)
    tip = M.smoothstep(0.07, 0.0, M.abs(amp - d)) * amp
    hue = M.fract(colx * 0.8 + t * 0.05)
    rgb = M.hsv(hue, 1.0, lit * (0.5 + 0.5 * amp))
    return (rgb[0] + tip, rgb[1] + tip, rgb[2] + tip)


def _shade(mode, x, y, levels, gain, brightness, art0, art1, w, h, field=None, t=0.0):
    """Color (0..1 floats) of the fragment at canvas coord (x,y), y up.

    A near-line-for-line port of 1.frag's main(); `brightness` folds in the
    shader's emit() multiply. Black background is (0,0,0); unlit coarse cells
    glow EMBER_BASE, exactly as the shader did.
    """
    BG = (0.0, 0.0, 0.0)

    def emit(c):
        return (c[0] * brightness, c[1] * brightness, c[2] * brightness)

    # MODES 12-15: the time-driven modes each draw their own field (no coarse/fine grid).
    if mode in SHAPE_MODES:
        return emit(_shape_pixel(mode, x, y, field or ()))
    if mode == STAR_MODE:
        return emit(_star_pixel(x, y, field or ()))
    # MODES 16-35: the ambiance field family (one branchless function, both backends).
    if mode in FIELD_MODES:
        return emit(_field_color(_SCALAR_M, mode, x, y, t, field, levels))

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
           art0=ART_DEFAULT0, art1=ART_DEFAULT1, w=WIDTH, h=HEIGHT, t=0.0,
           nstars=NSTARS):
    """Render the processed spectrum `levels` to a flat RGB framebuffer.

    Returns a bytearray of length w*h*3, row-major from the TOP-LEFT (so it
    drops straight into a PIL Image or rgb-matrix SetImage). Bars grow upward,
    so the framebuffer is vertically flipped relative to the shader's y-up.

    `t` (seconds) drives the time-based modes 12-14 (the scrolling-shape family),
    15 (the Warp starfield) and 16-35 (the ambiance field family); it's ignored by
    the audio-only modes 1-11, so it defaults to 0.0 and leaves every existing
    caller/test unchanged. render stays a pure function of (levels, t).
    """
    buf = bytearray(w * h * 3)
    if mode in SHAPE_MODES:
        field = _shapes(mode, t, levels, gain)
    elif mode == STAR_MODE:
        field = _stars(t, levels, gain, art0, art1, nstars)
    elif mode in FIELD_MODES:
        field = _field_scalars(levels, gain)      # audio scalars, sampled once/frame
    else:
        field = None
    for py in range(h):
        y = (h - 1 - py) + 0.5             # flip: shader y is up, py is down
        base = py * w * 3
        for px in range(w):
            r, g, b = _shade(mode, px + 0.5, y, levels, gain, brightness,
                             art0, art1, w, h, field, t)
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
