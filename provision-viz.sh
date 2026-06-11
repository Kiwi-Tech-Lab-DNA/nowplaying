#!/usr/bin/env bash
# Provision a fresh Raspberry Pi OS Lite card into the PANEL Pi — the Display-2
# LED-matrix visualizer running ALONE on its own board. This is the two-Pi split
# that permanently fixes the HUB75 flicker: the visualizer alone is rock-steady,
# so isolating it from Display 1's HDMI framebuffer writes = zero flicker.
# (See docs/product-architecture.md + the display2-flicker-root-cause memory.)
#
#   ./provision-viz.sh viz                 # ssh-config alias (default)
#   ./provision-viz.sh doug@192.168.1.116  # or explicit user@host
#
# Much smaller than the main appliance's provision.sh: NO shazamio, NO Pillow
# now-playing card, NO HDMI/touch, NO venv, NO comitup. Just the visualizer.
# Idempotent: safe to re-run.
#
# Flash the card first: Raspberry Pi OS Lite (64-bit), user `doug`, SSH on with
# ~/.ssh/GitHub.pub, on the LAN. Physically move the Adafruit HUB75 bonnet (with
# the soldered GPIO4<->GPIO18 hardware-PWM jumper) + the 64x32 panel + its own USB
# mic to this Pi before the panel will light.
set -euo pipefail
HOST="${1:-viz}"
KEY="${NP_SSH_KEY:-$HOME/.ssh/GitHub}"
SSH=(ssh -i "$KEY" -o ConnectTimeout=10)
SCP=(scp -i "$KEY" -q)
cd "$(dirname "$0")"

echo "==> [1/9] persist passwordless sudo (survives reboots / re-provisioning)"
# A freshly-flashed card grants the Imager-created user passwordless sudo, but
# Imager/cloud-init can DROP it after the first reboot — which then breaks every
# `sudo` below on a re-provision (and routine `deploy.sh`/service restarts over
# non-interactive ssh, which have no tty for a password prompt). Re-assert it now,
# while the fresh-card default still lets this first `sudo` through. Identical to
# what provision.sh installs on the main Pi. (On a box whose default was ALREADY
# dropped, this one line needs a one-time interactive `sudo` to bootstrap.)
"${SSH[@]}" "$HOST" "echo 'doug ALL=(ALL) NOPASSWD:ALL' | sudo tee /etc/sudoers.d/010_doug-nopasswd >/dev/null && \
  sudo chmod 440 /etc/sudoers.d/010_doug-nopasswd && echo '   passwordless sudo persisted'"

echo "==> [2/9] apt deps (numpy/PIL from apt; build tools for rgbmatrix)"
"${SSH[@]}" "$HOST" 'sudo DEBIAN_FRONTEND=noninteractive apt-get update -qq && \
  sudo DEBIAN_FRONTEND=noninteractive apt-get install -y \
    python3-numpy python3-pil python3-dev python3-pip build-essential git \
    cmake ninja-build alsa-utils fonts-dejavu-core'

echo "==> [3/9] build + install hzeller rpi-rgb-led-matrix into system python3"
# rgbmatrix is NOT on PyPI — build hzeller's source into /usr/bin/python3 (numpy/PIL
# already live there via apt). The nowplaying-viz unit runs /usr/bin/python3, NOT a
# venv, so it must land in system site-packages. As of the Feb-2026 overhaul the repo
# is PEP-517 pip-installable (scikit-build-core + cmake build the C++ core); pip's
# build isolation pulls scikit-build-core/cython itself. --break-system-packages is
# required to write into the externally-managed system python on trixie.
"${SSH[@]}" "$HOST" 'set -e
  PY=/usr/bin/python3
  if "$PY" -c "import rgbmatrix" 2>/dev/null; then
    echo "   rgbmatrix already present; skipping build"
  else
    test -d ~/rpi-rgb-led-matrix || git clone --depth 1 https://github.com/hzeller/rpi-rgb-led-matrix.git ~/rpi-rgb-led-matrix
    sudo "$PY" -m pip install ~/rpi-rgb-led-matrix --break-system-packages
  fi
  "$PY" -c "import rgbmatrix; print(\"   rgbmatrix OK ->\", rgbmatrix.__file__)"'

echo "==> [4/9] viz code + LAN sync -> ~/now-playing/"
# Only the files the visualizer process imports at runtime. np_silence imports
# `recognizer` only in its __main__ calibration block, so no shazamio is needed.
# nowplaying-sync.sh pulls the main Pi's control file + cover (see step 9).
"${SSH[@]}" "$HOST" 'mkdir -p ~/now-playing'
"${SCP[@]}" np_matrix.py np_viz.py np_clock.py np_lyrics.py np_config.py np_control.py \
            np_knobs.py np_silence.py nowplaying-sync.sh config.toml "$HOST:~/now-playing/"
"${SSH[@]}" "$HOST" 'chmod +x ~/now-playing/nowplaying-sync.sh'

echo "==> [5/9] systemd units (viz + LAN sync) + single-client ALSA mic"
"${SCP[@]}" systemd/nowplaying-viz.service systemd/nowplaying-sync.service \
            asound-viz.conf "$HOST:/tmp/"
"${SSH[@]}" "$HOST" 'sudo cp /tmp/nowplaying-viz.service /tmp/nowplaying-sync.service /etc/systemd/system/ && \
  sudo cp /tmp/asound-viz.conf /etc/asound.conf && \
  rm -f /tmp/nowplaying-viz.service /tmp/nowplaying-sync.service /tmp/asound-viz.conf && \
  sudo systemctl daemon-reload && \
  sudo systemctl enable nowplaying-viz.service nowplaying-sync.service'
# Pick up new render code / sync script when re-provisioning a LIVE panel.
# try-restart restarts each only if it's already running, so it's a safe no-op on
# a first provision (services not started until the post-provision reboot, which
# the isolcpus/snd-blacklist steps below require anyway).
echo "==> [5b/9] restart viz + sync if already running (pick up updated code)"
"${SSH[@]}" "$HOST" 'sudo systemctl try-restart nowplaying-viz.service nowplaying-sync.service && echo "   restarted (or no-op if not yet running)"'

echo "==> [6/9] kernel cmdline: reserve CPU 3 for the HUB75 refresh thread"
# isolcpus=3 keeps general tasks off core 3; rpi-rgb-led-matrix auto-pins its
# refresh thread there. Takes effect on the next reboot.
"${SSH[@]}" "$HOST" 'set -e
  CMD=/boot/firmware/cmdline.txt
  sudo cp -n "$CMD" "$CMD.bak"
  grep -q isolcpus "$CMD" || sudo sed -i "s/[[:space:]]*$/ isolcpus=3/" "$CMD"
  grep -o "isolcpus=[0-9]*" "$CMD"'

echo "==> [7/9] blacklist onboard audio (snd_bcm2835) so the USB mic is card 0"
# HUB75 bit-bang timing needs the onboard audio peripheral off; it also makes the
# USB mic enumerate as card 0 (asound.conf addresses it by name regardless).
"${SSH[@]}" "$HOST" 'echo "blacklist snd_bcm2835" | sudo tee /etc/modprobe.d/blacklist-snd_bcm2835.conf >/dev/null && \
  echo "   blacklisted (effective next reboot)"'

echo "==> [8/9] mic capture gain (set + persist for boot restore)"
# np_matrix does NOT manage the mixer (the recognizer normally would, but it does
# not run here). The real, self-healing gain set is the ExecStartPre in
# nowplaying-viz.service (runs on every service start, so it works after the mic
# is finally moved over AND after any replug); this provisioning attempt + store
# is just a bonus for boot-time alsa-restore. It usually FAILS on a first
# provision — the epilogue tells you to move the mic over afterward — and that's
# fine: the ExecStartPre covers it.
"${SSH[@]}" "$HOST" 'if amixer -c Device sset Mic 100% cap >/dev/null 2>&1; then \
    sudo alsactl store 2>/dev/null || true; echo "   mic gain set + stored"; \
  else echo "   mic not present yet (expected pre-move) — the viz unit sets gain at each start"; fi'

echo "==> [9/9] LAN sync key: panel Pi -> main Pi (pull control + cover)"
# nowplaying-sync.sh pulls over ssh as user doug; generate its key here. Its
# pubkey must be authorized on the MAIN Pi (printed below) — that's the one manual
# cross-box step provisioning can't do from here.
VIZPUB=$("${SSH[@]}" "$HOST" 'test -f ~/.ssh/id_ed25519 || ssh-keygen -t ed25519 -N "" -f ~/.ssh/id_ed25519 -C "viz-panel-sync" >/dev/null 2>&1; cat ~/.ssh/id_ed25519.pub')

cat <<EOF

panel Pi provisioned ($HOST).
  - rgbmatrix + viz code + units (viz + sync) installed; isolcpus=3 +
    snd_bcm2835 blacklist take effect on the next REBOOT.
  - Authorize the panel Pi's sync key on the MAIN Pi (one-time), e.g.:
        echo '$VIZPUB' | ssh np 'cat >> ~/.ssh/authorized_keys'
    Hardened alternative (the key only ever runs read-only rsync of the state
    dir, so it shouldn't grant a full shell on the main Pi): authorize it as
        command="/usr/bin/rrsync -ro /home/doug/.local/share/nowplaying",restrict $VIZPUB
    and on THIS panel Pi point the sync at the jail root with a unit override:
        sudo systemctl edit nowplaying-sync   ->   [Service] Environment=NP_SYNC_DIR=./
    (rrsync ships with Debian's rsync package; both steps or neither.)
  - Move the HUB75 bonnet (jumpered) + panel + USB mic to this Pi, then:
        ssh $HOST 'sudo reboot'
  - After reboot it should light the panel. Logs:
        ssh $HOST 'journalctl -u nowplaying-viz -f'
        ssh $HOST 'journalctl -u nowplaying-sync -f'
EOF
