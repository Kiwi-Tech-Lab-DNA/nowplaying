# Board 1 — patched WLED-MM audio usermod (LedFx-look DSP)

`audio_reactive.h` here is the **vendored copy** of WLED-MM's audio usermod with the
on-chip LedFx-look DSP baked into `postProcessFFTResults()`. The live build reads it from
`~/Code/WLED-MM/.pio/libdeps/board1/wled-audioreactive/audio_reactive.h` — a
PlatformIO-managed dependency checkout that `pio pkg update`/a clean can **wipe**. This
copy is the source of truth.

The board1 build now **re-applies it automatically**: WLED-MM's
`pio-scripts/patch_audioreactive.py` detects a stock libdeps copy (no `LFX_DSP`) on the
appliance build and drops this file in before its three injectors run. So a `pio` clean
just works — no manual step. It only copies when the libdeps copy is stock, so a local
edit there survives until the next clean (back-port it here when you're done).

## What changed

Everything is behind `#define LFX_DSP 1` near the top of `postProcessFFTResults()`
(stock WLED path kept under `#else` for A/B). The design and the reasoning are in
`docs/ledfx-dsp-spec.md`. In one line: each of the 16 GEQ bands is shown as its energy
**above its own slow rolling mean** (a beat = a bar rising over the baseline), with a
fixed resting bottom row. All tuning is `LFX_*` macros at the top of the function.

## Vendored path override

The auto-copy derives the source path as `<WLED-MM>/../nowplaying/firmware/board1/wled-mm/
audio_reactive.h` (the standard sibling layout). If your checkout differs, point the
`NP_VENDORED_AUDIOREACTIVE` env var at this file. If stock is detected and the vendored
file is missing, the build **fails loud** rather than silently shipping the plain GEQ look.

## Build + flash (COM/CH343 jack)

```bash
cd ~/Code/WLED-MM && ~/.local/bin/pio run -e board1 -t upload    # /dev/ttyACM0
```

## Runtime config (persisted on the board, survives flash)

- **Boot preset** `def.ps = 3` ("mountain" = fx 230 Equalizer LF + **pal 255**) — the board
  powers up straight into the look. Set via `POST /json/cfg {"def":{"ps":3,...}}`. The preset
  + its custom palette are versioned in `../equalizer/` and re-applied by provisioning (they
  are flash state, lost on erase). NOTE: the original `pal 253` was an artifact of how many
  custom palettes existed then — the render path resolves `customPalettes[255-pal]`, so the
  single `/palette0.json` we ship is **pal 255**, not 253. See `../equalizer/README.md`.
- **`soundSquelch = 40`** (`um.AudioReactive.config.squelch`) — the RMS silence gate; at the
  stock 8–30 the gate cracked open on room noise and the per-band normalize amplified it.
- Audio source must stay I2S (`digitalmic.type=1`, `sync.mode=0`) — see the
  `wled-onchip-rendering-eval` memory for the two HUB75 build gotchas that force these.

## Related WLED-MM working-tree changes (repo `~/Code/WLED-MM`, branch `mdev`)

`wled00/FX.cpp` + `FX.h` (`mode_2DEqualizerLF`, fx **230** — the "Equalizer LF" renderer
the mountain preset uses; **not** throwaway, it's the live look) and `bus_manager.cpp`
(§9.2 HUB75 pinout, load-bearing). These live in the WLED-MM fork, not here.
</content>
