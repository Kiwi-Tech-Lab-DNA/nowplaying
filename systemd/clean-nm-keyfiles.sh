#!/usr/bin/env bash
# Power-cut hygiene for the WiFi-creds carve-out.
#
# The carve-out is an ext4 loop file on the FAT boot partition (writable while
# the rest of the root is a read-only overlay). A hard power-cut mid-write can,
# after ext4 journal recovery, leave a 0-byte or truncated *.nmconnection —
# typically when comitup is writing its hotspot profile during onboarding/boot.
# NetworkManager ignores such files, but they pile up as litter a customer can't
# clear (no shell access). This runs once at boot, BEFORE NetworkManager, and
# removes ONLY files that are empty or lack a [connection] section — a valid
# keyfile (real WiFi creds included) is never touched.
set -u
dir=/etc/NetworkManager/system-connections
shopt -s nullglob
for f in "$dir"/*.nmconnection; do
    if [ ! -s "$f" ] || ! grep -q '^\[connection\]' "$f"; then
        rm -f "$f" && logger -t nm-keyfile-cleanup "removed invalid keyfile: ${f##*/}"
    fi
done
exit 0
