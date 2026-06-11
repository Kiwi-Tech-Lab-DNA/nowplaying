# Build log — the Now Playing appliance

> **What this file is:** the public-facing story of the build, kept as it
> happens — the raw material for a commission waitlist page, Instagram posts,
> a record-store info card, or (someday, maybe) a campaign page. Engineering
> truth lives in the other docs; this one is allowed to be a story. Drop
> photos in `docs/build-photos/` and replace the `[PHOTO: …]` markers.

## The pitch (one breath)

A desk appliance that **hears the room and knows the song**. No app, no
pairing, no typing — drop the needle, and within seconds the album art is on
one screen while an LED matrix dances the music's spectrum on the other. Flip
a mode knob and the matrix flashes the **lyrics, word by word, in time with
the singer**. It lives in a routed double-cut guitar body with gold hardware,
because gear this close to your records should look like it belongs there.

No phone. No subscription to a streaming service. It listens with a
microphone, like you do.

---

## The story so far

### Chapter 1 — The idea (early June 2026)

Vinyl doesn't tell you what's playing. That's part of the charm until a
houseguest asks "what IS this?" mid-side-B. The inspiration was the breed of
"now playing" stands you see in vinyl circles — but those need an app, or you
type the album in yourself. The whole point here: **the machine listens**. A
tiny computer, a USB microphone, and acoustic fingerprinting — the same trick
your phone does when you hold it up in a bar — running continuously, on a
desk, autonomously.

`[PHOTO: the bench at the very start — bare Pi, mic, tangle of wires]`
*(if not captured: stage a "humble beginnings" shot with the spare Pi)*

### Chapter 2 — Two screens, two personalities

- **Display 1** is a 5" touchscreen in portrait: album art, title, artist, a
  live progress bar that tracks where the song actually is. Tap it for the
  album's tracklist. When the music stops, it becomes a mosaic of everything
  it's heard lately — a visual listening diary.
- **Display 2** is a 64×32 LED matrix behind a diffuser: a real-time audio
  spectrum with **36 faces** — VU bars, ember fields colored from the current
  album's cover art, drifting 3D shapes, kaleidoscopes, auroras, a synthwave
  grid… and a clock that fades in when the room goes quiet.

`[PHOTO: both displays lit, mid-song — the money shot, re-take often]`
`[PHOTO: close-up of the matrix through the diffuser, one of the field modes]`

### Chapter 3 — The lyrics trick

The matrix's party piece: a mode that flashes the song's words **one at a
time, synced to the vocal** — karaoke distilled to a single glowing word.
Word-level timing data when it exists, gracefully interpolated when it
doesn't, and an animated neon ribbon riding the music through instrumental
breaks. People who've seen it point at it. That's the demo.

`[VIDEO: 15 seconds of lyrics mode on a song everyone knows]`

### Chapter 4 — The flicker war (2026-06-09 → 06-11)

The honest war story, and the build's best engineering tale. The LED panel is
driven by the Pi's CPU at microsecond precision — and *everything else the
computer did* made it shimmer. Once per second, in time with the screen
updates: flicker. The first diagnosis said it was fundamental — the two
displays could not share one computer — and for two days the prototype ran on
**two Raspberry Pis** networked together, one per display.

Then a deeper investigation found what was really going on (a kernel quirk
that sprays interrupts onto the "reserved" CPU core, unpinned clocks, and a
cache-thrashing redraw path), fixed all three, and collapsed the machine back
to **one Pi — flicker-free**. The fix made the whole product cheaper and
simpler. Full technical writeup: `flicker-single-pi-investigation.md`.

`[PHOTO: the two-Pi bench rig in its full cabled glory — chaos has charm]`
`[PHOTO: the single-Pi rig after consolidation — calm after the war]`

### Chapter 5 — The guitar body (decided 2026-06-10)

The enclosure is a **double-cut guitar body**: displays inset into the top,
three gold knurled-dome knobs (real rotary encoders — mode, brightness, mic
sensitivity), a gold bat-handle toggle with a Gibson-style "poker chip" ring
for power (RHYTHM up = ON), jack-plate power inlet on the rim. Rear-routed
control cavity, like the instrument it's pretending to be.

`[PHOTO: the body blank, untouched]`
`[PHOTO: routing the display cavities — chips flying]`
`[PHOTO: gold hardware laid out on the body before install]`
`[PHOTO: first fit of the panel + screen in the body]`

### Chapter 6 — (next) Knobs, batch, the record-store shelf

Parts ordered for the three physical knobs. Then: first complete unit,
**#001**, onto a record-store shelf with a commission card. A small batch of
ten if the signal is real — one custom carrier board, hand-built, numbered.

`[PHOTO: #001 finished, on the store shelf, price card visible]`

---

## Shot-list habits (capture as you go)

- **Before/after every physical step** — routing, soldering, first-fits.
- **Hands in frame** — hand-built is the product; show the hands.
- **The panel animates; shoot video, not stills** — 10–20s clips, panel
  slightly off-axis to avoid moiré; expose for the LEDs, let the room go dark.
- Keep originals in `docs/build-photos/` named `NN-description.jpg` in story
  order; this file references them by marker.
- One recurring shot, same angle, every session: the bench. Time-lapse of the
  whole build for free.

## Caption bank (grab-and-go)

- "It heard the song before I could read the label."
- "Two computers couldn't fix the flicker. One computer, properly taught, did."
- "Karaoke, one word at a time, on 2,048 LEDs."
- "RHYTHM up = ON."
- "No app. It just listens."
