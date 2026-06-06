#!/usr/bin/env bash
# Lock down a provisioned appliance for the field: a writable credential
# carve-out + read-only (overlay) root, so the brass power toggle — a hard 5V
# cut — can never corrupt the SD card. Run AFTER ./provision.sh, once the app
# boots + onboards correctly.
#
#   ./harden.sh doug@192.168.1.139 [lock|unlock|relock]
#
#     lock    (default) first-time lockdown on a fresh, WRITABLE card:
#             carve-out + volatile journald + overlay config. Reversible until
#             you reboot. Does NOT auto-reboot (the overlay is the brick-risk
#             step — you trigger it deliberately, after verifying the carve-out).
#     unlock  remove the overlay so root is writable again — for deploying code
#             to a locked unit. Reboots.
#     relock  re-enable the overlay (after an unlock + deploy). Reboots.
#
# VALIDATED on the Pi 3 spare (2026-06-05) — this mirrors the exact live steps.
# Key facts baked in from that bring-up:
#   - Creds live in /etc/NetworkManager/system-connections (NM keyfile store),
#     NOT /etc/netplan. That dir is the bind-mount target.
#   - No repartitioning (we flash on a Mac, no Linux card reader): the writable
#     store is a fixed-size ext4 FILE on the existing FAT boot partition,
#     loop-mounted at /data, with the creds dir bind-mounted onto it.
#   - Enable the overlay with `enable_overlayfs` (root only), NOT
#     `do_overlayfs 0`: in nonint mode the latter reuses its single arg to ALSO
#     write-protect /boot, which would make the carve-out loop file read-only.
#   - The cmdline token MUST be `overlayroot=tmpfs:recurse=0`. overlayroot's
#     default recurse=1 overlays EVERY nested fstab mount (incl. /data and the
#     bind) with a tmpfs upper -> creds become ephemeral. recurse=0 overlays
#     only root; /data + the bind stay real, writable, persistent.
#   - `raspi-config nonint disable_overlayfs` does NOT match the recurse token
#     (its sed wants a literal `overlayroot=tmpfs `), so unlock/relock here
#     manage the cmdline token by hand.
#   - The nm-keyfile-cleanup unit (boot-time removal of 0-byte keyfiles a
#     power-cut can leave) is installed by provision.sh, not here.
set -euo pipefail
HOST="${1:?usage: ./harden.sh <user@host|alias> [lock|unlock|relock]}"
MODE="${2:-lock}"
KEY="${NP_SSH_KEY:-$HOME/.ssh/GitHub}"
SSH=(ssh -i "$KEY" -o ConnectTimeout=10)

BOOT="/boot/firmware"                 # FAT boot partition on Pi OS trixie
DATA_IMG="$BOOT/data.ext4"
DATA_MB=128
CREDS="/etc/NetworkManager/system-connections"
OVERLAY_TOKEN="overlayroot=tmpfs:recurse=0"

# Run a heredoc'd bash script on the Pi.
remote() { "${SSH[@]}" "$HOST" 'bash -s'; }

case "$MODE" in
unlock)
  echo "==> unlock: removing overlay so root is writable (for deploy). Reboots."
  remote <<EOF
set -e
sudo sed -i 's/ *overlayroot=tmpfs:recurse=0//' $BOOT/cmdline.txt
echo -n "overlay token (want empty): "; grep -o 'overlayroot=[^ ]*' $BOOT/cmdline.txt || echo '(none)'
echo "rebooting to writable root..."
sudo systemd-run --on-active=2 --timer-property=AccuracySec=100ms systemctl reboot >/dev/null 2>&1
EOF
  echo "ok. once it's back: deploy with ./deploy.sh, then ./harden.sh $HOST relock"
  exit 0
  ;;
relock)
  echo "==> relock: re-enabling overlay (read-only root). Reboots."
  remote <<EOF
set -e
grep -q '$OVERLAY_TOKEN' $BOOT/cmdline.txt || sudo sed -i 's/^/$OVERLAY_TOKEN /' $BOOT/cmdline.txt
echo "overlay token: \$(grep -o 'overlayroot=[^ ]*' $BOOT/cmdline.txt)"
echo "rebooting to read-only root..."
sudo systemd-run --on-active=2 --timer-property=AccuracySec=100ms systemctl reboot >/dev/null 2>&1
EOF
  echo "ok."
  exit 0
  ;;
lock) : ;;   # fall through to the full lockdown below
*) echo "unknown mode '$MODE' (use: lock | unlock | relock)"; exit 2 ;;
esac

# ---------------------------------------------------------------------------
# lock: full first-time lockdown
# ---------------------------------------------------------------------------
echo "==> [0/4] preflight"
remote <<EOF
set -e
if [ "\$(sudo raspi-config nonint get_overlay_now)" = "0" ]; then
  echo "ERROR: overlay already active (root is read-only). Run './harden.sh $HOST unlock' first." >&2
  exit 1
fi
test -d "$CREDS" || { echo "ERROR: $CREDS missing — is comitup/NetworkManager provisioned?" >&2; exit 1; }
systemctl is-enabled nm-keyfile-cleanup.service >/dev/null 2>&1 \
  || echo "WARN: nm-keyfile-cleanup.service not enabled — re-run provision.sh so power-cut keyfile junk self-cleans."
echo "preflight ok (root writable, creds dir present)"
EOF

echo "==> [1/4] writable carve-out: ${DATA_MB}MB ext4 file on the FAT boot partition"
remote <<EOF
set -e
# create the carve-out file (dd, not fallocate — reliable on vfat) + format it
test -f '$DATA_IMG' || { sudo dd if=/dev/zero of='$DATA_IMG' bs=1M count=$DATA_MB status=none && sudo mkfs.ext4 -qF '$DATA_IMG'; }
sudo mkdir -p /data                       # mount point must exist in the read-only base
sudo mountpoint -q /data || sudo mount -o loop '$DATA_IMG' /data
# seed the carve-out with the CURRENT creds (base NM config + comitup AP), so the
# bind-mount doesn't hide the existing config; preserve the 0600 root perms.
sudo mkdir -p /data/nm-connections
sudo cp -a $CREDS/. /data/nm-connections/ 2>/dev/null || true
# persistent home for the idle-mode recent-plays mosaic; owned by the app user
# (evaluated on the Pi) so the daemon can write it under the read-only overlay.
sudo mkdir -p /data/now-playing
sudo chown "\$(id -un):\$(id -gn)" /data/now-playing
# fstab: loop mount first (nofail so a bad image never blocks boot), then bind
# the creds dir onto it (requires /data to be mounted first).
grep -q '^$DATA_IMG ' /etc/fstab || echo '$DATA_IMG /data ext4 loop,noatime,nofail 0 2' | sudo tee -a /etc/fstab >/dev/null
grep -q '^/data/nm-connections $CREDS ' /etc/fstab || echo "/data/nm-connections $CREDS none bind,nofail,x-systemd.requires-mounts-for=/data 0 0" | sudo tee -a /etc/fstab >/dev/null
# bind it live now and let NM re-read, so WiFi keeps working without a reboot
sudo mountpoint -q $CREDS || sudo mount --bind /data/nm-connections $CREDS
sudo nmcli connection reload || true
echo 'carve-out mounted:'; mount | grep -E '/data|system-connections' | sed 's/relatime.*/relatime)/'
EOF

echo "==> [2/4] volatile journald (logs in RAM, never touch the SD)"
remote <<EOF
set -e
sudo mkdir -p /etc/systemd/journald.conf.d
printf '[Journal]\nStorage=volatile\n' | sudo tee /etc/systemd/journald.conf.d/volatile.conf >/dev/null
EOF

echo "==> [3/4] overlay config (root-only overlay; /boot + carve-out stay writable)"
remote <<EOF
set -e
# pre-install overlayroot so a download hiccup can't half-state enable_overlayfs
sudo DEBIAN_FRONTEND=noninteractive apt-get install -y overlayroot >/dev/null
# enable ONLY the root overlay (NOT do_overlayfs 0 — that also write-protects /boot)
sudo raspi-config nonint enable_overlayfs
# force recurse=0 so /data + the creds bind stay REAL rw mounts (not tmpfs-overlaid)
grep -q '$OVERLAY_TOKEN' $BOOT/cmdline.txt || sudo sed -i 's/overlayroot=tmpfs/$OVERLAY_TOKEN/' $BOOT/cmdline.txt
echo "cmdline token: \$(grep -o 'overlayroot=[^ ]*' $BOOT/cmdline.txt)"
echo -n "/boot still writable: "; grep -q '/boot/firmware.*defaults' /etc/fstab && ! grep -q '/boot/firmware.*,ro' /etc/fstab && echo yes || echo CHECK
EOF

echo "==> [4/4] staged. The overlay is configured but NOT yet active."
cat <<EOF

Everything writable-side is in place; the overlay activates on the next boot
(the brick-risk step). Recommended sequence:

  1. Verify the carve-out persists creds BEFORE locking:
       add WiFi via the captive portal, reboot, confirm it reconnects.
  2. Lock it in (read-only root):
       ssh -i $KEY $HOST 'sudo reboot'
  3. Verify after reboot:
       findmnt /                -> overlay (root ephemeral, SD root ro = safe)
       findmnt /data            -> ext4 /dev/loop0 rw  (real carve-out)
       findmnt $CREDS           -> ext4 /dev/loop0[/nm-connections] rw
       sudo touch $BOOT/_w && sudo rm $BOOT/_w   -> /boot writable
  4. HARD-CUT TEST: pull power repeatedly mid-operation; it must always boot,
     and rejoin WiFi from the carve-out creds.

Deploying code to a locked unit later:
  ./harden.sh $HOST unlock   # writable root, reboots
  ./deploy.sh $HOST          # rsync + restart
  ./harden.sh $HOST relock   # read-only root, reboots
EOF
