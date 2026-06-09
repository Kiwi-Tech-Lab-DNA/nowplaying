# LED visualizer (Display 2)

The appliance is conceived as a **two-display** device:

1. **Display 1 — the 5" HDMI now-playing screen** this repo already drives
   (cover art + title/artist/album/year). See the [README](../README.md).
2. **Display 2 — a HUB75 LED matrix spectrum visualizer**, a **separate piece**
   from the now-playing screen.

This doc captures the design intent / rationale for Display 2. The whole appliance
combines two of Doug's projects: the audio visualizer (Display 2) + on-Pi song ID
(Display 1).

## Status: built (2026-06)

Display 2 is **implemented and running** on the dev Pi. The native rebuild below
is done; this doc is now the *why*, and the **as-built specifics live in
[CLAUDE.md](../CLAUDE.md)** ("Display 2 — the LED visualizer"). In short:

- `np_viz.py` — pure render math, 10 modes ported from the songid web GLSL
  visualizer plus a native **mode 11 "Block Spectrum"** (`test_np_viz.py`).
  `np_matrix.py` — the IO half (mic→numpy FFT→HUB75), with a `SpectrumReader`
  capture thread and a vectorized `VizRenderer` for Pi-3 speed
  (`test_np_matrix_viz.py` pins it to `np_viz`).
- Runs as its own `nowplaying-viz.service`, pinned via `isolcpus=3`. Shares the
  USB mic with the recognizer through an ALSA `dsnoop` device (`asound.conf`).
- Mode 10 "Album Embers" colors itself from the now-playing track's cover art.
- Still open: real cover-art coupling is done; the `adafruit-hat-pwm` mapping is
  optional pending a soldered GPIO4→GPIO18 jumper.

## Aesthetic / intent

A **Daft Punk-style dot-matrix LED panel** — a glowing, animated spectrum
visualizer that reacts to whatever's playing in the room, complementing the
album-art screen. Form-factor inspiration: petrudesign.com's "Smart Now Playing
Vinyl Record Stand" (walnut frame, diffused LED-matrix spectrum, knobs). See
[hardware-bom.md](hardware-bom.md) for the enclosure / diffuser / BOM.

## Two implementations: desktop prototype vs. Pi build

These are **different programs**, by decision — the desktop rig does not port to
the Pi.

### Desktop GLava rig — **aesthetic prototype only**

A prototype exists on **Doug's desktop machine** (not the Pi), used purely to
explore the *look*:

- Driven by **GLava** (a GLSL audio visualizer).
- A **custom GLSL shader** with a **horizontal rainbow** color scheme; modes
  explored.
- Audio fed from the **Logitech BRIO** mic.
- Hosted under **Hyprland** with **float + opaque** window rules.

It is a windowed desktop GLSL app and exists only to nail down the aesthetic.
The **GLava config itself stays on Doug's desktop** as a separate reference —
it is **not** part of this repo and is not deployed to the Pi.

### Pi build — **native HUB75 reimplementation** (decided)

The Pi visualizer is **rebuilt natively** as **mic → FFT → HUB75**, driven by
**[hzeller `rpi-rgb-led-matrix`](https://github.com/hzeller/rpi-rgb-led-matrix)**
(GPIO bit-bang, **no OpenGL**). GLava is **not** reused on the Pi.

Why a rebuild rather than a port:

1. **No OpenGL on the matrix path.** `rpi-rgb-led-matrix` bit-bangs GPIO; there
   is no GL context, so GLava's GL 3.3 requirement is irrelevant here.
2. **GLava can't hold state across frames.** It exposes only 5 uniforms
   (`audio_l`, `audio_r`, `audio_sz`, `screen`, `prev`) with **no time/frame
   uniform**, and `prev` is intra-frame, not cross-frame. So autonomous motion
   and fading trails are **impossible** in GLava. Anything stateful — a
   bouncing/trailing animation, a real game loop — has to live in the
   Python/HUB75 build. That is exactly why Display 2 is reimplemented, not
   ported.

So: the desktop GLava rig defines the aesthetic; the shipped visualizer is a
native `rpi-rgb-led-matrix` program reading the mic, running an FFT, and driving
the HUB75 panel directly.

## Runtime controls (Display 1 touch)

Mode, brightness, and mic-sensitivity (the visualizer **gain**) are adjustable
**live from Display 1's touchscreen** — no redeploy. The bottom-left LED-grid
**chip** (left of RE-CHECK, on both the now-playing and recently-played cards)
opens a controls page with mode ◀ ▶, brightness − +, and mic-sensitivity − +.

Because the visualizer is a **separate process** from the daemon, the daemon
hands changes over a tiny JSON control file, polled by the visualizer just like
`CoverPalette` polls the cover manifest:

- **Pure core:** `np_control.py` (stdlib-only — the mode-wrap / clamp / step logic
  *and* the atomic file read/write; `test_np_control.py`). Mode wraps 1..11; gain
  steps 0.25 over 0.25..4.0; brightness steps 0.1 over 0.1..1.0 (floored above 0
  so a step-down can't black the panel).
- **Daemon side** (`nowplaying.py`): the bottom-left chip (`np_display.in_viz_button`)
  opens a modal (`_viz_controls_screen`, sibling of the album-detail modal). While
  it's up, the touch thread routes taps through `np_display.viz_control_hit` to its
  own ‹/›/−/+ buttons. Each tap updates the daemon's in-memory state and rewrites
  the control file.
- **Visualizer side** (`np_matrix.VizControls`): polls the file (~0.4 s) and
  applies — gain/brightness are set on the live `VizRenderer` (read per frame, so
  instant); a mode change rebuilds the renderer and attaches/drops the Mode-10
  `CoverPalette`. `NP_VIZ_MODE` still pins the mode (and disables runtime mode
  switching) for a manual/debug run.

**Persistence / override:** the control file (`viz_control.json`) lives in the
persistent state dir (`np_store`'s — `/data` on a field unit, XDG off-Pi), so the
last-chosen values **survive reboot** and **override** `config.toml`'s
`[visualizer]` defaults. A fresh box has no file, so config applies. *Footgun:*
once touched, editing `[visualizer]` + redeploy won't change the live panel until
that file is removed.

## Spectrum reactive range (which frequencies move the panel)

Two stages turn the mic into the `AUDIO_SZ=256` log-spaced levels the modes draw,
and both are now tunable from `config.toml [visualizer]` (no per-box env — see the
`device-config-via-toml` rule). These are **deploy-time** knobs (not the live touch
controls), so edit + `./deploy.sh` to retune.

1. **`np_matrix.Spectrum.read`** (IO/numpy): FFT (`FFT_SIZE=2048`, `44.1 kHz`
   → 21.5 Hz/bin), EMA `smoothing`, optional per-bin **`tilt`** (dB/octave treble
   lift), then a `min_db`/`max_db` dB window → 0..1.
2. **`np_viz.log_gravity`** (pure/tested): log-bins those FFT bins onto the 256
   columns over a **`[min_hz, max_hz]`** source band, peak-per-column + gravity.

**The problem this fixes:** the original binning spread the 256 columns over FFT
bins 1..1024 — DC to **Nyquist (~22 kHz)**. But room music has almost no energy
above a few kHz, so the upper ~half of the panel mapped to dead air and only the
bass visibly moved. `log_gravity` now takes `min_bin`/`max_bin` (default = the
legacy full band, so the shader-fidelity tests are unchanged); `np_matrix` derives
them from `min_hz`/`max_hz` and passes them, concentrating the columns on the band
that actually has energy so the **whole panel reacts**.

**Knobs** (`config.toml [visualizer]`):
- **`max_hz`** (default 8000) — high edge of the reactive band. *The main lever.*
  Lower it if the top still looks dead; `0` restores the legacy Nyquist band.
- **`min_hz`** (default 0 → FFT bin 1, ~21 Hz) — low edge.
- **`tilt`** (default 0) — +dB/octave above 1 kHz. Tune `max_hz` first; raise
  `tilt` (try 3–6) only if bass still drowns the rest *within* the band.
- **`min_db`/`max_db`** (−100/−30) — the dB→0..1 window. **`smoothing`** (0.6).

**Calibrating:** set `debug = true` (or `NP_VIZ_DEBUG=1` for a manual run) and
watch `journalctl -u nowplaying-viz -f` — the `SpectrumReader` prints low/mid/high
band averages (`np_viz.band_levels`) ~1×/s. If `high` stays near 0 while music
plays, the top of the panel is dead → lower `max_hz` or raise `tilt` until all
three move. (The `NP_PNG` preview uses a synthetic bass-weighted demo spectrum, so
it can't show real-room treble deadness — calibrate on the panel.)

## Hardware context

- **Personal / prototype board:** Raspberry Pi 3 B/B+ (the unit this repo
  targets and drives Display 1 on). The matrix is pinned to an isolated CPU core
  (`isolcpus`) with recognition on the rest.
- **Product board target:** Raspberry Pi **Zero 2 W**.

Full bill of materials, power architecture, diffuser stack, and productization
notes are in **[hardware-bom.md](hardware-bom.md)**.

## Relationship to recognition

Song recognition is **not** tied to the visualizer. Recognition runs **on the
Pi via `shazamio`** (see `recognizer.py`); the desktop GLava prototype is purely
the visualizer and shares no recognition path with it. (`feed.py` /
`songid` is a *legacy* desktop bridge, unrelated to Display 2.)
