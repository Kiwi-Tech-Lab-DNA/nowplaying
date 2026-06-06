#!/usr/bin/env bash
# Rasterize the status-bar SVG glyphs to transparent PNGs the panel can paste.
#
#   ./assets/render-icons.sh
#
# The PNGs (not the SVGs) are what np_display loads and ships to the Pi. They're
# committed so the appliance needs no SVG toolchain; re-run this only when an
# icon changes. Rendered as a black glyph on transparent — np_display re-tints
# it at runtime via the alpha channel, so the stroke colour here doesn't matter.
#
# Source glyphs: Lucide (https://lucide.dev), ISC licence.
#   wifi      -> lucide "wifi"
#   wifi-off  -> lucide "wifi-off"   (confirmed-outage variant of the wifi glyph)
#   eth       -> lucide "ethernet-port"
set -euo pipefail
cd "$(dirname "$0")"
SIZE="${1:-96}"   # square source size; np_display downscales to the display size

command -v rsvg-convert >/dev/null || { echo "need rsvg-convert (pkg: librsvg)"; exit 1; }
for name in wifi wifi-off eth; do
  rsvg-convert -w "$SIZE" -h "$SIZE" -b none "${name}.svg" -o "${name}.png"
  echo "rendered ${name}.png (${SIZE}x${SIZE})"
done
