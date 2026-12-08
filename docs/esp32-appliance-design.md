# Now-Playing appliance — full system design (ESP32 + cloud)

The finished product, described as one appliance under the new architecture: a
guitar-body desk piece with two ESP32-S3 boards, a cloud "brain," and three
physical knobs. This is the *whole-appliance* design. It does **not** re-derive
the architecture decisions or the migration mechanics — those live in
[`esp32-migration.md`](./esp32-migration.md) (topology, cloud JSON contract,
inter-board UART link, Board-2 feature-mapping table, Board-2 hardware notes,
the kiwi cloud-service plan, the 7 build phases). Read that first; this doc
references it and fills the gaps it deliberately leaves: system overview, power
& enclosure, per-board firmware architecture, the multi-tenant cloud service,
failure modes, and the BOM.

> **Vocabulary** (matches the migration doc; inverts the repo's old terms):
> **Board 1 = visualizer** (HUB75 matrix + 3 knobs + the room mic + UART) — the
> old "Display 2". **Board 2 = touch display** (the 5" `ESP32-8048S050C`) — the
> old "Display 1" / the retired HDMI panel. The shipping Pi rig and its docs
> (`CLAUDE.md`, the memory index) still speak Display-1/Display-2 on purpose;
> they describe what's deployed today. Re-termination happens at cutover.

---

## 1. System overview

A standalone "now playing" appliance. A USB/I2S mic hears the room; a cloud
service recognizes the song and resolves its art, duration, tracklist, and
synced lyrics; two ESP32-S3 boards render the experience. No Raspberry Pi, no
HDMI panel, no on-device fingerprinting.

```mermaid
flowchart TB
    subgraph enclosure["one enclosure (guitar body)"]
        knobs["3 knobs<br/>(mode / brightness / gain)"]
        mic["mic<br/>(the room ear)"]
        b1["<b>Board 1 — visualizer</b><br/>ESP32-S3<br/>HUB75 64×32 + room ear"]
        b2["<b>Board 2 — touch display</b><br/>ESP32-S3<br/>5&quot; 800×480 IPS · GT911 touch"]
        knobs -->|I2C| b1
        mic -->|I2S| b1
        b1 <-->|"UART1 (IO17/IO18)<br/>← knob toast · RE-CHECK →"| b2
    end
    cloud["<b>kiwi cloud service</b><br/>FastAPI · Traefik HTTPS<br/>multi-tenant: state keyed by device identity<br/>shazamio + iTunes/Apple meta + LRCLIB/NetEase"]
    b1 -->|"HTTPS · POST /ingest<br/>(WAV, RMS-gated)"| cloud
    b2 -->|"HTTPS · GET /nowplaying, /album"| cloud
```

Three independent units, each self-contained against the others' failure:

- **Cloud service** — does mic→recognition→metadata→lyrics; holds per-appliance
  now-playing state. Has no ears of its own; it fingerprints audio Board 1
  uploads. Reuses this repo's pure logic modules nearly verbatim.
- **Board 1 (visualizer)** — the always-on hub and **room ear**. Drives the
  HUB75 matrix, reads the 3 knobs (I2C), buffers + uploads mic windows, and is
  the UART peer for Board 2.
- **Board 2 (touch display)** — a thin HTTPS display/touch client. Renders the
  now-playing card, idle mosaic, album-detail page, and setup card; sends
  RE-CHECK and receives the knob toast over UART. No mic, no recognition.

Why this shape and why each board owns what it owns is argued in
`esp32-migration.md` §"Why Board 2 has no mic" and the topology section.

---

## 2. Multi-tenancy & device identity

> **New this design pass.** The cloud is **multi-tenant**: one deployment serves
> many appliances in the field, each isolated to its own now-playing state.

### 2.1 The appliance is the tenant

One **appliance** (one guitar body = one Board 1 + one Board 2) is a single
tenant, addressed by a **`device_id`** and authenticated by a per-appliance
**`device_secret`** (a bearer token). Both boards carry the *same* credential —
they are two faces of one tenant: Board 1 writes that tenant's state (`/ingest`),
Board 2 reads it (`/nowplaying`, `/album`). The cloud never mixes two
appliances' tracks.

### 2.2 How a device gets its identity

Provisioned during WiFi onboarding (see §5), Board 2 is the credential owner:

1. At manufacture (or first boot) the appliance is issued a `device_id` +
   `device_secret`. Simplest path: pre-seed both into Board 2's NVS at flash
   time from a provisioning list. (Alternative: a self-registration call with a
   one-time **claim code** printed on the enclosure — deferred; pre-seed is
   enough for a small fleet.)
2. During onboarding Board 2 hands the WiFi creds **and** the
   `device_id`/`device_secret` to Board 1 over the inter-board link (§5.3), so
   both boards authenticate as the same tenant.
3. Every cloud request carries `Authorization: Bearer <device_secret>`; the
   server resolves it to a `device_id` and scopes all state to it.

### 2.3 Server-side state, per tenant

The single global "current track + recent ring" of the Pi daemon becomes a
**map keyed by `device_id`**:

```
state[device_id] = {
    current: <track dict | None>,
    recent:  <np_idle ring>,        # the idle mosaic, per appliance
    last_ingest_epoch_ms, miss_count, ...   # np_idle/np_silence bookkeeping
}
```

In-memory plus a small per-device JSON snapshot survives a small fleet. Past a
handful of appliances, promote to **Postgres** (`10.0.0.2:5432`, already
available) — one row per device for current state, a `recent` table for the ring.
The logic modules (`np_idle`, `np_silence`, `np_progress`) don't care; they
operate on one tenant's slice.

---

## 3. Cloud service design

A new containerized **FastAPI** app on kiwi-tech-lab-infra (Server 2 /
`10.0.0.3`, behind Traefik HTTPS), provisioned the normal way
(`app-provisioner/provision.py`, size **LG/XL** — shazamio shells to ffmpeg).
The endpoint *shapes* are in `esp32-migration.md` §"Cloud JSON contract"; this
section specifies behavior, the state machine, and the new multi-tenant/auth
and metadata details.

### 3.1 Endpoints (behavior)

- **`POST /ingest`** — auth required (Bearer). Body = WAV window (16 kHz mono
  S16) Board 1 uploaded. Server runs `recognizer` on the bytes, updates *this
  device's* state, and kicks off the best-effort lyrics + tracklist + duration
  fetches in a background thread (never on the request path). Returns quickly
  (the new track, or "no match"). Board 1 already RMS-gates uploads, so a silent
  room ≈ zero ingests.
- **`GET /nowplaying`** — auth required. Returns this device's
  `{state, title, artist, album, album_id, cover_url, duration_s, position_s,
  anchor_epoch_ms, recent[], lyrics}`. `state` ∈ `setup|playing|idle` is decided
  **server-side** (§3.2); Board 2 renders it dumb. Poll every ~3–5 s; Board 2
  interpolates the progress bar locally from `position_s + anchor_epoch_ms`.
- **`GET /album/{id}`** — auth required. Returns `{title, artist, cover_url,
  tracks[]}` for the tapped cover. **Data source = same as the Pi today**: the
  iTunes/Apple Music API (`recognizer.lookup_tracklist` → resolve collectionId →
  `np_album.parse_tracklist`), cached per album (the page reopens often). A miss
  → `tracks: []` → Board 2 draws "Tracklist unavailable," exactly like the
  current card. No new metadata provider.

### 3.2 The state machine (reuses the daemon's logic)

The server owns the same mode decision the daemon does today, per device:

- **SETUP** — only meaningful pre-onboarding; in practice a freshly-claimed
  device with no ingests yet. `np_setup`'s online/QR logic is mostly moot in the
  cloud (the boards own onboarding), but the `state:"setup"` value still drives
  Board 2's setup card until the first successful ingest.
- **PLAYING** — a recent match. `np_progress` seeds the bar from the Shazam match
  offset; `position_s`/`anchor_epoch_ms` let Board 2 animate locally.
- **IDLE** — a run of recognition **misses** (`np_idle.IDLE_AFTER`), *not*
  silence. Serves the `recent[]` mosaic. Idle flips on misses so speech never
  reads as music — identical rule to today.
- The **silence shortcut** (`np_silence`) still matters, but it now lives on
  **Board 1**: Board 1's local RMS gate decides whether to spend an `/ingest` at
  all (silent room → skip), so the "silent box ≈ zero calls" property is
  preserved at the edge rather than the server. The server still runs
  `np_silence`-style debounce over ingest cadence if needed for the state call.

### 3.3 Recognition & metadata pipeline (lifted from `recognizer.py`)

Per ingest, on a background worker:

1. **Recognize** — shazamio over the WAV → title/artist/album/artwork/apple_id/
   match-offset (`recognizer.extract`).
2. **Duration** — `recognizer.lookup_duration` (Apple lookup by adamId →
   iTunes text search fallback), cached.
3. **Tracklist** — `recognizer.lookup_tracklist` (collectionId → iTunes lookup →
   `np_album.parse_tracklist`), cached. Backs `GET /album/{id}`.
4. **Synced lyrics** — `recognizer.lookup_lyrics`: NetEase `yrc` (word-level) →
   LRCLIB (line-level) → none. Cached, best-effort, never raises. Returned as the
   raw lrc/yrc string in `/nowplaying.lyrics`; Board 1's lyrics renderer (the old
   `np_lyrics`/`LyricsFace`, reimplemented in C++) detects yrc-vs-LRC.

All four are the existing, tested host-side logic; only their *trigger* moves
from the daemon loop to an ingest worker.

### 3.4 Auth & privacy (Board 1 → cloud)

- **Auth: per-device bearer token** (`device_secret`). `/ingest`, `/nowplaying`,
  `/album` all require it; the token resolves to the `device_id` tenant. Reject
  unknown/expired tokens with 401. Endpoints sit behind Traefik HTTPS — the token
  is the tenant boundary, not network obscurity.
- **Audio retention: short, bounded cache.** Per the decision, ingested WAV
  windows are retained **briefly** (e.g. last N windows or ≤ a few minutes per
  device, for re-recognition/debugging) then purged — never archived. Document
  this as the privacy stance: room audio is fingerprinted and dropped; the cache
  is a rolling debug window, scoped per device, time-boxed. Make the TTL a config
  knob so it can go to zero (no retention) per deployment.

---

## 4. Firmware architecture (per board)

Both boards are Arduino-framework ESP32-S3. Shared house style: a `setup()` that
brings up WiFi + NVS + the board's peripherals, then a cooperative loop (or
FreeRTOS tasks where a thing must not block render). Credentials and the
`device_id`/`device_secret` live in **NVS**.

### 4.1 Board 2 — touch display

- **Libraries:** Arduino_GFX (ST7262 RGB parallel) + **LVGL 9** for the UI +
  GT911 capacitive touch. JPEG decode via JPEGDEC/TJpg_Decoder into PSRAM.
- **Tasks/loop:**
  - *UI/LVGL task* — pinned; runs `lv_timer_handler`, owns all drawing.
  - *Net task* — polls `GET /nowplaying` every ~3–5 s, fetches cover JPEGs and
    `GET /album/{id}` on demand; hands parsed data to the UI task via a queue.
    All flaky external HTTPS stays in the cloud, so this task only talks to the
    one Traefik host.
  - *UART task* — listens for knob-toast frames from Board 1 (→ flash toast),
    sends RE-CHECK frames on the touch button. See §6.
- **Screens (LVGL):** now-playing card (cover + title/artist + locally
  interpolated progress bar), idle mosaic (`recent[]`, LVGL scroll/gesture =
  the old `np_pager` swipe), album-detail page (`GET /album/{id}`), setup card
  (onboarding, §5). Portrait rotate is affordable here — the card redraws ~1 Hz;
  GT911 coords rotate in the same LVGL transform. Do not run high-FPS animation
  through the rotate. (Migration doc §"Hardware notes" for the pin/PSRAM caveats:
  confirm the 8 MB PSRAM variant; verify `UART1` IO17/IO18 don't collide with the
  RGB driver's reserved pins, and don't double-book IO17/IO18 against `P4`/`P5`.)
- **No mic, no recognition control, no touch control page** — knobs are physical
  on Board 1.

### 4.2 Board 1 — visualizer + room ear

> **Decision (2026-06-23, revised): firmware base = WLED-MM; match the LedFx look
> by porting LedFx's *audio DSP pipeline*, not its effects.** See
> `docs/adr/0001-onchip-ledfx-dsp-port.md` for the full record. Board 1 runs a
> **custom WLED-MM (`mdev`) build** — it already provides the HUB75 DMA driver,
> the I2S-mic AudioReactive FFT, web/JSON config, OTA, a **DDP realtime receiver**,
> an **Adalight/TPM2 serial receiver** (`wled_serial.cpp`), and **GIF rendering**
> (`image_loader.cpp` + the "Image" effect `mode_image`) for free. The §9.2 HUB75
> pinout is baked via a `-D SECTION9_2_PINOUT` block in `bus_manager.cpp`; the mic
> is runtime-config (`digitalmic.type=1`, `AudioReactive.sync.mode=0`).
>
> **Why the reframe:** stock WLED audio effects (GEQ) look bad (bass-heavy,
> treble-dead, flickery), but **the fault is the audio DSP, not the effects.** LedFx's
> draw code is trivial; all its quality lives in its shared pipeline. So the look
> comes from **rewriting WLED-MM's `postProcessFFTResults()`** (vendored
> `wled-audioreactive/audio_reactive.h`) to add LedFx's three missing pieces:
> per-band **adaptive AGC** (rolling-peak divide — the "bass drowns treble" fix),
> a hard **`db_spl` silence gate**, and proper **ExpFilter smoothing**. Fix the
> data (`fftResult[]`) once and *every* spectrum effect inherits the LedFx look —
> no per-effect porting. The earlier "port LedFx 2D effects into `FX.cpp`" attempt
> (`mode_2DEqualizerLF`, fx 230) is **abandoned/throwaway**. This keeps Board 1
> **on-chip** (the Pi-less goal — cloud is only for recognition).
>
> **GIF effects are a separate, near-free workstream:** Gifplayer = the stock
> "Image" effect; Keybeat2d = a small new beat-synced GIF effect (steps frames on
> `samplePeak`). Neither needs the DSP port.
>
> **Fallback (if on-chip fails):** revert to the Pi + HDMI appliance. Cloud-hosted
> LedFx and Pi→ESP32 LedFx-over-wifi streaming are both rejected (the latter:
> wifi-channel contention / fps problems on the old ESP32-Classic rig).
>
> **Dev A/B oracle:** prefer a **wired Adalight rig** — host LedFx (`adalight.py`
> serial out) → USB (the S3's native USB jack, not the CH343 bridge) → WLED
> serial-in → the same panel. Deterministic, no wifi contention; replaces the
> flaky wifi-DDP rig. (DDP-over-wifi still works for quick checks.) See the
> `wled-ledfx-ab-rig` memory + `~/Code/WLED-MM` (build env `board1`) / `~/Code/LedFx`.

- **Libraries:** WLED-MM (bundles ESP32-HUB75-MatrixPanel-DMA for the 64×32 panel,
  I2S mic capture + AudioReactive FFT, the DDP receiver); Adafruit Seesaw for the
  3 I2C encoder knobs (a custom usermod — stock WLED rotary is direct-GPIO, not
  I2C seesaw).
- **Tasks/loop:**
  - *Render task* — WLED's effect engine running the **native ported modes**
    (the spectrum modes, shapes, ambiance field family, clock face, lyrics face).
    The numpy twin disappears; on Board 1 it's all C++ per-LED in `FX.cpp`, sized
    for the 64×32 panel — the per-LED reference math from `np_viz._field_color` /
    the LedFx 2D effects is the spec to port. Lyrics mode renders words from the
    `lyrics` string the cloud returns (fetched by Board 2? — see §6 note on who
    carries lyrics).
  - *Mic/FFT task* — continuously drains the I2S mic into a ring; feeds the
    render task's "latest levels" slot (same decoupling as today's
    `SpectrumReader`), **and** maintains an ~8–12 s PCM window for ingest.
  - *Ingest task* — on a cadence (and on RE-CHECK), if the local RMS gate says
    the room isn't silent, `POST`s the WAV window to `/ingest`. Owns the silence
    gate (§3.2).
  - *Knob task* — reads the 3 Seesaw encoders over I2C, applies mode/brightness/
    gain locally, and emits a knob-event frame to Board 2 over UART for the toast
    (replaces the Python `ledfx_knobs` + the daemon's `_viz_watch`/`viz_nav.json`
    plumbing entirely). The mode-knob *press* semantics (jump to clock / dismiss
    toast) move into this task + the UART protocol.
  - *UART task* — receives RE-CHECK from Board 2 → triggers an immediate ingest.
- **Runs the gain knob = the one room mic** that feeds both the viz and
  recognition.

---

## 5. WiFi onboarding & lifecycle

> **Decision: Board 2 (touch) owns onboarding.** It has the screen and a usable
> on-screen keyboard; Board 1 (a 64×32 matrix) can't take a password.

### 5.1 First-run flow

1. Out of the box with no stored creds, **Board 2 starts a captive portal**
   (ESP32 WiFiManager-style AP). Its setup card shows the join instructions
   (and can show a QR for the AP, reusing `np_setup`'s QR-payload logic).
2. The user joins the AP from a phone, picks their network, enters the password.
3. Board 2 stores creds + the `device_id`/`device_secret` in NVS, connects, and
   confirms cloud reachability (a `GET /nowplaying` 200).
4. **Board 2 hands WiFi creds + the device identity to Board 1** over the
   inter-board link (§5.3). Board 1 connects and begins ingesting.

### 5.2 Board 1 has no onboarding UI

Board 1 never runs its own portal. It waits for creds from Board 2 over the
link. If it has stored creds (a reboot, not a first run) it just reconnects.
This keeps the "enter a password on a 64×32 panel" problem from ever existing.

### 5.3 Credential hand-off channel

The inter-board UART (§6) carries a small **provisioning frame** (SSID + PSK +
`device_id` + `device_secret`) from Board 2 → Board 1 at onboarding. Because
this crosses a wire inside one sealed enclosure, plaintext over UART is
acceptable; if ESP-NOW is used as the link instead, use its built-in PMK/LMK
encryption. The hand-off happens once per (re)provision.

### 5.4 Reset

A long-press on a knob (Board 1) or a touch gesture (Board 2) clears NVS creds
on both boards (the initiator tells the peer over UART), returning to first-run.

---

## 6. Inter-board protocol (UART, IO17/IO18)

The wire and its rationale are in `esp32-migration.md` §"Inter-board UART link"
(3-wire on Board 2's `UART1` header; ESP-NOW as wireless fallback). This section
defines the **frame format** the migration doc left open.

A tiny length-prefixed binary frame, COBS or `0x7E`-delimited, with a 1-byte
type and a CRC8:

```
[SYNC 0x7E][TYPE u8][LEN u8][PAYLOAD ...LEN][CRC8]
```

| TYPE | Name        | Dir         | Payload |
|------|-------------|-------------|---------|
| 0x01 | KNOB_EVENT  | B1 → B2     | `knob u8` (0=mode,1=bright,2=gain), `value i16` (new value/level), `flags u8` (e.g. bit0 = press) |
| 0x02 | RECHECK     | B2 → B1     | (empty) — Board 1 fires an immediate `/ingest` |
| 0x03 | PROVISION   | B2 → B1     | TLV: SSID, PSK, device_id, device_secret (onboarding only) |
| 0x04 | RESET       | either → peer | (empty) — clear NVS creds, return to first-run |
| 0x05 | HEARTBEAT   | both, ~1 Hz | `uptime_s u32` — liveness for the offline-peer failure mode (§7) |

Notes:
- **KNOB_EVENT** drives Board 2's toast with zero cloud involvement — the whole
  reason the wire exists. The mode-knob *press* (flags bit0) carries the
  jump-to-clock/dismiss semantics that used to live in the daemon's `_viz_watch`.
- **RECHECK** keeps `POST /recheck` out of the cloud contract — RE-CHECK is a
  board-to-board affair.
- **Lyrics ownership:** lyrics render on **Board 1** (the viz, lyrics mode), but
  the `lyrics` string comes from the cloud. Two options: (a) Board 1 fetches its
  own `/nowplaying` for the lyrics string (it's authenticated anyway for
  `/ingest`), or (b) Board 2 relays lyrics over UART. **Prefer (a)** — Board 1
  already has the token and the network; no large strings over the wire. Add it
  to Board 1's ingest/net task.

---

## 7. Failure modes

| Failure | Behavior |
|---|---|
| **Cloud unreachable** | Board 1 keeps the visualizer running on the live mic (the viz never needed the cloud); ingests queue/drop silently. Board 2 keeps its last card and shows a small "reconnecting" affordance; retries `/nowplaying` with backoff. No crash, no blank screen. |
| **WiFi down** | Same as cloud-unreachable for both boards, plus Board 1 can't ingest. On extended loss, Board 2 may offer to re-enter onboarding. Viz keeps playing. |
| **Board 2 offline** (HEARTBEAT lost) | Board 1 keeps visualizing, ingesting, and applying knobs locally — the appliance still "works," just without the touch screen. |
| **Board 1 offline** (HEARTBEAT lost) | Board 2 still polls `/nowplaying` and shows cards (state may go stale with no new ingests). RE-CHECK is dead until Board 1 returns; Board 2 surfaces that the ear is down. |
| **No match / silent room** | Local RMS gate skips ingests (silent box ≈ zero calls); after `IDLE_AFTER` misses the server returns `state:"idle"` → Board 2 shows the mosaic. Speech stays above the floor and keeps polling without flipping to music. |
| **No lyrics for a track** | Cloud returns empty `lyrics`; Board 1's lyrics mode falls back to `[visualizer] lyrics_fallback_mode` (the spectrum), same as today. |
| **Cover/tracklist fetch fails** | `/nowplaying` still returns text; cover is a placeholder; `/album/{id}` returns `tracks: []` → "Tracklist unavailable." Best-effort, never blocks the card. |
| **Bad/expired device token** | Cloud returns 401; boards surface a re-provision prompt (rare — tokens are long-lived per device). |

---

## 8. Power & enclosure

The case is the established **double-cut guitar body** (set-screw 6 mm D-shaft
knobs, a 10 A bat toggle + poker-chip cap, rear-routed cavity, no jewel lamp).

- **Power.** Single USB-C input (5 V) through the **10 A toggle** as the hard
  master switch, into a small 5 V distribution: both ESP32-S3 boards and the
  HUB75 panel run at 5 V. The 64×32 matrix is the dominant draw — budget for it
  (a 64×32 panel can pull a couple of amps at full white; the viz rarely does,
  but size the supply for it). A 3–4 A USB-C supply is the floor; size up if the
  panel brightness runs high. The two boards' own regulators handle their 3V3
  rails. **Do not** power either board's logic from the matrix rail's noisy tap —
  give the boards a clean 5 V leg.
- **Mounting.** Board 2's 5" panel is the face, behind a cutout (portrait). The
  HUB75 matrix sits where the old Display-2 panel lived. Both ESP32 boards and
  the knob encoders mount in the rear-routed cavity; the 3 D-shaft knobs come
  through the body to the Seesaw encoders on Board 1's I2C bus. The inter-board
  UART is a short JST pigtail between cavities — no soldering (the `ESP32-8048S050C`
  ships the `UART1` pigtail).
- **The toggle** is a true power cut (no soft shutdown needed — there's no SD
  card to corrupt now that the Pi is gone, which also retires the whole
  `harden.sh`/overlayfs lifecycle). Both boards cold-boot cleanly on power-up.

---

## 9. Wiring

> **Board 1 = ESP32-S3-N16R8** (16 MB flash + **8 MB octal PSRAM**). The octal
> PSRAM ("R8") permanently consumes **GPIO 33–37**; they're broken out but unusable.
> The HUB75 map below dodges those plus the other S3 reserved pins (SPI flash
> 26–32, strapping 0/3/45/46, UART0 console 43/44, native USB 19/20). The
> Seesaw addresses (`mode 0x37` / `bright 0x36` / `gain 0x38`, chained #5880s)
> and Board 2's `UART1` = **IO17/IO18** are fixed. The Board-1 GPIO assignments
> for HUB75 are **locked** (§9.2); the mic/I2C/UART pins are a **proposed** map
> from the leftover safe pool — adjust freely, just stay clear of 19/20, 26–37,
> 43/44, 45/46, 0, 3. Set the same numbers in the firmware (WLED-MM / ESPHome
> `hub75` / ESP32-HUB75-MatrixPanel-DMA) so wiring and firmware agree.

### 9.1 Power distribution

```mermaid
flowchart LR
    usbc["USB-C 5 V supply<br/>(≥3–4 A)"] -->|+5V| toggle["10 A bat toggle<br/>(hard master cut)"]
    toggle -->|+5V| bus["5 V distribution<br/>(common GND)"]
    bus ==>|"+5V / GND<br/>(high-current leg)"| matrix["HUB75 matrix 64×32<br/>VCC / GND"]
    bus -->|"+5V / GND<br/>(clean leg)"| b1["Board 1 — ESP32-S3<br/>5V in"]
    bus -->|"+5V / GND<br/>(clean leg)"| b2["Board 2 — ESP32-8048S050C<br/>5V in"]
```

| From | Net | To | Note |
|---|---|---|---|
| USB-C supply | +5V / GND | toggle → 5 V bus | single input, ≥3–4 A |
| 5 V bus (heavy) | +5V / GND | HUB75 matrix VCC/GND | dominant draw; size the supply for it |
| 5 V bus (clean) | +5V / GND | Board 1 5V/GND | **not** off the matrix's noisy tap |
| 5 V bus (clean) | +5V / GND | Board 2 5V/GND | each board's regulator makes its own 3V3 |

All grounds are common. The toggle is a true power cut — no soft shutdown (no SD card to corrupt).

### 9.2 Board 1 (visualizer / ear) — peripherals

```mermaid
flowchart LR
    subgraph b1["Board 1 — ESP32-S3-N16R8"]
        gpio["GPIO bank"]
        i2c["I2C + power<br/>SDA 47 · SCL 48 · 3V3 · GND"]
        i2s["I2S"]
        uart["UART&nbsp;(TX 18 / RX 17)"]
    end
    gpio ==>|"16-pin HUB75 ribbon:<br/>R1 G1 B1 · R2 G2 B2 · A B C D (E) · CLK LAT OE · GND"| matrix["HUB75 64×32"]
    i2c -->|"STEMMA QT 4-wire:<br/>GND · 3V3 · SDA · SCL"| k1["Seesaw mode<br/>0x37"]
    k1 -->|"QT chain (4-wire)"| k2["Seesaw bright<br/>0x36"]
    k2 -->|"QT chain (4-wire)"| k3["Seesaw gain<br/>0x38"]
    i2s -->|"SCK · WS · SD · 3V3 · GND"| mic["I2S MEMS mic<br/>(room ear)"]
    uart <-->|"TX↔RX · RX↔TX · GND"| b2["Board 2 UART1"]
```

- **HUB75 (16-pin IDC):** standard signal set — `R1 G1 B1 / R2 G2 B2`, address
  `A B C D` (+`E` only for 64-row panels), `CLK LAT OE`, `GND`. A 64×32 is
  1/16-scan, so **E is unconnected**. Power the panel's 5 V/GND straight from the
  supply (up to ~2–4 A), **not** through the ESP32, and **common the grounds**.
  The S3 drives 3.3 V logic — fine for one 64×32 on short jumpers; add a
  **74HCT245** (3.3→5 V buffer) on the 13 signal lines if you see sparkle/ghosting.
- **Knobs (I2C, chained — 4 wires each):** the #5880 Seesaws are STEMMA QT, so
  every link is a **4-conductor** cable — `GND` (blk), `3V3` (red), `SDA` (blu),
  `SCL` (yel). Only the **first** encoder wires back to Board 1 (GPIO 47/48 +
  3V3 + GND); each encoder has two QT ports so you **daisy-chain** to the next
  (`0x37 → 0x36 → 0x38`) — no extra runs to the board. All share the one bus,
  distinguished by address. The mode-knob *push* is the Seesaw's on-board switch,
  read over the same 4 wires.
- **Mic (I2S):** `SCK` (bit clock), `WS` (word select), `SD` (data) + `3V3`/`GND`.
  An I2S MEMS mic (e.g. INMP441/SPH0645) is the natural ESP32 path; if a USB
  C-Media mic is kept instead it's a USB-host wiring, not I2S — decide at bring-up.

**HUB75 GPIO (locked, clear of octal-PSRAM 33–37):**

| HUB75 | GPIO | HUB75 | GPIO | HUB75 | GPIO |
|---|---|---|---|---|---|
| R1 | 4 | A | 8 | LAT/STB | 13 |
| G1 | 5 | B | 9 | OE | 14 |
| B1 | 6 | C | 10 | CLK | 21 |
| R2 | 7 | D | 11 | E | 12 *(64×64 only; n/c here)* |
| G2 | 15 | B2 | 16 | GND | GND ×≥2 |

**Rainbow-ribbon color map (16-pin F-F jumper).** For hand-wiring with a standard
rainbow Dupont ribbon. Use the panel's **`IN`** header (not `OUT`). **Find pin 1**
by continuity: HUB75 GND is on pins 4/8/16, and pin 16 is a corner — probe the
four corners against the panel `GND` terminal; the one that beeps is pin 16, and
**pin 1 is diagonally opposite** (the pin-1 pad is also usually square on the
solder side). The standard ribbon has only **10 colors**, so they **repeat** from
pin 11 (`⟲`) — keep the ribbon in order, brown on pin 1, and trust pin *number*
over color.

The `IN` connector is a 2×8; numbering zig-zags by rows (1-2 top, … 15-16 bottom),
odd pins on pin 1's side, the three grounds (4/8/16) on the even side:

| Pin | Signal | ESP32 GPIO | Color | | Pin | Signal | ESP32 GPIO | Color |
|---|---|---|---|---|---|---|---|---|
| 1 | R1 | 4 | Brown | | 2 | G1 | 5 | Red |
| 3 | B1 | 6 | Orange | | 4 | GND | GND | Yellow |
| 5 | R2 | 7 | Green | | 6 | G2 | 15 | Blue |
| 7 | B2 | 16 | Purple | | 8 | GND | GND | Gray |
| 9 | A | 8 | White | | 10 | B | 9 | Black |
| 11 | C | 10 | Brown ⟲ | | 12 | D | 11 | Red ⟲ |
| 13 | CLK | 21 | Orange ⟲ | | 14 | LAT | 13 | Yellow ⟲ |
| 15 | OE | 14 | Green ⟲ | | 16 | GND | GND | Blue ⟲ |

Same wiring sorted by **ESP32 GPIO** (silkscreen number — pins are scattered on the
board, *not* in sequence; match the number, not the position):

| ESP32 pin | Color | Signal | | ESP32 pin | Color | Signal |
|---|---|---|---|---|---|---|
| GPIO 4 | Brown | R1 | | GPIO 13 | Yellow ⟲ | LAT |
| GPIO 5 | Red | G1 | | GPIO 14 | Green ⟲ | OE |
| GPIO 6 | Orange | B1 | | GPIO 15 | Blue | G2 |
| GPIO 7 | Green | R2 | | GPIO 16 | Purple | B2 |
| GPIO 8 | White | A | | GPIO 21 | Orange ⟲ | CLK |
| GPIO 9 | Black | B | | GND | Yellow | GND (pin 4) |
| GPIO 10 | Brown ⟲ | C | | GND | Gray | GND (pin 8) |
| GPIO 11 | Red ⟲ | D | | GND | Blue ⟲ | GND (pin 16) |

⚠️ **Duplicate-color traps** (10-color ribbon, so each appears twice — don't swap):
Brown → GPIO 4 (R1) & 10 (C) · Red → 5 (G1) & 11 (D) · Orange → 6 (B1) & 21 (CLK)
· Green → 7 (R2) & 14 (OE) · Yellow → GND-pin4 & 13 (LAT) · Blue → 15 (G2) &
GND-pin16. Colors assume a brown-edge ribbon in the standard order; if the cable
differs, follow physical ribbon position instead. Keep clear of GPIO 47/48 (knobs)
and 33–37 (dead PSRAM pins).

**Other Board-1 buses** (I2C + I2S **bench-verified 2026-06-23**; UART still proposed):

| Bus | Signals | Peripheral | GPIO | Status |
|---|---|---|---|---|
| I2C | SDA, SCL, 3V3, GND (4-wire QT) | 3× Seesaw (0x37/0x36/0x38, chained) | SDA **47**, SCL **48** (+3V3, GND) | ✅ all 3 detected (0x36 bright / 0x37 mode / 0x38 gain), turn+press work |
| I2S | SCK, WS, SD (+3V3, GND) | MEMS mic | SCK **38**, WS **39**, SD **40** | ✅ RMS responds to sound (24-bit/32-slot, Philips, L/R→GND) |
| UART | TX, RX (+GND) | → Board 2 | **TX 18**, **RX 17** | ✅ hardware-verified. ⚠️ This was previously documented as TX 17 / RX 18 — **backwards**. Authoritative source is the firmware: `WLED-MM/usermods/room_mic_uploader/room_mic_uploader.h:77-78` (`UART_RX_PIN = 17; UART_TX_PIN = 18;`). |

> **Bench note (2026-06-23):** Board-1 peripherals proven with throwaway PlatformIO
> smoke sketches in `firmware/board1-smoketest/`. Flash via the board's **"COM"** jack
> (CH343 UART bridge → auto-reset works, `Serial`=UART0 so build `CDC_ON_BOOT=0`);
> the **"USB"** jack is the S3 USB-Serial/JTAG (no auto-reset, re-enumerates on reset).

### 9.3 Board 2 (touch display) — connections

The panel (ST7262 RGB) and GT911 touch are **on-board** — no external display
wiring. Board 2's only off-board links are power and the inter-board UART.

```mermaid
flowchart LR
    subgraph b2["Board 2 — ESP32-8048S050C"]
        onboard["on-board: 800×480 RGB (ST7262)<br/>+ GT911 cap touch"]
        u1["UART1 header<br/>IO17 = TX · IO18 = RX"]
        pwr["5V in"]
        usb["2× USB-C<br/>(native USB · UART bridge / flash)"]
    end
    pwr -->|+5V / GND| onboard
    u1 <-->|"3-wire JST pigtail"| b1["Board 1 UART"]
```

**Inter-board UART crossover** (the one cable that matters):

| Board 2 (peer) | wire | Board 1 UART |
|---|---|---|
| peer TX | → | **RX = GPIO 17** |
| peer RX | ← | **TX = GPIO 18** |
| GND | — | GND |

> ⚠️ **Corrected 2026-07-12.** This table previously had Board 1's TX/RX swapped
> (TX 17 / RX 18). Board 1 **transmits on GPIO 18** and **receives on GPIO 17** —
> see `room_mic_uploader.h:77-78`. Get this wrong and the link is silently dead.
> Note also that "Board 2" is now the **Pi** (`nowplaying-pi`), not the
> ESP32-8048S050C described below; on the Pi the peer pins are header pin 8 (TXD)
> and pin 10 (RXD) on `/dev/serial0`.
s
TX↔RX crossed, common ground, no 5 V on this link (each board powered from §9.1).
Use the included `UART1` JST pigtail — **not** the `GND/RXD/TXD/5V` P1 connector
(that's UART0 / the flashing console). ESP-NOW is the solder-free wireless
fallback if IO17/IO18 collide with the RGB driver.

---

## 10. Bill of materials (appliance)

| Item | Qty | Notes |
|---|---|---|
| `ESP32-8048S050C` (Board 2, touch) | 1 | 5" 800×480 IPS, ST7262 RGB, GT911 touch — **confirm 8 MB PSRAM variant** |
| ESP32-S3-N16R8 (Board 1, viz) | 1 | 16 MB flash + 8 MB **octal** PSRAM; drives HUB75 + I2S mic. Octal PSRAM reserves GPIO 33–37 (§9.2) |
| 74HCT245 level shifter | 0–1 | optional 3.3→5 V buffer on the 13 HUB75 lines; add only if the panel sparkles/ghosts |
| HUB75 LED matrix 64×32 | 1 | the existing panel |
| USB/I2S microphone | 1 | the one room ear (gain knob tunes it) |
| Adafruit Seesaw rotary encoders | 3 | mode / brightness / gain, I2C on Board 1 |
| 6 mm D-shaft knobs (set-screw) | 3 | guitar-knob aesthetic |
| 10 A bat toggle + poker-chip cap | 1 | master power |
| USB-C 5 V supply (≥3–4 A) | 1 | sized for the matrix |
| 5 V distribution + clean board leg | 1 | keep board logic off the matrix's noisy rail |
| JST UART pigtail (UART1) | 1 | included with the touch board; no soldering |
| Guitar body + rear-rout cavity | 1 | the enclosure |

The cloud side has no per-unit BOM — one shared FastAPI container serves the
fleet (multi-tenant, §2).

---

## 11. Open hardware confirmations

Carried from `esp32-migration.md` §"Hardware notes," still to verify on bench:

- **8 MB PSRAM** on the `ESP32-8048S050C` (800×480×2 = 768 KB framebuffer must
  live in PSRAM).
- **Board 1 octal PSRAM — RESOLVED:** Board 1 is the `ESP32-S3-N16R8` (octal
  PSRAM reserves GPIO 33–37); the HUB75 map in §9.2 is clear of them. **74HCT245 —
  RESOLVED (bench, 2026-06-23): not needed.** The single 64×32 runs clean driven
  **direct at 3.3 V** (correct colors, no tearing/dead pixels/ghosting,
  `clkphase=false`).
- **Pin collisions (Board 2):** `UART1` IO17/IO18 vs the RGB panel driver's
  reserved pins; and don't double-book IO17/IO18 across `UART1` and the
  `P4`/`P5` headers.
- **Power draw** of the 64×32 matrix at the brightness the product runs, to fix
  the supply rating.

---

## 12. Decisions captured this pass

- **Onboarding:** Board 2 (touch) runs the captive portal and owns the device
  credential; hands WiFi + `device_id`/`device_secret` to Board 1 over the link.
- **`/album` data source:** unchanged from today — iTunes/Apple Music API via
  `recognizer.lookup_tracklist` + `np_album.parse_tracklist`. No new provider.
- **`/ingest`:** per-device **bearer-token auth**, **short rolling audio cache**
  (TTL config, can be zero), and the cloud is **multi-tenant** — state keyed by
  `device_id`, one appliance = one tenant.
- **Terminology:** this doc uses Board 1 / Board 2; `CLAUDE.md` and the memory
  index stay on Display 1/2 until cutover (they describe the shipping Pi rig).

## 13. Build order

Unchanged from `esp32-migration.md` §"Build phases" (1 cloud service → 2 Board-2
bring-up → 3 cover art → 4 idle/album/setup → 5 UART → 6 Board-1 firmware → 7
decommission), with two additions folded in: **multi-tenancy + auth land in
phase 1** (the cloud service is born multi-tenant, not retrofitted), and the
**credential hand-off + RESET frames** land in phase 5 (the UART link), since
onboarding's cross-board step rides that wire.
