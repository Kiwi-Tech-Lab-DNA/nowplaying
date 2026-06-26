# Board 1 — "Mountain" Equalizer preset (fx 230 + custom palette)

The boot/hero look on Board 1: a smooth 16-band spectrum (the on-chip LedFx
`Equalizer2d` port, **fx 230 "Equalizer LF"** in `wled00/FX.cpp`) painted with a
hand-tuned **landscape gradient** — white snow-cap → teal → cream → gold/tan →
dark brown → green → green → blue. That palette is why it's called "mountain".

This is **preset slot 3**, the original `def.ps=3` boot look. It and its palette were
runtime board state (LittleFS / cfg.json), so a flash erase wipes them — hence these
versioned source files + the provisioning step that re-uploads them.

## Files

- `palette-mountain.json` — the WLED custom palette. Provisioning uploads it to the
  board FS as **`/palette0.json`**, which makes it the **first** custom palette.
- `preset-mountain.json` — the slot-3 preset (one segment, fx 230, 64×32 bounds).
  Provisioning **merges** this with `../keybeat/presets-keybeat.json` into the single
  `/presets.json` the board loads.

## The gradient — where it came from (don't re-guess)

Recovered from the user's real LedFx bench config
(`~/.ledfx/config.json`, the `equalizer2d` effect on the HUB75 virtual):

```
linear-gradient(90deg, #ffffff 0%, #8dd2d2 14%, #edebe6 27%, #edca70 39%,
                       #3b2d0a 60%, #1eea2e 72%, #49b752 87%, #0000ff 100%)
```

LedFx percent → WLED palette index = `round(pct/100 * 255)`.

## Two traps that cost a whole session — read before touching the palette

1. **Custom-palette render ID is `255 − customIndex`, NOT `palcount + index`.**
   `FX_fcn.cpp:loadPalette()` resolves a segment's `pal` for rendering as
   `customPalettes[255 - pal]` (only when `pal > 245`). So `/palette0.json` is **`pal
   255`**, `/palette1.json` is 254, … The original mountain's `pal 253` meant
   `palette2.json` (the board had ≥3 custom palettes then). The `palcount+index`
   number (e.g. 75) you see in `/json/info` is the **UI enumeration** index — using it
   as a segment `pal` falls through to the built-in gradient table and reads it **out
   of bounds** → `memcpy` 72 bytes from a garbage pointer → **`LoadProhibited` crash /
   reboot loop**. We hit exactly this. Always reference custom palettes as `255 − idx`.

2. **The last gradient stop must be at index 255.** FastLED dynamic gradient palettes
   read until the index-255 terminator; a palette ending below 255 reads past its data.
   (`palette-mountain.json` ends at `255,"0000FF"`. Keep it that way.)

Custom palettes only (re)load on **boot** (`finalizeInit → loadCustomPalettes`) or an
LED-settings form save — uploading the file over `/edit` is not enough; reboot the board.

## Slider mapping (fx 230 `mode_2DEqualizerLF`, from the LedFx config)

| LedFx config | value | WLED seg field | value |
|---|---|---|---|
| gradient | mountain | `pal` | 255 (`/palette0.json`) |
| bands | 16 | `c1` | 61 → `map2(c1,0,255,1,64)=16` |
| power_gradient | Off | `c3` | 0 (color by band index) |
| center | false | `o1` | false |
| peak_marks | true | `o2` | true |
| peak_color | #ffffff | `col[2]` | white |
| peak_decay | 0.03 (slow) | `ix` | 16 |
| (bar smoothing) | — | `sx` / `c2` | 128 / 48 (on-chip default; tuned by eye) |

Renderer + the bass-smoothing DSP it depends on are documented in
`../wled-mm/README.md` and `../../../docs/ledfx-dsp-spec.md`.

## Verified

On hardware (`192.168.1.117`), 2026-06-26: fx 230 + pal 255 renders the mountain
spectrum, stable (no reboot loop), white peak caps falling slowly. User-confirmed match
to the LedFx look.
