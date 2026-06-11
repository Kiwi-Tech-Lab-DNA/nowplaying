# Product architecture — toward a minimal-BOM single-board unit

Forward-looking design notes for *if/when* this is produced in volume. Written
2026-06-09, right after the two-Pi split shipped on the dev rig.

> **2026-06-11 update — the headline tension below is RESOLVED.** The dev rig
> is consolidated back onto **one Pi 3** running both displays with zero
> visible flicker (option (A) below, plus system hardening), so the
> single-board Zero 2 W product path is validated on even weaker silicon than
> the target. What it took, and the corrected root cause (any 1 Hz burst of
> daemon work via the shared L2 — not fb writes specifically):
> `docs/flicker-single-pi-investigation.md`. `provision.sh` now installs the
> whole recipe. The sections below keep the original 06-09 analysis for the
> record; read "will very likely flicker" as "flickered until the 06-11 fix
> stack".

It builds on, and must be read with, the **Productization / business notes in
[hardware-bom.md](hardware-bom.md)** (board choice, the two must-fixes, and the
economics). Those are authoritative; this doc adds **one new constraint they
predate** — the flicker root cause — and works through what it means for the BOM.

## The headline tension

`hardware-bom.md` decides the **product board is a Pi Zero 2 W**, single board,
driving **both** displays (Display 1 = HDMI now-playing card, Display 2 = HUB75
LED matrix). The economics there are sound: the board is *not* the cost lever —
**hand-built hours and price are**. So the instinct is "fewest parts, cheapest
single board," and Doug's question that prompted this doc — *"can the two Pis
share a mic? I want as few parts as possible for bulk"* — comes from the same
place.

**But the 2026-06-09 flicker diagnosis changes the calculus.** We proved (by
elimination, see the `display2-flicker-root-cause` memory) that the HUB75 flicker
is **fundamental single-board contention**: the CPU **bit-bangs** the LED panel's
refresh, and **any** write to the HDMI framebuffer `/dev/fb0` (even an 8 KB one)
disturbs that bit-bang timing and flickers the panel. The visualizer *alone* is
rock-steady; the moment a second display shares the board, it flickers. That is
exactly why the dev rig was split onto two Pis — and it means:

> **A single Pi Zero 2 W driving both displays will very likely reproduce the
> flicker** — probably *worse* than the Pi 3B+ (less memory bandwidth, fewer
> cores), since the contention is memory-bus + CPU-timing, not raw clock speed.

So "minimal parts" and "both displays on one cheap Pi" are in tension. The product
question is really: **how do you get both displays on one board without the
flicker, at the lowest BOM + labor cost?**

## The mic question dissolves on one board

First, the easy part. The two-mic situation on the dev rig is *only* an artifact
of having two Pis (a USB mic is single-host; "sharing" it across two boards would
mean streaming PCM over the LAN — added latency + a failure mode, not fewer
parts). **On a single-board product there is one host, so the mic is shared in
software** via ALSA `dsnoop` — exactly the original single-Pi design (the
recognizer and the visualizer both open `shared_mic`). No streaming, no second
mic.

And the minimal-parts *mic upgrade* for a product — **corrected 2026-06-11**: a
bare I2S MEMS mic (INMP441/SPH0645) **does NOT work with the stock Adafruit
matrix pin mapping** — I2S/PCM needs GPIO 18/19/20/21 and the mapping consumes
21 (strobe), 20, and 18 (the hardware-PWM OE jumper). I2S is only on the table
with a custom GPIO mapping compiled into the matrix lib, i.e. only as part of a
full custom carrier + re-validation. The professional soldered-mic path that
keeps the proven pin config: the carrier's **internal USB hub** (needed anyway —
one Pi USB port must serve touch + mic) carries a **USB audio codec + MEMS mic
on-board** (FE1.1s/USB2514-class hub + CM108-class codec). Enumerates exactly
like today's USB mic — zero software change — and removes the external mic and
its panel-mount port.

## Resolving the flicker on one board — options, cheapest-BOM first

Ordered to respect the `hardware-bom.md` finding that **parts are not the cost
lever and labor/price are** — so a software fix that adds zero parts wins if it's
good enough.

### A. Single board + minimize `/dev/fb0` writes (zero added parts)
The flicker scales with framebuffer write size/frequency. Display 1 only *needs*
to redraw on real content change (a new track, a touch). If it redraws **only on
change** and writes **just the changed region** (partial mmap), the contention
drops to brief, rare flicker on track changes instead of the ~1 Hz constant
flicker (option (a) in the flicker memory; the dev rig's reverted "Path B"
band-splice refactor was a step toward this — 130 ms → 9 ms per tick, pixel-
identical). **Cheapest path, aligns with the BOM strategy. Risk:** needs testing
on the actual product board; "brief flicker on track change" may or may not pass
Doug's bar, and the per-second progress-bar/breathing animations would have to go
(or move to the LED panel).

### B. Offload the HUB75 panel to a co-processor (adds one ~$2–4 part)
Put an **ESP32 or RP2040** on the carrier to drive the panel over hardware
I2S/DMA — rock-steady, zero CPU bit-bang, no contention to fight. The Pi just
sends frames (SPI/UART). This *removes* the hzeller-library-on-the-CPU fragility
(`isolcpus`, the soldered GPIO4↔GPIO18 PWM jumper, the `slowdown_gpio`/`pwm_bits`
tuning) entirely. **This is how most commercial LED-matrix products do it.**

**Important nuance vs. the existing notes:** `hardware-bom.md` *rejected* ESP32 —
but as the **main board** (a full firmware + backend rewrite, negative ROI at
Doug's volumes). Using an MCU as a **dumb panel co-processor** alongside the Pi is
a different proposition: small firmware (receive frame → DMA to panel), no backend
change, no recognition logic. It still adds a part + a firmware artifact to
maintain, which cuts against "minimal," so it's only worth it if (A) can't hit an
acceptable flicker bar.

### C. Beefier single board (more $ on the board)
A Pi 4/5 or CM4/CM5 *might* have enough memory bandwidth to tolerate the dual-
display contention with plain `rgbmatrix`. But this spends money on the lever
`hardware-bom.md` says is *not* the lever, and contradicts the Zero 2 W decision.
Bit-bang HUB75 stays CPU-hungry and fragile regardless. **Least preferred.**

## Recommendation for the product path

1. **Re-validate the Zero 2 W "both displays, one board" assumption against the
   flicker finding** before committing — ideally bring up a single Zero 2 W with
   both displays and measure. The flicker diagnosis says it will flicker; confirm
   how badly.
2. **Try (A) first** (redraw-on-change + partial fb writes) — it's zero added
   parts and consistent with the BOM/labor economics. If Display 1's flicker on a
   single board is then "rare + brief on track change," ship that.
3. **Fall back to (B)** (MCU panel co-processor) only if (A) can't clear the bar.
   It's the robust answer and kills a pile of GPIO tuning, at the cost of one
   cheap part + small firmware.
4. **Mic:** one I2S MEMS mic, shared in software (`dsnoop`). No USB mic, no second
   mic, no streaming.
5. **Carrier:** consolidate onto a custom carrier (fold in the bonnet's level-
   shifting, one regulated 5 V feed, eMMC if a CM) to drop the bonnet + SD card +
   second-supply parts.

## Cross-references (don't duplicate — these stay authoritative elsewhere)
- **Board choice, economics, the two must-fixes** (license a real recognition API
  instead of `shazamio`; route it through Doug's backend proxy so no API key ships
  on an extractable SD) — [hardware-bom.md](hardware-bom.md) "Productization /
  business notes". The product's recognition path is a **service** cost, not a
  part.
- **Flicker root cause + the two-Pi split that fixed the dev rig** —
  `display2-flicker-root-cause` and `two-pi-split-topology` memories.
- **Display 2 design intent** — [led-visualizer.md](led-visualizer.md).

## What exists today
Since 2026-06-11 the rig is **one Pi 3** (hostname `nowplaying`; ssh alias `viz` or `nowplaying`)
running the full appliance — both displays, recognizer, touch, one C-Media mic
via dsnoop — flicker-free. That is the product configuration, minus the
board-level BOM work (carrier, I2S mic, licensed recognizer) described above.
The 2026-06-09→11 two-Pi split is retired; its scripts live in git history.
