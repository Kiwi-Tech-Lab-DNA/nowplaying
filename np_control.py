#!/usr/bin/env python3
"""Display 2 runtime controls — mode / brightness / mic-sensitivity state.

The now-playing daemon (Display 1, `nowplaying.py`) owns a touch UI that lets the
user switch the LED visualizer's mode, dim it, and change its mic sensitivity
(the visualizer `gain`) live, with no redeploy. Because the visualizer
(`np_matrix.py`) is a *separate process*, the daemon hands those choices over a
tiny JSON control file in the shared state dir; the visualizer polls it (just as
`CoverPalette` polls the cover manifest) and applies them.

This module is the pure, stdlib-only core of that channel: the mode-wrap / clamp
/ step *logic* AND the control-file read/write (json + os only — no PIL, numpy,
ALSA, or framebuffer), so it stays runnable and unit-testable on any machine,
the same posture as np_config. It imports np_viz (also stdlib) only to learn the
valid mode range from the one mode table.

State is a plain `{"mode", "gain", "brightness"}` dict:
- mode       : CLOCK_MODE(0) or 1..max(np_viz.MODE_NAMES) — 0 shows the idle clock,
               1..N pick a visualizer render mode; stepping wraps across the whole set
- gain       : GAIN_MIN..GAIN_MAX — spectrum amplification ("mic sensitivity")
- brightness : BRIGHT_MIN..BRIGHT_MAX — software dim of the rendered colors (0..1)

The control file *overrides* config.toml's `[visualizer]` values once written and
survives reboot (it lives in the persistent state dir), which is the point — a
live runtime choice should stick. A fresh box has no file, so config defaults
apply. (Footgun: editing `[visualizer]` + redeploy won't change the live values
until the control file is removed.)
"""
import json
import os

import np_viz

# Valid (selectable) mode range. The visualizer's render modes come from np_viz's
# one mode table (1..N). Two SYNTHETIC faces bracket them, neither an np_viz mode:
# mode 0 is "Clock" (np_clock instead of the spectrum — handy for a quiet placement
# or just to read the time), and the last slot is "Lyrics" (np_lyrics one-word-at-
# a-time, when the now-playing track has synced lyrics; np_matrix renders both, the
# same way it swaps in the clock on silence). So the selectable range is
# CLOCK_MODE..LYRICS_MODE and stepping wraps across all of it.
CLOCK_MODE = 0
CLOCK_NAME = "Clock"
LYRICS_MODE = max(np_viz.MODE_NAMES) + 1    # synthetic, sits after the viz modes
LYRICS_NAME = "Lyrics"
MODE_MIN = CLOCK_MODE                       # the clock sits first in the cycle
MODE_MAX = LYRICS_MODE                      # ...lyrics last, viz modes between


def mode_name(m):
    """Display name for a selectable mode: 'Clock' for CLOCK_MODE, 'Lyrics' for
    LYRICS_MODE, otherwise the viz mode table's name ('?' for an unknown value).
    The one place mode→label lives, so Display 1's controls and the visualizer's
    logs agree."""
    m = int(m)
    if m == CLOCK_MODE:
        return CLOCK_NAME
    if m == LYRICS_MODE:
        return LYRICS_NAME
    return np_viz.MODE_NAMES.get(m, "?")

# Spectrum amplification ("mic sensitivity"): the songid Gain slider. 1.0 is the
# shipped default; the range/step give a useful spread without a dead or clipped
# panel at the extremes.
GAIN_MIN, GAIN_MAX, GAIN_STEP = 0.25, 4.0, 0.25
# Software brightness, 0..1. Floored above 0 so a step-down can't black the panel
# (and leave the user with no visible feedback to step it back up).
BRIGHT_MIN, BRIGHT_MAX, BRIGHT_STEP = 0.1, 1.0, 0.1

# The control file the daemon writes and the visualizer reads, in the state dir.
CONTROL_FILE = "viz_control.json"

# A SEPARATE, transient nav-signal file written by the visualizer's KnobReader (a
# knob *press*) and polled by the daemon. Deliberately not CONTROL_FILE: a momentary
# press must never perturb the persistent mode/gain/brightness state. The reverse
# direction of the control channel — the only way a press read by the root viz
# process reaches the daemon that owns Display 1.
NAV_FILE = "viz_nav.json"

# The six touch actions the Display 1 controls page can request.
ACTIONS = ("mode_next", "mode_prev", "gain_up", "gain_down", "bright_up", "bright_down")

# Last-resort defaults if a caller hands apply_action/save outright garbage; the
# real defaults come from config.toml via the caller's fallback (see clamp_state).
DEFAULTS = {"mode": np_viz.MODE_DEFAULT, "gain": 1.0, "brightness": 1.0}


def _round(x):
    return round(x, 3)                       # keep the file free of float drift


def wrap_mode(mode, delta):
    """Step `mode` by `delta` (+1 next / -1 prev), wrapping within MODE_MIN..MAX
    (so 'next' off the last mode lands on the first, and vice versa)."""
    span = MODE_MAX - MODE_MIN + 1
    return (int(mode) - MODE_MIN + delta) % span + MODE_MIN


def clamp_mode(m):
    return min(MODE_MAX, max(MODE_MIN, int(m)))


def clamp_gain(g):
    return _round(min(GAIN_MAX, max(GAIN_MIN, float(g))))


def clamp_brightness(b):
    return _round(min(BRIGHT_MAX, max(BRIGHT_MIN, float(b))))


def _field(value, clamp, fallback):
    """`clamp(value)`, or `fallback` when value is missing/garbage (e.g. a string
    or None where a number is expected) — the per-field defensive read."""
    try:
        return clamp(value)
    except (TypeError, ValueError):
        return fallback


def parse(raw, fallback):
    """A validated `{mode,gain,brightness}` from arbitrary `raw` (typically parsed
    JSON or in-memory state), each field clamped into range and falling back to
    `fallback`'s value when absent or unusable. A non-dict `raw` returns `fallback`
    wholesale. `fallback` must already be a complete, valid state (build one with
    clamp_state). Mirrors np_config's posture: bad input degrades, never raises."""
    out = dict(fallback)
    if not isinstance(raw, dict):
        return out
    if "mode" in raw:
        out["mode"] = _field(raw["mode"], clamp_mode, fallback["mode"])
    if "gain" in raw:
        out["gain"] = _field(raw["gain"], clamp_gain, fallback["gain"])
    if "brightness" in raw:
        out["brightness"] = _field(raw["brightness"], clamp_brightness, fallback["brightness"])
    return out


def clamp_state(raw):
    """Normalize an arbitrary state-ish dict (e.g. config.toml's [visualizer]
    values) into a complete, in-range state. The canonical way to build the
    fallback/initial state a caller passes to parse()/load()."""
    return parse(raw, DEFAULTS)


def apply_action(state, action):
    """The state after one controls-page `action` (see ACTIONS). Pure: returns a
    new dict, never mutates `state`; an unknown action is a no-op. `state` is
    normalized first so a stale/partial dict can't leak out of range."""
    s = clamp_state(state)
    mode, gain, bright = s["mode"], s["gain"], s["brightness"]
    if action == "mode_next":
        mode = wrap_mode(mode, +1)
    elif action == "mode_prev":
        mode = wrap_mode(mode, -1)
    elif action == "gain_up":
        gain = clamp_gain(gain + GAIN_STEP)
    elif action == "gain_down":
        gain = clamp_gain(gain - GAIN_STEP)
    elif action == "bright_up":
        bright = clamp_brightness(bright + BRIGHT_STEP)
    elif action == "bright_down":
        bright = clamp_brightness(bright - BRIGHT_STEP)
    return {"mode": mode, "gain": gain, "brightness": bright}


def load(dirpath, fallback):
    """Control state from CONTROL_FILE in `dirpath`, falling back per-field to
    `fallback` on a missing dir/file, unreadable file, or bad JSON. Never raises
    — config problems must not take down either process."""
    if not dirpath:
        return dict(fallback)
    try:
        with open(os.path.join(dirpath, CONTROL_FILE)) as f:
            raw = json.load(f)
    except (OSError, ValueError):
        return dict(fallback)
    return parse(raw, fallback)


def save(dirpath, state, durable=True):
    """Atomically write `state` (normalized) to CONTROL_FILE in `dirpath`. True on
    success, False (logged) on no dir or any IO error — best-effort like
    np_store.save_recent, so a read-only/absent layer can't crash the daemon.

    `durable=False` skips the fsync: the write is still atomic (os.replace), it just
    isn't forced to the platter before returning. The live-knob path uses this so a
    fast spin can rewrite the file every poll without blocking the reader thread on
    ~30 SD syncs/sec; the caller hardens the final settled value with a durable
    write. A power cut mid-spin can then lose only the in-progress value, which the
    next read/boot re-derives anyway — an acceptable trade for the responsiveness."""
    if not dirpath:
        return False
    try:
        tmp = os.path.join(dirpath, CONTROL_FILE + ".tmp")
        with open(tmp, "w") as f:
            json.dump(clamp_state(state), f)
            if durable:
                f.flush()
                os.fsync(f.fileno())   # hard-power-cut safety; see np_store.save_recent
        os.replace(tmp, os.path.join(dirpath, CONTROL_FILE))
        return True
    except (OSError, ValueError) as e:
        print("viz control save failed:", e)
        return False


def save_nav(dirpath, axis, seq):
    """Atomically write a nav event — a knob `axis` ('mode'|'gain'|'brightness')
    press with a monotonic `seq` — to NAV_FILE in `dirpath`. True on success, False
    (logged) on no dir / IO error. Best-effort like save(); never raises."""
    if not dirpath:
        return False
    try:
        tmp = os.path.join(dirpath, NAV_FILE + ".tmp")
        with open(tmp, "w") as f:
            json.dump({"axis": str(axis), "seq": int(seq)}, f)
            f.flush()
            os.fsync(f.fileno())
        os.replace(tmp, os.path.join(dirpath, NAV_FILE))
        return True
    except (OSError, ValueError) as e:
        print("viz nav save failed:", e)
        return False


def load_nav(dirpath):
    """The latest nav event as {'axis', 'seq'}, or None on a missing dir/file, bad
    JSON, or a non-dict payload. Never raises — a nav glitch must not crash the
    daemon's watcher."""
    if not dirpath:
        return None
    try:
        with open(os.path.join(dirpath, NAV_FILE)) as f:
            raw = json.load(f)
    except (OSError, ValueError):
        return None
    return raw if isinstance(raw, dict) else None


# --- LedFx knob toast --------------------------------------------------------
# On the standalone appliance the HUB75 panel is driven by LedFx (not np_matrix),
# so the knobs are read by ledfx_knobs.py instead of the viz process. It can't use
# the mode-int model above — its "modes" are LedFx effect/preset *looks* with text
# labels — so it writes a richer, self-describing toast payload here that Display 1
# overlays exactly like a viz-control turn (`_draw_toast` handles both shapes). A
# separate file from CONTROL_FILE: this is a transient feedback signal, never the
# persistent mode/gain/brightness state. Payload keys: label/brightness/gain (+
# gain_min/gain_max for the bar range, axis, and a monotonic seq).
LEDFX_TOAST_FILE = "ledfx_toast.json"


def save_ledfx_toast(dirpath, payload):
    """Atomically write a LedFx knob-toast `payload` dict to LEDFX_TOAST_FILE in
    `dirpath`. True on success, False (logged) on no dir / IO error. Best-effort
    and NOT fsync'd: a fast knob spin rewrites it many times per second (like
    save(durable=False)), and a lost in-flight value just isn't shown. Never
    raises — the knob loop must not depend on the toast landing."""
    if not dirpath:
        return False
    try:
        tmp = os.path.join(dirpath, LEDFX_TOAST_FILE + ".tmp")
        with open(tmp, "w") as f:
            json.dump(dict(payload), f)
        os.replace(tmp, os.path.join(dirpath, LEDFX_TOAST_FILE))
        return True
    except (OSError, ValueError, TypeError) as e:
        print("ledfx toast save failed:", e)
        return False


def load_ledfx_toast(dirpath):
    """The latest LedFx knob-toast payload as a dict, or None on a missing
    dir/file, bad JSON, or a non-dict payload. Never raises — a toast glitch must
    not crash the daemon's watcher."""
    if not dirpath:
        return None
    try:
        with open(os.path.join(dirpath, LEDFX_TOAST_FILE)) as f:
            raw = json.load(f)
    except (OSError, ValueError):
        return None
    return raw if isinstance(raw, dict) else None
