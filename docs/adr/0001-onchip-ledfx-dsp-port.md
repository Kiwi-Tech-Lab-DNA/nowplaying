# Board 1 viz: port LedFx's audio DSP into WLED-MM, not its effects

**Status:** accepted (2026-06-23) — supersedes the §4.2 "port LedFx effects into `FX.cpp`" note in `docs/esp32-appliance-design.md`.

## Context

Board 1 (the ESP32-S3 visualizer + room ear) runs a custom WLED-MM build. Stock
WLED-MM audio effects (GEQ) look bad — bass-heavy, treble-dead, flickery. LedFx
is the target aesthetic. The first attempt was to hand-port individual LedFx 2D
effects into native WLED `FX.cpp` modes (e.g. `mode_2DEqualizerLF`, fx 230).

## Decision

**Abandon porting LedFx *effects*. Port LedFx's *audio-analysis pipeline* instead.**
The quality lives in LedFx's shared DSP, not its (trivial) draw code. Concretely,
rewrite WLED-MM's `postProcessFFTResults()` (vendored
`wled-audioreactive/audio_reactive.h`) to add the three things LedFx has and WLED
lacks: **(1)** per-band adaptive AGC — divide each band by its own slow-decaying
rolling peak (`ExpFilter` decay≈0.01 / rise≈0.99), the fix for "bass drowns
treble"; **(2)** a hard silence gate — compute `db_spl` and zero the whole
spectrum below `min_volume`; **(3)** proper temporal smoothing (rise/decay
`ExpFilter`). Mel/log band spacing is already approximated by WLED's `fftAddAvg`,
so it's a tuning knob, not a rewrite. Fix the *data* (`fftResult[]`) and **every**
spectrum effect inherits the LedFx look — no per-effect porting.

## Constraints captured (the rejected alternatives)

- **On-chip rendering is mandatory for the product.** The only accepted fallback
  is reverting to the **Pi + HDMI appliance** (the current shipping product).
- **Cloud-hosted LedFx is rejected** (no-go), and **Pi→ESP32 LedFx streaming over
  wifi is rejected** (wifi-channel contention caused fps problems on the old rig).
- **Full LedFx cannot run on the ESP32** (CPython/numpy/scipy/aubio stack; no
  viable MicroPython path) — so "LedFx on the chip" means *its look*, via the DSP
  port, plus WLED's on-chip UI. Config-authoring stays on the bench in real LedFx.

## Consequences

- The GIF effects the user wants are **independent of this port**: Gifplayer = WLED-MM's
  stock "Image" effect (`mode_image`, exists today); Keybeat2d = a small new
  beat-synced GIF effect driven by `samplePeak`.
- A/B reference for the port = a **wired Adalight rig** (LedFx `adalight.py` serial
  out → USB → WLED `wled_serial.cpp` Adalight-in → panel), replacing the flaky
  wifi-DDP rig. Use the S3's native USB jack (not the CH343 bridge) to avoid baud limits.
- The "port effects" *strategy* (hand-porting many LedFx effects) is abandoned in favour
  of fixing `fftResult[]` once. The §9.2 pinout block in `bus_manager.cpp` is kept regardless.
- **Update (2026-06-26):** `mode_2DEqualizerLF` (fx 230) itself was NOT thrown away — it was
  kept and is the **live boot look** ("Mountain", `def.ps=3`). The DSP-port decision above
  still holds (fx 230 renders the corrected `fftResult[]`, same as any spectrum effect would);
  fx 230 just happens to be the chosen renderer + custom palette for the hero look. See
  `firmware/board1/equalizer/README.md`.
