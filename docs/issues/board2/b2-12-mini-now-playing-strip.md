# b2-12 — Mini now-playing strip on the RECENTLY screen

**Status:** done — verified on hardware (`/dev/ttyUSB0`).
**Branch:** `wled-onchip-rendering`. **File:** `firmware/board2/src/main.cpp`.

## Goal

Port the Pi's mini now-playing banner to Board 2. On the Pi, the recently-played
screen carried a compact now-playing strip whenever a track was playing and the
user had flipped to that view (`np_display._now_strip`, gated by
`np_view.shows_now_strip = playing && VIEW_RECENT`, dismissed by tapping it —
`in_strip`). b2-09 gave Board 2 the two-tab header so you can reach the mosaic
mid-song; this slice fills the gap so that view still shows *what's playing*.

## Behaviour

While a track is playing **and** the user is on the **RECENTLY** tab, a compact
banner pins to the bottom of `card_idle`:

- a small album cover thumbnail (left),
- a blue **"NOW PLAYING"** label,
- the track title (1 line, ellipsized),
- the artist (1 line, ellipsized),
- a thin progress bar underneath.

Tapping the strip flips back to the full **NOW PLAYING** card. The strip is
hidden when nothing is playing (idle → mosaic stands alone) or on the NOW
PLAYING tab. This is exactly the Pi's `shows_now_strip` / `in_strip` contract.

## Design / decisions (the load-bearing bits)

- **`build_mini_strip(card_idle)`** builds the strip as a **FLOATING** child, so
  it sits outside the mosaic's flex flow (no 3×3 grid layout shift) and pins to
  the card bottom. On the 800-tall portrait it clears the mosaic above it.
- **Cover reuse — zero extra fetch/decode.** The strip's cover image shares the
  full card's decoded PSRAM buffer via `cover_dsc` (LVGL references, doesn't copy
  the descriptor). `mini_cover_refresh()` re-points it whenever the card cover
  rebinds (`ui_consume_cover`). It sets `src = NULL` first so LVGL drops the
  decode cached against the now-freed old buffer before re-binding — `cover_dsc`
  is reused in place, so the pointer alone wouldn't invalidate the cache. Falls
  back to a placeholder square when there's no live cover (`cur_cover_buf == NULL`).
- **Progress bar mirrors the card bar** off the same interpolation state
  (`progress_render` drives both `prog_bar` and `mini_prog_bar` from one
  `last_val`/`last_hidden` cache; they're never both visible, so the lock-step is
  free). Same `PROG_BAR_STEPS` range, same accent styling.
- **Title/artist** mirror the card labels via `label_set_if_changed` with their
  own caches, so they stay current even while the strip is hidden on the NOW view
  — a flip to RECENTLY mid-song is instant.
- **Show/hide** is `apply_view` → `set_mini_strip_visible(want == card_idle &&
  playing)`, guarded (like the other setters) so it only touches LVGL on the
  actual flip — this RGB panel flickers on every framebuffer write.
- **Tap** → `mini_strip_cb` sets `g_user_view = VIEW_NOW` and `apply_view(ui_np)`
  (instant, no wait for the next poll), with the same `g_swipe_request` guard as
  the tabs so a page-swipe that grazes the strip doesn't also fire a tap. Child
  rows/labels carry `EVENT_BUBBLE` so taps anywhere on the strip reach it, and
  `GESTURE_BUBBLE` so a swipe still pages the mosaic.

## Verification (serial)

Held `state:playing` (Nirvana — "Smells Like Teen Spirit") by re-ingesting the
fixture every ~40 s; drove taps physically (GT911 can't be simulated).

- `[tab] RECENTLY` → strip shown; cover/title/artist/progress confirmed visually.
- `[mini] strip tap -> NOW PLAYING` → immediate `[ui] render state=playing` (the
  full card), reproduced twice.
- No crash / heap / assert across the session. Builds clean (RAM 44.7%,
  Flash 41.3%).

## Follow-ups / not in scope

- The pre-existing mosaic poll-starvation (Cloudinary TLS tile fetches stalling
  the net task) is unchanged by this slice.
- Lyrics screen remains the next obvious Board 2 feature.
