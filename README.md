# nowplaying

A standalone "now playing" desk appliance on a Raspberry Pi 3B+. A USB mic hears
whatever is playing in the room; the Pi recognizes the song (Shazam) and renders
the **cover art + title / artist / album / year** on a 5" portrait HDMI panel,
with a touch **RE-CHECK** button to force a fresh identification.

This repo is the **canonical source**. The Pi runs deployed copies in
`~/now-playing/` — there is no git on the Pi; push changes with `deploy.sh`.

## Hardware
- Raspberry Pi 3 Model B+ — Pi OS Lite 64-bit (Debian 13 / trixie)
- Hosyond 5" IPS HDMI panel, 800×480, **capacitive touch over USB**, mounted portrait
- USB mic — Adafruit Mini USB Mic (C-Media), ALSA card name "Device" (selected by
  name in `config.toml`; the Logitech BRIO was the old dev stand-in)
- HUB75 64×32 LED matrix (Waveshare P4) on an Adafruit RGB Matrix Bonnet — the
  Display 2 spectrum visualizer, a separate panel from this screen, now built and
  running. See [docs/led-visualizer.md](docs/led-visualizer.md) ("Display 2")

Full bill of materials, power architecture, diffuser stack, and productization
notes: [docs/hardware-bom.md](docs/hardware-bom.md).

## Architecture
```
USB mic ──arecord──▶ recognizer.py ──shazamio──▶ {title,artist,album,year,artwork}
                                                         │
 /dev/input/event0 (touch) ──▶ nowplaying.py ◀──────────┘
                                   │  compose portrait frame (Pillow)
                                   ▼
                        np_display.py ──RGB565──▶ /dev/fb0  (5" panel)
```

- **`np_display.py`** — composes the portrait 480×800 card (art + text +
  progress bar + button), rotates to the 800×480 panel, packs RGB565, writes
  `/dev/fb0`. No X/Wayland. Also owns the touch→canvas coordinate mapping
  (`panel_to_canvas`, `in_button`). `NP_PNG=path python3 np_display.py` renders
  the canvas to a file for eyeballing layout off the Pi.
- **`np_progress.py`** — dependency-free timing/format helpers (`fmt_time`,
  `live_position`, `clamp_duration`) shared by the display and the daemon, kept
  separate so the progress math is unit-testable on any machine.
- **`recognizer.py`** — captures from the mic via ALSA `arecord`, recognizes with
  `shazamio` (pure-Python Shazam); returns the same dict shape as
  `songid.extract()`, plus the Shazam match `offset` and a best-effort iTunes
  `duration` (for the progress bar). `shazamio` is imported lazily so the parsing
  and duration helpers test without it.
- **`nowplaying.py`** — the daemon: capture→recognize→render loop plus a touch
  thread. Between identifications it redraws ~1×/s to animate a live progress bar
  (seeded from the match offset + elapsed time) and schedules the next identify
  near the song's end (duration-aware), falling back to every 25 s when the
  length is unknown. Tapping RE-CHECK forces an immediate re-identify.
- **`np_show.py`** — render one track from JSON on stdin (manual testing / the
  legacy desktop bridge).
- **`feed.py`** — *legacy* desktop bridge: ran `songid` off the desktop's BRIO and
  pushed tracks to the Pi over SSH, from before the mic moved onto the Pi. Kept for
  reference; unused once recognition runs on the Pi.
- **`touch_cal.py`** — one-off touch coordinate calibration helper.

## Display 2 — LED visualizer
This screen is **Display 1**. The appliance is **two displays**: the 5" HDMI
now-playing screen here, plus a **HUB75 LED matrix spectrum visualizer** (a Daft
Punk-style dot-matrix panel) — **built and running** as its own
`nowplaying-viz.service`. A desktop GLava rig nailed down the aesthetic; the Pi
visualizer is a native `rpi-rgb-led-matrix` reimplementation (mic → FFT → HUB75,
`np_viz.py` + `np_matrix.py`), not a GLava port. It has 15 spectrum modes plus two
synthetic faces — an idle **Clock** (shown on silence) and a **Lyrics** mode that
flashes the song's words one at a time in sync with the music (word-level timing
from NetEase, line-level from LRCLIB, `np_lyrics.py`). On a single-Pi build both
displays share one USB mic via an ALSA `dsnoop` device; as of 2026-06-09 the dev
rig **runs Display 2 on its own Pi** (a flicker fix — see
[docs/product-architecture.md](docs/product-architecture.md)). Details in
[docs/led-visualizer.md](docs/led-visualizer.md); hardware in
[docs/hardware-bom.md](docs/hardware-bom.md).

## Pi setup (one-time)
```bash
# system packages
sudo apt-get install -y python3-pil python3-numpy python3-evdev fonts-dejavu-core

# python venv (reuses the apt numpy/PIL/evdev)
python3 -m venv --system-site-packages ~/now-playing/venv
~/now-playing/venv/bin/pip install -r requirements.txt

# code + service
scp *.py np:~/now-playing/                       # or ./deploy.sh
sudo cp systemd/nowplaying*.service /etc/systemd/system/
cp systemd/nowplaying-prep.sh ~/now-playing/ && chmod +x ~/now-playing/nowplaying-prep.sh
sudo systemctl daemon-reload
sudo systemctl enable --now nowplaying.service
```

## Everyday use
```bash
./deploy.sh                         # push code changes + restart the service
ssh np 'journalctl -u nowplaying -f'  # live logs
python3 test_np_progress.py && python3 test_recognizer.py  # pure-logic tests (no PIL/shazamio)
```

A different mic? Set the ALSA device: `NP_MIC=plughw:CARD=Foo,DEV=0`.
Flip the panel orientation: `NP_ROTATE=270` (default `90`).

## Notes / decisions
- Recognition uses **`shazamio`**, not `songrec`: there's no arm64 `songrec`
  package and no Rust toolchain on the Pi. shazamio works here because the Pi is
  on Python 3.13 with the `audioop-lts` backport (the `audioop` removal that
  breaks it is a 3.13 change). For a shipped product, swap to a licensed API
  (AudD / ACRCloud) behind a backend proxy.
- Display rotation is done in software (portrait canvas → 800×480 panel), so there
  are no `config.txt` HDMI hacks — the panel auto-negotiates 800×480 via EDID.
- `nowplaying-prep.service` unbinds the framebuffer console (fbcon) at boot so its
  cursor/messages never draw over the UI.
