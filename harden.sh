#!/usr/bin/env bash
# Lock down a provisioned appliance for the field: a writable credential
# carve-out + read-only root so the brass power toggle (a hard 5V cut) can
# never corrupt the SD. Run AFTER ./provision.sh and after confirming the app
# boots + onboards correctly.
#
#   ./harden.sh doug@192.168.1.139
#
# DRAFT — the loopback/overlay specifics below are NOT yet validated on this
# exact OS image. Run it step by step on the SPARE card, over ETHERNET, with a
# re-flash as the recovery path. Do NOT run on the working prototype.
#
# Design (no repartitioning — required since we flash on a Mac with no Linux
# card reader): the writable store is a fixed-size ext4 FILE on the existing
# FAT boot partition, loop-mounted at /data, with the NM/netplan creds dir
# bind-mounted onto it. Root is then made read-only via overlayfs; /boot stays
# writable so the loop file is writable. Logs go to RAM (volatile journald).
set -euo pipefail
HOST="${1:?usage: ./harden.sh <user@host|alias>}"
KEY="${NP_SSH_KEY:-$HOME/.ssh/GitHub}"
SSH=(ssh -i "$KEY" -o ConnectTimeout=10)
BOOT="/boot/firmware"          # FAT boot partition on Pi OS (trixie); verify with `mount`
DATA_IMG="$BOOT/data.ext4"
DATA_MB=128

echo "==> [1/3] writable carve-out: ${DATA_MB}MB ext4 file on the FAT boot partition"
"${SSH[@]}" "$HOST" "set -e
  test -f '$DATA_IMG' || { sudo dd if=/dev/zero of='$DATA_IMG' bs=1M count=$DATA_MB status=none && sudo mkfs.ext4 -qF '$DATA_IMG'; }
  sudo mkdir -p /data                         # mount point must exist in the read-only base
  sudo mountpoint -q /data || sudo mount -o loop '$DATA_IMG' /data
  # seed the carve-out with the CURRENT netplan dir (base NM config + room for
  # customer WiFi), so the bind-mount does not hide the existing OS config.
  sudo mkdir -p /data/netplan
  sudo cp -a /etc/netplan/. /data/netplan/ 2>/dev/null || true
  # fstab: loop mount first, then bind the creds dir onto it.
  grep -q '^$DATA_IMG ' /etc/fstab || echo '$DATA_IMG /data ext4 loop,noatime,nofail 0 2' | sudo tee -a /etc/fstab
  grep -q '^/data/netplan /etc/netplan ' /etc/fstab || echo '/data/netplan /etc/netplan none bind,nofail,x-systemd.requires-mounts-for=/data 0 0' | sudo tee -a /etc/fstab
  sudo mountpoint -q /etc/netplan || sudo mount --bind /data/netplan /etc/netplan
  echo 'carve-out mounted:'; mount | grep -E '/data|/etc/netplan'"

echo "==> [2/3] volatile journald (logs in RAM, never touch the SD)"
"${SSH[@]}" "$HOST" "sudo mkdir -p /etc/systemd/journald.conf.d && \
  printf '[Journal]\nStorage=volatile\n' | sudo tee /etc/systemd/journald.conf.d/volatile.conf"

echo "==> [3/3] read-only root — THE BRICK-RISK STEP, do deliberately"
cat <<EOF

carve-out + volatile logs are in place. VERIFY them first:
  ssh -i $KEY $HOST 'findmnt /etc/netplan; touch /etc/netplan/_w && echo writable && rm /etc/netplan/_w'
  # then add WiFi via the captive portal and REBOOT; confirm the WiFi survives.

Only once that is solid, enable read-only root (keep /boot WRITABLE for the
loop file) and reboot:
  ssh -i $KEY $HOST 'sudo raspi-config nonint do_overlayfs 0'   # 0 = enable; VERIFY the arg on-box
  ssh -i $KEY $HOST 'sudo reboot'

Verify after reboot:
  - 'findmnt /' shows overlay; root is read-only (touch /x in / should fail).
  - WiFi still connects (creds persisted via the carve-out).
  - HARD-CUT TEST: pull power repeatedly mid-operation; it must always boot.

To deploy code to an overlay-locked unit later, root must be remounted rw
(e.g. via overlayroot-chroot) — see notes in deploy.sh before shipping.
EOF
