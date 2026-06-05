#!/usr/bin/env bash
# Boot prep for the now-playing appliance.
#
# Stop the Linux text console (fbcon) from drawing its cursor / kernel messages
# onto the framebuffer that our UI owns, and keep the panel always-on.
set -u

# Unbind fbcon from the framebuffer (the "frame buffer device" vtconsole).
for v in /sys/class/vtconsole/vtcon*; do
    if grep -q "frame buffer device" "$v/name" 2>/dev/null; then
        echo 0 > "$v/bind" 2>/dev/null || true
    fi
done

# Disable console blanking where the knob is writable (always-on display).
echo 0 > /sys/module/kernel/parameters/consoleblank 2>/dev/null || true

exit 0
