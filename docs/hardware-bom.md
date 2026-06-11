# Hardware, BOM, power & enclosure

The physical appliance: a walnut-framed desk piece combining **Display 1** (the
5" HDMI now-playing screen this repo drives) and **Display 2** (a diffused HUB75
LED-matrix spectrum visualizer — see [led-visualizer.md](led-visualizer.md)),
with vintage-style controls.

**Decided as of 2026-06-04 unless noted.** Figures here are authoritative and
supersede any scattered earlier numbers (e.g. an earlier 5V/5A supply or a
"modulefans" screen).

Form-factor inspiration: petrudesign.com's "Smart Now Playing Vinyl Record
Stand" — walnut frame, diffused LED-matrix spectrum, knobs.

## Bill of materials (personal build)

| Part | Choice | ~Cost | Notes |
|------|--------|------|-------|
| Board | Raspberry Pi 3 B/B+ (already owned) | — | Supersedes the earlier Pi Zero 2 WH plan **for the personal build**. Chosen for full-size HDMI, USB-A (mic plugs straight in), soldered 40-pin header, 1GB RAM headroom. Matrix pinned to an isolated CPU core (`isolcpus`); recognition on the rest. **The bench rig is currently TWO Pis** — see the note below the table. |
| LED matrix | Waveshare RGB-Matrix-P4-64×32 (P4 / 4mm pitch, ~256×128mm, HUB75, black PCB) | ~$33 | Buy **new** to avoid dead pixels. |
| Matrix driver | Adafruit RGB Matrix Bonnet (PID 3211) | ~$15 | Level-shifts Pi 3.3V GPIO → 5V HUB75; 5V barrel input. Solder the 2×20 header. |
| Screen (Display 1) | Hosyond 5" IPS 800×480 HDMI, capacitive touch over USB, USB-powered | ~$43 | HDMI + USB = **zero GPIO/bonnet conflict**; restockable. **Avoid** the Hosyond DSI variant and resistive eBay units (touch-over-GPIO collides with the bonnet). |
| Power supply | Adafruit 5V/10A brick (PID 658) | ~$30 | Single brick feeds everything (peak draw ~7A). |
| Mic | Adafruit Mini USB Mic (PID 3367) | ~$6 | + panel-mount USB-A (PID 908) for a clean exterior mic port. USB sidesteps the HUB75-timing-vs-onboard-audio (`snd_bcm2835`) conflict. |
| Cooling | Adafruit heatsink (PID 3082) | — | **Passive, NO FAN** — fan noise would be picked up by the mic / heard near the hi-fi. Add enclosure vents. |
| Standoffs | Adafruit M2.5 nylon set (PID 3299) | — | Stack to a ~5mm diffuser air gap. |
| Power inlet | Panel-mount 2.1mm barrel jack (PID 610) | — | On the back; brick stays **external** (no mains inside the wood box). |
| Aesthetic controls | Vintage brass/chrome bat-handle SPST toggle (rated ≥10A) + vintage "jewel" pilot lamp | — | Toggle on the **+5V rail**. Jewel lamp also on the 5V rail → instant "powered" feedback ahead of Pi boot. |

### Current bench rig: two Pis (2026-06-09)

The BOM above is the **single-board enclosure target**. The **dev bench presently
runs two Raspberry Pi 3s** as a workaround for the LED-panel flicker — on one Pi,
Display-1's `/dev/fb0` writes contend with the panel's CPU-bit-banged refresh
(`display2-flicker-root-cause` memory). The split:

- **Main Pi** (`np`/`nowplaying`): Display 1 + recognizer. Mic: **Logitech BRIO**
  (a dev mic that happened to be on hand — not the Adafruit USB mic in the table).
- **Panel Pi** (`viz`/`vis.local`, a second Pi 3): the HUB75 panel + bonnet
  (jumpered) + visualizer only, provisioned by `provision-viz.sh`. Mic: the
  Adafruit/C-Media USB mic. A `nowplaying-sync.service` pulls the control file +
  cover from the main Pi over the LAN.

So the bench has **2 boards, 2 mics, 2 SD cards** and shares the **one ethernet
cable** (so the panel Pi is usually on wifi). This is a flicker fix for current
hardware, **not the product** — a sellable unit collapses back to one board (see
[product-architecture.md](product-architecture.md)).

**Power on the bench:** the two Pis are typically on separate supplies during dev.
If you run the whole two-Pi rig off the single 5V/10A brick, peak draw rises to
~7.5–8A (the second Pi adds ~1A on top of the ~7A single-Pi figure) — still within
10A, but give each Pi its own solid 5V feed and watch `vcgencmd get_throttled` for
undervoltage. Single-board product draw stays ~7A.

## Power architecture

```
AC wall → external 5V/10A brick → back-panel barrel jack
        → vintage SPST toggle on +5V → distribution
distribution ─┬─ PANEL: its OWN thick harness (high current,
              │         NOT through the thin barrel-squid/bonnet)
              ├─ Pi:    via the bonnet barrel jack
              └─ Screen: via barrel-to-USB
```

- The switch **must** be on the **5V DC side** (never mains) and rated **≥10A**.
- The matrix panel gets its **own thick harness** straight from distribution —
  do not run panel current through the thin barrel-squid / bonnet.
- The brick stays **external**; no mains wiring inside the wood enclosure.

**Why read-only root exists:** the brass toggle is a **hard power cut**. That is
exactly why the read-only-overlay work in
[appliance-onboarding-plan.md](appliance-onboarding-plan.md) exists — it makes
hard cuts SD-safe with **no wiring change**.

## Diffuser stack

The "soft glowing squares on black" look. Front → back:

1. **TAP Plastics Chemcast BLACK LED acrylic, 1/8"** (front face)
2. **TAP frosted P95 "Lighting White" 69%-transmission, 1/8"** (diffuser)
3. **~5mm air gap** (via the nylon standoffs)
4. **The HUB75 panel**

Run the panel **brighter** to compensate for the stack.

**Key lessons (don't substitute the wrong material):**

- The front must be **"Black LED" acrylic** (black when off, transmits when lit)
  — **NOT "Black Opaque"** (0% transmission, blocks everything).
- The diffuser must be **high-transmission Lighting White 69%** — **NOT** Matte
  White 9% (too dim) and **NOT** clear (hotspots).
- **Gray smoke** (Falken / SIBE-R #2074 dark) is the cheap/fast substitute for
  the front face.
- Tune softness via the **air-gap height**.

### Soft glow vs. defined squares (the "pixel-grid" look)

The stack above is tuned for **soft glowing squares** — the air gap blooms each
LED's light into a rounded glow. Some reference units (the Divoom/Pixoo/Tidbyt
family) instead show **crisp, hard-edged squares with clean black gutters**. That
is the *same emissive LED matrix*, **not an LCD** — the difference is purely
optical: a **black pixel-grid mask** (a "louvre" / egg-crate, one square window
per cell, walls ≈ the gap depth) sits in front of the LEDs, confining each pixel
to its own cell and physically drawing the dark lanes. To convert this build to
that look: add a black grid in the air gap aligned to the cells, keep the black-
acrylic front, and shorten/relocate the diffuser so each cell diffuses on its own.

For a software-only taste of it (no grid, lower fidelity — bloom still softens the
edges), **mode 11 "Block Spectrum"** renders chunky bars as discrete blocks with a
blanked black gutter between them, so the panel itself draws the lanes. Block size
and gutter are `np_viz.BLOCK_SIZE`/`BLOCK_GAP` (default 2-LED blocks + 1-LED gutter
= a centered 21×11 grid on a 64×32 panel). A physical grid is the crisp version;
mode 11 is the layout preview. See `docs/led-visualizer.md`.

## Productization / business notes

Doug is considering selling these as small-volume, handmade "art-tech
woodworking," via record-store consignment + Etsy.

> **Read alongside [product-architecture.md](product-architecture.md)** (added
> 2026-06-09). The board/economics/must-fix decisions below stay authoritative,
> but a later finding bears on the single-board plan: a single Pi driving **both**
> displays flickers the LED panel (Display-1 framebuffer writes contend with the
> panel's bit-bang refresh). The dev rig works around it by splitting onto two
> Pis; the product must resolve it on one board (minimize `/dev/fb0` writes, or
> offload the panel to a cheap MCU). See that doc.

**Board:** the **product** board is the **Pi Zero 2 W** — Adafruit **PID 5291**
(bare, ~$15) or **PID 6008** (pre-soldered 2×20 header; the Matrix Bonnet needs
the header, so it's 6008 or 5291 + solder a strip). Bench extras the full-size
Pi didn't need: a mini-HDMI adapter for the 5" panel and a micro-USB OTG hub
(one data port must carry both the mic and the panel's USB touch; the product
carrier replaces the mic with I2S). The software is already designed for it —
validated single-board on a Pi 3 (same SoC family) 2026-06-11, see
[product-architecture.md](product-architecture.md). The **Pi 3 stays the
personal/prototype rig**. ESP32-S3 was **rejected** — the margin win only pays
off at volumes Doug isn't targeting, and the firmware/backend rewrite is
negative ROI.

**Two must-fixes for any sellable unit:**

1. **Drop the unofficial Shazam path** — license a real recognition API (AudD or
   ACRCloud). The reverse-engineered endpoint is a ToS + reliability bomb that
   could brick fielded units.
2. **Route recognition through Doug's own backend proxy** (he runs a SaaS) so the
   API key isn't on an extractable SD and providers can be swapped server-side.

**Economics (rough):** fully-loaded cost **~$258/unit** — materials incl.
wood/finish/knobs/packaging ~$130 (**not** the ~$80 electronics-only figure) +
~5 hand-built hr @ $25/hr ≈ $125 labor. At a $200–300 target this **loses money
at $200–250**, **~breakeven at $300 on Etsy**, and **still negative on 30%
consignment**. The real levers are **hours-per-unit** (jigs / CNC / batching to
≤2 hr) and **price** ($300+, favor Etsy over consignment) — **not** the $16
board.

**Supply:** for product screens/panels, buy a **branded, restockable SKU**
(Waveshare / Hosyond) — not mislabeled open-box generics. Supply consistency
matters across a production run.
