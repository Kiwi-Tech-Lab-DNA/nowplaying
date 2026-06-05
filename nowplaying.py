#!/usr/bin/env python3
"""On-Pi now-playing appliance.

Loop: capture from the USB mic -> recognize (shazamio) -> render album art +
title/artist/album/year to the 5" panel. A background thread watches the touch
panel; tapping the RE-CHECK button forces an immediate re-identification.
"""
import io
import threading
import urllib.request

import evdev
from evdev import ecodes
from PIL import Image

import np_display
import recognizer

POLL_SECONDS = 25       # auto re-identify cadence between songs
CAPTURE_SECONDS = 10    # mic capture window per identification

recheck = threading.Event()


def touch_listener():
    try:
        dev = evdev.InputDevice("/dev/input/event0")
    except Exception as e:
        print("touch: no device:", e)
        return
    x = y = None
    for ev in dev.read_loop():
        if ev.type == ecodes.EV_ABS:
            if ev.code in (ecodes.ABS_X, ecodes.ABS_MT_POSITION_X):
                x = ev.value
            elif ev.code in (ecodes.ABS_Y, ecodes.ABS_MT_POSITION_Y):
                y = ev.value
        elif ev.type == ecodes.EV_KEY and ev.code == ecodes.BTN_TOUCH and ev.value == 1:
            if x is not None and y is not None and np_display.in_button(x, y):
                recheck.set()


def load_art(url):
    if not url:
        return None
    try:
        req = urllib.request.Request(url, headers={"User-Agent": "now-playing/1.0"})
        with urllib.request.urlopen(req, timeout=12) as r:
            return Image.open(io.BytesIO(r.read())).convert("RGB")
    except Exception as e:
        print("art load failed:", e)
        return None


def render(info, art, status=None):
    if info:
        np_display.show(info.get("title") or "Unknown", info.get("artist") or "",
                        album=info.get("album"), year=info.get("year"),
                        art=art, status=status)
    else:
        np_display.show("Listening…", "tap RE-CHECK to identify",
                        art=None, status=status)


def main():
    threading.Thread(target=touch_listener, daemon=True).start()
    info, art = None, None
    manual = False
    print("now-playing daemon up")
    while True:
        render(info, art, status="LISTENING…" if (manual or info is None) else None)
        try:
            new = recognizer.identify(CAPTURE_SECONDS)
        except Exception as e:
            print("identify error:", e)
            new = None
        if new and new.get("title"):
            changed = (new.get("title"), new.get("artist")) != \
                      ((info or {}).get("title"), (info or {}).get("artist"))
            if changed:
                art = load_art(new.get("artwork"))
                info = new
                print(f"now playing: {info.get('title')} - {info.get('artist')}")
        render(info, art, status=None)
        manual = recheck.wait(timeout=POLL_SECONDS)
        recheck.clear()


if __name__ == "__main__":
    main()
