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

- `np_viz.py` — pure render math: 10 modes ported from the songid web GLSL
  visualizer, a native **mode 11 "Block Spectrum"**, a native **time-driven
  scrolling-shape family, modes 12–14**, and the cover-colored **Warp starfield,
  mode 15** (`test_np_viz.py`).
  `np_matrix.py` — the IO half (mic→numpy FFT→HUB75), with a `SpectrumReader`
  capture thread and a vectorized `VizRenderer` for Pi-3 speed
  (`test_np_matrix_viz.py` pins it to `np_viz`).
- Runs as its own `nowplaying-viz.service`, pinned via `isolcpus=3`. On a single-Pi
  build it shares the USB mic with the recognizer through an ALSA `dsnoop` device.
- Mode 10 "Album Embers" colors itself from the now-playing track's cover art.
- **Mode 16 "Lyrics"** flashes the song's words one at a time, synced to the music
  (`np_lyrics.py` + `np_matrix.LyricsFace`). Source chain (fetched on the main Pi,
  pushed over the LAN sync as `lyrics.json`): **NetEase `yrc` word-level → LRCLIB
  line-level → spectrum fallback.** Each word is its own hashed color; long gaps
  between lines render an audio-reactive "Lyric Ribbon" instead of black. See the
  "Lyrics mode" section below and **[CLAUDE.md](../CLAUDE.md)**.
- The `adafruit-hat-pwm` mapping is now the default in `config.toml` — the
  GPIO4→GPIO18 hardware-PWM jumper is **soldered** (done 2026-06-09).
- **(Historical — superseded 2026-06-11, see below.)** As of 2026-06-09 the dev rig moved Display 2 onto its own Pi (the two-Pi
  split) to eliminate the residual flicker — on one Pi, Display-1 framebuffer
  writes contend with the panel's bit-bang refresh. The panel Pi runs only the
  visualizer + a LAN sync that pulls the control file + cover from the main Pi
  (so each Pi has its own mic, no `dsnoop`). Full rationale + the single-board
  product path: [product-architecture.md](product-architecture.md).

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

   **This is now exercised: modes 12–14 ("scrolling shapes")** are the first
   time-driven modes — a field of pseudo-3D shapes (soft glow blobs / isometric
   shaded cubes / rotating wireframe tetrahedra) that drift right→left and react to
   the room (bass pulses size+brightness, a spectrum sample tints color, and a
   louder room thickens the field). Time enters as an explicit `t` argument to
   `np_viz.render` — never hidden state — so these modes stay a *pure function of
   `(levels, t)`*: deterministic, unit-tested, and byte-for-byte matched by the
   numpy `VizRenderer` twin like modes 1–11. The motion is the only thing GLava
   structurally couldn't do; everything else (pure-vs-IO split, twin equivalence)
   is unchanged.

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

## Idle clock (shown when the room is silent)

A quiet room has no music, so every mode just twitches on the mic's noise floor —
distracting motion that means nothing. So when the room goes quiet the panel shows
a **clock** instead, and snaps back to the spectrum the instant sound returns.
(Verified on the dev Pi 2026-06-09: clock appears after the hold in a quiet room,
and playing music restores the spectrum immediately.)

- **Detection** reuses the silence machinery, not the visuals: `np_matrix.Spectrum`
  now computes a per-window **RMS** (same 0..32767 full-scale as
  `np_silence.rms_s16le`), and `SpectrumReader` feeds it to a
  **`np_silence.SilenceGate`** — a pure, tested streaming debounce that flips to
  silent only after `clock_hold_seconds` of sustained sub-`clock_rms` quiet, and
  back to not-silent on the first louder window (so music resumes the spectrum with
  no lag). One quiet window (a beat gap) can never trip it.
- **Rendering** follows the pure-vs-IO split: **`np_clock.py`** is the stdlib-only
  half — a 3×5 bitmap font, 12h/24h text (`clock_text`), and a centered, auto-scaled
  draw to the same `w*h*3` framebuffer contract as `np_viz.render` (so it drops
  straight into the panel). `np_matrix.ClockFace` is the IO half: it owns the wall
  clock (`time.localtime`) and **caches** the frame, re-rendering only when the
  minute ticks or the colon blinks — so the clock costs ~0 per frame, unlike the
  per-frame spectrum. The clock honors the visualizer's software `brightness`.
- **Independent of the daemon.** Display 1's daemon has its own SILENCE/IDLE logic,
  but that's about *song state* (a known-duration track that stopped) and drives the
  HDMI screen. This gate is a separate process reading the room mic and only decides
  **Display 2's idle face** — the two never talk.

**Knobs** (`config.toml [visualizer]`, deploy-time):
- **`clock`** (default `true`) — `false` keeps the spectrum up even in silence.
- **`clock_24h`** (default `false`) — `false` = 12h no leading zero (`9:05`);
  `true` = 24h zero-padded (`21:05`).
- **`clock_blink`** (default `true`) — blink the colon once per second.
- **`clock_rms`** (code default 300; **shipped 700**, calibrated below) — silence
  floor. Raise if the clock never appears, lower if it appears while music plays
  quietly.
- **`clock_hold_seconds`** (default 15) — sustained quiet before the clock takes over.

**Calibrating `clock_rms`** — the floor must clear the room-noise *peak*, not its
average: the gate resets on **any single** ~46 ms window over the floor, and those
short windows are far jumpier than the daemon's 0.7 s silence probes (which is why
the daemon's `[detection.silence] rms=300` is too low here — don't reuse it). Set
`[visualizer] debug = true` (or `NP_VIZ_DEBUG=1`) and watch `journalctl -u
nowplaying-viz -f` in a **quiet** room: the line now prints
`rms` (current), `rmsmax` (peak over the last second), `floor`, and `silent` —

    viz: rms=227 rmsmax=364 floor=700.0 silent=True | low=… mid=… high=…

set `clock_rms` a little above the highest `rmsmax` you see (so genuine sounds
still reset it, but room hiss doesn't). On the dev Pi the C-Media USB mic at 100%
gain peaks ~500–600 in a quiet room, so **700** is the shipped value; `300` and
`600` both failed (room noise crossed them). Re-measure if the mic, its gain, or
the room's ambient level changes.

**Preview** off-Pi: `python3 np_clock.py 9:08` (ASCII to the terminal) or
`NP_PNG=/tmp/clock.png python3 np_clock.py 9:08` (upscaled PNG, needs PIL).

## Lyrics mode (Mode 16)

A one-word-at-a-time **karaoke face**: the song's words flash on the panel, big and
in sync with the music. Like the idle clock it's a **synthetic mode** (not an
`np_viz` render mode) — `np_control.LYRICS_MODE` (16), rendered by
`np_matrix.LyricsFace` from the pure, tested `np_lyrics.py`.

- **Where lyrics come from.** The **main Pi's** recognizer fetches synced lyrics
  best-effort, in a **background thread** (LRCLIB/NetEase are slow and flaky — they
  must never block the recognize→render path). Source chain:
  1. **NetEase Cloud Music `yrc`** — *word-level*, exact per-word start+duration
     (`[lineMs,durMs](wordMs,durMs,0)word …`). The ideal: each word lands on its
     real sung beat and holds for its real duration (incl. long held notes), no
     interpolation. Unofficial endpoint; needs a `Referer` header; coverage skews
     popular (Western-indie is spotty).
  2. **LRCLIB** — *line-level* LRC (free, no auth). `np_lyrics` interpolates words
     within each line at a natural singing pace (per-word base + per-char), flowing
     from the line's timestamp rather than stretched across the whole gap.
  3. **None** → the panel shows `[visualizer] lyrics_fallback_mode` (a spectrum).
- **How it reaches the panel.** The daemon writes the raw lyrics string + a
  track-position anchor (+ a `written` epoch that absorbs write→read latency) to
  `lyrics.json` in the state dir, where `LyricsFace` polls it (same box since the
  2026-06-11 consolidation) and **re-anchors a local monotonic clock on every
  fresh write**, so word timing can't drift over a long song and a re-identify
  silently corrects it.
- **Format-agnostic.** `np_lyrics.build_timeline()` auto-detects yrc-vs-LRC, so
  swapping/adding a lyrics source needs no schema change. The panel rebuilds its
  timeline when the lyrics arrive mid-song (the background fetch lands after the
  match) or the song changes.
- **Look.** Each word is its own vivid color (`word_color`, hash→hue — deterministic
  but "random"). **Long gaps between sung lines render the "Lyric Ribbon"** — a
  flowing neon waveform whose swing + glow react to the room audio (numpy, in
  `LyricsFace._ribbon`) — instead of black.
- **Knobs** (`config.toml [visualizer]`): **`lyrics_fallback_mode`** (default 8 —
  spectrum shown when a track has no lyrics) and **`lyrics_debug`** (default false;
  also `NP_LYRICS_DEBUG=1`) which stamps the panel's believed position (M:SS) in the
  corner to confirm its clock matches the song.
- **Product path.** NetEase + LRCLIB are unofficial/community (like shazamio). For a
  shipped product, license **Musixmatch richsync** (word-level) or bundle lyrics
  with a licensed recognizer (AudD/ACRCloud — line-level only).

**Preview** the word font off-Pi: `python3 np_lyrics.py DANCING` (ASCII) or
`NP_PNG=/tmp/word.png python3 np_lyrics.py LOVE` (upscaled PNG, needs PIL).

## Hardware context

- **Personal / prototype board:** Raspberry Pi 3 B/B+ (the unit this repo
  targets and drives Display 1 on). The matrix is pinned to an isolated CPU core
  (`isolcpus`) with recognition on the rest.
- **Product board target:** Raspberry Pi **Zero 2 W**.

Full bill of materials, power architecture, diffuser stack, and productization
notes are in **[hardware-bom.md](hardware-bom.md)**.

## Relationship to recognition

The **spectrum modes** are **not** tied to recognition — they react to raw room
audio. Recognition runs **on the Pi via `shazamio`** (see `recognizer.py`); the
desktop GLava prototype is purely the visualizer and shares no recognition path
with it. (`feed.py` / `songid` is a *legacy* desktop bridge, unrelated to Display 2.)

Two faces **do** consume the recognized track, fed from the main Pi over the LAN
sync (never a direct recognition path on the panel): **Mode 10 "Album Embers"**
(cover-art colors, via `np_store`'s manifest) and **Mode 16 "Lyrics"** (synced
lyrics, via `lyrics.json`). Both degrade gracefully when there's no current track.
