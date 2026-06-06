#!/usr/bin/env python3
"""Disk persistence for the idle-mode recent-plays ring, so the no-music mosaic
survives a reboot instead of starting empty.

State lands in the appliance's writable carve-out (`/data`, kept real under the
field overlay by `harden.sh`'s `recurse=0`), falling back to an XDG dir off the
Pi / before lockdown. A song's cover is written once as a small JPEG thumbnail
(content-keyed filename, write-if-absent), and a tiny atomic JSON manifest records
the newest-first order — keeping SD writes to one new thumbnail + one small file
per *new* song. Everything is best-effort: any IO error logs and no-ops, so a
read-only or absent layer can never crash or block the daemon.

Unlike np_idle (pure), this module does touch PIL + the filesystem, like
np_display — the ring's *logic* stays in np_idle; this only mirrors it to disk.
"""
import hashlib
import json
import os

from PIL import Image

import np_idle

THUMB_PX = 256          # cover thumbnail edge; mosaic cells are ~125px, so ample
MANIFEST = "recent.json"


def _candidates():
    """Writable-state dirs to try, best first. NP_STATE_DIR wins (dev/tests);
    then the persistent /data carve-out when it's actually mounted (the field
    appliance); then an XDG dir for an unlocked card / off-Pi previews."""
    env = os.environ.get("NP_STATE_DIR")
    if env:
        return [env]
    dirs = []
    if os.path.ismount("/data"):
        dirs.append("/data/now-playing")
    dirs.append(os.path.expanduser("~/.local/share/nowplaying"))
    return dirs


def state_dir():
    """First candidate we can create and write to, or None if none are usable."""
    for d in _candidates():
        try:
            os.makedirs(d, exist_ok=True)
            probe = os.path.join(d, ".wtest")
            with open(probe, "w"):
                pass
            os.remove(probe)
            return d
        except OSError:
            continue
    return None


def _key(info):
    raw = f"{info.get('title')}\x00{info.get('artist')}".encode("utf-8")
    return hashlib.sha1(raw).hexdigest()[:16]


def save_recent(recent, dirpath=None):
    """Mirror the newest-first `recent` ring to disk. Writes each cover thumbnail
    only if absent, rewrites the manifest atomically, and prunes orphaned covers.
    Returns True on success, False (after logging) on any IO error or no writable
    layer."""
    d = dirpath or state_dir()
    if not d:
        return False
    try:
        items, keep = [], set()
        for info, art in recent[:np_idle.RECENT_MAX]:
            if not info or art is None:
                continue
            fn = f"cover_{_key(info)}.jpg"
            path = os.path.join(d, fn)
            keep.add(fn)
            if not os.path.exists(path):
                thumb = art.convert("RGB").copy()
                thumb.thumbnail((THUMB_PX, THUMB_PX))
                thumb.save(path + ".tmp", "JPEG", quality=85)
                os.replace(path + ".tmp", path)
            items.append({"info": info, "cover": fn})
        tmp = os.path.join(d, MANIFEST + ".tmp")
        with open(tmp, "w") as f:
            json.dump({"version": 1, "items": items}, f)
        os.replace(tmp, os.path.join(d, MANIFEST))
        for name in os.listdir(d):                 # drop covers no longer cited
            if name.startswith("cover_") and name.endswith(".jpg") and name not in keep:
                try:
                    os.remove(os.path.join(d, name))
                except OSError:
                    pass
        return True
    except (OSError, ValueError) as e:
        print("recent save failed:", e)
        return False


def load_recent(dirpath=None):
    """Rebuild the `[(info, art), …]` ring from disk, newest-first. Skips any
    entry whose cover is missing or corrupt; returns [] if there's nothing saved
    or the layer is unreadable. Capped to RECENT_MAX."""
    d = dirpath or state_dir()
    if not d:
        return []
    try:
        with open(os.path.join(d, MANIFEST)) as f:
            data = json.load(f)
    except (OSError, ValueError):
        return []
    out = []
    for entry in (data.get("items") or [])[:np_idle.RECENT_MAX]:
        info, cover = entry.get("info"), entry.get("cover")
        if not info or not cover:
            continue
        try:
            art = Image.open(os.path.join(d, cover))
            art.load()
            art = art.convert("RGB")
        except (OSError, ValueError):
            continue
        out.append((info, art))
    return out
