"""Equivalence tests: np_matrix.VizRenderer (numpy) must match np_viz.render.

np_viz is the stdlib-only *reference* renderer the visuals are specified against
(test_np_viz.py). VizRenderer is the vectorized numpy twin that actually drives
the panel — it has to produce the same frame, modulo +-1/255 float rounding at
channel boundaries. These tests need numpy (the same dep np_matrix's live path
needs) but no PIL/mic/matrix.

Run on the host with numpy:
    python3 -m pytest test_np_matrix_viz.py
    # or the inline runner (no pytest):
    python3 -c "import inspect,test_np_matrix_viz as t; \
[f() for n,f in inspect.getmembers(t,inspect.isfunction) if n.startswith('test_')]"
"""
import np_matrix
import np_viz


def _max_diff(a, b):
    assert len(a) == len(b)
    return max(abs(x - y) for x, y in zip(a, b))


def _check(levels, mode, gain=1.0, brightness=1.0,
           art0=np_viz.ART_DEFAULT0, art1=np_viz.ART_DEFAULT1, t=0.0,
           nstars=np_viz.NSTARS):
    ref = np_viz.render(levels, mode=mode, gain=gain, brightness=brightness,
                        art0=art0, art1=art1, t=t, nstars=nstars)
    got = np_matrix.VizRenderer(mode, gain=gain, brightness=brightness,
                                art0=art0, art1=art1, nstars=nstars).render(levels, t)
    assert len(got) == len(ref) == np_viz.WIDTH * np_viz.HEIGHT * 3
    d = _max_diff(ref, got)
    assert d <= 1, f"mode {mode} gain {gain} bri {brightness} t {t}: max channel diff {d}"


def test_matches_reference_all_modes():
    levels = np_viz.demo_spectrum()
    for mode in np_viz.MODE_NAMES:
        _check(levels, mode)


def test_matches_on_silence_and_full():
    silent = [0.0] * np_viz.AUDIO_SZ
    full = [1.0] * np_viz.AUDIO_SZ
    for mode in np_viz.MODE_NAMES:
        _check(silent, mode)
        _check(full, mode)


def test_matches_across_phases():
    # several "moving" spectra so head-dot / argmax / glow boundaries get exercised
    for k in range(6):
        levels = np_viz.log_gravity(np_viz.demo_spectrum(phase=k * 0.7))
        for mode in np_viz.MODE_NAMES:
            _check(levels, mode)


def test_matches_with_gain_and_brightness():
    levels = np_viz.demo_spectrum()
    for mode in np_viz.MODE_NAMES:
        _check(levels, mode, gain=0.5)
        _check(levels, mode, gain=2.0)
        _check(levels, mode, brightness=0.4)


def test_album_embers_matches_with_art_color():
    levels = np_viz.demo_spectrum()
    _check(levels, 10, art0=(0.0, 0.2, 1.0), art1=(0.1, 0.0, 0.8))


def test_matches_shape_modes_across_time():
    # The moving modes (12-14) must match the reference at arbitrary times, not just
    # t=0 (which the loops above cover). Non-integer and large t exercise where the
    # scroll-wrap `%` and the sin/cos in the wire projection would diverge if the
    # twin drifted from the scalar reference.
    demo = np_viz.demo_spectrum()
    cases = {"silent": [0.0] * np_viz.AUDIO_SZ,
             "full": [1.0] * np_viz.AUDIO_SZ,
             "demo": demo,
             "log": np_viz.log_gravity(demo)}
    for t in (0.0, 0.37, 1.5, 10.0, 123.456):
        for mode in np_viz.SHAPE_MODES:
            for levels in cases.values():
                _check(levels, mode, t=t)
                _check(levels, mode, gain=2.0, brightness=0.4, t=t)


def test_matches_warp_across_time_and_palette():
    # Mode 15 (Warp) is time-driven like 12-14, so the twin must match the reference
    # at arbitrary t — and with a cover palette, since stars are art-colored.
    demo = np_viz.demo_spectrum()
    cases = {"silent": [0.0] * np_viz.AUDIO_SZ,
             "full": [1.0] * np_viz.AUDIO_SZ,
             "demo": demo,
             "log": np_viz.log_gravity(demo)}
    for t in (0.0, 0.37, 1.5, 10.0, 123.456):
        for levels in cases.values():
            _check(levels, np_viz.STAR_MODE, t=t)
            _check(levels, np_viz.STAR_MODE, gain=2.0, brightness=0.4, t=t)
            _check(levels, np_viz.STAR_MODE, t=t,
                   art0=(0.0, 0.2, 1.0), art1=(0.1, 0.0, 0.8))


def test_matches_warp_with_custom_star_count():
    # The config `stars` knob must keep the twin byte-matched at non-default counts,
    # including 0 (empty field, a fully black frame).
    levels = np_viz.log_gravity(np_viz.demo_spectrum())
    for nstars in (0, 1, 12, 64):
        _check(levels, np_viz.STAR_MODE, t=0.6, nstars=nstars)


def test_matches_field_modes_across_time():
    # The ambiance family (16-35) is time-driven like 12-15, so the numpy twin must
    # match the per-LED reference at arbitrary t, spectra, gain and brightness — and
    # for the spectrum-sampling members (Sunburst/Oscilloscope/Mirror Bars) on a
    # log-binned spectrum too. This is the byte-match the dual-backend design buys.
    demo = np_viz.demo_spectrum()
    cases = {"silent": [0.0] * np_viz.AUDIO_SZ,
             "full": [1.0] * np_viz.AUDIO_SZ,
             "demo": demo,
             "log": np_viz.log_gravity(demo)}
    for t in (0.0, 0.37, 1.5, 10.0, 123.456):
        for mode in np_viz.FIELD_MODES:
            for levels in cases.values():
                _check(levels, mode, t=t)
                _check(levels, mode, gain=2.0, brightness=0.4, t=t)


def test_render_returns_bytes():
    levels = np_viz.demo_spectrum()
    out = np_matrix.VizRenderer(8).render(levels)
    assert isinstance(out, (bytes, bytearray))


def test_matches_at_huge_t():
    # The panel's t grows unbounded (days of uptime); sin argument-reduction is
    # where the math.sin reference and numpy's SIMD paths would first disagree,
    # and the hash amplifier (fract(sin(x)*43758)) magnifies any drift. One huge
    # t over every time-driven mode pins it.
    levels = np_viz.log_gravity(np_viz.demo_spectrum())
    for mode in (*np_viz.SHAPE_MODES, np_viz.STAR_MODE, *np_viz.FIELD_MODES):
        _check(levels, mode, t=1e5)


def test_matches_at_non_default_geometry():
    # Everything above runs the default 64x32, but w/h are parameters and config
    # exposes rows/cols/chain — mode 11's centered block grid and the coarse/fine
    # cell grids are exactly where a non-default size would diverge first. One
    # representative from each render family at a chained-panel width.
    levels = np_viz.log_gravity(np_viz.demo_spectrum())
    w, h = 128, 32
    for mode in (4, 8, 11, 13, np_viz.STAR_MODE, 16, 32):
        ref = np_viz.render(levels, mode=mode, w=w, h=h, t=0.7)
        got = np_matrix.VizRenderer(mode, w=w, h=h).render(levels, 0.7)
        assert len(got) == len(ref) == w * h * 3
        d = _max_diff(ref, got)
        assert d <= 1, f"mode {mode} at {w}x{h}: max channel diff {d}"
