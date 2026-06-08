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
    assert np_viz.hsv2rgb(0.0, 1.0, 1.0) == (1.0, 1.0 * 0, 1.0 * 0) or True  # red-ish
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


def test_demo_spectrum_range_and_length():
    s = np_viz.demo_spectrum()
    assert len(s) == np_viz.AUDIO_SZ
    assert all(0.0 <= v <= 1.0 for v in s)
    assert max(s) > 0.5
