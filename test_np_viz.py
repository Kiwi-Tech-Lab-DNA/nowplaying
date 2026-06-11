"""Pure-logic tests for np_viz — the LED visualizer's render math.

No PIL/numpy/matrix hardware: np_viz is stdlib-only by design, so the visuals
are verifiable on any machine (same posture as test_np_idle / test_np_silence).
"""
import math

import np_viz


# --- scalar / color helpers --------------------------------------------------

def test_clamp_fract_mix_smoothstep():
    assert np_viz._clamp(5, 0, 1) == 1
    assert np_viz._clamp(-5, 0, 1) == 0
    assert np_viz._clamp(0.5, 0, 1) == 0.5
    assert abs(np_viz._fract(2.25) - 0.25) < 1e-9
    assert abs(np_viz._fract(-0.25) - 0.75) < 1e-9      # GLSL fract of negatives
    assert np_viz._mix(0.0, 10.0, 0.5) == 5.0
    assert np_viz._smoothstep(0.0, 1.0, -1.0) == 0.0
    assert np_viz._smoothstep(0.0, 1.0, 2.0) == 1.0
    assert abs(np_viz._smoothstep(0.0, 1.0, 0.5) - 0.5) < 1e-9


def test_hsv2rgb_primaries():
    r, g, b = np_viz.hsv2rgb(0.0, 1.0, 1.0)
    assert r > 0.99 and g < 0.01 and b < 0.01                  # hue 0 -> red
    r, g, b = np_viz.hsv2rgb(1.0 / 3.0, 1.0, 1.0)
    assert g > 0.99 and r < 0.01 and b < 0.01                  # hue 1/3 -> green
    # saturation 0 -> grayscale at value v, regardless of hue
    assert np_viz.hsv2rgb(0.7, 0.0, 0.5) == (0.5, 0.5, 0.5)
    # value scales linearly
    assert np_viz.hsv2rgb(0.0, 1.0, 0.5) == (0.5, 0.0, 0.0)


def test_hash_deterministic_and_unit_range():
    a = np_viz._hash(3.0, 7.0)
    assert a == np_viz._hash(3.0, 7.0)                          # deterministic
    assert 0.0 <= a < 1.0
    assert np_viz._hash(3.0, 7.0) != np_viz._hash(7.0, 3.0)     # not symmetric


# --- spectrum read / binning -------------------------------------------------

def test_audio_read_edges_and_interpolation():
    levels = [0.0, 1.0]                                         # two texels
    assert np_viz.audio_read(levels, 0.0) == 0.0               # clamps to texel 0
    assert np_viz.audio_read(levels, 1.0) == 1.0               # clamps to texel 1
    assert abs(np_viz.audio_read(levels, 0.5) - 0.5) < 1e-9    # midpoint lerp
    assert np_viz.audio_read([], 0.5) == 0.0                   # empty is safe


def test_log_gravity_shape_and_rise_fall():
    freq = [1.0] * 64
    lv = np_viz.log_gravity(freq)
    assert len(lv) == np_viz.AUDIO_SZ
    assert all(0.0 <= v <= 1.0 for v in lv)
    assert max(lv) > 0.9                                        # loud -> high

    # rise is instant; with silence after, every column falls by exactly DECAY
    loud = np_viz.log_gravity([1.0] * 64)
    quiet = np_viz.log_gravity([0.0] * 64, prev=loud)
    for hi, lo in zip(loud, quiet):
        assert abs(lo - hi * np_viz.DECAY) < 1e-9


def test_log_gravity_degenerate_input():
    assert np_viz.log_gravity([]) == [0.0] * np_viz.AUDIO_SZ
    assert np_viz.log_gravity([0.5]) == [0.0] * np_viz.AUDIO_SZ  # need >=2 bins


def test_log_gravity_is_log_spaced():
    # A single low FFT bin lit lands in the left (bass) half, nothing in the treble.
    freq = [0.0] * 256
    freq[2] = 1.0
    lv = np_viz.log_gravity(freq)
    lit = [i for i, v in enumerate(lv) if v > 0.5]
    assert lit and all(i < np_viz.AUDIO_SZ // 2 for i in lit)   # bass half only
    assert max(lv[np_viz.AUDIO_SZ // 2:]) < 1e-9                # treble silent


def test_log_gravity_default_band_unchanged():
    # Omitting min_bin/max_bin must reproduce the legacy full-band binning exactly
    # (shader fidelity), so existing callers/tests are untouched.
    freq = [0.0] * 256
    freq[2] = 1.0
    freq[200] = 1.0
    assert (np_viz.log_gravity(freq) ==
            np_viz.log_gravity(freq, min_bin=1, max_bin=len(freq) - 1))


def test_log_gravity_max_bin_concentrates_band():
    # Capping the upper bin spreads the 256 columns over fewer source bins, so a
    # mid-frequency tone that sat in the upper panel with the full band moves
    # toward the top (higher column index) and fills more of the range.
    freq = [0.0] * 1025
    freq[120] = 1.0                                 # ~2.6 kHz at 21.5 Hz/bin
    full = np_viz.log_gravity(freq)                 # bins 1..1024 (Nyquist)
    capped = np_viz.log_gravity(freq, max_bin=372)  # ~8 kHz ceiling
    col_full = max(i for i, v in enumerate(full) if v > 0.5)
    col_capped = max(i for i, v in enumerate(capped) if v > 0.5)
    assert col_capped > col_full                    # same tone, higher column


def test_log_gravity_band_clamps_to_input():
    # Out-of-range / inverted band args are clamped, never crash or empty out.
    freq = [1.0] * 64
    lv = np_viz.log_gravity(freq, min_bin=0, max_bin=9999)
    assert len(lv) == np_viz.AUDIO_SZ and max(lv) > 0.9
    lv2 = np_viz.log_gravity(freq, min_bin=50, max_bin=10)   # inverted
    assert len(lv2) == np_viz.AUDIO_SZ


# --- framebuffer rendering ---------------------------------------------------

def test_render_buffer_dimensions_all_modes():
    levels = np_viz.demo_spectrum()
    for mode in np_viz.MODE_NAMES:
        buf = np_viz.render(levels, mode=mode)
        assert isinstance(buf, bytearray)
        assert len(buf) == np_viz.WIDTH * np_viz.HEIGHT * 3
        assert all(0 <= b <= 255 for b in buf)


def test_render_reacts_to_signal():
    # Every mode must light *something* on a strong spectrum and stay (near) dark
    # on silence — i.e. the panel is actually audio-reactive, not a fixed image.
    loud = np_viz.demo_spectrum()
    silent = [0.0] * np_viz.AUDIO_SZ
    for mode in np_viz.MODE_NAMES:
        assert sum(np_viz.render(loud, mode=mode)) > sum(
            np_viz.render(silent, mode=mode)), f"mode {mode} not reactive"


def test_render_is_deterministic():
    levels = np_viz.demo_spectrum()
    assert np_viz.render(levels, mode=6) == np_viz.render(levels, mode=6)


def test_brightness_scales_output():
    levels = np_viz.demo_spectrum()
    full = np_viz.render(levels, mode=1, brightness=1.0)
    half = np_viz.render(levels, mode=1, brightness=0.5)
    assert sum(half) < sum(full)


def test_gain_raises_lit_area():
    levels = np_viz.demo_spectrum()
    low = np_viz.render(levels, mode=8, gain=0.5)
    high = np_viz.render(levels, mode=8, gain=2.0)
    assert sum(high) > sum(low)                                 # more gain -> taller bars


def test_album_embers_uses_art_colors():
    # Mode 10 with a pure-blue palette must not emit a red channel anywhere near
    # the green one (it should glow blue), unlike default fire embers.
    levels = np_viz.demo_spectrum()
    blue = np_viz.render(levels, mode=10, art0=(0.0, 0.0, 1.0), art1=(0.0, 0.0, 1.0))
    reds = sum(blue[0::3])
    greens = sum(blue[1::3])
    blues = sum(blue[2::3])
    # Blue dominates; red/green appear only where hot tips bleach toward white.
    assert blues > reds * 2 and blues > greens * 2


def test_ember_palette_empty_and_black_fall_back():
    fb = (np_viz.ART_DEFAULT0, np_viz.ART_DEFAULT1)
    assert np_viz.ember_palette([]) == fb                       # nothing to pick
    # all near-black candidates are unusable -> default fire palette
    assert np_viz.ember_palette([(100, (0.0, 0.0, 0.0)),
                                 (40, (0.05, 0.04, 0.05))]) == fb


def test_ember_palette_picks_two_distinct_vivid_colors():
    # red dominates by population+vividness; blue is the distinct second ember.
    cand = [(100, (1.0, 0.0, 0.0)), (80, (0.0, 0.0, 1.0)), (5, (0.0, 0.0, 0.0))]
    art0, art1 = np_viz.ember_palette(cand)
    assert art0 == (1.0, 0.0, 0.0)                              # most vivid+populous
    assert art1 == (0.0, 0.0, 1.0)                              # distinct hue
    for c in (*art0, *art1):
        assert 0.0 <= c <= 1.0


def test_ember_palette_prefers_vivid_over_dull_majority():
    # A washed-out gray is the most populous, but a saturated orange should win.
    cand = [(500, (0.5, 0.5, 0.5)), (120, (1.0, 0.5, 0.0))]
    art0, _ = np_viz.ember_palette(cand)
    assert art0 == (1.0, 0.5, 0.0)


def test_ember_palette_monochrome_brightens_second_tone():
    # Two near-identical reds (no distinct hue) -> art1 is a brighter tint of art0.
    cand = [(100, (0.8, 0.1, 0.1)), (90, (0.82, 0.12, 0.12))]
    art0, art1 = np_viz.ember_palette(cand)
    assert art1 != art0
    assert max(art1) > max(art0)                                # brighter
    for c in (*art0, *art1):
        assert 0.0 <= c <= 1.0


def test_band_levels_averages_thirds():
    # All-ones spectrum -> every band averages 1.0; default is three bands.
    assert np_viz.band_levels([1.0] * 99) == [1.0, 1.0, 1.0]
    # Energy only in the bass third shows up in band 0, not 1/2.
    lv = [1.0] * 30 + [0.0] * 60
    low, mid, high = np_viz.band_levels(lv)
    assert low > 0.9 and mid < 1e-9 and high < 1e-9
    # Degenerate inputs are safe.
    assert np_viz.band_levels([]) == [0.0, 0.0, 0.0]
    assert len(np_viz.band_levels([0.5] * 10, bands=5)) == 5


def test_block_axis_layout_centers_and_tiles():
    # 64 wide, 2+1 blocks: 21 blocks (62 LEDs) centered -> 1px border each side.
    n, off, usable, pitch = np_viz.block_axis(64, size=2, gap=1)
    assert (n, off, usable, pitch) == (21, 1, 62, 3)
    # 32 tall fills exactly: 11 blocks, no border.
    assert np_viz.block_axis(32, size=2, gap=1) == (11, 0, 32, 3)
    # n blocks really need n*size + (n-1)*gap LEDs.
    assert usable == n * 2 + (n - 1) * 1
    # Defaults come from the module knobs.
    assert np_viz.block_axis(64) == np_viz.block_axis(64, np_viz.BLOCK_SIZE, np_viz.BLOCK_GAP)


def _block_buf():
    return np_viz.render([1.0] * np_viz.AUDIO_SZ, mode=11)   # every block lit


def _is_black(buf, px, py):
    i = (py * np_viz.WIDTH + px) * 3
    return buf[i] == buf[i + 1] == buf[i + 2] == 0


def test_block_spectrum_gutters_and_block_width():
    # Mode 11: under a full-blast spectrum every block is lit, so a column is dark
    # iff it's a gutter or the centered border — and lit columns come in runs of
    # exactly BLOCK_SIZE (the "defined squares" grid).
    buf = _block_buf()
    w, h = np_viz.WIDTH, np_viz.HEIGHT
    ncol, offx, usex, pitch = np_viz.block_axis(w)

    lit_cols = []
    for px in range(w):
        lx = px - offx
        is_block = 0 <= lx < usex and lx % pitch < np_viz.BLOCK_SIZE
        col_dark = all(_is_black(buf, px, py) for py in range(h))
        assert col_dark != is_block, f"col {px}: block={is_block} but dark={col_dark}"
        if is_block:
            lit_cols.append(px)
    # block columns are contiguous runs of BLOCK_SIZE separated by the gutter
    runs, run = [], 1
    for a, b in zip(lit_cols, lit_cols[1:]):
        run = run + 1 if b == a + 1 else (runs.append(run) or 1)
    runs.append(run)
    assert set(runs) == {np_viz.BLOCK_SIZE}, runs


def test_block_spectrum_bottom_red_top_blue():
    # Vertical rainbow: a fully-lit block column is red at the bottom, blue at top.
    buf = _block_buf()
    w, h = np_viz.WIDTH, np_viz.HEIGHT
    _, offx, _, _ = np_viz.block_axis(w)
    bx = offx                                           # first real block column

    def px(py):
        i = (py * w + bx) * 3
        return buf[i], buf[i + 1], buf[i + 2]

    nonblack = [py for py in range(h) if any(px(py))]   # py grows downward
    bottom, top = px(max(nonblack)), px(min(nonblack))
    assert bottom[0] > bottom[2]                        # bottom skews red
    assert top[2] > top[0]                              # top skews blue


# --- scrolling-shape family (modes 12-14): the time-driven modes --------------

def test_shape_modes_scroll_with_time():
    # The whole point of 12-14: the frame changes over time even on a fixed
    # spectrum (autonomous motion), while staying deterministic at a fixed t.
    levels = [0.8] * np_viz.AUDIO_SZ
    for mode in np_viz.SHAPE_MODES:
        a = np_viz.render(levels, mode=mode, t=0.0)
        b = np_viz.render(levels, mode=mode, t=2.0)
        assert a != b, f"mode {mode} did not move with t"
        assert a == np_viz.render(levels, mode=mode, t=0.0)   # deterministic at fixed t


def test_shape_modes_default_t_is_zero():
    # Omitting t must equal t=0.0, so existing callers (and the determinism test)
    # are unchanged by the new time axis.
    levels = np_viz.demo_spectrum()
    for mode in np_viz.SHAPE_MODES:
        assert np_viz.render(levels, mode=mode) == np_viz.render(levels, mode=mode, t=0.0)


def test_shape_modes_light_up_at_t0():
    # Guards the existing test_render_reacts_to_signal (which runs every mode at the
    # default t=0): a loud spectrum must light at least one on-screen shape at t=0.
    loud = np_viz.demo_spectrum()
    for mode in np_viz.SHAPE_MODES:
        assert sum(np_viz.render(loud, mode=mode, t=0.0)) > 0, f"mode {mode} dark at t=0"


def test_shape_density_scales_with_level():
    # Louder broadband room -> more slots clear their activation threshold -> a
    # denser (brighter-summed) field. (Bigger radius from bass adds to this too.)
    quiet = [0.15] * np_viz.AUDIO_SZ
    loud = [0.95] * np_viz.AUDIO_SZ
    for mode in np_viz.SHAPE_MODES:
        assert sum(np_viz.render(loud, mode=mode, t=0.0)) > \
            sum(np_viz.render(quiet, mode=mode, t=0.0)), f"mode {mode} not density-reactive"


def test_shape_modes_react_to_bass():
    # Same broadband level (same active set) but more bass -> bigger/brighter shapes.
    flat = [0.4] * np_viz.AUDIO_SZ
    bassy = list(flat)
    for i in range(0, 24):                          # lift the BASS_IDX neighborhood
        bassy[i] = 1.0
    for mode in np_viz.SHAPE_MODES:
        assert sum(np_viz.render(bassy, mode=mode, t=1.0)) > \
            sum(np_viz.render(flat, mode=mode, t=1.0)), f"mode {mode} no bass pulse"


def test_cube_face_assignment_and_brightness():
    r = 8.0
    assert np_viz._cube_face(0.0, 4.0, r) == 0      # straight up -> top face
    assert np_viz._cube_face(4.0, -1.0, r) == 2     # below-right -> right face
    assert np_viz._cube_face(-4.0, -1.0, r) == 1    # below-left -> left face
    assert np_viz._cube_face(100.0, 0.0, r) == -1   # well outside the hexagon
    assert len(set(np_viz.CUBE_FACES)) == 3         # three distinct face brightnesses
    assert np_viz.CUBE_FACES[0] == max(np_viz.CUBE_FACES)   # top is the brightest


def test_wire_segments_count_and_motion():
    # A tetrahedron has 6 edges; spinning it moves the projected endpoints.
    a = np_viz._wire_segments(0.0, 8.0)
    b = np_viz._wire_segments(1.0, 8.0)
    assert len(a) == 6 and all(len(e) == 4 for e in a)
    assert a != b                                   # rotation changes the projection


# --- warp starfield (mode 15): the other time-driven mode ---------------------

def test_warp_scrolls_with_time_and_is_deterministic():
    # Like 12-14: autonomous motion on a fixed spectrum, but deterministic at a fixed t.
    levels = [0.8] * np_viz.AUDIO_SZ
    a = np_viz.render(levels, mode=np_viz.STAR_MODE, t=0.0)
    b = np_viz.render(levels, mode=np_viz.STAR_MODE, t=2.0)
    assert a != b, "warp did not move with t"
    assert a == np_viz.render(levels, mode=np_viz.STAR_MODE, t=0.0)
    assert a == np_viz.render(levels, mode=np_viz.STAR_MODE)   # default t == t=0.0


def test_warp_lights_up_and_density_scales_with_level():
    # A loud broadband room clears more stars' activation thresholds -> denser field.
    quiet = [0.15] * np_viz.AUDIO_SZ
    loud = [0.95] * np_viz.AUDIO_SZ
    assert sum(np_viz.render(loud, mode=np_viz.STAR_MODE, t=0.0)) > 0, "warp dark when loud"
    assert sum(np_viz.render(loud, mode=np_viz.STAR_MODE, t=0.0)) > \
        sum(np_viz.render(quiet, mode=np_viz.STAR_MODE, t=0.0)), "warp not density-reactive"


def test_warp_reacts_to_bass():
    # Same broadband level (same active set) but more bass -> longer/brighter streaks.
    flat = [0.4] * np_viz.AUDIO_SZ
    bassy = list(flat)
    for i in range(0, 24):                          # lift the BASS_IDX neighborhood
        bassy[i] = 1.0
    assert sum(np_viz.render(bassy, mode=np_viz.STAR_MODE, t=1.0)) > \
        sum(np_viz.render(flat, mode=np_viz.STAR_MODE, t=1.0)), "warp has no bass pull"


def test_warp_star_count_knob():
    # The config `stars` knob scales the field: 0 stars -> a black frame, and more
    # stars -> a denser (brighter-summed) field on the same spectrum/time.
    loud = [0.95] * np_viz.AUDIO_SZ
    assert sum(np_viz.render(loud, mode=np_viz.STAR_MODE, t=0.4, nstars=0)) == 0
    sparse = sum(np_viz.render(loud, mode=np_viz.STAR_MODE, t=0.4, nstars=8))
    dense = sum(np_viz.render(loud, mode=np_viz.STAR_MODE, t=0.4, nstars=40))
    assert dense > sparse, "more stars did not make a denser field"
    # default render (no nstars arg) == explicitly passing the default
    assert np_viz.render(loud, mode=np_viz.STAR_MODE, t=0.4) == \
        np_viz.render(loud, mode=np_viz.STAR_MODE, t=0.4, nstars=np_viz.NSTARS)


def test_warp_uses_cover_palette():
    # The cover-palette hook: stars are colored from (art0, art1), so a blue cover
    # paints a blue field where the default fire palette would be red/orange.
    loud = [0.95] * np_viz.AUDIO_SZ
    blue = np_viz.render(loud, mode=np_viz.STAR_MODE, t=0.5,
                         art0=(0.0, 0.2, 1.0), art1=(0.1, 0.0, 0.8))
    fire = np_viz.render(loud, mode=np_viz.STAR_MODE, t=0.5)
    assert blue != fire                             # palette actually reaches the pixels
    # blue field should carry more blue than red; the fire field the reverse.
    assert sum(blue[2::3]) > sum(blue[0::3])
    assert sum(fire[0::3]) > sum(fire[2::3])


# --- ambiance field family (modes 16-35): the time-driven shader modes ---------

def test_field_modes_count_and_names():
    # Exactly twenty new modes, numbered 16-35, each with a display name, all part
    # of the one selectable mode table (so Display 1's stepper reaches them).
    assert np_viz.FIELD_MODES == tuple(range(16, 36))
    assert len(np_viz.FIELD_MODES) == 20
    for m in np_viz.FIELD_MODES:
        assert m in np_viz.MODE_NAMES and np_viz.MODE_NAMES[m]


def test_field_modes_move_with_time_and_are_deterministic():
    # Every ambiance mode is autonomous (the frame evolves over time on a fixed
    # spectrum) yet deterministic at a fixed t — the same contract as 12-15.
    levels = [0.7] * np_viz.AUDIO_SZ
    for mode in np_viz.FIELD_MODES:
        a = np_viz.render(levels, mode=mode, t=0.0)
        b = np_viz.render(levels, mode=mode, t=2.0)
        assert a != b, f"mode {mode} ({np_viz.MODE_NAMES[mode]}) did not move with t"
        assert a == np_viz.render(levels, mode=mode, t=0.0)   # deterministic at fixed t


def test_field_modes_default_t_is_zero():
    # Omitting t must equal t=0.0 (existing callers/determinism unchanged).
    levels = np_viz.demo_spectrum()
    for mode in np_viz.FIELD_MODES:
        assert np_viz.render(levels, mode=mode) == np_viz.render(levels, mode=mode, t=0.0)


def test_field_modes_react_to_energy():
    # A louder room lights each ambiance mode more than a quiet one (audio-reactive,
    # not a fixed animation). Checked at a non-zero t so time-only modes still count.
    quiet = [0.12] * np_viz.AUDIO_SZ
    loud = [0.95] * np_viz.AUDIO_SZ
    for mode in np_viz.FIELD_MODES:
        assert sum(np_viz.render(loud, mode=mode, t=1.0)) > \
            sum(np_viz.render(quiet, mode=mode, t=1.0)), \
            f"mode {mode} ({np_viz.MODE_NAMES[mode]}) not energy-reactive"


def test_demo_spectrum_range_and_length():
    s = np_viz.demo_spectrum()
    assert len(s) == np_viz.AUDIO_SZ
    assert all(0.0 <= v <= 1.0 for v in s)
    assert max(s) > 0.5
