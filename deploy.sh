#!/usr/bin/env bash
# Push the now-playing Python code to the Pi and restart the service.
#
#   ./deploy.sh [ssh-host]      # default host: np  (see ~/.ssh/config)
#
# The Pi has no git; this is how code gets there. The venv and deployed copies
# live in ~/now-playing/ on the Pi.
set -euo pipefail
PI="${1:-np}"
DEST="now-playing"
cd "$(dirname "$0")"

echo "-> copying *.py + config + assets to ${PI}:~/${DEST}/"
scp -q np_progress.py np_setup.py np_display.py np_show.py np_splash.py np_idle.py np_pager.py np_silence.py np_change.py np_config.py np_control.py np_store.py np_view.py np_album.py np_viz.py np_matrix.py np_clock.py np_lyrics.py recognizer.py nowplaying.py config.toml "${PI}:~/${DEST}/"
ssh "${PI}" "mkdir -p ~/${DEST}/assets"
scp -q assets/wifi.png assets/wifi-off.png assets/eth.png "${PI}:~/${DEST}/assets/"

echo "-> restarting nowplaying.service (sudo on the Pi)"
ssh -t "${PI}" "sudo systemctl restart nowplaying && sleep 2 && systemctl --no-pager --lines=0 status nowplaying"

# Display 2 visualizer runs np_matrix.py as its own service; restart it too so a
# code push reaches the panel. Best-effort: not every box has the HUB75 panel /
# unit installed, so a missing unit is a no-op, never a deploy failure.
echo "-> restarting nowplaying-viz.service if ENABLED"
# Guard on is-enabled, not just installed: on the two-Pi rig the visualizer lives
# on the panel Pi (updated via provision-viz.sh) and the main Pi's nowplaying-viz
# is installed-but-DISABLED. A blind `restart` would START it there and grab the
# single-client BRIO mic, starving the recognizer (see the viz-on-main-pi-starves-
# mic incident). So only restart where viz is actually enabled — i.e. a single-Pi
# build, where it shares the mic via dsnoop and SHOULD pick up new render code.
ssh "${PI}" "if systemctl is-enabled --quiet nowplaying-viz.service 2>/dev/null; then \
  sudo systemctl restart nowplaying-viz.service && echo '   viz restarted'; \
else echo '   (nowplaying-viz not enabled here; skipped — viz runs on the panel Pi)'; fi"

echo "ok. live logs:  ssh ${PI} 'journalctl -u nowplaying -f'"
