# Physical knobs — handoff (resume here when the parts arrive)

Three rotary encoders to control the Display-2 visualizer's **mode**, **brightness**,
and **mic sensitivity** with physical knobs — no touch, no redeploy. This doc is the
pick-up point: what's done, what the hardware is, and the exact remaining work.

## Status (2026-06-12)

- ✅ **Pure logic done + tested.** `np_knobs.py` + `test_np_knobs.py` (green on the host
  via the stdlib runner). It turns an encoder's absolute count into `np_control` actions
  and owns the brightness hardware/software split. Nothing here needs hardware.
- ✅ **Hardware wired + verified (2026-06-12).** 3 encoders chained, address jumpers
  soldered (A0→0x37, A1→0x38), powered from the RGB Matrix Bonnet's broken-out **5V**
  pad (no 3V3 on this bonnet's front row; seesaw takes 3–5V), SDA/SCL/GND to the bonnet.
  `i2cdetect -y 1` on `nowplaying` shows **0x36 0x37 0x38**.
- ✅ **Reader + fake harness done (2026-06-12).** `np_matrix.KnobReader` (the polling
  thread), `_SeesawBackend` / `_FakeKnobBackend` (swappable), the `NP_KNOBS_FAKE`
  keyboard harness + `python3 np_matrix.py knobs` headless entry, config keys (`knobs`,
  `<axis>_reverse`, `<axis>_counts_per_detent`, `knob_settle_seconds`), and
  `test_np_matrix_knobs.py` (seed/glitch/reload-then-persist/coalesce, green on host).
  **Verified on real hardware 2026-06-12**: deployed with `knobs=true`, all three
  encoders drive their axis (CW=up, no reverse), the journal shows each `knobs:`
  write applied on the next frame (`viz controls:`), panel reacts live. Deps were
  hand-installed on the Pi (`adafruit-blinka adafruit-circuitpython-seesaw` into
  system python3) — **still need to fold into `provision.sh` (item 4)** so a
  re-provision keeps them.
- ⏳ **Still IO-pending:** runtime hw-brightness combine (item 2 — the brightness knob
  currently drives *software* dim only), provisioning deps + I2C-enable (item 4), and
  the sync-ownership flip (item 5; moot on the single-Pi product). Details below.
- 📦 **Parts:** 3× #5880 I2C QT rotary encoders, 2× #4399 50mm STEMMA QT cables, 1×
  #4397 QT→female-socket jumper. (All arrived + installed.)

## Decisions already locked (don't re-litigate)

| Knob | Controls | Notes |
|------|----------|-------|
| Mode | `viz_control.mode` 0..`np_control.MODE_MAX` | detent → `mode_next`/`mode_prev`, wraps. MODE_MAX is **derived** from `np_viz.MODE_NAMES` (currently 36 = Lyrics) — never hardcode or "sanity-check" a fixed top |
| Brightness | **combined** hw+sw | one 0–1 value → `matrix.brightness` (0–100) **and** the software multiply; `np_knobs.split_brightness` |
| Mic | `viz_control.gain` 0.25–4.0 | software viz reactivity **only** — never ALSA, never recognition |

- **Hardware = Adafruit I2C QT (#5880, seesaw).** Chosen over bare GPIO encoders because
  the seesaw decodes quadrature on its own MCU → the Pi can't miss steps while the matrix
  bit-bangs the refresh. Only uses the bonnet's free **I2C** bus (4 wires total).
- **Owner = the panel Pi** (the box running the visualizer). This is also exactly the
  single-Pi product design.
- **Push switches: unbound in v1.** The encoders have them; we deliberately don't wire
  them yet (a clicky-dead button is worse UX than none). Blackout-on-push is a later
  IO-only add.

## Hardware bring-up (physical, ~30 min)

1. **Address jumpers** (so the three chain on one bus): leave knob #1 at default **0x36**;
   solder-bridge **A0** on knob #2 → **0x37**; solder-bridge **A1** on knob #3 → **0x38**.
   (These addresses are `np_knobs.DEFAULT_LAYOUT`.)
2. **Chain them:** encoder→encoder→encoder with the two #4399 cables; the #4397 jumper
   takes the chain head to the bonnet's **SDA (GPIO2) / SCL (GPIO3) / 3V3 / GND**. The
   bonnet leaves these free (Adafruit's own pinout confirms) — tap them via a 2×20
   stacking header *or* solder to the bonnet's SDA/SCL pads (it has no Qwiic connector).
3. **Enable I2C** on the panel Pi: `sudo raspi-config nonint do_i2c 0` (or `dtparam=i2c_arm=on`).
4. **Scan:** `i2cdetect -y 1` should show **0x36 0x37 0x38**. If a knob is missing,
   recheck its jumper/cable before touching software.

## Software remaining (the IO half)

All in `np_matrix.py` (the panel-side IO process) + provisioning. `np_knobs` is the pure
core it drives — use its API, don't re-implement value logic.

### 1. `KnobReader` thread in `np_matrix.py`
Mirror the `SpectrumReader`/`LyricsFace` lazy-import pattern (import `adafruit_seesaw`
inside the thread so the host stays clean). Loop ~30–60 Hz:
- **seed each knob's `last_count` from a FIRST read of its seesaw position, not 0** —
  the seesaw keeps its accumulated count across a viz-service restart, so a 0 baseline
  would look like a huge turn. (`np_knobs.apply_rotation` also caps any delta past
  `MAX_DETENTS_PER_POLL` as a glitch and just resyncs the baseline — both layers matter:
  the seed avoids a discarded first poll, the cap survives mid-run counter resets.)
- read each knob's seesaw position;
- per knob: `state, baseline = np_knobs.apply_rotation(state, knob, last_count, pos)`;
- store `baseline` back as `last_count`; if `state` changed, **reload-then-persist**:
  `state = np_control.load(dir, state)` immediately before the apply+`np_control.save`,
  so a touch-UI write between knob polls isn't clobbered with stale values (the daemon's
  touch handler does the same on its side). Then signal the render loop to re-read.
- **Coalesce persists on a fast spin:** apply live immediately (the Event below), but
  write the file only once the knob settles (~200 ms quiet) — every *mode* write triggers
  a full `VizRenderer` rebuild in `maybe_apply`, and a spin across 37 modes would
  otherwise mean dozens of SD writes + rebuilds in a second.
- Build the `Knob` list from config (`[visualizer]`), falling back to
  `np_knobs.DEFAULT_LAYOUT`.

Why persist instead of apply directly: it reuses the *one* funnel. `VizControls.maybe_apply`
already polls `viz_control.json` via `np_control.load` and applies it —
the knob just becomes another writer of that file, exactly like the touch UI. For snappier
feel than the 0.4s poll, set a `threading.Event` the loop checks to call `maybe_apply`
immediately after a knob write.

### 2. Runtime hardware brightness (the "combined" range)
Today `hw_brightness` is init-only: `opts.brightness = cfg["hw_brightness"]` (in
`_run_panel`), and software brightness is the per-frame multiply `* self.brightness`
(`VizRenderer`, set in `VizControls.maybe_apply`). The live `matrix` object exists in the
render loop (`matrix = RGBMatrix(...)`, used at the `SwapOnVSync` call). (Symbol names,
not line numbers — the file moves too fast for line refs.) To make brightness combined:
- when the control's `brightness` changes,
  `hw, sw = np_knobs.split_brightness(brightness, hw_max=cfg["hw_brightness"])` —
  **pass the configured ceiling**: it's a power/heat cap (currently 70), and the default
  `hw_max=100` would let a full knob override it;
- set `renderer.brightness = sw` (software, existing) **and** `matrix.brightness = hw`
  (hardware — the hzeller binding exposes it as a live-settable property).
- `maybe_apply` doesn't currently see `matrix`; either pass it in, or return the desired
  `hw` and set `matrix.brightness` in the loop where `matrix` is in scope. **Verify on the
  bench that setting `matrix.brightness` live doesn't flash the panel.**

### 3. `NP_KNOBS_FAKE` bench harness (build with the IO; lets you test pre-hardware)
An env-gated fake that feeds counts from the keyboard (e.g. `m`/`M` = mode down/up, etc.)
into the same `apply_rotation` path, so the *entire* control flow is exercisable on the
host and on the Pi before the encoders land. Keep the seesaw read behind the same
interface so the fake and real reader are swappable. (The systemd unit has no TTY — the
fake is a foreground-run-only tool.)

### 4. Provisioning (`provision-viz.sh`)
- **copy `np_knobs.py`** — it's already in the script's explicit file list, but keep it
  there: the moment `np_matrix` imports it, a panel Pi provisioned without it ImportErrors.
- **deps** into *system* python3 (the viz uses `/usr/bin/python3`, not the venv) — extend
  the pip line at step [3/9]: add `adafruit-blinka adafruit-circuitpython-seesaw`
  (`--break-system-packages`, like rgbmatrix). Blinka pulls `lgpio` on Bookworm.
  *Fallback if Blinka is heavy:* read the seesaw registers over `smbus2` directly —
  Blinka drags a heavy platform-detection stack onto a Pi OS Lite box, and the encoder
  register read is ~30 lines.
- **enable I2C** as a new step (`raspi-config nonint do_i2c 0`).

### 5. Sync ownership flip (make the panel authoritative)
`nowplaying-sync.sh:37` currently pulls `viz_control.json` main→panel. With the knobs
writing it locally on the panel, **remove `--include='viz_control.json'`** there, else the
main Pi's push clobbers the knob values. Cover + lyrics keep syncing. (The Display-1 touch
viz-screen then no longer drives the panel — harmless; removing it is an optional follow-up.
On the single-Pi product there's no sync at all, so this is moot.)

### 6. Config keys (`config.toml [visualizer]`)
Add: `knobs = true`, the per-knob layout (address → axis, plus optional `reverse` /
`counts_per_detent`), and the brightness split floor if we want it tunable. Defaults live
in `np_knobs.DEFAULT_LAYOUT` / the `HW_BRIGHT_*` constants.

## Verify (in order)
1. Host: `python3 -m pytest test_np_knobs.py` (or stdlib runner) — already green.
2. Host/Pi: `NP_KNOBS_FAKE` — drive mode/brightness/gain from the keyboard, watch
   `viz_control.json` change and the panel react.
3. Bench: `i2cdetect` shows 0x36/0x37/0x38; turn each real knob → right axis moves, right
   direction (flip `reverse` per knob if backwards); confirm no missed steps on a fast spin;
   confirm `matrix.brightness` change doesn't flash.

## Risks to confirm on the bench
- Setting `matrix.brightness` live mid-refresh — documented, unbenchmarked here. Watch for flicker.
- I2C reads vs refresh timing — reads are tiny; throttle to ~30 Hz if any contention shows.
- Bonnet header physical access (stacking header vs solder pads) depends on the mount.
- `counts_per_detent` — #5880 reports 1/detent in Adafruit's examples; if a real knob
  double-steps, bump it in config (the carry logic is already tested).

## Key files
- `np_knobs.py` / `test_np_knobs.py` — pure core (done, incl. the `MAX_DETENTS_PER_POLL`
  glitch cap and the `split_brightness(…, hw_max=)` ceiling).
- `np_control.py` — the value funnel (`apply_action`, `wrap_mode`, clamps) the knobs reuse.
- `np_matrix.py` — IO host: `VizControls.maybe_apply`, `VizRenderer` software brightness,
  `_run_panel` (matrix options + render loop). Find by symbol, not line number.
- `nowplaying-sync.sh` — the `viz_control.json` include to drop (step 5).
- `provision-viz.sh` — file copy list (has `np_knobs.py`), step [3/9] deps, add I2C enable.
