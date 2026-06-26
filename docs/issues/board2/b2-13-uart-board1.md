# b2-13 — Inter-board UART link: RE-CHECK + listening, knob toast, heartbeat

**Supersedes** the planning slice `nowplaying-project/docs/issues/board2/b2-09-uart-board1.md`
(that doc kept the number `b2-09`, but `b2-09` was already spent on the two-tab header,
commit `1034bbe`). Renumbered here to **b2-13** — the next free Board 2 slice after b2-12.

**Slice goal:** the direct Board 1 ↔ Board 2 wire works, **full-duplex**. Board 2 sends
**RE-CHECK** on a touch button (Board 1 fires an immediate `/ingest`) and shows a breathing
**"Listening for music…"** cue when idle; Board 1 → Board 2 carries **knob toasts** and a
**heartbeat** ("ear up/down"). First real two-board integration. **No cloud** in this path —
the wire is what keeps it responsive even if WiFi is down.

**Spec:** `nowplaying/docs/esp32-appliance-design.md §6` (frame format), this doc for the
realized pinout + phasing. **Needs Board 1** (the WLED-MM `room_mic_uploader` usermod) for the
end-to-end RE-CHECK / heartbeat — see `nowplaying-project` roadmap + the board1-ingest memory.

## Decisions (locked 2026-06-26)

- **Full-duplex, not one-way.** RE-CHECK's value is the *return* status (Board 1 telling Board 2
  "listening now / got it"), and knob events are inherently B1→B2 — so Board 2 needs **RX**, and
  the IO18 collision below is on the critical path (can't be deferred).
- **Transport = UART1 on the P4 JST** (`GND · 3.3V · IO17 · IO18`). Single mating pigtail, no
  soldering. `IO17 = TX`, `IO18 = RX`, `GND`; skip 3.3V. Crossed to Board 1 `GPIO17/18` + GND.
  ESP-NOW remains the wireless fallback if the wire ever proves unworkable.
- **IO18 reclaimed from the GT911 touch INT.** The exposed free pins on this panel are scarce
  (IO17 + the SD-slot pins on P2); IO18 is the only other pin on the UART connector and it's the
  touch INT. The `TAMC_GT911` driver only drives IO18 for ~10 ms at boot to latch the I2C address
  (0x5D), then leaves it `INPUT` and **polls touch over I2C** — it never reads INT again. So after
  `ts.begin()`, IO18 is free to be UART RX. **Verified 2026-06-26** (`IO18_INT_PROBE`): under both
  pull-up and pull-down, IO18 stayed flat with **0 transitions across 8 s of active touch** → the
  GT911 does not drive INT. It sits high via a board pull-up on the INT net — ideal for a UART RX
  idle line. `Serial1.begin(115200, SERIAL_8N1, RX=18, TX=17)` **after** `ts.begin()`.
- **Frame codec** (`firmware/board2/src/uart_link.h`, portable — copy into the WLED-MM usermod):
  `[SYNC 0x7E][TYPE u8][LEN u8][PAYLOAD ...LEN][CRC8]`, CRC8 poly 0x07 over TYPE/LEN/PAYLOAD.
  No byte-stuffing; a 0x7E in payload just fails CRC and the streaming decoder resyncs on the
  next SYNC (fine at ~1 Hz). Types: `0x01 KNOB_EVENT`, `0x02 RECHECK`, `0x05 HEARTBEAT` here;
  `0x03 PROVISION` / `0x04 RESET` are b2-10's — slots reserved, not built.

## Milestones

- **2b — loopback (no Board 1): ✅ VERIFIED 2026-06-26 — 3/3 round-trip.** Jumper `IO17→IO18`
  on P4; `UART_LOOPBACK_TEST` sent RECHECK / HEARTBEAT / KNOB_EVENT on TX and each round-tripped
  byte-identical on RX (payloads verified). Proved the codec, the UART1 config, and that IO18
  actually *receives* real bytes despite its pull-up (the one thing the boot probe couldn't) —
  IO18 reclaim confirmed, no fallback to option 2 needed.
- **Board 2 app — v1 ✅ VERIFIED 2026-06-26:** a `uart_task` (core 0, owns Serial1) emits a ~1 Hz
  HEARTBEAT, sends RECHECK on the button, and decodes inbound (HEARTBEAT→liveness; KNOB_EVENT
  logged). A floating **RE-CHECK pill** on the now-playing card: tap → RECHECK frame on IO17
  (confirmed on serial) + optimistic "LISTENING…" for 12 s (confirmed on the panel). A tri-state
  **listening dot** (grey unknown / green alive / red down) driven by heartbeat freshness — kept
  *static* (repaints only on state change) to spare this whole-screen-per-write flicker-prone panel.
  Touch confirmed intact after the IO18 reclaim.
  - **v2 (deferred — needs Board 1 sending / visual tuning):** inbound KNOB_EVENT→LVGL toast,
    HEARTBEAT→explicit "ear down" banner, the idle-screen "Listening for music…" cue, and a
    flicker-checked animated breath on the dot. Pill hit-area sits low — nudge up if it bugs.
- **Board 1 (WLED-MM):** `room_mic_uploader` gains a UART RX → immediate ingest on RECHECK
  (watchdog-safe HTTP, bypassing the RMS gate), emits HEARTBEAT, and later KNOB_EVENT when the
  knob C++ lands.
- **First cross-board connect:** ~330 Ω series resistor on the RX leg as insurance until the
  pull-up-vs-driven question is fully closed by receiving real Board 1 bytes.

## Acceptance

Loopback: 3/3 frames round-trip with the jumper. End-to-end (with Board 1): pressing RE-CHECK
makes Board 1 ingest within ~1 s and `/nowplaying` updates; a Board 1 knob flashes the right
toast on Board 2; pulling the cable drops the heartbeat → "ear down", recovers on reconnect;
frames survive a mid-stream byte glitch (CRC reject + resync).
