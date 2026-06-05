#!/usr/bin/env python3
"""Desktop bridge: identify the room's song with songid (BRIO mic) and push it
to the Pi's now-playing screen.

The recognizer runs here (the BRIO hears the analog hi-fi); the {title, artist,
artwork} is sent over SSH to the Pi, which downloads the cover and draws it on
the 5" panel. Once the Pi has its own USB mic, the same np_show.py runs there
directly and this bridge is no longer needed.

Usage:
  ./feed.py           # loop: identify continuously, push when the track changes
  ./feed.py --once    # single identification + push (good for a quick test)
"""
import sys
import json
import subprocess
import time

sys.path.insert(0, "/home/doug/Code/songid")
import songid  # noqa: E402  (reuse the recognizer: identify(), DEFAULT_MIC)

PI = "np"          # ssh alias for the Pi (see ~/.ssh/config)
SECONDS = 8        # capture window per identification


def push(info):
    """Send one track to the Pi for rendering."""
    payload = json.dumps({
        "title":   info.get("title"),
        "artist":  info.get("artist"),
        "artwork": info.get("artwork"),
    })
    r = subprocess.run(
        ["ssh", PI, "cd ~/now-playing && python3 np_show.py"],
        input=payload, text=True, capture_output=True,
    )
    msg = (r.stdout + r.stderr).strip()
    if msg:
        print(f"  -> pi: {msg}")


def main():
    once = "--once" in sys.argv
    source, label = songid.DEFAULT_MIC, "room mic"
    last = None
    print("Now-playing feed -> Pi. Ctrl-C to stop.\n")
    while True:
        info = songid.identify(source, SECONDS, label)
        if info and info.get("title"):
            key = (info.get("title"), info.get("artist"))
            if key != last:                 # only push when the track changes
                push(info)
                last = key
        if once:
            break
        time.sleep(2)


if __name__ == "__main__":
    main()
