# ESP32 migration — retire the Pi + HDMI panel (design)

Replace the Raspberry Pi and the 5" HDMI panel with an **ESP32-S3 display board**
(DIYmalls `ESP32-8048S050C`, 800×480 IPS, GT911 capacitive touch). The Pi leaves
entirely; the "brain" moves to the cloud. This is a **design/handoff doc**, not yet built.

> **Vocabulary.** Two ESP32-S3 boards in one enclosure:
> - **Board 1** — the **visualizer**: HUB75 LED matrix + the 3 physical knobs + the mic
>   (the room ear) + the inter-board UART. (This is the old "Display 2".)
> - **Board 2** — the **touch display**: the new 5" `ESP32-8048S050C`. (This replaces the
>   old "Display 1" / the Pi's HDMI panel.)
>
> Note the numbering inverts the repo's old `Display 1`/`Display 2` terms (where Display 1
> was the now-playing screen). Within this doc, Board 1 = viz, Board 2 = touch.

> **Why this isn't a swap.** The boards can't run a line of the Python in this repo —
> `np_display`/`recognizer`/the `np_*` daemon are gone as *running code* on the device.
> What survives is the **logic**: the pure modules lift into a cloud service; only the
> display/touch IO is rewritten in C++. The pure-vs-IO split (see `CLAUDE.md`) is what
> makes that possible.

## Target topology

```mermaid
flowchart LR
    knobs["3 knobs"] -->|I2C| b1
    b1["<b>Board 1 (viz)</b> ESP32-S3<br/>HUB75 viz + room ear"]
    b1 <-->|"UART1 (IO17/IO18)<br/>knob events → · ← RE-CHECK trigger"| b2
    b2["<b>Board 2 (touch display)</b><br/>RE-CHECK · idle swipe · cover→track list<br/>+ flashes knob toast (over UART, no cloud)"]
    b1 -->|"mic → POST /ingest"| cloud
    b2 -->|"GET /nowplaying, /album"| cloud
    cloud["<b>kiwi cloud service</b><br/>shazamio + lyrics +<br/>nowplaying state"]
```

Three boxes, each self-contained against the others:

- **Cloud service** (kiwi-tech-lab-infra, Server 2 / `10.0.0.3`, behind Traefik HTTPS):
  does mic→recognition→lyrics. **Has no ears of its own** — it fingerprints audio that
  Board 1 uploads. Reuses this repo's logic modules nearly as-is.
- **Board 1 — visualizer ESP32-S3** (HUB75 LED matrix, already its own board + mic): the
  **room ear**. Also hosts the **physical knobs** (mode/brightness/gain) and the inter-board UART.
- **Board 2 — touch display** (the new 5" panel): a thin display + touch client. **No mic.**
  Talks HTTPS to the cloud for data; talks UART to Board 1 for the toast + RE-CHECK.

## Why Board 2 has no mic

A cloud brain can't hear the room. Audio capture must stay physical. Board 1 is **already**
draining a mic continuously for the FFT and is always on, so it doubles as the recognition
ear: it buffers a ~8–12 s PCM window and `POST`s it to the cloud, which runs shazamio on the
bytes. The gain knob therefore tunes the one room mic — which feeds both the visualizer and
recognition. Board 2 never needs a mic.

## Cloud JSON contract

Recognition control (cadence, silence-gate, RE-CHECK) is a **private affair between the two
boards** — it does **not** appear in the cloud contract. The cloud only recognizes and serves.

```
# Board 1 (viz) → cloud
POST /ingest        body = WAV window (16 kHz mono S16). Server runs shazamio,
                    updates nowplaying state, kicks off best-effort lyrics fetch.
                    Board 1 gates this with a cheap local RMS (skip uploads while
                    the room is silent) — preserves "silent box ≈ zero calls".

# Board 2 (touch display) → cloud
GET  /nowplaying  → { state: "setup"|"playing"|"idle",
                      title, artist, album, album_id,
                      cover_url, duration_s, position_s, anchor_epoch_ms,
                      recent: [ { album_id, cover_url } ],   # idle mosaic
                      lyrics }                               # raw lrc/yrc string
GET  /album/{id}  → { title, artist, cover_url, tracks: [ ... ] }  # tap-a-cover page
```

Notes:
- **Server sends `state`.** The idle/silence/setup *decision* stays server-side (reuses
  `np_idle`/`np_silence`/`np_setup`). Board 2 just renders whatever `state` says — keep it dumb.
- **Interpolate progress client-side** from `position_s` + `anchor_epoch_ms`; poll
  `/nowplaying` every ~3–5 s, animate the bar locally. Same feel as today's 1 Hz redraw, far less traffic.
- **Cover art is a URL** Board 2 GETs as JPEG (server resizes/caches); decode with
  JPEGDEC/TJpg_Decoder into PSRAM.
- Keep the Board 2↔cloud link **plain HTTPS via the Traefik domain**. All the flaky external
  HTTPS (Shazam/NetEase/LRCLIB) stays server-side.

## Inter-board UART link (Board 2 ↔ Board 1)

A **3-wire GPIO UART** on Board 2's broken-out **`UART1` header (IO17/IO18)** — JST with
included pigtails, no soldering. *Not* the `GND/RXD/TXD/5V` P1 connector (that's UART0 /
the programming console — leave it free for flashing + logs). Carries:

- **Knob events** Board 1 → Board 2 → flashes the toast locally (~instant, no cloud). This
  is the whole reason for the wire: the toast is a local event between two boxes in one enclosure.
- **RE-CHECK** Board 2 → Board 1 → Board 1 fires an immediate `/ingest`. So `POST /recheck`
  never exists in the cloud contract.

Alternative: **ESP-NOW** (wireless peer-to-peer between the two boards) needs zero GPIO and
sidesteps any pin double-booking. Default to the wire (co-located, more reliable); keep
ESP-NOW as the fallback.

## Board 2 feature mapping (old Display-1 features → touch display)

| Current feature | Was driven by | On Board 2 |
|---|---|---|
| Now-playing card, progress bar, splash | framebuffer | LVGL render |
| **RE-CHECK** | touch | touch → UART → Board 1 `/ingest` |
| **Idle mosaic, swipe to page** (`np_pager`) | touch swipe | LVGL scroll/gesture over `recent[]` |
| **Tap cover → album detail / track listing** | touch | touch → `GET /album/{id}` |
| **Knob toast** (mode/brightness/gain feedback) | knobs + Pi | knob event over UART → toast (kept) |
| Mode / brightness / **gain** control | physical knobs | **knobs stay** — wired to Board 1 (I2C), applied locally. **No touch control page.** |
| SETUP / WiFi onboarding | Pi + comitup | **rewrite**: ESP32 WiFiManager captive portal (no Pi → no comitup) |

## Hardware notes (Board 2, the `ESP32-8048S050C`)

- ESP32-S3, 800×480 RGB parallel (ST7262), GT911 cap touch, PSRAM + flash.
  **Confirm the 8 MB PSRAM variant** (800×480×2 = 768 KB framebuffer needs to live there).
- Plenty of broken-out IO per the back silkscreen: `UART1` (IO17/IO18), `SPI`
  (IO19/IO11/IO12/IO13), `P2`/`P3` (1.25 mm extended IO), `P4`/`P5` (1.0 mm: GND/3V3/IO17/IO18),
  TF card slot, 2-pin speaker, two USB-C (native USB + UART bridge). IO17/IO18 appear on
  both `UART1` and `P4`/`P5` — same pins, don't double-book; verify none collide with the
  RGB panel driver's reserved pin set.
- **Portrait rotation is affordable here** (unlike Board 1's matrix): the card redraws ~1 Hz,
  so a software rotate is cheap. Don't run high-FPS animation through it. GT911 touch
  coordinates get rotated in the same transform (LVGL rotation config).
- The two USB-C ports are **not** a board-to-board link (one is native USB, one is the
  UART-bridge for flashing). Use the GPIO UART, not USB host/device.

## Cloud service (kiwi-tech-lab-infra)

A new containerized FastAPI app, provisioned the normal way:
`cd app-provisioner && ./provision.py` (allocates a `800X` port, Traefik route, env file,
HTTPS host). Size **LG/XL** — shazamio shells out to ffmpeg + fingerprints; budget
~1–1.5 GB / 1–1.5 CPU (not XS/SM). Reuses this repo's logic almost verbatim: `recognizer`,
`np_silence`, `np_idle`, `np_pager`, `np_setup`, `np_progress`, the lyrics fetch. State
(current track + recent ring) lives in the container (in-memory + a small JSON file is
plenty; Postgres on `10.0.0.2:5432` is available if wanted). Drop only `np_display`,
`np_store`, framebuffer + touch IO.

## Build phases

1. **Cloud service.** Wrap `recognizer` + the pure `np_*` modules in FastAPI; implement
   `/ingest`, `/nowplaying`, `/album`. Verify with `curl` + a recorded WAV. Existing host
   tests still cover the logic.
2. **Board 2 bring-up.** LVGL + Arduino_GFX hello-world on the ST7262 → WiFi → poll
   `/nowplaying` → render the now-playing card.
3. **Cover art** download + JPEG decode into PSRAM.
4. **Idle mosaic + progress interpolation + album-detail page + setup/onboarding card.**
5. **UART link.** Board 2 ↔ Board 1: RE-CHECK out, knob events in → toast.
6. **Board 1 firmware.** Add: mic window buffer + `/ingest` upload (RMS-gated), read the
   3 knobs over I2C (Adafruit Seesaw / C++), emit knob events on UART, watch UART for RE-CHECK.
7. **Decommission** the HDMI panel + the Pi. Cut `np_display`/framebuffer from the device path.

## Open / rewrite (not ports)

- **WiFi onboarding** — new ESP32 captive-portal code; `np_setup`'s QR/online-decision logic
  can assist but the provisioning engine is different (no comitup).
- **Knob reading** — `ledfx_knobs` (Python) doesn't come along; re-read the seesaw encoders
  in C++ on Board 1.
- **Album track listing** — needs a server-side metadata source for `/album/{id}`.
