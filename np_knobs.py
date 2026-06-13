#!/usr/bin/env python3
"""Display 2 physical knobs — encoder counts → control actions (pure core).

Three rotary encoders (Adafruit I2C QT / seesaw, #5880, chained on the panel
Pi's free I2C bus) drive the same three runtime settings the Display-1 touch UI
already exposes: the visualizer **mode**, its **brightness**, and its mic
**gain**. Each seesaw decodes its own quadrature and reports an *absolute*
accumulated position over I2C, so the host just samples a counter — it cannot
miss steps even while the matrix bit-bangs its refresh (which is exactly why we
chose the I2C encoders over raw-GPIO ones; see CLAUDE.md / docs).

This module is the **pure, stdlib-only** half (same posture as np_control /
np_clock / np_lyrics): it turns a knob's `(old_count, new_count)` into the
np_control action list and folds it through `np_control.apply_action`, and it
owns the brightness hardware/software split. No I2C, no seesaw, no numpy — the
IO half (a `KnobReader` thread in np_matrix that polls the seesaws, persists
viz_control.json, and drives the panel/NeoPixels) imports this and stays off the
host test path. So the whole count→state translation is unit-testable here.

A knob turn is just N detents of one axis: e.g. +2 detents on the mode knob ==
two `mode_next` taps. That keeps the knobs and the touch buttons a single code
path — np_control is still the one funnel that clamps/wraps/persists.

Push switches: the #5880 encoders have them, but v1 leaves them unbound (a knob
that turns is the whole feature; a clicky-but-dead button is the only push UX
worse than none — see CLAUDE.md). Wiring a push (e.g. brightness-push = panel
blackout) is an IO-layer follow-up; nothing here precludes it.
"""
from dataclasses import dataclass

import np_control

# Each controllable axis → its (increase, decrease) np_control action pair. The
# knob's "clockwise" detents emit the first; counter-clockwise the second. This
# is the only place the knob→action mapping lives, so adding an axis is one row.
AXES = {
    "mode":       ("mode_next", "mode_prev"),
    "gain":       ("gain_up", "gain_down"),
    "brightness": ("bright_up", "bright_down"),
}

# Counts the seesaw reports per physical detent. The #5880's PEC11 reports 1
# count/detent in Adafruit's own examples; kept configurable per knob in case a
# different encoder (or a 2x/4x-quadrature variant) is swapped in on a custom
# board. >1 means we accumulate a carry instead of jumping multiple steps/detent.
DEFAULT_COUNTS_PER_DETENT = 1

# Sanity cap on detents per poll. A seesaw counter reset (encoder brown-out, I2C
# glitch, or just the viz service restarting while the seesaw keeps its
# accumulated count and a fresh reader baseline of 0) shows up as a huge bogus
# delta — tens of thousands of "detents". Unbounded, that grinds through that
# many apply_action folds and lands mode on a random value (gain/brightness
# merely saturate, but mode WRAPS). No human exceeds ~8 detents in a 30 Hz poll
# window, so anything bigger is treated as a glitch: apply nothing, resync the
# baseline to the new count.
MAX_DETENTS_PER_POLL = 8

# Push switch: the #5880 routes its encoder's push to seesaw GPIO 24 (Adafruit's
# own guide). The IO half reads it as INPUT_PULLUP — low while pressed — and feeds
# the raw level to is_press_edge so a HELD button fires a single event, not one per
# poll. v1 binds a press to exactly one thing: dismiss Display 1's knob-feedback
# toast for the axis currently being adjusted (the daemon matches the pressed knob's
# axis to the live toast). A press from any other knob is intentionally a no-op,
# reserved for a future binding (per-knob action / blackout).
PUSH_PIN = 24


def is_press_edge(prev_down, now_down):
    """True only on the poll where a push switch goes from up to down (a fresh
    press). Level→edge so holding the button fires once, not every poll. Pure, so
    the IO reader's debounce stays host-testable."""
    return bool(now_down) and not bool(prev_down)


# Brightness split: the matrix's hardware PWM dim (0..100) preserves color depth,
# where scaling 8-bit pixels in software crushes it — so dim with hardware first
# and only fall to software below the floor where the panel's PWM stops dimming
# cleanly. The single 0..1 knob value decomposes into both (see split_brightness).
HW_BRIGHT_MAX = 100
HW_BRIGHT_FLOOR = 4


@dataclass(frozen=True)
class Knob:
    """One physical encoder: its I2C address, the axis it drives, and per-unit
    wiring quirks. `reverse` flips a backwards-mounted encoder so clockwise still
    means 'up'. Immutable — it's config, not state (the live count lives in the
    IO reader)."""
    address: int
    axis: str
    reverse: bool = False
    counts_per_detent: int = DEFAULT_COUNTS_PER_DETENT


# Default physical layout: the three chained encoders at the default seesaw
# address (0x36) plus the two address-jumper bumps (0x37, 0x38). The axis each
# address drives is just a label here — swap two rows to re-assign which physical
# knob does what without re-jumpering the boards (done 2026-06-12 to put brightness
# on 0x36 and mode on 0x37). Per-knob reverse / counts-per-detent still override
# from config.toml [visualizer]; the IO reader builds the live layout from there.
DEFAULT_LAYOUT = (
    Knob(0x36, "brightness"),
    Knob(0x37, "mode"),
    Knob(0x38, "gain"),
)


def detents(old_count, new_count, counts_per_detent=DEFAULT_COUNTS_PER_DETENT, reverse=False):
    """Signed whole detents turned between two absolute encoder counts. Truncates
    toward zero so a partial detent (when counts_per_detent > 1) doesn't over- or
    under-shoot — the leftover is recovered via consumed_count(). `reverse` flips
    direction. A no-op turn (or sub-detent jitter) returns 0."""
    raw = int(new_count) - int(old_count)
    cpd = max(1, int(counts_per_detent))
    steps = int(raw / cpd)                      # toward zero: whole detents only
    return -steps if reverse else steps


def consumed_count(old_count, detents_turned, counts_per_detent=DEFAULT_COUNTS_PER_DETENT, reverse=False):
    """The absolute count the caller should adopt as its new baseline after
    applying `detents_turned` whole detents. Equals new_count when the move was a
    whole number of detents; when counts_per_detent > 1 it leaves the fractional
    remainder so a slow turn accumulates instead of dropping counts."""
    cpd = max(1, int(counts_per_detent))
    raw_steps = -detents_turned if reverse else detents_turned
    return int(old_count) + raw_steps * cpd


def rotation_actions(axis, detents_turned):
    """The np_control action list for turning `axis` by `detents_turned` (signed):
    |detents| repeats of the increase action (positive) or decrease action
    (negative). Unknown axis or zero detents → no actions."""
    pair = AXES.get(axis)
    if not pair or not detents_turned:
        return []
    action = pair[0] if detents_turned > 0 else pair[1]
    return [action] * abs(int(detents_turned))


def apply_rotation(state, knob, old_count, new_count, max_detents=MAX_DETENTS_PER_POLL):
    """Fold a knob turn into the control state. Returns (new_state, baseline):
    the state after stepping `knob`'s axis by the detents between old/new counts
    (clamped/wrapped by np_control), and the count to store as the next baseline.
    Pure — never mutates `state`. With no movement, returns the normalized state
    and old_count unchanged. A delta past `max_detents` is a counter glitch/reset,
    not a turn — nothing is applied and the baseline resyncs to `new_count`."""
    d = detents(old_count, new_count, knob.counts_per_detent, knob.reverse)
    s = np_control.clamp_state(state)
    if abs(d) > max(1, int(max_detents)):
        return s, int(new_count)
    for action in rotation_actions(knob.axis, d):
        s = np_control.apply_action(s, action)
    return s, consumed_count(old_count, d, knob.counts_per_detent, knob.reverse)


def split_brightness(effective, hw_max=HW_BRIGHT_MAX):
    """Decompose one 0..1 brightness into (hw_brightness 0..hw_max, software 0..1)
    for the combined-range dim. Dims with hardware PWM across the range (color
    depth preserved), engaging software scaling only below HW_BRIGHT_FLOOR — the
    point where the panel's hardware dim stops being clean. `hw_max` is the
    configured hardware ceiling ([visualizer] hw_brightness — a power/heat cap,
    NOT always 100; the IO half must pass it or a full knob would override the
    cap). `effective` is the stored viz_control brightness, clamped to
    np_control's range; at 1.0 this is (hw_max, 1.0) == the configured full, so
    it's backward-compatible with software-only behavior.

    (Within np_control's current 0.1..1.0 floor the result is always (hw, 1.0) —
    pure hardware dimming. The software branch is what extends the bottom toward
    near-black once BRIGHT_MIN is lowered, which a physical knob makes safe since
    the control is always recoverable by turning back up.)"""
    e = np_control.clamp_brightness(effective)
    hw_max = max(HW_BRIGHT_FLOOR, int(hw_max))
    hw = round(e * hw_max)
    if hw >= HW_BRIGHT_FLOOR:
        return hw, 1.0
    hw = HW_BRIGHT_FLOOR
    sw = np_control.clamp_brightness(e * hw_max / hw)
    return hw, sw
