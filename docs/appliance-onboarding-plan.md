# Plan — appliance power-safety + WiFi onboarding

**Date:** 2026-06-05
**Goal:** Turn the now-playing build from "a Pi I SSH into" into a **sealed appliance a stranger can unbox**: flip a power toggle, get it on their WiFi from a phone, and never worry about the SD card dying from power-cuts.

**Decided:** read-only root (overlayfs) · writable carve-out for credentials · **comitup** for AP-fallback onboarding · **phone-driven QR** setup (password typed on the phone, never on-screen) · screen stays display-only.

---

## The three layers (and how they fit)

```
┌─ App (framebuffer) ─────────────────────────────────────────┐
│  nowplaying.py: top-level state                             │
│    OFFLINE  → setup screen (AP name + QR + status)          │
│    ONLINE   → now-playing loop (today's behaviour)          │
│  state source: comitup state / nmcli connectivity          │
└────────────────────────────────────────────────────────────┘
┌─ Onboarding (comitup) ──────────────────────────────────────┐
│  boot: known network? → CONNECTED. else → HOTSPOT (AP).    │
│  can't reconnect later (moved/changed pw)? → auto AP again. │
│  open AP "NowPlaying-XXXX" + captive portal (comitup-web).  │
│  writes chosen creds → NetworkManager system-connections.  │
└────────────────────────────────────────────────────────────┘
┌─ OS image (read-only root) ─────────────────────────────────┐
│  overlayfs root: nothing written to SD → hard power-cut OK. │
│  writable carve-out (small ext4 partition), bind-mounted at │
│    /etc/NetworkManager/system-connections  → WiFi persists. │
└────────────────────────────────────────────────────────────┘
```

The key idea: read-only root makes the **brass toggle on the 5V rail** (already the plan) safe with **no hardware change**; the writable carve-out is the *one* place creds survive; comitup writes there; the app reads connectivity to decide which screen to show.

---

## Work items

### A. comitup onboarding
- **Install** comitup + comitup-web (David Steele's apt repo / `.deb`). Depends on NetworkManager — Pi OS trixie already defaults to NM, so no dhcpcd removal needed (verify `systemctl status NetworkManager`).
- **Configure** `/etc/comitup.conf`:
  - `ap_name: Now Playing <nnn>` — **human-readable base** (decided) + comitup's `<nnn>` suffix, which keeps it unique if two units are powered up near each other during setup. (A bare "Now Playing" would collide.)
  - **open AP** (leave `ap_password` unset) so the QR can auto-join with no password
  - **comitup-web default portal** for now (decided — no skinning yet)
- **States:** comitup exposes `HOTSPOT` / `CONNECTING` / `CONNECTED` via `comitup-cli` and D-Bus (`com.github.davesteele.comitup`). The app reads this.
- **Re-onboarding is automatic:** if it can't connect on boot, comitup raises the AP again — no secret button combo. (This is why comitup over wifi-connect.)
- **Verify:** with the prototype on **ethernet**, forget the wifi connection → confirm comitup raises `NowPlaying-XXXX`, a phone joining it gets the captive portal, entering creds connects and drops the AP.

### B. Read-only root + writable carve-out
- **Overlay** via `raspi-config` → Performance → Overlay File System (also sets `/boot` read-only). Underneath this is overlayroot in the initramfs.
- **Writable carve-out:** a small (~128 MB) ext4 partition labeled `data`, holding two things (decided):
  - **WiFi creds** — bind-mount the dir where NM actually persists connections. **Correction (step 2 recon): on this Pi, NM stores connections as netplan YAML at `/etc/netplan/90-NM-<uuid>.yaml`, NOT `/etc/NetworkManager/system-connections/`** (which is empty). So the carve-out bind-mount target is `/etc/netplan/` (or just the `90-NM-*` files). Verify on the production image — if it uses keyfile storage instead, switch the target. (Via `/etc/fstab`, read at boot — fine on read-only root; a separately-mounted partition is unaffected by the root overlay.)
  - **App config** — an app-config dir (e.g. `/data/nowplaying/`), reserved now even though it's empty today. It's the future home for the **backend pairing token / device identity** (productization: recognition via Doug's proxy, key not on the SD) and any user prefs. Cheap to add now, painful to retrofit into a read-only image later.
  - **Logs do NOT persist** (decided): set journald `Storage=volatile` (in read-only `/etc`, static — fine) so logs live in RAM and never touch the SD.
- **Important:** keep the **dev Pi 3 writable** during active development — overlay is a *release-image* step, not something to leave on while iterating (toggling it needs a reboot). Bake it into the shipping image and validate the power-cut behaviour in a dedicated pass.
- **`deploy.sh`:** add an optional `--release`/remount path for overlay-enabled units (`overlayroot-chroot` or remount-rw → push → re-lock). Dev path stays as-is.
- **Verify:** on a test SD with overlay on — change WiFi, reboot, confirm it persists; pull power mid-operation repeatedly, confirm it always boots.

### C. Setup screen + QR + connectivity detection (app code)
- **`np_display.py`:** add `compose_setup(ap_ssid, status)` → heading ("Set me up"), a **QR code**, and a one-line instruction. Same `to_fb()` path.
- **QR:** add `qrcode` to `requirements.txt` (pure-Python, renders to a PIL image we already handle). Encode a **WiFi-join** payload for the open AP: `WIFI:S:<ap_ssid>;T:nopass;;` → phone scans, auto-joins, captive portal pops.
- **`nowplaying.py`:** lift the loop into a top-level state machine:
  - `online()` check via comitup state (preferred) or `nmcli -t -f STATE g` (`full` = online).
  - **OFFLINE** → render setup screen (AP SSID from comitup) and poll until online.
  - **ONLINE** → today's identify→render loop (now with the progress bar).
  - Transition cleanly both ways (moved house → comitup drops to AP → screen flips back to setup).
- **Test-first:** the SSID→QR-payload string and the online/offline decision are pure — unit-test them like `np_progress` (no PIL/D-Bus needed).

### D. Boot splash
- **`np_splash.py`** + a oneshot systemd unit ordered `After=nowplaying-prep.service` / `Before=nowplaying.service`: paint a "warming up…" frame to `/dev/fb0` so the ~30s boot is never a blank screen. (The jewel pilot lamp already gives instant "powered" feedback since it's on the 5V rail, ahead of the Pi.)

---

## Build order (sequenced to avoid locking myself out of the Pi)

1. **C + D first (pure app work, low risk):** setup screen, QR, state machine, splash. Fully testable on the prototype without touching networking — temporarily stub "offline" to preview the setup screen on the panel.
2. **A (comitup) — do it while on ETHERNET** (`192.168.1.139`) so a wifi takeover can't lock me out. Validate the AP + portal + auto-fallback. Wire the app's real connectivity check to comitup here.
3. **B (read-only) last, on a release image / test SD** — not on the live dev card. Validate persistence + hard-cut safety, then it's the shipping recipe.

Each step is independently verifiable on the **Pi 3 prototype** (it has WiFi); the product **Pi Zero 2 W** image is the same recipe applied later.

---

## Risks / cautions
- **Lock-out:** comitup and read-only both can sever remote access. Mitigation = keep ethernet as the out-of-band path for steps A/B; do read-only on a throwaway SD first.
- **Single radio:** the Pi can't be on the user's WiFi *and* serve the AP at once — expected; comitup sequences AP→client. The device is offline (can't ID songs) only during setup.
- **Writable-partition corruption window:** a hard power-cut *while saving creds* (rare, seconds long) could lose that partition's contents — worst case is "re-enter WiFi," never a bricked OS. Acceptable.
- **Overlay + deploy friction:** dev stays writable; the remount step only matters for shipping units. Don't enable overlay on the dev card.

## Out of scope (for now)
- On-device control UI (skip/mode/brightness) — would need capacitive-USB touch or GPIO knobs; separate effort.
- Licensed recognition API (AudD/ACRCloud) + backend proxy — that's the productization swap from shazamio, tracked in project notes, not this plan.
- The LED-matrix visualizer — separate piece, not this screen.

## Step 2 — comitup: DONE + verified on the prototype (2026-06-05)
- comitup **`1.43-1` is in Debian apt** (no third-party repo). Installed; postinst enables + starts `comitup.service`. `comitup-web` (captive portal) is `static`, auto-started by comitup in HOTSPOT state.
- `/etc/comitup.conf`: set `ap_name: NowPlaying-<nnn>` (no spaces — comitup uses it for the ZeroConf hostname too). Left open (no `ap_password`). This unit resolves `<nnn>` → **275**.
- **Broadcast SSID is the clean `NowPlaying-275`** (the NM *connection* is named `NowPlaying-275-0000`, but the `802-11-wireless.ssid` field is `NowPlaying-275` — the QR must use the ssid field, not the connection name).
- Verified live (reversible test, ethernet lifeline): CONNECTED coexists with home WiFi + eth0 → deleting the WiFi profile flips comitup to **HOTSPOT** raising `NowPlaying-275` + captive portal → restoring the profile + `systemctl restart comitup` returns it to **CONNECTED**. eth0 never dropped.
- **Access facts that correct the handoff/README:** `sudo` on the Pi is **passwordless** (`sudo -n` works) — no root pane or password needed. For comitup-era work always connect over **ethernet**: `ssh -i ~/.ssh/GitHub doug@192.168.1.139` (the `np`/mDNS alias can ride WiFi, which comitup seizes). eth0 = `192.168.1.139`.
- **App integration:** `online()` stays on `nmcli CONNECTIVITY` (`full` = online; on a WiFi-only unit, hotspot = not full = setup screen — correct). The setup screen's AP SSID is being made **dynamic** (read the active `802-11-wireless` connection's ssid via nmcli) so each unit shows its own name. NOTE: during ethernet-tethered testing, `CONNECTIVITY` reads `full` even in hotspot (eth provides internet) — only an artifact of the test rig, not the real device.

## Step 3 — approach finalized (2026-06-05), in progress
Done on a **spare SD, fresh build** (decided). Logistics: no Linux card reader — flashed on a Mac with Raspberry Pi Imager (stock Pi OS Lite, hostname `nowplaying`, user `doug`, SSH+key, **no WiFi**), booted on ethernet, then provisioned over SSH. Two scripts written (desktop-side, mirror `deploy.sh`):
- **`provision.sh <user@host>`** — stock card → working *writable* onboarding appliance (apt deps, venv, code, systemd units, comitup, mic-gain store). Leaves it WiFi-less so it boots into the hotspot (real customer first-run).
- **`harden.sh <user@host>`** — the read-only lock-down. **Carve-out = a fixed-size ext4 FILE on the FAT boot partition** (loop-mounted at `/data`, NM/netplan creds dir bind-mounted onto it) — chosen because repartitioning needs a Linux card reader we do not have. Then volatile journald + `raspi-config nonint do_overlayfs` for read-only root, `/boot` left writable for the loop file. DRAFT: loopback/overlay specifics validated live on the spare; re-flash is the recovery path.

## Resolved (2026-06-05)
- **AP name:** human-readable base `Now Playing <nnn>` (comitup suffix kept for uniqueness).
- **Captive portal:** comitup-web default for now; revisit branding later.
- **Carve-out:** ~128 MB ext4 holding WiFi creds **+** an app-config dir (reserved for the backend pairing token / prefs). **Logs are volatile** (RAM journald), not persisted.
