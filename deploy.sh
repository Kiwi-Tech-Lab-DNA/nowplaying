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
scp -q np_progress.py np_setup.py np_display.py np_show.py np_splash.py np_idle.py np_pager.py np_silence.py np_change.py np_config.py np_store.py np_view.py np_album.py np_viz.py np_matrix.py recognizer.py nowplaying.py config.toml "${PI}:~/${DEST}/"
ssh "${PI}" "mkdir -p ~/${DEST}/assets"
scp -q assets/wifi.png assets/wifi-off.png assets/eth.png "${PI}:~/${DEST}/assets/"

echo "-> restarting nowplaying.service (sudo on the Pi)"
ssh -t "${PI}" "sudo systemctl restart nowplaying && sleep 2 && systemctl --no-pager --lines=0 status nowplaying"

echo "ok. live logs:  ssh ${PI} 'journalctl -u nowplaying -f'"
