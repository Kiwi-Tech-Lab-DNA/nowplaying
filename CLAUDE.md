# CLAUDE.md

This file provides guidance to Claude Code (claude.ai/code) when working with code in this repository.

## What this is

A standalone "now playing" desk appliance on a Raspberry Pi 3B+. A USB mic hears the room, the Pi recognizes the song (shazamio), and renders cover art + metadata on a 5" portrait HDMI panel written directly to `/dev/fb0` (no X/Wayland). Touch over USB drives a RE-CHECK button. See `README.md` for the hardware story.

It is a **two-display** appliance. **Display 1** is the now-playing HDMI screen above. **Display 2** is a HUB75 LED-matrix spectrum visualizer (`np_viz.py` + `np_matrix.py`, its own `nowplaying-viz.service`) that reacts to the room audio — built and running as of 2026-06.

> **Current dev rig = TWO Pis (2026-06-09).** Running both displays on one Pi flickers the panel — Display-1's `/dev/fb0` writes contend with the panel's CPU-bit-banged refresh (see the `display2-flicker-root-cause` memory). So the dev rig is **split**: the **main Pi** (`np`/`nowplaying`) runs Display 1 + the recognizer; a dedicated **panel Pi** (`viz`/`vis.local`) runs *only* the visualizer (`provision-viz.sh`). Each Pi has its **own** USB mic (so no `dsnoop` share); a LAN sync (`nowplaying-sync.service`) bridges the touch controls + cover from the main Pi to the panel. On a **single-Pi build** (the product target) both displays instead share one USB mic via an ALSA `dsnoop` device. See the Display 2 section below, `docs/led-visualizer.md`, and `docs/product-architecture.md`.

**This repo is the canonical source. The Pi has no git** — it runs deployed copies in `~/now-playing/`. Code reaches the Pi only via `./deploy.sh`. Never assume the Pi mirrors the working tree unless a deploy just ran.

## Commands

```bash
./deploy.sh [host]              # scp *.py + config + assets to the MAIN Pi (default host `np`); restarts nowplaying (+ nowplaying-viz only if installed there — it is NOT, on the two-Pi rig)
ssh np 'journalctl -u nowplaying -f'        # Display 1 / recognizer live logs (main Pi)

# Display 2 lives on its OWN Pi now (the two-Pi split). It is provisioned/updated separately:
./provision-viz.sh viz          # provision OR update the panel Pi (idempotent); copies viz code + units
ssh viz 'journalctl -u nowplaying-viz -f'   # Display 2 visualizer logs (panel Pi)
ssh viz 'journalctl -u nowplaying-sync -f'  # panel Pi LAN sync (pulls control + cover from the main Pi)

python3 -m pytest               # run the pure-logic tests (host machine, no Pi/hardware needed)
python3 -m pytest test_np_silence.py -k rms   # single test / pattern

# Off-Pi visual preview — every renderer honors NP_PNG to write a file instead of /dev/fb0:
NP_PNG=/tmp/out.png python3 np_display.py    # the now-playing card
NP_PNG=/tmp/out.png python3 np_splash.py     # the boot splash
NP_FORCE_SETUP=1 NP_PNG=/tmp/out.png python3 np_display.py   # the setup/onboarding card
NP_PNG=/tmp/viz.png python3 np_matrix.py     # contact sheet of all 14 visualizer modes (needs PIL)
NP_VIZ_MODE=10 NP_PNG=/tmp/viz.png python3 np_matrix.py      # just one mode
NP_PNG=/tmp/clock.png python3 np_clock.py 9:08   # the Display-2 idle clock (shown when the room is silent)
python3 np_clock.py 12:08                     # same, as ASCII to the terminal (no PIL)
```

There is no pytest config and no linter — tests are plain `pytest` over `test_*.py`. If `pytest` isn't installed on your host, run a test file directly with the stdlib runner:
`python3 -c "import inspect,test_np_viz as t; [f() for n,f in inspect.getmembers(t,inspect.isfunction) if n.startswith('test_')]"` (swap in any `test_*` module).

## Architecture

### The "pure helpers vs. IO module" split

The central design rule: **rendering/audio/filesystem IO is quarantined from logic so the logic is unit-testable on any machine** (no PIL, numpy, evdev, ALSA, or framebuffer needed). When adding a feature, put the decision/math in a pure module and the IO in the matching heavy one.

- **Pure, dependency-free (stdlib only), have `test_*.py`:** `np_progress.py` (progress-bar timing), `np_idle.py` (recent-plays ring + listening-pulse level), `np_pager.py` (recently-played mosaic paging + swipe-gesture classification), `np_setup.py` (WiFi-QR payload + online/offline decision), `np_silence.py` (RMS, the "is it stopped" debounce, and `SilenceGate` — the per-window streaming silence debounce Display 2 uses to gate its idle clock), `np_viz.py` (Display 2: the LED visualizer's render math — log+gravity spectrum binning, all 14 modes incl. the time-driven scrolling-shape family 12–14, the `ember_palette` color chooser; `test_np_viz.py`), `np_clock.py` (Display 2: the idle-clock bitmap font + 12h/24h text + centered framebuffer render shown when the room is silent; `test_np_clock.py`).
- **Heavy IO, no host-runnable tests:** `np_display.py` (composes the portrait canvas with Pillow, rotates to 800×480, packs RGB565, writes `/dev/fb0`; owns touch→canvas coordinate mapping), `np_store.py` (mirrors the idle ring to disk as JPEG thumbs + a JSON manifest), `np_splash.py`, `recognizer.py` (ALSA `arecord` capture + shazamio; shazamio imported lazily so parsing/duration helpers test without it), `np_matrix.py` (Display 2: mic→numpy FFT→HUB75 panel; numpy/PIL/rgbmatrix imported lazily — `test_np_matrix_viz.py` pins its vectorized renderer to `np_viz` using only numpy).

### The daemon (`nowplaying.py`)

One capture→recognize→render loop plus a touch thread, driving a small mode state machine. Modes:
- **SETUP** — when `np_setup.nmcli_is_online()` is false: shows the WiFi-onboarding QR card, polls until connectivity is `full`.
- **NOW PLAYING** — a track is identified; redraws ~1×/s to animate a live progress bar (seeded from the Shazam match offset), and schedules the next identify near the song's end (duration-aware), else every ~25s.
- **IDLE** — after a run of recognition misses (`IDLE_AFTER`): a mosaic of recent album covers (9 per page, swipe to page through up to `RECENT_MAX`) + a breathing "LISTENING…" pulse. Idle flips on **recognition misses, never on silence** (speech must not read as music). The idle re-identify poll is itself **silence-gated**: each cycle does a cheap local `np_silence` mic probe and skips the Shazam call entirely while the room is below the audible floor (so an overnight-silent box makes ~zero network calls), spending a real identify only once sound returns — still speech-safe, since a talking room stays above the floor and keeps polling.
- **SILENCE shortcut** — a song caught early with a known duration would park the loop on a long wait; sustained room silence (`np_silence`, ~15s hold) is the speech-proof signal that the music *stopped*, breaking the wait to re-identify early.

`render()` in the daemon is the single funnel into `np_display`; `np_idle.remember()` mutates one module-level `recent` list — the only state held across identifies — and `np_store` persists it.

### Display 2 — the LED visualizer (`np_matrix.py` + `np_viz.py`)

A **separate process** from the daemon (its own `nowplaying-viz.service`) — and, on the current dev rig, a **separate Pi** (see the two-Pi note at the top) — driving a 64×32 HUB75 panel via hzeller `rpi-rgb-led-matrix`. Same pure-vs-IO split: `np_viz.py` is the stdlib-only render math (14 modes — 10 ported from the songid web GLSL visualizer, a native Mode 11 "Block Spectrum", and the native time-driven scrolling-shape family Modes 12–14 — and log+gravity spectrum binning); `np_matrix.py` is the IO half (mic→numpy FFT→panel). Key facts for anyone touching it:

- **Two paths to the same frame.** `np_viz.render()` is the pure, per-LED reference renderer the tests pin. `np_matrix.VizRenderer` is a **vectorized numpy twin** that actually drives the panel (the per-LED Python loop is too slow on a Pi 3); `test_np_matrix_viz.py` asserts they match byte-for-byte (±1/255). Change the visuals in `np_viz` first (with a test), then mirror into `VizRenderer`.
- **Capture is decoupled from render.** A `SpectrumReader` thread continuously drains the mic (`arecord`) + runs the FFT/gravity into a "latest levels" slot; the render loop samples that slot at its own FPS. This is what prevents `arecord` overruns when a frame is slow.
- **Idle clock on silence.** A quiet room has no music to visualize, so the spectrum just twitches on the mic noise floor. `Spectrum` computes a per-window RMS that `SpectrumReader` feeds to a `np_silence.SilenceGate`; after `[visualizer] clock_hold_seconds` (~15s) of sub-`clock_rms` quiet the render loop draws `np_clock` (a cached bitmap clock — `ClockFace` re-renders only on a minute tick / colon blink, so it costs ~0 per frame) instead of the spectrum, snapping back the instant sound returns. This is **independent of the daemon's** SILENCE/IDLE logic (a different process, the room mic not the song state) — it only decides Display 2's idle face. Off with `[visualizer] clock=false`; format/blink via `clock_24h`/`clock_blink`.
- **Reactive band is tunable.** `log_gravity` log-spreads the 256 columns over a `[min_hz, max_hz]` source band (not Nyquist — room music dies above a few kHz, so the uncapped band left the upper panel dead); `Spectrum` adds a per-bin `tilt` (dB/oct) + `min_db`/`max_db` window. All in `config.toml [visualizer]` (`min_hz`/`max_hz`/`tilt`/`min_db`/`max_db`/`smoothing`), currently `max_hz=6000`, `tilt=4`. Calibrate with `[visualizer] debug=true` / `NP_VIZ_DEBUG=1` → low/mid/high band print in the viz journal.
- **Mic sharing.** On a **single-Pi build**, the visualizer and the recognizer both open `shared_mic`, an ALSA **`dsnoop`** device (`asound.conf` → `/etc/asound.conf`) — raw `hw`/`plughw` is single-client. On the **two-Pi dev rig** there's only one mic client per box, so `dsnoop` isn't needed: the panel Pi maps `shared_mic` straight to its mic (`asound-viz.conf`) and the main Pi does likewise to its mic. Either way `[audio] mic = "shared_mic"` in `config.toml` is identical on both boxes; only the per-box `/etc/asound.conf` backing differs.
- **Mode 10 "Album Embers"** colors its embers from the now-playing cover: `np_matrix` reads the newest cover from `np_store`'s manifest, PIL-quantizes it, and `np_viz.ember_palette` picks the two colors. Because the viz runs as **root** and the daemon as **doug**, the unit pins `HOME=/home/doug` so the root process finds the daemon's XDG state dir off-`/data` (a field unit shares `/data`). The active mode is `[visualizer] mode` (currently 10).
- **Scrolling shapes (Modes 12–14) are the only time-driven modes.** 12 "Glow Drift" (soft additive blobs), 13 "Drift Cubes" (isometric shaded solids), 14 "Wire Spin" (rotating wireframe tetrahedra) — a shared field of pseudo-3D shapes drifting right→left. Unlike 1–11, they need **time**: it enters as an explicit `t` (seconds) arg to `render()` / `VizRenderer.render()` (the live loop passes elapsed monotonic time; default `t=0.0` leaves modes 1–11 and all existing tests untouched), so they stay a **pure function of `(levels, t)`** — no hidden state, twin still byte-matched, still testable. The whole field comes from one pure `np_viz._shapes(mode,t,levels,gain)` called identically by the reference and the numpy twin (so per-shape scalars are byte-identical; only per-pixel compositing is vectorized — the same trick Plasma uses). Slot placement is hash-seeded (deterministic "random"); audio drives size+brightness (bass), hue (per-shape spectrum sample), and field density (broadband level gates each slot). Tunable via the `SHAPE_*`/`CUBE_FACES`/`WIRE_LINE` constants in `np_viz.py`.
- **CPU pinning.** `isolcpus=3` on the kernel cmdline reserves a core; `rpi-rgb-led-matrix` auto-pins its refresh thread there. The unit deliberately sets **no** `CPUAffinity` (that would fight the lib). Runs as root with `drop_privileges=0` so the post-GPIO-init mic open keeps audio access.

### Appliance lifecycle (shell scripts)

- **`provision.sh <host>`** — turns a fresh stock Pi OS Lite card into the appliance (apt deps, venv, code, systemd units). Idempotent; leaves the system **writable** with no WiFi preseeded so it boots into the comitup onboarding hotspot (the real customer first-run).
- **`harden.sh <host> [lock|unlock|relock]`** — locks the field unit: a writable `/data` credential carve-out + overlayfs read-only root, so the hard 5V power toggle can never corrupt the SD card. The header documents hard-won facts (the `overlayroot=tmpfs:recurse=0` token is load-bearing — default `recurse=1` would make `/data` ephemeral). To deploy to a locked unit: `unlock` → `deploy.sh` → `relock`. `np_store` writes to `/data` only when it's a real mountpoint, falling back to an XDG dir off-Pi/pre-lockdown.

### systemd ordering

`nowplaying-prep.service` (unbinds fbcon so the console cursor never draws over the UI) → `nowplaying-splash.service` (paints "warming up" during cold boot) → `nowplaying.service` (the app, which overwrites the splash with the first real frame). **`nowplaying-viz.service`** (Display 2) is independent of that HDMI chain — on a single-Pi build it orders `After=nowplaying.service` so the recognizer sets the shared mic's gain before the visualizer reads it. On the **two-Pi rig** the visualizer is on its own Pi, so that ordering is moot — the panel Pi sets its own mic gain in `provision-viz.sh` and runs `nowplaying-viz` + `nowplaying-sync` (installed by `provision-viz.sh`); the main Pi's `nowplaying-viz` is **disabled**. The Display-1 units are installed/enabled by `provision.sh`.

## Key constraints / decisions

- Recognition uses **`shazamio`**, not `songrec` (no arm64 package, no Rust on the Pi). Works because the Pi is on Python 3.13 with the **`audioop-lts`** backport (3.13 removed stdlib `audioop`). For a shipped product, swap to a licensed API (AudD / ACRCloud) behind a proxy.
- Display rotation is **software** (portrait canvas → 800×480 panel), so there are no `config.txt` HDMI hacks.
- The venv is created with `--system-site-packages` so numpy/Pillow/evdev come from apt, not pip; `requirements.txt` only carries shazamio, audioop-lts, qrcode. **`rgbmatrix` is NOT in the venv** — it's pip-installed into system `python3`, which is why `nowplaying-viz.service` runs `/usr/bin/python3` (not the venv) while `nowplaying.service` uses the venv.
- On a single-Pi build the mic is shared via ALSA `dsnoop` (`asound.conf`), addressed by card **name** (`CARD=Device`) since onboard audio is blacklisted for HUB75 timing (so the USB mic is card 0). The dsnoop slave pins the mic's native S16_LE/mono/44.1k (it must — `dsnoop` binds raw `hw`, which can't sample-rate-convert). The **two-Pi rig** has one mic client per box, so each uses a plain single-client `plug`→`hw` map instead (`asound-viz.conf` on the panel Pi; a BRIO map on the main Pi) — no `dsnoop`. The card is still addressed by name. `recognizer.set_capture_gain()` resolves the real ALSA card from `arecord -l` when the mic is an alias like `shared_mic`, so gain lands on the right hardware (C-Media `Device`, Logitech `BRIO`, …).

## Useful env vars

`NP_MIC` (ALSA device), `NP_ROTATE` (panel orientation, default 90), `NP_PNG` (render to file), `NP_FORCE_SETUP` (pin the setup card), `NP_SILENCE_RMS` / `NP_SILENCE_DEBUG` (silence-floor calibration — run `python3 np_silence.py` to print live RMS), `NP_STATE_DIR` (override the idle-ring persistence dir; the visualizer reads it too, to find covers for Album Embers), `NP_VIZ_MODE` (force one visualizer mode, overriding `[visualizer] mode`), `NP_VIZ_DEBUG` (log the visualizer's low/mid/high spectrum bands to its journal, for tuning the `[visualizer] min_hz`/`max_hz`/`tilt` reactive range). The Display-2 idle clock is config-only (`[visualizer] clock`/`clock_24h`/`clock_blink`/`clock_rms`/`clock_hold_seconds`) — no env var; preview it off-Pi with `NP_PNG`/ASCII via `np_clock.py`.
