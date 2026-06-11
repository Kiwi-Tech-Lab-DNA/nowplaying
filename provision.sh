#!/usr/bin/env bash
# Provision a FRESH stock Raspberry Pi OS Lite card into the now-playing
# appliance — the reusable "release recipe". Run from the desktop against a
# freshly-flashed Pi reachable over SSH (ethernet recommended).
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

echo "==> [1/6] apt deps (system site packages for the venv + capture tools)"
"${SSH[@]}" "$HOST" 'sudo DEBIAN_FRONTEND=noninteractive apt-get update -qq && \
  sudo DEBIAN_FRONTEND=noninteractive apt-get install -y \
    python3-pil python3-numpy python3-evdev python3-venv fonts-dejavu-core \
    alsa-utils'

echo "==> [2/6] code -> ~/now-playing/"
"${SSH[@]}" "$HOST" 'mkdir -p ~/now-playing/assets'
# Same glob as deploy.sh — every non-test module plus config.toml. NEVER go back
# to a hand-list here: the old one silently rotted ~14 modules behind the daemon's
# imports, so a fresh provision booted straight into an ImportError crash-loop.
"${SCP[@]}" $(ls *.py | grep -v '^test_') config.toml requirements.txt \
            systemd/nowplaying-prep.sh systemd/clean-nm-keyfiles.sh "$HOST:~/now-playing/"
"${SCP[@]}" assets/wifi.png assets/wifi-off.png assets/eth.png "$HOST:~/now-playing/assets/"
"${SSH[@]}" "$HOST" 'chmod +x ~/now-playing/nowplaying-prep.sh ~/now-playing/clean-nm-keyfiles.sh'

echo "==> [3/6] python venv (reuses apt numpy/PIL/evdev) + pip deps"
"${SSH[@]}" "$HOST" 'test -d ~/now-playing/venv || python3 -m venv --system-site-packages ~/now-playing/venv; \
  ~/now-playing/venv/bin/pip install -q -r ~/now-playing/requirements.txt'

echo "==> [4/6] systemd units (prep + splash + app + visualizer + keyfile cleanup) + ALSA dsnoop + console/sudo hardening"
"${SCP[@]}" systemd/nowplaying-prep.service systemd/nowplaying-splash.service \
            systemd/nowplaying.service systemd/nowplaying-viz.service \
            systemd/nm-keyfile-cleanup.service asound.conf "$HOST:/tmp/"
# nowplaying-viz is installed but DELIBERATELY NOT ENABLED: this script has never
# copied the viz code or built rgbmatrix (that's provision-viz.sh, on the panel
# Pi), so enabling it here just crash-loops — and worse, deploy.sh's viz-restart
# guard keys on `is-enabled`, so an enabled-but-broken viz on the main Pi gets
# STARTED by the first deploy and steals the single-client BRIO mic from the
# recognizer (the documented viz-on-main-pi-starves-mic incident). A future
# single-Pi build enables it by hand after installing the viz stack. The explicit
# `disable` heals boxes provisioned by older versions of this script.
"${SSH[@]}" "$HOST" 'sudo cp /tmp/nowplaying-prep.service /tmp/nowplaying-splash.service \
    /tmp/nowplaying.service /tmp/nowplaying-viz.service /tmp/nm-keyfile-cleanup.service /etc/systemd/system/ && \
  sudo cp /tmp/asound.conf /etc/asound.conf && \
  rm -f /tmp/nowplaying-*.service /tmp/nm-keyfile-cleanup.service /tmp/asound.conf && \
  sudo systemctl daemon-reload && \
  sudo systemctl enable nowplaying-prep.service nowplaying-splash.service nowplaying.service \
    nm-keyfile-cleanup.service'
"${SSH[@]}" "$HOST" 'sudo systemctl disable --now nowplaying-viz.service 2>/dev/null || true'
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
  # Reserve CPU 3 for the HUB75 refresh thread (rpi-rgb-led-matrix auto-pins to
  # it) so the visualizer is flicker-free; takes effect on the next reboot.
  grep -q isolcpus /boot/firmware/cmdline.txt || \
    sudo sed -i 's/\$/ isolcpus=3/' /boot/firmware/cmdline.txt"

echo "==> [5/6] comitup onboarding (open AP) + enable the WiFi radio for the hotspot"
# A fresh card keeps wlan0 'unavailable' until a WiFi country is set (regulatory),
# so comitup cannot raise its hotspot without this. comitup is also restarted so
# it picks up ap_name (its service started during apt install, before we set it).
"${SSH[@]}" "$HOST" "sudo DEBIAN_FRONTEND=noninteractive apt-get install -y comitup && \
  (grep -q '^ap_name:' /etc/comitup.conf || echo 'ap_name: NowPlaying-<nnn>' | sudo tee -a /etc/comitup.conf) && \
  sudo raspi-config nonint do_wifi_country $WIFI_COUNTRY && \
  sudo rfkill unblock wifi && sudo nmcli radio wifi on && \
  sudo systemctl restart comitup"

echo "==> [6/6] mic gain persistence (BRIO capture up; store for boot restore)"
# Runtime gain does not persist by itself; alsactl store snapshots current mixer
# state so alsa-restore re-applies it at boot. Adjust card name per mic.
"${SSH[@]}" "$HOST" 'amixer -c BRIO sset Mic 90% cap 2>/dev/null || true; sudo alsactl store 2>/dev/null || true'

cat <<EOF

provisioned. Next:
  - reboot:           ssh -i $KEY $HOST 'sudo reboot'
  - with ETHERNET in, it boots online -> now-playing screen.
  - to test ONBOARDING from scratch: unplug ethernet (and no known WiFi) ->
    comitup raises the 'NowPlaying-<nnn>' hotspot + the on-screen QR setup card.
  - when satisfied, lock it down (read-only + carve-out):  ./harden.sh $HOST
EOF
