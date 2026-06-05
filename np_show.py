#!/usr/bin/env python3
"""Render a now-playing frame from a JSON track description on stdin.

JSON: {"title","artist","album","year","artwork"}  (artwork = url|path|null)
"""
import sys, json, io, urllib.request
from PIL import Image
import np_display

def load_art(src):
    if not src:
        return None
    try:
        if src.startswith(("http://", "https://")):
            req = urllib.request.Request(src, headers={"User-Agent": "now-playing/1.0"})
            with urllib.request.urlopen(req, timeout=12) as r:
                return Image.open(io.BytesIO(r.read()))
        return Image.open(src)
    except Exception as e:
        print(f"np_show: art load failed: {e}", file=sys.stderr)
        return None

def main():
    d = json.load(sys.stdin)
    np_display.show(d.get("title") or "Unknown", d.get("artist") or "",
                    album=d.get("album"), year=d.get("year"),
                    art=load_art(d.get("artwork")))
    print(f"np_show: rendered {d.get('title')!r} - {d.get('artist')!r}")

if __name__ == "__main__":
    main()
