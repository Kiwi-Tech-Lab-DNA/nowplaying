#!/usr/bin/env python3
"""On-Pi song recognition.

Capture a few seconds from the USB mic (BRIO) via ALSA `arecord`, recognize it
with shazamio (pure-Python Shazam), and return the same info dict shape as
songid.extract() — so np_display/np_show render it unchanged.
"""
import asyncio
import os
import subprocess
import tempfile
from pathlib import Path
from shazamio import Shazam

MIC = os.environ.get("NP_MIC", "plughw:CARD=BRIO,DEV=0")


def capture(seconds, path):
    subprocess.run(
        ["arecord", "-D", MIC, "-f", "S16_LE", "-r", "44100", "-c", "1",
         "-d", str(seconds), str(path)],
        capture_output=True, text=True, check=False,
    )


def apple_music_id(track):
    for action in ((track.get("hub") or {}).get("actions") or []):
        if action.get("type") == "applemusicplay" and action.get("id"):
            return str(action["id"])
    return None


def extract(track_json):
    """Pull title/artist/album/year/artwork out of a Shazam response."""
    track = (track_json or {}).get("track")
    if not track:
        return None
    images = track.get("images") or {}
    info = {
        "title": track.get("title"),
        "artist": track.get("subtitle"),
        "album": None,
        "year": None,
        "url": track.get("url"),
        "artwork": images.get("coverarthq") or images.get("coverart"),
        "apple_id": apple_music_id(track),
    }
    for section in track.get("sections", []):
        for md in section.get("metadata", []) or []:
            key = (md.get("title") or "").lower()
            if key == "album":
                info["album"] = md.get("text")
            elif key in ("released", "year"):
                info["year"] = md.get("text")
    return info


async def _recognize(path):
    sh = Shazam()
    if hasattr(sh, "recognize"):
        return await sh.recognize(str(path))
    return await sh.recognize_song(str(path))


def identify(seconds=8):
    with tempfile.TemporaryDirectory() as tmp:
        wav = Path(tmp) / "clip.wav"
        capture(seconds, wav)
        if not wav.exists() or wav.stat().st_size < 1000:
            return None
        return extract(asyncio.run(_recognize(wav)))


if __name__ == "__main__":
    import json
    import sys
    secs = int(sys.argv[1]) if len(sys.argv) > 1 else 8
    print(f"… listening on the BRIO for {secs}s", file=sys.stderr)
    info = identify(secs)
    print(json.dumps(info, indent=2, ensure_ascii=False) if info else "No match")
