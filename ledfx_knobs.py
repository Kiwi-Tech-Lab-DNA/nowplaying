#!/usr/bin/env python3
"""Physical-knob control for LedFx on the standalone appliance.

The appliance's three Adafruit I2C seesaw rotary encoders (0x36/0x37/0x38) drive
the np_viz visualizer today. This daemon points the *same* hardware at **LedFx's
REST API** instead, so the knobs control LedFx effects on the HUB75 panel:

    mode  (0x37) -> cycle a curated list of "looks" (an effect or a saved preset)
    bright(0x36) -> the LedFx virtual's max_brightness (0.1 .. 1.0)
    gain  (0x38) -> a numeric field of the active effect (default "speed")

Design posture matches the rest of the appliance: the pure quadrature/detent
maths is REUSED from the tested `np_knobs` core (detents/consumed_count/Knob/
is_press_edge); this file is only the IO half — seesaw reads + LedFx HTTP calls —
and the seesaw import is lazy so the daemon stays runnable/testable off-Pi.

Test off-hardware against a running LedFx (drives the panel via the DDP bridge):
    python3 ledfx_knobs.py --simulate "mode:+1"          # one look forward
    python3 ledfx_knobs.py --simulate "bright:-2,mode:+3" # several axes at once

Run on the Pi (real encoders):
    python3 ledfx_knobs.py --ledfx http://127.0.0.1:8888 --virtual hub75-esp32
"""
import argparse
import json
import os
import sys
import time
import urllib.error
import urllib.request

# Pure, tested detent core from the appliance. Only the stdlib-safe helpers —
# NOT apply_rotation (that folds through np_control's np_viz mode model).
from np_knobs import (DEFAULT_LAYOUT, MAX_DETENTS_PER_POLL, Knob,
                      consumed_count, detents)
# Just the toast-file IO (stdlib-safe, no viz coupling): on each knob turn we drop
# a feedback payload in the shared state dir so the now-playing daemon overlays a
# mode/brightness/gain toast on the 5" LCD. See np_control.save_ledfx_toast.
from np_control import LEDFX_TOAST_FILE, save_ledfx_toast

# A "look" is one entry the mode knob cycles to. Three shapes:
#   {"label", "preset": <id>, "effect_id": <type>}                 -> a saved (user) preset
#   {"label", "preset": <id>, "effect_id": <type>, "category": "ledfx_presets"} -> built-in
#   {"label", "effect": <type>, "config": {...}}                   -> a bare effect
# Defaults: the diamond presets + a spread of matrix effects/presets.
DEFAULT_LOOKS = [
    {"label": "Ripple", "preset": "ripple", "effect_id": "diamond2d"},
    {"label": "Heartbeat", "preset": "heartbeat", "effect_id": "diamond2d"},
    {"label": "Ocean", "preset": "ocean", "effect_id": "diamond2d"},
    {"label": "Neon Pulse", "preset": "neon-pulse", "effect_id": "diamond2d"},
    {"label": "Sunset", "preset": "sunset", "effect_id": "diamond2d"},
    # synced one-word lyrics (custom lyrics2d effect reads the daemon's lyrics.json;
    # empty config auto-detects the nowplaying state dir). Falls back to black when
    # the track has no synced lyrics.
    {"label": "Lyrics", "effect": "lyrics2d", "config": {}},
    {"label": "Graphic EQ", "effect": "equalizer2d",
     "config": {"bands": 32, "peak_marks": True, "gradient": "Rainbow"}},
    # a built-in preset (exercises "category")
    {"label": "EQ Flare", "preset": "flare", "effect_id": "equalizer2d",
     "category": "ledfx_presets"},
    # bare matrix effects, default config
    {"label": "Plasma", "effect": "plasma2d", "config": {}},
    {"label": "Matrix Rain", "effect": "digitalrain2d", "config": {}},
    {"label": "Bands", "effect": "bands_matrix", "config": {}},
    {"label": "Noise", "effect": "noise2d", "config": {}},
    {"label": "Blade", "preset": "blade", "effect_id": "keybeat2d",
     "category": "ledfx_presets"},
]

BRIGHT_MIN, BRIGHT_MAX, BRIGHT_STEP = 0.1, 1.0, 0.1
GAIN_MIN, GAIN_MAX, GAIN_STEP = 0.0, 5.0, 0.2
POLL_HZ = 30


def _clamp(v, lo, hi):
    return max(lo, min(hi, v))


def _state_dir(override=None):
    """The nowplaying shared state dir where Display 1 (nowplaying.py) looks for
    the knob-toast file. Mirrors np_store.state_dir's order without importing it
    (np_store pulls in PIL): an explicit override / NP_STATE_DIR env wins, else the
    appliance's XDG dir. Returns the first one we can create, or None (toasts off —
    knob control still works)."""
    for d in (override, os.environ.get("NP_STATE_DIR"),
              os.path.expanduser("~/.local/share/nowplaying")):
        if not d:
            continue
        try:
            os.makedirs(d, exist_ok=True)
            return d
        except OSError:
            continue
    return None


class LedFxControl:
    """Holds the live control state and pushes changes to LedFx over REST."""

    def __init__(self, base, virtual, looks, gain_field="speed", toast_dir=None):
        self.base = base.rstrip("/")
        self.virtual = virtual
        self.looks = looks
        self.gain_field = gain_field
        self.look_idx = 0
        self.brightness = BRIGHT_MAX
        self.gain = 1.0
        # where to drop the LCD knob-toast (None → feature off); seq lets the
        # watcher tell consecutive writes apart even at sub-mtime granularity.
        self.toast_dir = toast_dir
        self._toast_seq = 0

    # --- HTTP -------------------------------------------------------------
    def _api(self, method, path, body=None):
        url = f"{self.base}{path}"
        data = json.dumps(body).encode() if body is not None else None
        req = urllib.request.Request(url, data=data, method=method,
                                     headers={"Content-Type": "application/json"})
        try:
            with urllib.request.urlopen(req, timeout=4) as r:
                return json.loads(r.read() or "{}")
        except (urllib.error.URLError, ValueError) as e:
            print(f"[ledfx_knobs] API {method} {path} failed: {e}", flush=True)
            return None

    # --- axis actions -----------------------------------------------------
    def apply_look(self, idx):
        look = self.looks[idx]
        if "preset" in look:
            # category defaults to your saved presets; set "ledfx_presets" for a
            # built-in (e.g. equalizer2d's "flare").
            r = self._api("PUT", f"/api/virtuals/{self.virtual}/presets", {
                "category": look.get("category", "user_presets"),
                "effect_id": look["effect_id"],
                "preset_id": look["preset"],
            })
        else:
            r = self._api("POST", f"/api/virtuals/{self.virtual}/effects", {
                "type": look["effect"], "config": look.get("config", {}),
            })
        ok = bool(r and r.get("status") == "success")
        print(f"[ledfx_knobs] look -> {look['label']} ({'ok' if ok else 'FAIL'})",
              flush=True)
        # re-assert brightness: a fresh effect resets the virtual's dim
        self.push_brightness()
        return ok

    def push_brightness(self):
        # /api/virtuals/{id} nests the virtual under its id key:
        #   {"status": ..., "<id>": {"config": {...}, ...}}
        data = self._api("GET", f"/api/virtuals/{self.virtual}")
        if not data:
            return False
        conf = (data.get(self.virtual) or {}).get("config")
        if not conf:
            return False
        conf["max_brightness"] = round(self.brightness, 3)
        # config updates go through POST /api/virtuals {id, config} — the
        # per-virtual PUT is reserved for activate/deactivate.
        r = self._api("POST", "/api/virtuals",
                      {"id": self.virtual, "config": conf})
        return bool(r and r.get("status") == "success")

    def push_gain(self):
        # the third knob nudges a numeric field of the *active* effect (e.g.
        # diamond2d "speed"); harmless no-op if this effect lacks that field.
        eff = self._api("GET", f"/api/virtuals/{self.virtual}/effects")
        if not eff or "effect" not in eff:
            return False
        etype = eff["effect"].get("type")
        if self.gain_field not in (eff["effect"].get("config") or {}):
            print(f"[ledfx_knobs] gain: '{self.gain_field}' not on {etype}, skipped",
                  flush=True)
            return False
        r = self._api("PUT", f"/api/virtuals/{self.virtual}/effects", {
            "type": etype, "config": {self.gain_field: round(self.gain, 3)},
        })
        return bool(r and r.get("status") == "success")

    def _emit_toast(self, axis):
        """Best-effort: write the live knob state to the shared toast file so the
        now-playing daemon pops a mode/brightness/gain overlay on its LCD. Never
        raises — the readout is optional; knob control must not depend on it."""
        if not self.toast_dir:
            return
        self._toast_seq += 1
        save_ledfx_toast(self.toast_dir, {
            "seq": self._toast_seq,
            "axis": axis,
            "label": self.looks[self.look_idx].get("label", "?"),
            "brightness": round(self.brightness, 3),
            "gain": round(self.gain, 3),
            "gain_min": GAIN_MIN,
            "gain_max": GAIN_MAX,
        })

    def step(self, axis, d):
        """Apply `d` signed detents to one axis."""
        if not d:
            return
        if axis == "mode":
            self.look_idx = (self.look_idx + d) % len(self.looks)
            self.apply_look(self.look_idx)
        elif axis == "brightness":
            self.brightness = _clamp(self.brightness + d * BRIGHT_STEP,
                                     BRIGHT_MIN, BRIGHT_MAX)
            print(f"[ledfx_knobs] brightness -> {self.brightness:.2f}", flush=True)
            self.push_brightness()
        elif axis == "gain":
            self.gain = _clamp(self.gain + d * GAIN_STEP, GAIN_MIN, GAIN_MAX)
            print(f"[ledfx_knobs] gain ({self.gain_field}) -> {self.gain:.2f}",
                  flush=True)
            self.push_gain()
        else:
            return
        self._emit_toast(axis)


# --- seesaw IO backend (lazy import, like np_matrix.KnobReader) ------------
class SeesawBackend:
    """Reads absolute encoder counts from the chained #5880 seesaws over I2C."""

    def __init__(self, addresses):
        import board  # noqa: lazy — only present on the Pi
        import busio
        from adafruit_seesaw import digitalio, rotaryio, seesaw
        self._i2c = busio.I2C(board.SCL, board.SDA)
        self._enc = {}
        for addr in addresses:
            ss = seesaw.Seesaw(self._i2c, addr=addr)
            self._enc[addr] = rotaryio.IncrementalEncoder(ss)
        self._digitalio, self._seesaw = digitalio, seesaw

    def read_positions(self):
        return {addr: enc.position for addr, enc in self._enc.items()}


class FakeBackend:
    """Off-hardware backend: counts are injected programmatically for testing."""

    def __init__(self, addresses):
        self.counts = {addr: 0 for addr in addresses}

    def read_positions(self):
        return dict(self.counts)


def run_loop(control, layout, backend):
    """Poll the encoders forever, folding each turn into LedFx."""
    # seed baselines from a FIRST read — the seesaw keeps its count across a
    # restart, so a 0 baseline would look like a giant turn (np_knobs lesson).
    last = backend.read_positions()
    print("[ledfx_knobs] running; turn a knob.", flush=True)
    period = 1.0 / POLL_HZ
    while True:
        pos = backend.read_positions()
        for knob in layout:
            old, new = last.get(knob.address, 0), pos.get(knob.address, 0)
            d = detents(old, new, knob.counts_per_detent, knob.reverse)
            if abs(d) > MAX_DETENTS_PER_POLL:
                # Glitch read, not a real turn: the chained I2C seesaws
                # occasionally return INT32_MIN (-2147483648) over the bus, which
                # detents() turns into a huge bogus step that oscillates the panel
                # (look/brightness flip-flop). Resync the baseline and apply
                # nothing — mirrors np_knobs.apply_rotation's max_detents guard.
                last[knob.address] = new
                continue
            if d:
                control.step(knob.axis, d)
                last[knob.address] = consumed_count(
                    old, d, knob.counts_per_detent, knob.reverse)
        time.sleep(period)


def simulate(control, layout, spec):
    """Apply a one-shot 'axis:delta,axis:delta' spec and exit (for testing)."""
    by_axis = {k.axis: k for k in layout}
    for part in spec.split(","):
        axis, _, delta = part.strip().partition(":")
        axis = axis.strip()
        if axis not in by_axis:
            print(f"[ledfx_knobs] unknown axis '{axis}'", flush=True)
            continue
        control.step(axis, int(delta))


def main():
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("--ledfx", default="http://127.0.0.1:8888")
    p.add_argument("--virtual", default="hub75-esp32")
    p.add_argument("--gain-field", default="speed",
                   help="effect config field the gain knob nudges")
    p.add_argument("--state-dir", default=None,
                   help="nowplaying state dir for the LCD knob-toast file "
                        "(default: $NP_STATE_DIR or ~/.local/share/nowplaying)")
    p.add_argument("--simulate", metavar="SPEC",
                   help="apply 'mode:+1,bright:-2' once and exit (no hardware)")
    args = p.parse_args()

    layout = DEFAULT_LAYOUT
    toast_dir = _state_dir(args.state_dir)
    if toast_dir:
        print(f"[ledfx_knobs] LCD knob-toasts -> {os.path.join(toast_dir, LEDFX_TOAST_FILE)}",
              flush=True)
    else:
        print("[ledfx_knobs] no writable state dir; LCD knob-toasts disabled",
              flush=True)
    control = LedFxControl(args.ledfx, args.virtual, DEFAULT_LOOKS,
                           gain_field=args.gain_field, toast_dir=toast_dir)

    if args.simulate:
        simulate(control, layout, args.simulate)
        return

    try:
        backend = SeesawBackend([k.address for k in layout])
    except Exception as e:
        sys.exit(f"[ledfx_knobs] seesaw init failed ({e}). "
                 f"On the Pi: enable I2C + install adafruit-circuitpython-seesaw. "
                 f"Off-Pi, use --simulate.")
    run_loop(control, layout, backend)


if __name__ == "__main__":
    main()
