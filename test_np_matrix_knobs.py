"""IO-logic tests for np_matrix.KnobReader — the physical-knob reader.

KnobReader lives in np_matrix (the heavy IO module), but its count->control-file
logic is pure enough to test on any machine: np_matrix imports numpy/PIL lazily,
and the reader only touches np_knobs (stdlib) + np_control (json/os). We drive it
with a programmable fake backend (not the keyboard one) and a real temp state dir,
calling _seed()/_flush() directly so there's no thread-timing flakiness.

What's covered here that the pure np_knobs tests can't: the reader's baseline
seeding, the reload-then-persist anti-clobber, the glitch resync, and that a turn
actually lands in viz_control.json. Run with pytest, or the stdlib runner.
"""
import tempfile

import np_control
import np_knobs
import np_matrix


class FakeBackend:
    """Programmable seesaw stand-in: position() returns whatever count the test
    sets per address. (Distinct from np_matrix._FakeKnobBackend, which reads the
    keyboard — here we want deterministic counts, no TTY.)"""

    def __init__(self, counts):
        self.counts = dict(counts)              # {address: absolute count}

    def position(self, knob):
        return self.counts[knob.address]

    def close(self):
        pass


# Default layout addresses, for readability in the tests.
MODE = 0x36
BRIGHT = 0x37
GAIN = 0x38

FB = np_control.clamp_state({"mode": 5, "gain": 1.0, "brightness": 1.0})


def _reader(d, backend, fallback=FB, settle=0.2):
    return np_matrix.KnobReader(np_knobs.DEFAULT_LAYOUT, lambda: d, fallback,
                                backend, settle=settle)


def test_seed_takes_baseline_from_first_read_not_zero():
    # The seesaw keeps its accumulated count across a restart, so the reader must
    # baseline from a real read — otherwise that standing count reads as a turn.
    backend = FakeBackend({MODE: 1000, BRIGHT: -7, GAIN: 42})
    with tempfile.TemporaryDirectory() as d:
        r = _reader(d, backend)
        r._seed()
        assert r._baseline == {MODE: 1000, BRIGHT: -7, GAIN: 42}
        # A flush with the SAME counts (no movement) writes nothing.
        r._flush(backend.counts)
        assert np_control.load(d, FB) == FB     # file untouched -> fallback


def test_clockwise_mode_detents_step_and_persist():
    backend = FakeBackend({MODE: 0, BRIGHT: 0, GAIN: 0})
    with tempfile.TemporaryDirectory() as d:
        r = _reader(d, backend)
        r._seed()
        backend.counts[MODE] = 2                 # +2 detents on the mode knob
        r._flush(backend.counts)
        # mode 5 -> two mode_next steps -> 7; baseline adopts the new count
        assert np_control.load(d, FB)["mode"] == np_control.wrap_mode(5, +2) == 7
        assert r._baseline[MODE] == 2


def test_reverse_flips_direction():
    layout = (np_knobs.Knob(MODE, "mode", reverse=True),)
    backend = FakeBackend({MODE: 0})
    with tempfile.TemporaryDirectory() as d:
        r = np_matrix.KnobReader(layout, lambda: d, FB, backend)
        r._seed()
        backend.counts[MODE] = 1                 # +1 raw, but reversed -> mode_prev
        r._flush(backend.counts)
        assert np_control.load(d, FB)["mode"] == np_control.wrap_mode(5, -1) == 4


def test_gain_and_brightness_axes():
    backend = FakeBackend({MODE: 0, BRIGHT: 0, GAIN: 0})
    with tempfile.TemporaryDirectory() as d:
        r = _reader(d, backend)
        r._seed()
        backend.counts[GAIN] = 1                 # one gain_up
        backend.counts[BRIGHT] = -1              # one bright_down
        r._flush(backend.counts)
        s = np_control.load(d, FB)
        assert s["gain"] == np_control.clamp_gain(1.0 + np_control.GAIN_STEP)
        assert s["brightness"] == np_control.clamp_brightness(1.0 - np_control.BRIGHT_STEP)


def test_counter_glitch_applies_nothing_and_resyncs_baseline():
    # A counter reset / I2C glitch shows up as a huge delta; np_knobs caps it, so
    # the reader must apply nothing and resync the baseline (not wrap mode wildly).
    backend = FakeBackend({MODE: 0, BRIGHT: 0, GAIN: 0})
    with tempfile.TemporaryDirectory() as d:
        r = _reader(d, backend)
        r._seed()
        backend.counts[MODE] = 50_000            # absurd jump past MAX_DETENTS_PER_POLL
        r._flush(backend.counts)
        assert np_control.load(d, FB) == FB      # nothing written
        assert r._baseline[MODE] == 50_000       # but baseline caught up


def test_reload_then_persist_does_not_clobber_a_touch_write():
    # Between knob polls the touch UI may write viz_control.json. The reader must
    # reload it before applying, folding its detent onto the touched values rather
    # than onto its stale in-memory copy.
    backend = FakeBackend({MODE: 0, BRIGHT: 0, GAIN: 0})
    with tempfile.TemporaryDirectory() as d:
        r = _reader(d, backend)
        r._seed()
        # Simulate a touch write: gain bumped to 3.0 via the file, out of band.
        np_control.save(d, {"mode": 5, "gain": 3.0, "brightness": 1.0})
        backend.counts[MODE] = 1                 # knob turns the mode one detent
        r._flush(backend.counts)
        s = np_control.load(d, FB)
        assert s["mode"] == np_control.wrap_mode(5, +1) == 6   # knob applied
        assert s["gain"] == 3.0                  # touch's gain preserved, not clobbered


def test_event_set_only_on_a_real_change():
    backend = FakeBackend({MODE: 0, BRIGHT: 0, GAIN: 0})
    with tempfile.TemporaryDirectory() as d:
        r = _reader(d, backend)
        r._seed()
        r._flush(backend.counts)                 # no movement
        assert not r.event.is_set()
        backend.counts[MODE] = 1
        r._flush(backend.counts)                 # a real step
        assert r.event.is_set()


class PressBackend(FakeBackend):
    """FakeBackend plus a programmable push-switch level per address."""

    def __init__(self, counts, downs=None):
        super().__init__(counts)
        self.downs = dict(downs or {})

    def pressed(self, knob):
        return bool(self.downs.get(knob.address, False))


def test_press_edge_writes_a_nav_event_for_that_axis():
    backend = PressBackend({MODE: 0, BRIGHT: 0, GAIN: 0})
    with tempfile.TemporaryDirectory() as d:
        r = _reader(d, backend)
        r._seed()                                    # buttons up at boot
        assert np_control.load_nav(d) is None        # nothing yet
        backend.downs[GAIN] = True                   # press the gain knob
        r._poll_switches()
        assert np_control.load_nav(d) == {"axis": "gain", "seq": 1}


def test_held_button_does_not_refire_then_a_second_press_does():
    backend = PressBackend({MODE: 0, BRIGHT: 0, GAIN: 0})
    with tempfile.TemporaryDirectory() as d:
        r = _reader(d, backend)
        r._seed()
        backend.downs[MODE] = True
        r._poll_switches()                           # press -> seq 1
        r._poll_switches()                           # still held -> no new event
        assert np_control.load_nav(d) == {"axis": "mode", "seq": 1}
        backend.downs[MODE] = False
        r._poll_switches()                           # release (silent)
        backend.downs[MODE] = True
        r._poll_switches()                           # fresh press -> seq 2
        assert np_control.load_nav(d) == {"axis": "mode", "seq": 2}


def test_press_at_boot_is_not_a_phantom_event():
    # A button already held when the reader seeds must NOT read as a fresh press.
    backend = PressBackend({MODE: 0, BRIGHT: 0, GAIN: 0}, downs={BRIGHT: True})
    with tempfile.TemporaryDirectory() as d:
        r = _reader(d, backend)
        r._seed()
        r._poll_switches()                           # still held since boot
        assert np_control.load_nav(d) is None


def test_switch_read_errors_are_swallowed():
    # A backend with no pressed() (or one that throws) must not break polling.
    backend = FakeBackend({MODE: 0, BRIGHT: 0, GAIN: 0})   # no pressed() at all
    with tempfile.TemporaryDirectory() as d:
        r = _reader(d, backend)
        r._seed()
        r._poll_switches()                           # no-op, no crash
        assert np_control.load_nav(d) is None


def test_knob_layout_reverse_from_config():
    # _knob_layout reads <axis>_reverse / <axis>_counts_per_detent from the config
    # getter, defaulting to DEFAULT_LAYOUT otherwise.
    overrides = {"gain_reverse": True, "mode_counts_per_detent": 4}
    g = lambda key, default=None: overrides.get(key, default)
    layout = {k.axis: k for k in np_matrix._knob_layout(g)}
    assert layout["gain"].reverse is True
    assert layout["mode"].counts_per_detent == 4
    assert layout["brightness"].reverse is False         # untouched default
    assert layout["mode"].address == MODE                # addresses unchanged
