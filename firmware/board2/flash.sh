#!/usr/bin/env bash
# Build + flash Board 2 (ESP32-8048S050C). The CH343 UART jack has auto-reset,
# so a plain `pio run -t upload` works with no BOOT/RST button dance.
# Usage: ./flash.sh [port]
set -euo pipefail
PORT="${1:-$(ls /dev/ttyACM* 2>/dev/null | head -1)}"
cd "$(dirname "$0")"
echo "Building + flashing env=board2 to port=${PORT}"
pio run -e board2 -t upload --upload-port "$PORT"
echo
echo ">>> Done. Run: pio device monitor -b 115200 -p ${PORT}"
