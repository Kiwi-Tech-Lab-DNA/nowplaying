#!/usr/bin/env bash
# Flash a built env to Board 1 over the USB-Serial/JTAG port WITHOUT auto-reset.
# Auto-reset (DTR/RTS -> EN/IO0) doesn't work on this board's native "USB" port,
# so: put the board in download mode first (hold BOOT, tap RST, release BOOT),
# run this, then tap RST to boot the freshly-flashed app.
#
# Usage: ./flash.sh [panel|mic] [port]
set -euo pipefail
ENV="${1:-panel}"
PORT="${2:-$(ls /dev/ttyACM* 2>/dev/null | head -1)}"
ESPTOOL="$HOME/.local/bin/esptool"
BUILD=".pio/build/$ENV"
BOOT_APP0="$HOME/.platformio/packages/framework-arduinoespressif32/tools/partitions/boot_app0.bin"

cd "$(dirname "$0")"
echo "Flashing env=$ENV to port=$PORT"
"$ESPTOOL" --chip esp32s3 --port "$PORT" --baud 921600 \
  --before no-reset --after no-reset \
  write-flash -z --flash-size 16MB \
  0x0     "$BUILD/bootloader.bin" \
  0x8000  "$BUILD/partitions.bin" \
  0xe000  "$BOOT_APP0" \
  0x10000 "$BUILD/firmware.bin"
echo
echo ">>> Flash done. Tap the RST button on Board 1 to boot the app. <<<"
