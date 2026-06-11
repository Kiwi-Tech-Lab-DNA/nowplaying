#!/usr/bin/env bash
# Panel Pi -> main Pi LAN sync. Pulls the main appliance's visualizer control file
# and the now-playing cover/manifest into the panel Pi's local state dir, so the
# visualizer tracks the main box across the network:
#   - viz_control.json : Display 1's touch controls (mode/gain/brightness)
#   - recent.json + cover_*.jpg : covers for Album Embers (10) / Warp (15) colors
#   - lyrics.json : the now-playing track's synced lyrics + position, for the
#     Lyrics mode (np_control.LYRICS_MODE — the slot past the last viz mode)
#
# One-way mirror — the panel only ever READS these. Runs as a loop under
# nowplaying-sync.service (user doug); the viz process (root, HOME=/home/doug)
# reads the same dir. A network blip just leaves the last-known files in place, so
# the panel keeps showing the last cover/mode instead of going blank.
#
# The main Pi is addressed by mDNS (nowplaying.local) so the sync follows it across
# eth0/wlan0. Override the source with NP_SYNC_HOST / NP_SYNC_USER, cadence with
# NP_SYNC_INTERVAL (seconds).
#
# Latency: tap -> panel ~= NP_SYNC_INTERVAL + the viz's 0.4s control poll. To keep
# a touch-control change snappy we poll twice a second; the cost of doing that over
# ssh is amortized with an ssh ControlMaster — the FIRST rsync opens one shared
# connection and every later poll reuses it (no per-poll key handshake), so an
# unchanged dir is a near-instant delta check. The network link (wifi/cable) is NOT
# the bottleneck at this cadence; hard-wiring the Pis would not lower this.
set -u
SRC_HOST="${NP_SYNC_HOST:-nowplaying.local}"
SRC_USER="${NP_SYNC_USER:-doug}"
# NP_SYNC_DIR=./ when the key is authorized through an rrsync jail (see
# provision-viz.sh's epilogue); the default absolute path works with a plain key.
SRC_DIR="${NP_SYNC_DIR:-/home/doug/.local/share/nowplaying/}"
DST_DIR="/home/doug/.local/share/nowplaying/"
INTERVAL="${NP_SYNC_INTERVAL:-0.5}"
# ControlMaster socket dir: the systemd unit provides /run/np-sync via
# RuntimeDirectory (a system service has no XDG_RUNTIME_DIR); the /tmp fallback
# is for a by-hand run only — predictable path under a world-writable parent, so
# not for service use.
CM_DIR="${RUNTIME_DIRECTORY:-${XDG_RUNTIME_DIR:-/tmp}/np-sync}"

mkdir -p "$DST_DIR" "$CM_DIR"
SSH_CMD="ssh -o BatchMode=yes -o ConnectTimeout=8 -o StrictHostKeyChecking=accept-new \
  -o ControlMaster=auto -o ControlPath=$CM_DIR/cm-%r@%h:%p -o ControlPersist=60"
# Log only the reachable<->unreachable EDGES, so the journal says when the main
# Pi went away / came back without printing anything on the every-0.5s cadence.
# --delete propagates np_store's cover pruning (only the include-matched names
# can be deleted; *.tmp and everything else is excluded, hence protected).
state=""
while true; do
    if rsync -a --delete --timeout=10 -e "$SSH_CMD" \
        --include='recent.json' --include='viz_control.json' \
        --include='lyrics.json' --include='cover_*.jpg' --exclude='*' \
        "${SRC_USER}@${SRC_HOST}:${SRC_DIR}" "$DST_DIR" 2>/dev/null; then
        [ "$state" != up ] && echo "sync: ${SRC_USER}@${SRC_HOST} reachable"
        state=up
    else
        [ "$state" != down ] && \
            echo "sync: ${SRC_HOST} unreachable — keeping last-known files"
        state=down
    fi
    sleep "$INTERVAL"
done
