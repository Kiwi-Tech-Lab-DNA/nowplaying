"""Pure-logic tests for np_knobs — encoder counts → control actions.

No I2C/seesaw/numpy: np_knobs is stdlib-only (it folds through np_control), so
the count→detent→action→state translation and the brightness hw/sw split are
verifiable on any machine. Run with pytest, or the stdlib runner from CLAUDE.md.
"""
import np_control
import np_knobs as k


# --- detents: absolute counts -> signed whole detents -------------------------

def test_detents_basic_direction_and_magnitude():
    assert k.detents(0, 3) == 3
    assert k.detents(5, 5) == 0
    assert k.detents(10, 7) == -3


def test_detents_reverse_flips():
    assert k.detents(0, 3, reverse=True) == -3
    assert k.detents(10, 7, reverse=True) == 3


def test_detents_counts_per_detent_truncates_toward_zero():
    # 4 counts/detent: 4 counts == 1 detent, 3 counts == 0 (carry the remainder)
    assert k.detents(0, 4, counts_per_detent=4) == 1
    assert k.detents(0, 3, counts_per_detent=4) == 0
    assert k.detents(0, 9, counts_per_detent=4) == 2
    assert k.detents(0, -9, counts_per_detent=4) == -2     # toward zero, not floor


def test_detents_zero_counts_per_detent_is_safe():
    # a bad config value can't divide-by-zero; floors at 1
    assert k.detents(0, 5, counts_per_detent=0) == 5


# --- consumed_count: baseline advance (keeps the sub-detent remainder) --------

def test_consumed_count_whole_detents_reaches_new():
    assert k.consumed_count(0, k.detents(0, 4)) == 4
    assert k.consumed_count(10, k.detents(10, 7)) == 7


def test_consumed_count_leaves_remainder_when_partial():
    # moved 3 of 4 counts -> 0 detents applied, baseline stays so the 4th count
    # (arriving next poll) completes the detent instead of being lost
    d = k.detents(0, 3, counts_per_detent=4)
    assert d == 0
    assert k.consumed_count(0, d, counts_per_detent=4) == 0
    # and once the 4th count arrives from the same baseline, it's a full detent
    d2 = k.detents(0, 4, counts_per_detent=4)
    assert d2 == 1
    assert k.consumed_count(0, d2, counts_per_detent=4) == 4


def test_consumed_count_reverse_round_trips_to_raw_new():
    # reverse only flips the logical direction; the baseline still tracks the raw
    # counter so deltas stay correct next poll
    d = k.detents(0, 4, reverse=True)
    assert d == -4
    assert k.consumed_count(0, d, reverse=True) == 4


# --- rotation_actions: detents -> np_control action list ----------------------

def test_rotation_actions_each_axis_both_directions():
    assert k.rotation_actions("mode", 2) == ["mode_next", "mode_next"]
    assert k.rotation_actions("mode", -1) == ["mode_prev"]
    assert k.rotation_actions("gain", 3) == ["gain_up"] * 3
    assert k.rotation_actions("gain", -2) == ["gain_down"] * 2
    assert k.rotation_actions("brightness", 1) == ["bright_up"]
    assert k.rotation_actions("brightness", -1) == ["bright_down"]


def test_rotation_actions_zero_and_unknown_axis():
    assert k.rotation_actions("mode", 0) == []
    assert k.rotation_actions("nope", 3) == []


def test_every_axis_action_is_a_real_np_control_action():
    for inc, dec in k.AXES.values():
        assert inc in np_control.ACTIONS
        assert dec in np_control.ACTIONS


# --- apply_rotation: the whole fold through np_control ------------------------

def _state(mode=5, gain=1.0, brightness=0.5):
    return {"mode": mode, "gain": gain, "brightness": brightness}


def test_apply_rotation_steps_mode_by_detents():
    knob = k.Knob(0x36, "mode")
    state, base = k.apply_rotation(_state(mode=5), knob, old_count=0, new_count=3)
    assert state["mode"] == 8                       # +3 detents == three mode_next
    assert base == 3
    # untouched axes ride along unchanged
    assert state["gain"] == 1.0 and state["brightness"] == 0.5


def test_apply_rotation_reverse_knob_goes_the_other_way():
    knob = k.Knob(0x37, "mode", reverse=True)
    state, base = k.apply_rotation(_state(mode=5), knob, 0, 2)
    assert state["mode"] == 3                        # reversed: two mode_prev
    assert base == 2                                 # baseline still raw count


def test_apply_rotation_clamps_via_np_control():
    # gain saturates at GAIN_MAX no matter how far the knob is spun
    knob = k.Knob(0x38, "gain")
    state, _ = k.apply_rotation(_state(gain=np_control.GAIN_MAX), knob, 0, 50)
    assert state["gain"] == np_control.GAIN_MAX


def test_apply_rotation_mode_wraps():
    knob = k.Knob(0x36, "mode")
    state, _ = k.apply_rotation(_state(mode=np_control.MODE_MAX), knob, 0, 1)
    assert state["mode"] == np_control.MODE_MIN      # off the end wraps to first


def test_apply_rotation_mode_wraps_backward():
    knob = k.Knob(0x36, "mode")
    state, _ = k.apply_rotation(_state(mode=np_control.MODE_MIN), knob, 0, -1)
    assert state["mode"] == np_control.MODE_MAX      # off the start wraps to last


def test_apply_rotation_reverse_with_multi_count_detents():
    # reverse + counts_per_detent>1 together: 8 raw counts = 2 detents, flipped
    knob = k.Knob(0x36, "mode", reverse=True, counts_per_detent=4)
    state, base = k.apply_rotation(_state(mode=5), knob, 0, 8)
    assert state["mode"] == 3                        # two mode_prev
    assert base == 8                                 # baseline tracks raw counts


def test_apply_rotation_glitch_delta_resyncs_without_applying():
    # A seesaw counter reset (brown-out, I2C glitch, or a service restart seeding
    # the baseline at 0 while the seesaw kept its count) must NOT grind through
    # thousands of folds and land mode on a random value — apply nothing, adopt
    # the new count as the baseline.
    knob = k.Knob(0x36, "mode")
    start = _state(mode=5)
    state, base = k.apply_rotation(start, knob, 25000, 0)
    assert state == np_control.clamp_state(start)    # untouched
    assert base == 0                                 # resynced to the live counter
    state, base = k.apply_rotation(start, knob, 0, 25000)   # and the other sign
    assert state == np_control.clamp_state(start)
    assert base == 25000
    # right at the cap is still a legitimate (fast) turn
    state, base = k.apply_rotation(start, knob, 0, k.MAX_DETENTS_PER_POLL)
    assert state["mode"] != start["mode"]
    assert base == k.MAX_DETENTS_PER_POLL


def test_apply_rotation_no_movement_is_normalized_noop():
    knob = k.Knob(0x36, "mode")
    start = _state(mode=5)
    state, base = k.apply_rotation(start, knob, 7, 7)
    assert state == np_control.clamp_state(start)
    assert base == 7
    assert start == _state(mode=5)                   # input not mutated


def test_apply_rotation_multi_count_detent_carries_baseline():
    knob = k.Knob(0x36, "gain", counts_per_detent=4)
    # 3 of 4 counts: no step yet, baseline holds at old so the move completes next
    state, base = k.apply_rotation(_state(gain=1.0), knob, 0, 3)
    assert state["gain"] == 1.0
    assert base == 0


# --- split_brightness: combined hardware + software dim -----------------------

def test_split_brightness_full_is_hardware_full():
    assert k.split_brightness(1.0) == (100, 1.0)


def test_split_brightness_respects_configured_hw_ceiling():
    # the panel ships with a power/heat cap ([visualizer] hw_brightness = 70);
    # a knob at full must mean "the configured full", never override the cap
    assert k.split_brightness(1.0, hw_max=70) == (70, 1.0)
    assert k.split_brightness(0.5, hw_max=70) == (35, 1.0)


def test_split_brightness_prefers_hardware_across_range():
    # within np_control's 0.1..1.0 floor it's pure hardware dim, software at 1.0
    hw, sw = k.split_brightness(0.5)
    assert hw == 50 and sw == 1.0
    hw, sw = k.split_brightness(0.1)
    assert hw == 10 and sw == 1.0


def test_split_brightness_clamps_input_to_np_control_range():
    assert k.split_brightness(5.0) == (100, 1.0)          # over -> full
    # under the brightness floor clamps up to BRIGHT_MIN (0.1) first
    hw, sw = k.split_brightness(-1.0)
    assert (hw, sw) == k.split_brightness(np_control.BRIGHT_MIN)


def test_split_brightness_software_branch_below_hw_floor():
    # exercise the extend-toward-near-black path directly (what a lowered
    # BRIGHT_MIN would unlock): below the hardware floor, hw pins and sw makes up
    # the rest. clamp_brightness is monkeyed so we can feed a sub-floor value.
    import np_control as c
    orig = c.BRIGHT_MIN
    try:
        c.BRIGHT_MIN = 0.0
        hw, sw = k.split_brightness(0.02)                 # 0.02*100 = 2 < floor(4)
        assert hw == k.HW_BRIGHT_FLOOR
        assert 0.0 < sw < 1.0
    finally:
        c.BRIGHT_MIN = orig


# --- default layout sanity ----------------------------------------------------

def test_default_layout_is_three_distinct_axes_and_addresses():
    layout = k.DEFAULT_LAYOUT
    assert len(layout) == 3
    assert {kb.axis for kb in layout} == {"mode", "brightness", "gain"}
    assert len({kb.address for kb in layout}) == 3       # chainable, no clashes
    for kb in layout:
        assert kb.axis in k.AXES


# --- push switch: level -> single press edge ----------------------------------

def test_is_press_edge_fires_only_on_down_transition():
    assert k.is_press_edge(False, True) is True          # up -> down = a press

def test_is_press_edge_held_button_does_not_refire():
    assert k.is_press_edge(True, True) is False           # still held: no new event

def test_is_press_edge_release_and_idle_are_silent():
    assert k.is_press_edge(True, False) is False          # down -> up = release
    assert k.is_press_edge(False, False) is False         # idle

def test_is_press_edge_single_press_over_a_poll_stream():
    # a held-then-released press yields exactly one edge across the poll stream
    stream = [False, False, True, True, True, False, False]
    edges = sum(k.is_press_edge(p, n) for p, n in zip(stream, stream[1:]))
    assert edges == 1
