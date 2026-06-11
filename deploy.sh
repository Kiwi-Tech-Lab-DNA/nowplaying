#!/usr/bin/env bash
# Push the now-playing Python code to the Pi and restart the service.
#
#   ./deploy.sh [ssh-host]      # default host: viz  (see ~/.ssh/config)
#
# Since the 2026-06-11 consolidation the appliance is ONE Pi — both displays,
# recognizer, touch, one dsnoop-shared mic — hostname `nowplaying`, reachable
# via ssh alias `viz` or `nowplaying` (both -> nowplaying.local). The old main
# Pi is the decommissioned spare, renamed `np-spare` (alias `np`) so it can
# never collide with the appliance over nowplaying.local again.
# The Pi has no git; this is how code gets there. The venv and deployed copies
# live in ~/now-playing/ on the Pi.
set -euo pipefail
PI="${1:-viz}"
DEST="now-playing"
cd "$(dirname "$0")"

# Refuse to deploy into a LOCKED (overlayfs) field unit: scp would land on the
# tmpfs overlay upper, the restart would run the new code, and the next power
# cycle would silently revert to the old code with no error anywhere.
if ssh "${PI}" 'findmnt -no FSTYPE /' 2>/dev/null | grep -q '^overlay'; then
  echo "!! ${PI}'s root is a read-only overlay (locked field unit) — this deploy"
  echo "   would silently evaporate on the next reboot. Unlock first:"
  echo "       ./harden.sh ${PI} unlock    # then deploy, then: ./harden.sh ${PI} relock"
  exit 1
fi

echo "-> copying *.py + config + assets to ${PI}:~/${DEST}/"
ssh "${PI}" "mkdir -p ~/${DEST}/assets"
# Every non-test module ships, via glob: a hand-maintained list rots silently as
# modules are added (provision.sh's once did, leaving a fresh box in an
# ImportError crash-loop). A few never-imported extras (feed.py, touch_cal.py)
# riding along is the cheap price of never rotting.
scp -q $(ls *.py | grep -v '^test_') config.toml "${PI}:~/${DEST}/"
scp -q assets/wifi.png assets/wifi-off.png assets/eth.png "${PI}:~/${DEST}/assets/"

echo "-> restarting nowplaying.service (sudo on the Pi)"
ssh -t "${PI}" "sudo systemctl restart nowplaying && sleep 2 && systemctl --no-pager --lines=0 status nowplaying"

# Display 2 visualizer runs np_matrix.py as its own service; restart it too so a
# code push reaches the panel. Best-effort: not every box has the HUB75 panel /
# unit installed, so a missing unit is a no-op, never a deploy failure.
echo "-> restarting nowplaying-viz.service if ENABLED"
# Guard on is-enabled, not just installed: on the consolidated appliance viz is
# enabled (dsnoop shares the mic, so restarting is safe and picks up new render
# code); on a spare/decommissioned box it's disabled and a blind restart would
# wrongly start it (the historical viz-steals-the-mic incident on the old
# two-Pi rig). is-enabled does the right thing on both.
ssh "${PI}" "if systemctl is-enabled --quiet nowplaying-viz.service 2>/dev/null; then \
  sudo systemctl restart nowplaying-viz.service && echo '   viz restarted'; \
else echo '   (nowplaying-viz not enabled here; skipped — not the appliance box)'; fi"

echo "ok. live logs:  ssh ${PI} 'journalctl -u nowplaying -f'"
