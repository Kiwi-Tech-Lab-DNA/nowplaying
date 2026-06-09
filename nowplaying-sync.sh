#!/usr/bin/env bash
# Panel Pi -> main Pi LAN sync. Pulls the main appliance's visualizer control file
# and the now-playing cover/manifest into the panel Pi's local state dir, so the
# visualizer tracks the main box across the network:
#   - viz_control.json : Display 1's touch controls (mode/gain/brightness)
#   - recent.json + cover_*.jpg : Mode 10 "Album Embers" colors from the cover
#
# One-way mirror — the panel only ever READS these. Runs as a loop under
# nowplaying-sync.service (user doug); the viz process (root, HOME=/home/doug)
# reads the same dir. A network blip just leaves the last-known files in place, so
# the panel keeps showing the last cover/mode instead of going blank.
#
# The main Pi is addressed by mDNS (nowplaying.local) so the sync follows it across
# eth0/wlan0. Override the source with NP_SYNC_HOST / NP_SYNC_USER, cadence with
# NP_SYNC_INTERVAL (seconds; ~1-2s is plenty — a tap takes effect within that lag).
set -u
SRC_HOST="${NP_SYNC_HOST:-nowplaying.local}"
SRC_USER="${NP_SYNC_USER:-doug}"
SRC_DIR="/home/doug/.local/share/nowplaying/"
DST_DIR="/home/doug/.local/share/nowplaying/"
INTERVAL="${NP_SYNC_INTERVAL:-2}"

mkdir -p "$DST_DIR"
while true; do
    rsync -a --timeout=10 \
        -e 'ssh -o BatchMode=yes -o ConnectTimeout=8 -o StrictHostKeyChecking=accept-new' \
        --include='recent.json' --include='viz_control.json' \
        --include='cover_*.jpg' --exclude='*' \
        "${SRC_USER}@${SRC_HOST}:${SRC_DIR}" "$DST_DIR" 2>/dev/null || true
    sleep "$INTERVAL"
done
