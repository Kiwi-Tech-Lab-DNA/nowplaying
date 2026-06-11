#!/usr/bin/env bash
# Provision a FRESH stock Raspberry Pi OS Lite card into the now-playing
# appliance — the reusable "release recipe". Run from the desktop against a
# freshly-flashed Pi reachable over SSH (ethernet recommended).
#
# SINGLE-BOARD, BOTH DISPLAYS (since 2026-06-11): one Pi drives the 5" HDMI
# now-playing card (Display 1), the recognizer/touch, AND the HUB75 LED matrix
# (Display 2), sharing one USB mic via ALSA dsnoop. The HUB75 is flicker-free
# next to Display 1 because of three legs this script installs together: the
# core-isolation kernel cmdline + force_turbo, the RT/pinned viz unit, and
# np_display's banded framebuffer writes. Don't drop one leg without re-running
# the bench judgment — docs/flicker-single-pi-investigation.md tells the story.
# (The 2026-06 two-Pi dev split this replaces lives in git history:
# provision-viz.sh / nowplaying-sync.sh, removed in the consolidation commit.)
#
#   ./provision.sh doug@192.168.1.139        # explicit user@host (ethernet)
#   ./provision.sh np                         # or an ssh-config alias
#
# Idempotent: safe to re-run. Leaves the system WRITABLE and with NO WiFi
# preseeded, so it boots into the comitup onboarding hotspot — the real
# customer first-run. Lock it down afterward with ./harden.sh.
#
# Flash the card first (on any machine, e.g. Raspberry Pi Imager on a Mac):
#   - OS:        Raspberry Pi OS Lite (64-bit)
#   - hostname:  nowplaying
#   - user:      doug   (paths below assume /home/doug)
#   - SSH:       enabled, public key = ~/.ssh/GitHub.pub  (id_ed25519.pub)
#   - WiFi:      LEAVE BLANK (the appliance onboards its own WiFi)
#   - boot with ETHERNET plugged in so this script can reach it.
set -euo pipefail
HOST="${1:?usage: ./provision.sh <user@host|alias>}"
KEY="${NP_SSH_KEY:-$HOME/.ssh/GitHub}"
WIFI_COUNTRY="${NP_WIFI_COUNTRY:-US}"   # regulatory domain; wlan0 stays blocked until set
SSH=(ssh -i "$KEY" -o ConnectTimeout=10)
SCP=(scp -i "$KEY" -q)
cd "$(dirname "$0")"

echo "==> [1/8] apt deps (venv site-packages + capture tools + rgbmatrix build deps)"
"${SSH[@]}" "$HOST" 'sudo DEBIAN_FRONTEND=noninteractive apt-get update -qq && \
  sudo DEBIAN_FRONTEND=noninteractive apt-get install -y \
    python3-pil python3-numpy python3-evdev python3-venv python3-dev python3-pip \
    fonts-dejavu-core alsa-utils build-essential git cmake ninja-build'

echo "==> [2/8] code -> ~/now-playing/"
"${SSH[@]}" "$HOST" 'mkdir -p ~/now-playing/assets'
# Same glob as deploy.sh — every non-test module plus config.toml. NEVER go back
# to a hand-list here: the old one silently rotted ~14 modules behind the daemon's
# imports, so a fresh provision booted straight into an ImportError crash-loop.
"${SCP[@]}" $(ls *.py | grep -v '^test_') config.toml requirements.txt \
            systemd/nowplaying-prep.sh systemd/clean-nm-keyfiles.sh "$HOST:~/now-playing/"
"${SCP[@]}" assets/wifi.png assets/wifi-off.png assets/eth.png "$HOST:~/now-playing/assets/"
"${SSH[@]}" "$HOST" 'chmod +x ~/now-playing/nowplaying-prep.sh ~/now-playing/clean-nm-keyfiles.sh'

echo "==> [3/8] python venv (reuses apt numpy/PIL/evdev) + pip deps"
"${SSH[@]}" "$HOST" 'test -d ~/now-playing/venv || python3 -m venv --system-site-packages ~/now-playing/venv; \
  ~/now-playing/venv/bin/pip install -q -r ~/now-playing/requirements.txt'

echo "==> [4/8] rgbmatrix (hzeller rpi-rgb-led-matrix) into SYSTEM python3"
# Display 2's library. NOT on PyPI — built from hzeller's source into
# /usr/bin/python3 (nowplaying-viz runs system python, not the venv; numpy/PIL
# are there via apt). PEP-517 pip-installable since the Feb-2026 overhaul;
# --break-system-packages is required on an externally-managed system python.
"${SSH[@]}" "$HOST" 'set -e
  PY=/usr/bin/python3
  if "$PY" -c "import rgbmatrix" 2>/dev/null; then
    echo "   rgbmatrix already present; skipping build"
  else
    test -d ~/rpi-rgb-led-matrix || git clone --depth 1 https://github.com/hzeller/rpi-rgb-led-matrix.git ~/rpi-rgb-led-matrix
    sudo "$PY" -m pip install ~/rpi-rgb-led-matrix --break-system-packages
  fi
  "$PY" -c "import rgbmatrix; print(\"   rgbmatrix OK ->\", rgbmatrix.__file__)"'

echo "==> [5/8] systemd units (prep + splash + app + visualizer + keyfile cleanup) + ALSA dsnoop + console/sudo hardening"
"${SCP[@]}" systemd/nowplaying-prep.service systemd/nowplaying-splash.service \
            systemd/nowplaying.service systemd/nowplaying-viz.service \
            systemd/nm-keyfile-cleanup.service asound.conf "$HOST:/tmp/"
"${SSH[@]}" "$HOST" 'sudo cp /tmp/nowplaying-prep.service /tmp/nowplaying-splash.service \
    /tmp/nowplaying.service /tmp/nowplaying-viz.service /tmp/nm-keyfile-cleanup.service /etc/systemd/system/ && \
  sudo cp /tmp/asound.conf /etc/asound.conf && \
  rm -f /tmp/nowplaying-*.service /tmp/nm-keyfile-cleanup.service /tmp/asound.conf && \
  sudo systemctl daemon-reload && \
  sudo systemctl enable nowplaying-prep.service nowplaying-splash.service nowplaying.service \
    nowplaying-viz.service nm-keyfile-cleanup.service'
# /etc/asound.conf defines the `dsnoop` mic share so the recognizer and the LED
# visualizer can capture the one USB mic simultaneously (see asound.conf). It's a
# static system file, so it bakes into the read-only root before harden.sh locks.
# Persist passwordless sudo (Imager/cloud-init can drop it after the first reboot,
# which breaks re-provisioning + harden.sh), and keep the Linux console, its login
# prompt, and the blinking cursor OFF the panel framebuffer (the app owns /dev/fb0).
"${SSH[@]}" "$HOST" "set -e
  echo 'doug ALL=(ALL) NOPASSWD:ALL' | sudo tee /etc/sudoers.d/010_doug-nopasswd >/dev/null
  sudo chmod 440 /etc/sudoers.d/010_doug-nopasswd
  sudo systemctl disable --now getty@tty1
  sudo cp -n /boot/firmware/cmdline.txt /boot/firmware/cmdline.txt.bak
  sudo sed -i 's/console=tty1/console=tty3/' /boot/firmware/cmdline.txt
  grep -q vt.global_cursor_default /boot/firmware/cmdline.txt || \
    sudo sed -i 's/\$/ vt.global_cursor_default=0 logo.nologo consoleblank=0 loglevel=3/' /boot/firmware/cmdline.txt
  # Flicker leg 1/3 — core isolation: cores 2+3 are reserved (viz feed threads
  # pinned to 2 by the unit, the library refresh thread auto-pins to 3), with
  # idle=poll + IRQ/workqueue steering to cores 0/1. nohz_full/rcu_nocbs are
  # inert on the stock kernel (no NO_HZ_FULL) but arm automatically if the
  # hzeller optimized kernel is ever installed. Migrates an old isolcpus=3.
  ISO='isolcpus=domain,managed_irq,2,3 nohz_full=2,3 rcu_nocbs=2,3 irqaffinity=0,1 idle=poll'
  if grep -q 'isolcpus=domain' /boot/firmware/cmdline.txt; then :
  elif grep -q 'isolcpus=3' /boot/firmware/cmdline.txt; then
    sudo sed -i \"s/isolcpus=3/\$ISO/\" /boot/firmware/cmdline.txt
  else
    sudo sed -i \"s/\$/ \$ISO/\" /boot/firmware/cmdline.txt
  fi
  # Flicker leg 2/3 — pinned clocks (stock turbo, NO overclock: overclocking is
  # itself a documented flicker cause). Leg 3/3 is np_display's banded writes.
  grep -q force_turbo /boot/firmware/config.txt || \
    echo 'force_turbo=1' | sudo tee -a /boot/firmware/config.txt
  # HUB75 bit-bang timing needs onboard audio off (also makes the USB mic card 0)
  echo 'blacklist snd_bcm2835' | sudo tee /etc/modprobe.d/blacklist-snd_bcm2835.conf >/dev/null"

echo "==> [6/8] comitup onboarding (open AP) + enable the WiFi radio for the hotspot"
# A fresh card keeps wlan0 'unavailable' until a WiFi country is set (regulatory),
# so comitup cannot raise its hotspot without this. comitup is also restarted so
# it picks up ap_name (its service started during apt install, before we set it).
"${SSH[@]}" "$HOST" "sudo DEBIAN_FRONTEND=noninteractive apt-get install -y comitup && \
  (grep -q '^ap_name:' /etc/comitup.conf || echo 'ap_name: NowPlaying-<nnn>' | sudo tee -a /etc/comitup.conf) && \
  sudo raspi-config nonint do_wifi_country $WIFI_COUNTRY && \
  sudo rfkill unblock wifi && sudo nmcli radio wifi on && \
  sudo systemctl restart comitup"

echo "==> [7/8] mic gain persistence (product C-Media mic; store for boot restore)"
# Best-effort: the recognizer re-applies gain at every start and the viz unit's
# ExecStartPre does too, so this is just a bonus snapshot for alsa-restore.
"${SSH[@]}" "$HOST" 'amixer -c Device sset Mic 100% cap 2>/dev/null || true; sudo alsactl store 2>/dev/null || true'

echo "==> [8/8] sanity"
"${SSH[@]}" "$HOST" 'grep -o "isolcpus=[^ ]*" /boot/firmware/cmdline.txt; grep force_turbo /boot/firmware/config.txt'

cat <<EOF

provisioned. Next:
  - reboot:           ssh -i $KEY $HOST 'sudo reboot'
  - with ETHERNET in, it boots online -> now-playing screen + LED visualizer
    (both displays, one board — isolcpus/force_turbo take effect on this reboot).
  - to test ONBOARDING from scratch: unplug ethernet (and no known WiFi) ->
    comitup raises the 'NowPlaying-<nnn>' hotspot + the on-screen QR setup card.
  - when satisfied, lock it down (read-only + carve-out):  ./harden.sh $HOST
EOF
