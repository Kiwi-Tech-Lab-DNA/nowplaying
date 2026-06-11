# Single-Pi flicker — re-investigation (2026-06-10)

> **OUTCOME (2026-06-11): SOLVED — single-Pi, both displays, zero visible
> flicker**, verified by Doug on the bench (a plain Pi 3 Model B running the
> FULL appliance: Display 1 + recognizer + touch + visualizer, one C-Media mic
> via dsnoop). The fix that worked was rungs 1+2 **plus a Display-1 "tick
> diet"** (below) — no custom kernel needed. Key empirical corrections to this
> doc's own hypotheses, found on the bench:
> - **fb writes were never the (whole) story**: with writes instrumented to
>   ZERO the 1 Hz flicker persisted; with the daemon stopped the panel was rock
>   steady. The trigger is **any per-second burst of daemon work** — the 130 ms
>   full-canvas PIL compose and the full-frame rotate+RGB565-pack were each
>   enough (shared-L2/SDRAM contention, exactly the #1754 mechanism).
> - The dirty-band fb writer's first version diffed **rows only** — defeated by
>   the 90° rotation (the portrait progress bar lands as a panel-vertical
>   strip ≈ all rows). The 2D bounding-box version fixed that.
> - A confound to remember: the idle clock's 1 Hz colon blink reads as "steady
>   flicker" from a distance — `clock_blink=false` while bench-judging.
> The shipped fix, per tick (1 Hz, playing): patch a ~34-row band on a cached
> canvas (~2 ms, no compose), rotate+pack ONLY that strip, splice into a cached
> packed frame, write a ~33 KB panel-column box (chunk-paced) — vs the original
> 130 ms compose + 768 KB write. Track changes still do one full compose+write
> (brief, rare; judged acceptable). The optimized kernel (rung 4) was NOT
> needed; it stays in reserve if a residual ever shows under heavier load.

The 2026-06-09 diagnosis ended at "any `/dev/fb0` write disturbs the HUB75
bit-bang → fundamental single-board contention → two-Pi split" (see the
`display2-flicker-root-cause` memory and
[product-architecture.md](product-architecture.md)). This doc records a deeper
2026-06-10 investigation: **three mechanisms were missed, at least one of them
fixable only by a kernel patch that now exists upstream.** The two-Pi rig stays
as-is; this is the experiment ladder for the single-board product question.

## What the original diagnosis got right

- The hardware-PWM jumper (OE on PWM0 via GPIO4↔GPIO18) was necessary and real.
- `limit_refresh_hz` doesn't help — the disturbance is intra-frame.
- Flicker scales with fb write size and never reaches zero; the visualizer
  alone is rock-steady. All reproduced findings stand.

## What was missed (new findings, with sources)

### 1. The kernel ROTATES the muxed GPU IRQ across all cores — including isolated core 3

On BCM2836/7 (Pi 2/3/Zero 2 W), *every* peripheral interrupt — USB (which on a
3B+ carries Ethernet and the mic), SD, DMA, VCHIQ/mailbox, and the vc4
vblank/HVS IRQs raised by display activity — funnels through **one** muxed
"GPU IRQ". The downstream Raspberry Pi kernel's `armctrl_ack_irq` calls
`bcm2836_arm_irqchip_spin_gpu_irq()` on **every ack**, deliberately rotating
that IRQ to the next online core — `isolcpus` and `irqaffinity=` do not apply,
and the irqchip has no `irq_set_affinity`, which is **exactly why every
`smp_affinity` write returned `EIO`** during the 06-09 session. A stock Pi 3
shows the USB IRQ count split ~evenly across all four cores.

So "isolcpus=3 keeps the core clean" was never true: ~¼ of all interrupt
activity — including the interrupt activity *caused by each fb write* — lands
mid-bit-bang on core 3, and no userspace/cmdline knob can prevent it. This is
the best candidate for the "8 KB write still flickers a little" floor.

**The fix exists upstream:** hzeller's repo now ships an
[optimized-kernel guide](https://github.com/hzeller/rpi-rgb-led-matrix/tree/master/optimized-kernel)
(grew out of [issue #1754](https://github.com/hzeller/rpi-rgb-led-matrix/issues/1754),
whose reporter had *our exact symptom* — once-per-second flicker on a Pi 3 that
survived `--led-limit-refresh`, `chrt`, and the old cmdline). It includes a
**Pi 3/Zero-2-W-specific kernel patch replacing the GPU-IRQ spin with a pin to
cores 0/1**, plus prebuilt trixie 64-bit kernels/images. The maintainer
confirmed the flicker disappeared on Pi 3 with it.

### 2. Clocks were never pinned, and frequency scaling is officially implicated

Nothing in this repo (provision.sh, config.txt edits) sets `force_turbo` or the
`performance` governor, so the main Pi almost certainly ran the `ondemand`
governor: a ~1 Hz bursty workload (recognizer cycles, 1 Hz fb writes) causes
~1 Hz arm/core frequency transitions, and `core_freq` **drives the L2 cache and
memory/peripheral bus** — bit-bang GPIO pacing shifts with it (same mechanism
as the documented `enable_uart=1` core-clock lock for the mini-UART). The
optimized-kernel guide's "Performance Mods" recommend, verbatim:

- `force_turbo=1` (stock turbo frequencies — do NOT also overclock; overclocking
  is a documented flicker *cause*, issues #41/#551)
- `performance` governor
- cmdline: `isolcpus=domain,managed_irq,2,3 nohz_full=2,3 rcu_nocbs=2,3 irqaffinity=0,1 idle=poll`
  (two isolated cores now, not one)
- `echo 3 > /sys/devices/virtual/workqueue/cpumask` (unbound kernel workqueues →
  cores 0/1; on a 6.1 kernel the fbdev deferred-io damage worker is exactly such
  an unbound work item)
- run the viz as `taskset -c 2 chrt -f 99 …` (refresh thread still auto-pins to 3)
- Explicitly: PREEMPT_RT was *not* needed and can hurt.

### 3. The fb write cost is memcpy + L2 eviction, not a per-write KMS flush

Read from kernel sources: on rpi-6.6.y/6.12.y, vc4's fbdev uses
`drm_fbdev_dma` with **no** `.dirty` callback → a `write()` to `/dev/fb0` is a
**plain memcpy into the vmapped CMA scanout buffer**. No shadow buffer, no
deferred-io worker, no DIRTYFB/HVS recomposition per write. (Only rpi-6.1.y had
the shadow+deferred path.) Two consequences:

- Dropping `vc4-kms-v3d` for the legacy firmware fb would buy little on a
  modern kernel — both paths are "memcpy into scanout memory".
- The scaling term has a concrete mechanism: a 768 KB frame write blows through
  the Pi 3's **512 KB shared L2**, evicting the refresh thread's working set
  (cache-eviction contention was independently identified in #1754 — "went away
  on a Pi 4, which has a bigger cache"). **Partial writes attack this
  directly**: the per-second progress-bar tick only changes a few rows; a
  dirty-band mmap write is a few KB, not 768 KB. (The reverted "Path B"
  band-splice refactor already proved the *compose* side: 130 ms → 9 ms,
  pixel-identical. The write side was never done.)

Also documented and previously unknown to us: hzeller's `lib/Makefile` has a
`FIXED_FRAME_MICROSECONDS` compile-time option aimed at "time-buffer glitches
created by the rest of the system" — a one-line rebuild worth a try, though it
pads whole frames so it may share `limit_refresh_hz`'s fate.

## The experiment ladder (single-Pi bench)

Cheapest first; each rung is independently measurable. **Bench setup that
avoids moving the HUB75:** plug the 5" HDMI panel into the *panel Pi* and run a
1 Hz `dd if=/dev/zero of=/dev/fb0 bs=768k count=1` loop there — that reproduces
the original repro (fb writes + bit-bang on one board) without touching the
bonnet. Per the house rule, the watch-the-panel runs wait for Doug's "start".

1. **Pin clocks** — `force_turbo=1` in config.txt + `performance` governor.
   10 minutes. If the dd-loop flicker drops sharply, the governor hypothesis is
   confirmed for the scaling term.
2. **Adopt the new cmdline + workqueue mask + `taskset -c 2 chrt -f 99`**
   (replaces our lone `isolcpus=3`). Still stock kernel — this can't stop the
   GPU-IRQ rotation, so expect improvement-not-cure; it derisks rung 4.
3. **Dirty-band fb writes in `np_display`** — mmap `/dev/fb0`, track the
   previous frame, write only changed rows; full-frame only on track change.
   Re-run the dd test with realistic daemon writes instead.
4. **hzeller optimized kernel** (prebuilt Pi 3 trixie 64-bit) — the GPU-IRQ
   pin patch is the only way to keep interrupts off the refresh core on this
   irqchip. This is the rung that fixed the upstream reporter's 1 Hz flicker.
5. Optional: `FIXED_FRAME_MICROSECONDS` rebuild if a residual remains.

**Bar:** zero visible flicker with the recognizer identifying + 1 Hz card
redraws. If the ladder tops out short of the bar, the single-board answer is
hardware (below), and the two-Pi rig remains the dev topology either way.

## Product fallbacks if the ladder fails (researched 2026-06-10)

Ranked; full details in the research notes. These reframe
[product-architecture.md](product-architecture.md) §B with concrete prior art:

- **MCU co-processor (~$10–25), the strongest "one cheap part" path** — an
  ESP32-S3 (or RP2350 / Pimoroni Interstate 75 W) refreshes the panel from its
  own RAM via DMA; the Pi streams 64×32 frames over USB CDC (~184 KB/s at
  30 fps — trivial; pyserial on our side). **Exact prior art exists:**
  [ZeDMD](https://github.com/PPUC/ZeDMD) is precisely "ESP32-S3 receives RGB
  frames over USB and drives HUB75 128×32", mature, with a C client lib; our
  panel is literally half a ZeDMD. WLED-MM's HUB75 fork sustains 25–45 fps
  under live network streaming. Definitively jitter-immune.
- **Pi 5 / RP1 PIO — the true single-board endgame** — the RP1's PIO clocks the
  panel in hardware: Adafruit **PioMatter** (pip-installable, takes numpy
  framebuffers — a near-drop-in for `VizRenderer`) and hzeller's new
  `--led-rp1-pio` backends (merged ~Apr 2026). Young code; needs soak testing.
  Spends money on the board, against the BOM strategy.
- **Colorlight 5A-75B (~$15–35) dark horse** — commodity FPGA LED-receiver
  card; the Pi sends raw L2 Ethernet frames (open senders exist), FPGA
  self-refreshes the panel. Needs the gigabit port; one-time config tool is
  Windows-only.
- **Rejected by research:** SMI/DMA (no HUB75 driver exists; SMI provably
  conflicts with the active display driver — raspberrypi/linux#5027; hzeller
  evaluated DMA and dropped it as too slow) and ICN2053-class "smart" panels
  alone (the host must still generate continuous GCLK + row scan — no Pi
  support, hzeller #466 open since 2018; they only help *on top of* an MCU).

## Source index

- hzeller optimized-kernel guide + Pi3 GPU-IRQ patch:
  github.com/hzeller/rpi-rgb-led-matrix/tree/master/optimized-kernel (and issue #1754)
- GPU-IRQ rotation: `bcm2836_arm_irqchip_spin_gpu_irq` in
  raspberrypi/linux `drivers/irqchip/irq-bcm2835.c`
- vc4 fbdev paths: `drivers/gpu/drm/vc4/vc4_drv.c` (6.1: drm_fbdev_generic;
  6.6/6.12: drm_fbdev_dma, no `.dirty`)
- Memory-bus flicker reports: hzeller README Troubleshooting; issues #1004
  (HDMI console activity), #940 (composite scanout), #1689 (USB saturation),
  #41/#551 (overclocking causes flicker)
- Co-processor prior art: github.com/PPUC/ZeDMD; mm.kno.wled.ge/2D/HUB75;
  Pimoroni Interstate 75 W; Adafruit PioMatter (Pi 5); q3k/chubby75 (Colorlight)
