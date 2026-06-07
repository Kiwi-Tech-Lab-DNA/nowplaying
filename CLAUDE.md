# CLAUDE.md

This file provides guidance to Claude Code (claude.ai/code) when working with code in this repository.

## What this is

A standalone "now playing" desk appliance on a Raspberry Pi 3B+. A USB mic hears the room, the Pi recognizes the song (shazamio), and renders cover art + metadata on a 5" portrait HDMI panel written directly to `/dev/fb0` (no X/Wayland). Touch over USB drives a RE-CHECK button. See `README.md` for the hardware story and the LED-visualizer ("Display 2") plans in `docs/`.

**This repo is the canonical source. The Pi has no git** — it runs deployed copies in `~/now-playing/`. Code reaches the Pi only via `./deploy.sh`. Never assume the Pi mirrors the working tree unless a deploy just ran.

## Commands

```bash
./deploy.sh [host]              # scp *.py + assets to the Pi (default host `np`) and restart the service
ssh np 'journalctl -u nowplaying -f'   # live logs
python3 -m pytest               # run the pure-logic tests (host machine, no Pi/hardware needed)
python3 -m pytest test_np_silence.py -k rms   # single test / pattern

# Off-Pi visual preview — every renderer honors NP_PNG to write a file instead of /dev/fb0:
NP_PNG=/tmp/out.png python3 np_display.py    # the now-playing card
NP_PNG=/tmp/out.png python3 np_splash.py     # the boot splash
NP_FORCE_SETUP=1 NP_PNG=/tmp/out.png python3 np_display.py   # the setup/onboarding card
```

There is no pytest config and no linter — tests are plain `pytest` over `test_*.py`.

## Architecture

### The "pure helpers vs. IO module" split

The central design rule: **rendering/audio/filesystem IO is quarantined from logic so the logic is unit-testable on any machine** (no PIL, numpy, evdev, ALSA, or framebuffer needed). When adding a feature, put the decision/math in a pure module and the IO in the matching heavy one.

- **Pure, dependency-free (stdlib only), have `test_*.py`:** `np_progress.py` (progress-bar timing), `np_idle.py` (recent-plays ring + listening-pulse level), `np_pager.py` (recently-played mosaic paging + swipe-gesture classification), `np_setup.py` (WiFi-QR payload + online/offline decision), `np_silence.py` (RMS + "is it stopped" debounce).
- **Heavy IO, no host-runnable tests:** `np_display.py` (composes the portrait canvas with Pillow, rotates to 800×480, packs RGB565, writes `/dev/fb0`; owns touch→canvas coordinate mapping), `np_store.py` (mirrors the idle ring to disk as JPEG thumbs + a JSON manifest), `np_splash.py`, `recognizer.py` (ALSA `arecord` capture + shazamio; shazamio imported lazily so parsing/duration helpers test without it).

### The daemon (`nowplaying.py`)

One capture→recognize→render loop plus a touch thread, driving a small mode state machine. Modes:
- **SETUP** — when `np_setup.nmcli_is_online()` is false: shows the WiFi-onboarding QR card, polls until connectivity is `full`.
- **NOW PLAYING** — a track is identified; redraws ~1×/s to animate a live progress bar (seeded from the Shazam match offset), and schedules the next identify near the song's end (duration-aware), else every ~25s.
- **IDLE** — after a run of recognition misses (`IDLE_AFTER`): a mosaic of recent album covers (9 per page, swipe to page through up to `RECENT_MAX`) + a breathing "LISTENING…" pulse. Idle flips on **recognition misses, never on silence** (speech must not read as music). The idle re-identify poll is itself **silence-gated**: each cycle does a cheap local `np_silence` mic probe and skips the Shazam call entirely while the room is below the audible floor (so an overnight-silent box makes ~zero network calls), spending a real identify only once sound returns — still speech-safe, since a talking room stays above the floor and keeps polling.
- **SILENCE shortcut** — a song caught early with a known duration would park the loop on a long wait; sustained room silence (`np_silence`, ~15s hold) is the speech-proof signal that the music *stopped*, breaking the wait to re-identify early.

`render()` in the daemon is the single funnel into `np_display`; `np_idle.remember()` mutates one module-level `recent` list — the only state held across identifies — and `np_store` persists it.

### Appliance lifecycle (shell scripts)

- **`provision.sh <host>`** — turns a fresh stock Pi OS Lite card into the appliance (apt deps, venv, code, systemd units). Idempotent; leaves the system **writable** with no WiFi preseeded so it boots into the comitup onboarding hotspot (the real customer first-run).
- **`harden.sh <host> [lock|unlock|relock]`** — locks the field unit: a writable `/data` credential carve-out + overlayfs read-only root, so the hard 5V power toggle can never corrupt the SD card. The header documents hard-won facts (the `overlayroot=tmpfs:recurse=0` token is load-bearing — default `recurse=1` would make `/data` ephemeral). To deploy to a locked unit: `unlock` → `deploy.sh` → `relock`. `np_store` writes to `/data` only when it's a real mountpoint, falling back to an XDG dir off-Pi/pre-lockdown.

### systemd ordering

`nowplaying-prep.service` (unbinds fbcon so the console cursor never draws over the UI) → `nowplaying-splash.service` (paints "warming up" during cold boot) → `nowplaying.service` (the app, which overwrites the splash with the first real frame).

## Key constraints / decisions

- Recognition uses **`shazamio`**, not `songrec` (no arm64 package, no Rust on the Pi). Works because the Pi is on Python 3.13 with the **`audioop-lts`** backport (3.13 removed stdlib `audioop`). For a shipped product, swap to a licensed API (AudD / ACRCloud) behind a proxy.
- Display rotation is **software** (portrait canvas → 800×480 panel), so there are no `config.txt` HDMI hacks.
- The venv is created with `--system-site-packages` so numpy/Pillow/evdev come from apt, not pip; `requirements.txt` only carries shazamio, audioop-lts, qrcode.

## Useful env vars

`NP_MIC` (ALSA device), `NP_ROTATE` (panel orientation, default 90), `NP_PNG` (render to file), `NP_FORCE_SETUP` (pin the setup card), `NP_SILENCE_RMS` / `NP_SILENCE_DEBUG` (silence-floor calibration — run `python3 np_silence.py` to print live RMS), `NP_STATE_DIR` (override the idle-ring persistence dir).
