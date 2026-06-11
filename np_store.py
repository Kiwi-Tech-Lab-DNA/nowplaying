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


# Filesystems that live in RAM and so DON'T survive a reboot. A hardened field
# unit's /data is a real (ext4/f2fs) carve-out; but an unlocked dev box sometimes
# has a transient tmpfs mounted at /data, which holds the recent-plays manifest
# happily across service restarts (RAM persists) yet is wiped on the next cold
# boot — silently losing all album history. Trusting ismount() alone can't tell
# the two apart, so persistence checks the fstype and refuses an ephemeral one.
_EPHEMERAL_FSTYPES = {"tmpfs", "ramfs", "devtmpfs"}


def _fstype(path, mounts_text):
    """The filesystem type backing mountpoint `path` per /proc/mounts `mounts_text`,
    or None if `path` has no mount line. Pure (text in) so it's unit-testable. Last
    match wins — a later mount at the same point shadows an earlier one."""
    found = None
    for line in mounts_text.splitlines():
        parts = line.split()
        if len(parts) >= 3 and parts[1] == path:
            found = parts[2]
    return found


def _persistent_mount(path):
    """True only when `path` is a mountpoint backed by a real, reboot-surviving
    filesystem. A tmpfs/ramfs mount (the ephemeral dev-box /data) is explicitly
    rejected so we fall through to the XDG dir instead of losing history on the
    next power cycle. Unreadable /proc/mounts → not trusted (prefer the safe
    persistent fallback)."""
    if not os.path.ismount(path):
        return False
    try:
        with open("/proc/mounts") as f:
            ft = _fstype(path, f.read())
    except OSError:
        return False
    return ft is not None and ft not in _EPHEMERAL_FSTYPES


def _candidates():
    """Writable-state dirs to try, best first. NP_STATE_DIR wins (dev/tests);
    then the /data carve-out when it's a *persistent* mount (the hardened field
    appliance — never an ephemeral tmpfs, see _persistent_mount); then an XDG dir
    for an unlocked card / off-Pi previews."""
    env = os.environ.get("NP_STATE_DIR")
    if env:
        return [env]
    dirs = []
    if _persistent_mount("/data"):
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
            f.flush()
            os.fsync(f.fileno())   # survive the hard 5V power toggle: rename-
                                   # replace alone doesn't guarantee the data hit
                                   # disk on every fs (f2fs /data in particular)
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
