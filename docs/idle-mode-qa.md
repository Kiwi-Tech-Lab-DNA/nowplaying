# Manual QA — no-music ("idle") mode

A human-run checklist for validating the idle-mode feature on the real
appliance. This is a *guide for a person*, not an automated suite — the unit
tests (`test_np_idle.py`) cover the pure helpers; everything below needs eyes on
the panel and sound in the room.

## What the feature does (the contract you're checking)

When no recognizable **music** is playing, the now-playing card is replaced by a
**no-music card**: a `RECENTLY PLAYED` mosaic of recent album covers, a breathing
"Listening for music…" pulse, and the live `RE-CHECK` button. The trigger is
**recognition misses**, not silence — a talking-head video (sound, but not music)
must still go idle. Music returning flips it straight back.

Key knobs (in `nowplaying.py` / `np_idle.py`):

| Constant | Value | Meaning |
| --- | --- | --- |
| `IDLE_AFTER` | 3 | consecutive identify misses before flipping to idle |
| `IDLE_POLL_SECONDS` | 20 | how often idle re-identifies (to catch resumed music) |
| `CAPTURE_SECONDS` | 10 | mic window per identify (so ~3 × ~12s ≈ 30–45s to flip) |
| `RECENT_MAX` | 90 | covers kept (mosaic shows 9/page; swipe left/right for more) |
| `IDLE_BREATH_SECONDS` | 3 | pulse period |

> Tier 2 (real mic-RMS-driven pulse) is **out of scope** for this pass. The pulse
> here is the synthetic Tier-1 "breath". Don't QA against room loudness.

---

## 1. Off-Pi layout preview (no Pi needed)

Render the idle card to a PNG and eyeball it. From the repo root, in the preview
venv (PIL/numpy), pointing `NP_FONT_DIR` at wherever DejaVu lives:

```bash
. .venv-preview/bin/activate
export NP_FONT_DIR=/usr/share/fonts/TTF   # or /usr/share/fonts/truetype/dejavu on the Pi
NP_IDLE=9  NP_NET=eth  NP_PNG=/tmp/idle-full.png  python3 np_display.py
NP_IDLE=5  NP_NET=wifi NP_PNG=/tmp/idle-some.png  python3 np_display.py
NP_IDLE=0              NP_PNG=/tmp/idle-empty.png python3 np_display.py
# paging: 25 covers = 3 pages; preview page 0 and page 2 (dots show position)
NP_IDLE=25 NP_PAGE=0   NP_PNG=/tmp/idle-p0.png    python3 np_display.py
NP_IDLE=25 NP_PAGE=2   NP_PNG=/tmp/idle-p2.png    python3 np_display.py
```

Open the PNGs and confirm:
- [ ] Header reads `RECENTLY PLAYED` (top-left); the uplink glyph (wifi/eth) sits
      top-right, same position as the now-playing card.
- [ ] `NP_IDLE=9` fills a clean 3×3 grid; cells are square and evenly gapped, no
      overflow past the margins.
- [ ] `NP_IDLE=5` shows 5 covers (full top row + 2) with the rest of the grid
      empty — no stretching to fill.
- [ ] The pulse dot + "Listening for music…" caption sit below the mosaic and
      above the button.
- [ ] `NP_IDLE=0` (empty) shows the **"No music yet / covers you hear will collect
      here"** placeholder instead of a blank grid; pulse + button still present.
- [ ] `RE-CHECK` button renders identically to the now-playing card.
- [ ] `NP_IDLE=25 NP_PAGE=0` shows a row of **page dots** below the grid, the first
      one blue; `NP_PAGE=2` shows the last page (7 covers) with the **third** dot
      blue. `NP_IDLE=9` (one page) shows **no dots**.

(`NP_IDLE`'s pulse is frozen mid-breath in a PNG — animation is checked on the
panel in step 8.)

---

## 2. Play → idle transition (the core flip)

1. Boot the appliance online; start music near the mic.
2. [ ] Confirm the normal `NOW PLAYING` card appears (cover, title/artist, and a
       progress bar if a duration resolved).
3. Stop the music (pause the source / silence the room).
4. [ ] Within roughly `IDLE_AFTER` × (capture + lookup) ≈ **30–45 s**, the panel
       flips to the `RECENTLY PLAYED` mosaic.
5. [ ] The progress bar is **gone** — the last song is no longer shown ticking
       (this also confirms the old "frozen last song forever" bug is fixed).
6. [ ] The just-played song is the **first/top-left** cover in the mosaic.

---

## 3. Talking-video case (sound, but not music)

1. From a playing or idle state, play a **talking-only** clip (podcast / news /
   talking-head YouTube) at normal volume — sound present, no music.
2. [ ] The panel still goes (or stays) idle after the miss debounce. Non-music
       audio must **not** keep it on the now-playing card.

This is the whole reason detection is miss-based and not silence/RMS-based — if
this fails, the feature's core premise is broken.

---

## 4. Idle → play transition (snap back)

1. From the idle mosaic, start recognizable music again.
2. [ ] Within **one idle poll** (`IDLE_POLL_SECONDS` ≈ 20 s + one capture) the
       panel returns to the `NOW PLAYING` card for the new song.
3. [ ] If the song has a known duration, the progress bar reappears and advances.

---

## 5. RE-CHECK while idle

1. Sit on the idle mosaic.
2. Tap the `RE-CHECK` button on the touch panel.
3. [ ] It forces an **immediate** identify (no waiting out the 20 s poll). If
       music is playing it jumps to the now-playing card; if not, it stays idle.

---

## 6. Mosaic population over several songs

Play several **distinct** songs (let each be recognized), with idle gaps in
between is fine.

- [ ] Newest song is always top-left; order is newest-first across the grid.
- [ ] Playing **one** song across multiple identifies does **not** add duplicate
      tiles of it (consecutive-dedup) — the count grows only on a *new* song.
- [ ] A song that comes round **again later** (with a different song in between)
      *is* allowed to appear a second time.
- [ ] After more than 9 distinct songs, page dots appear and the 10th spills onto
      **page 2** (the grid still shows the newest 9; the oldest are a swipe away).
- [ ] After more than `RECENT_MAX` (90) distinct songs, the ring caps and drops the
      oldest (the last page never grows past 90 total).

---

## 6b. Swipe paging (the new gesture)

With more than 9 albums remembered (see step 6), on the **recently-played screen**:

1. [ ] **Swipe left** on the mosaic → it pages to **older** covers; the active page
       dot advances one to the right. Swiping past the last page is a no-op (clamps).
2. [ ] **Swipe right** → pages back toward newer covers; past page 1 is a no-op.
3. [ ] A swipe must **not** open an album tile — a horizontal drag pages; only a
       *tap* (little movement) opens the tile under it.
4. [ ] On a later page, **tap a tile** → it opens the correct album's detail page
       (the tapped cover, not page 0's), confirming the page offset is applied.
5. [ ] While a track plays and you've flipped to the recently-played screen (the
       now-strip is up), swiping still pages the grid; the strip stays put.
6. [ ] A **new track** being recognized snaps the mosaic back to **page 1** (the
       newest album is visible again) — you don't get stranded on an old page.

---

## 7. Net glyph + connectivity survive idle

1. While **idle**, confirm the uplink glyph (wifi/eth) still renders top-right.
2. If you can force a real ISP outage (unplug the modem's WAN, leave the LAN up)
   while idle: [ ] the glyph degrades to its slashed/dimmed `-off` variant, same
   as on the now-playing card.
3. While **idle**, drop WiFi entirely (forget network / power the AP off):
   [ ] the appliance returns to the **setup/QR screen** — i.e. the
   `still_online` / OFFLINE⇄ONLINE machine is unaffected by idle mode.
4. Reconnect: [ ] it comes back online and resumes the identify loop (idle or
   playing as appropriate).

---

## 8. The pulse animates (never looks frozen)

1. Watch the idle mosaic for ~10 s without touching anything.
2. [ ] The pulse dot visibly **breathes** (grows/shrinks, brightens/dims) on a
       ~3 s cycle. It must never sit perfectly still — a frozen panel would read
       as a crash, and the breathing is what makes the talking-video idle state
       read as intentional.

---

## Regression sweep (quick)

- [ ] Normal music playback, song changes, and the progress bar all behave as
      before idle mode existed.
- [ ] Fresh boot with an empty mosaic shows the placeholder, not a broken grid.
- [ ] `python3 test_np_idle.py` (and the other `test_*.py`) pass off-Pi.
