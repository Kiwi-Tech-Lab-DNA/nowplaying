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

- `np_viz.py` — pure render math, all 10 modes ported from the songid web GLSL
  visualizer (`test_np_viz.py`). `np_matrix.py` — the IO half (mic→numpy FFT→HUB75),
  with a `SpectrumReader` capture thread and a vectorized `VizRenderer` for Pi-3
  speed (`test_np_matrix_viz.py` pins it to `np_viz`).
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
