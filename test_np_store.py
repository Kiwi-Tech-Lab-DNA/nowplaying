#!/usr/bin/env python3
"""Tests for np_store: disk persistence of the idle-mode recent-plays ring.

Needs PIL (covers are real JPEG thumbnails) but not the Pi. Each test uses its
own temp dir passed straight to save_recent/load_recent, so nothing touches the
real state layer; the state_dir() resolution is exercised separately via env.
"""
import os
import tempfile

try:
    from PIL import Image
except ImportError:          # a PIL-less host: skip THIS module, don't abort the
    import pytest            # whole pytest collection (which would lose every
    pytest.skip("Pillow not installed", allow_module_level=True)  # pure test too)

import np_idle
import np_store as s


def _info(title, artist="A"):
    # distinct album per title so np_idle.remember (album-keyed) doesn't collapse
    # these into one tile — these tests exercise persistence, not dedup.
    return {"title": title, "artist": artist, "album": f"Album {title}", "year": 2020}


def _art(color=(200, 30, 30), size=(600, 600)):
    return Image.new("RGB", size, color)


def _tmp():
    return tempfile.mkdtemp(prefix="npstore-")


def test_roundtrip_preserves_order_and_info():
    d = _tmp()
    recent = []
    np_idle.remember(recent, _info("One"), _art())
    np_idle.remember(recent, _info("Two"), _art((30, 200, 30)))
    assert s.save_recent(recent, d) is True
    loaded = s.load_recent(d)
    assert [r[0]["title"] for r in loaded] == ["Two", "One"]
    assert loaded[0][0]["album"] == "Album Two" and loaded[0][0]["year"] == 2020


def test_loaded_art_is_usable_rgb_image():
    d = _tmp()
    s.save_recent([(_info("X"), _art(size=(640, 640)))], d)
    (info, art), = s.load_recent(d)
    assert isinstance(art, Image.Image) and art.mode == "RGB"
    assert max(art.size) <= s.THUMB_PX            # downscaled to a thumbnail


def test_skips_missing_info_or_art_on_save():
    d = _tmp()
    s.save_recent([(None, _art()), (_info("Real"), None)], d)
    assert s.load_recent(d) == []


def test_caps_to_recent_max():
    d = _tmp()
    recent = [(_info(f"t{n}"), _art()) for n in range(np_idle.RECENT_MAX + 6)]
    s.save_recent(recent, d)
    assert len(s.load_recent(d)) == np_idle.RECENT_MAX


def test_missing_manifest_loads_empty():
    assert s.load_recent(_tmp()) == []


def test_corrupt_cover_is_skipped_not_fatal():
    d = _tmp()
    s.save_recent([(_info("Good"), _art()), (_info("Bad"), _art((0, 0, 255)))], d)
    bad = os.path.join(d, f"cover_{s._key(_info('Bad'))}.jpg")
    with open(bad, "wb") as f:
        f.write(b"not a jpeg")
    loaded = s.load_recent(d)
    assert [r[0]["title"] for r in loaded] == ["Good"]


def test_orphan_covers_are_pruned():
    d = _tmp()
    s.save_recent([(_info("A"), _art()), (_info("B"), _art((0, 255, 0)))], d)
    s.save_recent([(_info("A"), _art())], d)      # B dropped from the ring
    covers = [n for n in os.listdir(d) if n.startswith("cover_")]
    assert covers == [f"cover_{s._key(_info('A'))}.jpg"]


def test_existing_cover_not_rewritten():
    d = _tmp()
    s.save_recent([(_info("Keep"), _art())], d)
    cover = os.path.join(d, f"cover_{s._key(_info('Keep'))}.jpg")
    Image.new("RGB", (8, 8), (1, 2, 3)).save(cover, "JPEG")   # stand-in marker
    marker_size = os.path.getsize(cover)
    s.save_recent([(_info("Keep"), _art())], d)   # same key -> must not clobber
    assert os.path.getsize(cover) == marker_size


def test_fstype_reads_mountpoint_fstype():
    mounts = ("/dev/root / ext4 rw,relatime 0 0\n"
              "tmpfs /data tmpfs rw,nosuid 0 0\n"
              "/dev/mmcblk0p2 /mnt/store ext4 rw 0 0\n")
    assert s._fstype("/data", mounts) == "tmpfs"
    assert s._fstype("/mnt/store", mounts) == "ext4"
    assert s._fstype("/nope", mounts) is None       # not a mountpoint line


def test_fstype_last_match_wins():
    # a later mount at the same point shadows the earlier one
    mounts = "x /data tmpfs rw 0 0\ny /data ext4 rw 0 0\n"
    assert s._fstype("/data", mounts) == "ext4"


def test_persistent_mount_rejects_tmpfs():
    # tmpfs /data must NOT be trusted (it's wiped on reboot) — this is the bug that
    # lost the album history. Stub the IO so the pure decision is what's tested.
    real_ismount, real_open = os.path.ismount, open
    os.path.ismount = lambda p: p == "/data"
    import builtins
    def fake_open(path, *a, **k):
        if path == "/proc/mounts":
            import io
            return io.StringIO("tmpfs /data tmpfs rw 0 0\n")
        return real_open(path, *a, **k)
    builtins.open = fake_open
    try:
        assert s._persistent_mount("/data") is False     # tmpfs → rejected
        assert s._persistent_mount("/notmounted") is False
    finally:
        os.path.ismount, builtins.open = real_ismount, real_open


def test_persistent_mount_accepts_real_fs():
    real_ismount, real_open = os.path.ismount, open
    os.path.ismount = lambda p: p == "/data"
    import builtins
    def fake_open(path, *a, **k):
        if path == "/proc/mounts":
            import io
            return io.StringIO("/dev/mmcblk0p3 /data ext4 rw 0 0\n")
        return real_open(path, *a, **k)
    builtins.open = fake_open
    try:
        assert s._persistent_mount("/data") is True       # ext4 → trusted
    finally:
        os.path.ismount, builtins.open = real_ismount, real_open


def test_state_dir_honors_env_override():
    d = _tmp()
    old = os.environ.get("NP_STATE_DIR")
    os.environ["NP_STATE_DIR"] = d
    try:
        assert s.state_dir() == d
    finally:
        if old is None:
            del os.environ["NP_STATE_DIR"]
        else:
            os.environ["NP_STATE_DIR"] = old


if __name__ == "__main__":
    import sys
    fns = [v for k, v in sorted(globals().items()) if k.startswith("test_")]
    failed = 0
    for fn in fns:
        try:
            fn()
            print(f"  ok  {fn.__name__}")
        except AssertionError as e:
            failed += 1
            print(f"FAIL  {fn.__name__}: {e}")
    print(f"\n{len(fns) - failed}/{len(fns)} passed")
    sys.exit(1 if failed else 0)
