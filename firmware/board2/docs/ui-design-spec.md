# Board 2 UI — design spec (from Claude Design)

Extracted 2026-06-29 from the Claude Design project `Board2 UI.dc.html`
(project `40628215-b897-475e-97f3-3cffc3157d1e`). The DC source is an interactive prototype; this
doc is the **device-relevant** spec — the control rail, "Sim/Real size" toggle, and credit-card
calibration panel in the prototype are scaffolding, NOT part of the 800×480 device UI.

Re-fetch the live source any time with DesignSync `get_file` (no export needed).

## Foundations

- **Frame:** 800×480, landscape, fixed. Inner radius 14px (device glass), screen bg `#0a0b0e`.
- **Text:** primary `#f3f4f6`, brighter title `#fbfbfd`. Muted greys via `rgba(243,244,246,α)`:
  α≈0.7 (elapsed time), 0.46 (album / subtitle), 0.4 / 0.34 (least). 
- **Accent `--ac`:** per-album, derived from the cover's dominant hue: `oklch(0.76 0.145 <hue>)`.
  Used for artist name, NOW PLAYING label + equalizer, progress fill, tab underline, HEARD marks.
  → On device, compute an accent from the cover (or fall back to one fixed accent if that's too
  costly). This is the one "dynamic" token.
- **Warning amber:** `#e9b765` (mic dot offline, ear-down banner, glow).
- **Mic-OK green:** `oklch(0.78 0.13 150)`.
- **Font:** Montserrat, weights 400/500/600/700.

### Type scale used (⚠ device only has 14/28/40 compiled)

| px | weight | where |
|----|--------|-------|
| 9  | 600 | mini-strip "NOW PLAYING" eyebrow |
| 10 | 600 | HEARD label, rail labels |
| 11 | 600 | "NOW PLAYING" eyebrow, board caption |
| 12 | 600 | back-link, knob-toast label |
| 13 | 500/600 | clock, progress times, pill label, banner |
| 15 | 500/700 | album subtitle, track num, toast meta |
| 16 | 500/600 | idle subtitle, track title |
| 17 | 600 | mini-strip track |
| 18 | 600 | tab labels |
| 24 | 600/700 | now-playing artist, album-detail title |
| 25 | 700 | knob-toast mode name |
| 30 | 700 | idle "Listening" |
| 44 | 700 | now-playing title |

**Decision needed before porting:** enable each size in `platformio.ini` + `sim/lv_conf.h` (flash
cost per face), OR snap to a rounded set (e.g. 14/18/24/28/40) and accept minor deviation.

## Screens

### Tab header (all screens except Album)
60px tall, padding 0 32px, z 8. Left: two tabs "NOW PLAYING" / "RECENTLY PLAYED", 34px gap, label
`600 18px` letter-spacing 0.13em (active `#f4f5f7`, inactive `rgba(...,0.38)`), 2px accent underline
(scaleX 0→1, 0.3s). Right: 7px mic dot (green ok / amber offline + glow) + clock `500 13px` 0.5 alpha.

### Now Playing
Blurred cover backdrop (`blur(64px) saturate(1.3) scale(1.4)`) + dark gradient overlay
(`rgba(10,11,14,0.55)→0.82`). Content inset `60px 0 0`, padding 0 40px, 40px gap:
- **Cover** 340×340, radius 12, shadow `0 30px 70px -24px rgba(0,0,0,.85)`, 1px inset outline.
- **Right column:** eyebrow row = 3-bar equalizer (3px bars, accent, `eq .9s` staggered) + "NOW
  PLAYING" `600 11px` 0.22em accent. Title `700 44px/1.04`, 2-line clamp. Artist `600 24px` accent,
  12px above. Album `500 15px` 0.46 alpha, 5px above. Progress block 34px above, max-width 380px:
  5px track `rgba(255,255,255,.13)`, accent fill, 13px white knob; below it elapsed (`0.7`) /
  `-remaining` (`0.4`) `500 13px` tabular-nums.
- **RE-CHECK pill:** bottom 26px, centered, z 7. `11px 22px`, radius 999, `rgba(18,20,26,.72)` +
  blur(14), 1px border. Idle = 8px accent dot breathing; busy = spinner + "RE-CHECKING…". Label
  `600 13px` 0.16em.

### Recently (mosaic)
Inset `60px 0 66px`, centered. **4×2 grid**, cells 154×154, 18px gap, radius 10. Each tile = cover
art; if it's the playing album, a top-right equalizer chip (`rgba(0,0,0,.45)`+blur). Below grid:
paging dots (active 18×5 `0.85`, others 5×5 `0.28`), 7px gap.
- **Mini now-playing strip:** bottom, 66px, z 6, `rgba(13,14,18,.92)`+blur(16), 1px top border.
  44px cover + eyebrow "NOW PLAYING" `600 9px` accent + "{title} — {artist}" `600 17px` (artist
  `500` 0.42). Right: 4-bar equalizer. Idle variant: blue-grey bars, "LISTENING" eyebrow, "Nothing
  recognised yet", chevron.

### Album detail (no tab header)
Two columns, z 5:
- **Left** 300px, padding 26, bg `rgba(255,255,255,.015)`, 1px right border. Back-link (chevron +
  "RECENTLY PLAYED" `600 12px` 0.16em). Cover 248×248 radius 12. Title `700 24px/1.12`. Artist
  `600 15px` accent. Meta "{n} TRACKS · {dur}" `500 12px` mono 0.4 alpha.
- **Right** tracklist, scroll-y, padding 18 22. Rows 46px, gap 15, padding 0 16, radius 9; playing
  row bg `rgba(255,255,255,.06)`. Leading: number `500 15px` right-aligned 0.34 alpha — OR a 3-bar
  equalizer when that track is playing. Title `500/600 16px` (playing `#fbfbfd`, else 0.82). Trailing
  HEARD = accent check + "HEARD" `600 10px` 0.12em.
- **Unavailable state:** centered minus-circle icon + "Tracklist unavailable" `600 15px` 0.5 alpha.

### Idle / Listening
Inset `60px 0 0`, centered. 140×140 zone: three concentric rings (`1px` blue-grey, `ring 2.8s`
staggered, scale 0.35→1.7 fade) around a 4-bar equalizer (5px bars, `#adc2dd`). "Listening" `700 30px`
38px below; subtitle "Play something in the room — I'll recognise it and show what's on." `500 16px`
0.46, max-width 360.

### Ear-down banner
Top, 42px, z 12, `rgba(60,44,16,.94)`+blur, 1px amber-ish bottom border. Crossed-mic icon `#e9b765`
+ "Microphone offline — can't hear the room" `600 13px` `#f3e4c4`.

### Knob toast
Bottom 30px, centered, z 14, 320px, padding `18px 22px`, radius 18, `rgba(20,22,28,.86)`+blur(20),
1px border, big shadow. Header = icon (sun / mic / 2×2 grid) + label `600 12px` 0.18em + meta
`700 15px` tabular. **Brightness/Mic-gain:** 7px track + white fill bar (`width .25s`), meta "{n}%".
**Mode:** mode name `700 25px` + 6 pips (7px, active white / else `0.22`), meta "{i} / {n}".

## Mapping to the data structs (`now_playing.h`)
- now-playing title/artist/album/cover ← `NowPlaying.title/artist/album/cover_url`; progress ←
  `position_s`/`duration_s` interpolated from `received_ms`; equalizer is decorative.
- mosaic tiles ← `recent[].cover_url`; tap → `recent[].id` → `ui_request_album`.
- album title/artist/cover/meta ← `Album.*`; rows ← `tracks[].number/title/heard`; unavailable ←
  `Album.ok == false`.
- accent `--ac` has no struct field — derive from the decoded cover, or use one fixed accent.
