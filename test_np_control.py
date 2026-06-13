"""Pure-logic + file-IO tests for np_control — Display 2's runtime control state.

No PIL/numpy/matrix/ALSA: np_control is stdlib-only (json + os) by design, so
the mode/gain/brightness transition logic and the on-disk control file are
verifiable on any machine (same posture as test_np_config / test_np_store's pure
parts). Run with pytest, or the stdlib runner from CLAUDE.md if pytest is absent.
"""
import json
import os
import tempfile

import np_control as c
import np_viz


# --- mode wrap ---------------------------------------------------------------

def test_wrap_mode_steps_and_wraps():
    assert c.wrap_mode(5, +1) == 6
    assert c.wrap_mode(5, -1) == 4
    assert c.wrap_mode(c.MODE_MAX, +1) == c.MODE_MIN     # last -> Clock (wrap up)
    assert c.wrap_mode(c.MODE_MIN, -1) == c.MODE_MAX     # Clock -> last (wrap down)
    # the selectable set is the Clock, every viz render mode, then Lyrics
    assert c.MODE_MIN == c.CLOCK_MODE
    assert c.MODE_MAX == c.LYRICS_MODE == max(np_viz.MODE_NAMES) + 1


def test_wrap_mode_stays_in_range_over_a_full_loop():
    m = c.MODE_MIN
    seen = set()
    for _ in range(c.MODE_MAX - c.MODE_MIN + 1):
        assert c.MODE_MIN <= m <= c.MODE_MAX
        seen.add(m)
        m = c.wrap_mode(m, +1)
    # visits the clock + every viz mode + lyrics once, then returns to the start
    assert seen == {c.CLOCK_MODE, c.LYRICS_MODE} | set(np_viz.MODE_NAMES)
    assert m == c.MODE_MIN


def test_mode_name_clock_and_viz():
    assert c.mode_name(c.CLOCK_MODE) == c.CLOCK_NAME
    assert c.mode_name(c.LYRICS_MODE) == c.LYRICS_NAME
    some = max(np_viz.MODE_NAMES)
    assert c.mode_name(some) == np_viz.MODE_NAMES[some]
    assert c.mode_name(999) == "?"                       # unknown viz mode


# --- clamps ------------------------------------------------------------------

def test_clamp_gain_bounds_and_rounding():
    assert c.clamp_gain(100.0) == c.GAIN_MAX
    assert c.clamp_gain(-5.0) == c.GAIN_MIN
    assert c.clamp_gain(1.0) == 1.0
    # rounding keeps the file clean of float drift
    assert c.clamp_gain(0.1 + 0.2) == round(0.1 + 0.2, 3)


def test_clamp_brightness_bounds():
    assert c.clamp_brightness(5.0) == c.BRIGHT_MAX
    assert c.clamp_brightness(0.0) == c.BRIGHT_MIN       # 0 would black the panel
    assert c.clamp_brightness(0.5) == 0.5


# --- apply_action ------------------------------------------------------------

def _state(mode=5, gain=1.0, brightness=0.5):
    return {"mode": mode, "gain": gain, "brightness": brightness}


def test_apply_action_each_action():
    assert c.apply_action(_state(), "mode_next")["mode"] == 6
    assert c.apply_action(_state(), "mode_prev")["mode"] == 4
    assert c.apply_action(_state(gain=1.0), "gain_up")["gain"] == c.clamp_gain(1.0 + c.GAIN_STEP)
    assert c.apply_action(_state(gain=1.0), "gain_down")["gain"] == c.clamp_gain(1.0 - c.GAIN_STEP)
    assert c.apply_action(_state(brightness=0.5), "bright_up")["brightness"] == \
        c.clamp_brightness(0.5 + c.BRIGHT_STEP)
    assert c.apply_action(_state(brightness=0.5), "bright_down")["brightness"] == \
        c.clamp_brightness(0.5 - c.BRIGHT_STEP)


def test_apply_action_clamps_at_edges():
    assert c.apply_action(_state(gain=c.GAIN_MAX), "gain_up")["gain"] == c.GAIN_MAX
    assert c.apply_action(_state(gain=c.GAIN_MIN), "gain_down")["gain"] == c.GAIN_MIN
    assert c.apply_action(_state(brightness=c.BRIGHT_MAX), "bright_up")["brightness"] == c.BRIGHT_MAX
    assert c.apply_action(_state(brightness=c.BRIGHT_MIN), "bright_down")["brightness"] == c.BRIGHT_MIN


def test_apply_action_only_touches_its_axis():
    s = _state(mode=3, gain=2.0, brightness=0.7)
    out = c.apply_action(s, "mode_next")
    assert out["gain"] == 2.0 and out["brightness"] == 0.7
    assert s == _state(mode=3, gain=2.0, brightness=0.7)  # input not mutated


def test_apply_action_unknown_is_noop():
    s = c.clamp_state(_state())
    assert c.apply_action(s, "nope") == s


# --- parse / clamp_state -----------------------------------------------------

FB = {"mode": 8, "gain": 1.0, "brightness": 1.0}


def test_parse_good_dict():
    assert c.parse({"mode": 3, "gain": 2.0, "brightness": 0.4}, FB) == \
        {"mode": 3, "gain": 2.0, "brightness": 0.4}


def test_parse_missing_keys_fall_back_per_field():
    assert c.parse({"mode": 2}, FB) == {"mode": 2, "gain": 1.0, "brightness": 1.0}


def test_parse_out_of_range_clamped():
    out = c.parse({"mode": 99, "gain": 999.0, "brightness": -1.0}, FB)
    assert out == {"mode": c.MODE_MAX, "gain": c.GAIN_MAX, "brightness": c.BRIGHT_MIN}


def test_parse_garbage_fields_use_fallback():
    out = c.parse({"mode": "x", "gain": None, "brightness": "y"}, FB)
    assert out == FB


def test_parse_non_dict_returns_fallback():
    assert c.parse(None, FB) == FB
    assert c.parse([1, 2, 3], FB) == FB
    assert c.parse("nope", FB) == FB


def test_clamp_state_normalizes_config_values():
    # config can hold out-of-range values; clamp_state is how a fallback is built
    # (mode -3 is below CLOCK_MODE, so it clamps up to MODE_MIN)
    assert c.clamp_state({"mode": -3, "gain": 10.0, "brightness": 2.0}) == \
        {"mode": c.MODE_MIN, "gain": c.GAIN_MAX, "brightness": c.BRIGHT_MAX}


# --- file IO -----------------------------------------------------------------

def test_save_then_load_round_trips():
    with tempfile.TemporaryDirectory() as d:
        s = {"mode": 7, "gain": 1.5, "brightness": 0.3}
        assert c.save(d, s) is True
        assert c.load(d, FB) == s
        # really wrote the documented filename as JSON
        with open(os.path.join(d, c.CONTROL_FILE)) as f:
            assert json.load(f) == s


def test_load_missing_file_returns_fallback():
    with tempfile.TemporaryDirectory() as d:
        assert c.load(d, FB) == FB


def test_load_corrupt_json_returns_fallback():
    with tempfile.TemporaryDirectory() as d:
        with open(os.path.join(d, c.CONTROL_FILE), "w") as f:
            f.write("{not json")
        assert c.load(d, FB) == FB


def test_load_none_dir_returns_fallback():
    assert c.load(None, FB) == FB


def test_save_non_durable_still_writes_atomically():
    # The live-knob path saves without fsync; the file must still land (atomic
    # os.replace), leaving no temp file behind.
    with tempfile.TemporaryDirectory() as d:
        s = {"mode": 9, "gain": 2.0, "brightness": 0.5}
        assert c.save(d, s, durable=False) is True
        assert c.load(d, FB) == s
        assert not os.path.exists(os.path.join(d, c.CONTROL_FILE + ".tmp"))


def test_save_none_dir_is_false():
    assert c.save(None, FB) is False


def test_save_bad_dir_is_false():
    assert c.save("/no/such/dir/anywhere", FB) is False


# --- nav signal (knob press back-channel) ------------------------------------

def test_save_nav_then_load_round_trips():
    with tempfile.TemporaryDirectory() as d:
        assert c.save_nav(d, "gain", 3) is True
        assert c.load_nav(d) == {"axis": "gain", "seq": 3}
        # wrote the documented filename, distinct from the control file
        with open(os.path.join(d, c.NAV_FILE)) as f:
            assert json.load(f) == {"axis": "gain", "seq": 3}

def test_save_nav_does_not_touch_control_file():
    with tempfile.TemporaryDirectory() as d:
        c.save(d, {"mode": 7, "gain": 1.5, "brightness": 0.3})
        c.save_nav(d, "mode", 1)
        assert c.load(d, FB) == {"mode": 7, "gain": 1.5, "brightness": 0.3}

def test_load_nav_missing_or_bad_returns_none():
    with tempfile.TemporaryDirectory() as d:
        assert c.load_nav(d) is None                      # no file yet
        with open(os.path.join(d, c.NAV_FILE), "w") as f:
            f.write("{not json")
        assert c.load_nav(d) is None                      # corrupt
        with open(os.path.join(d, c.NAV_FILE), "w") as f:
            json.dump([1, 2], f)
        assert c.load_nav(d) is None                      # non-dict payload

def test_nav_none_dir_is_safe():
    assert c.save_nav(None, "mode", 1) is False
    assert c.load_nav(None) is None
