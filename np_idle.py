#!/usr/bin/env python3
"""Pure helpers for the no-music "idle" screen.

Deliberately dependency-free (no PIL/numpy/evdev) — like np_progress and
np_setup — so the recent-plays ring buffer and the listening-pulse level can be
unit-tested on any machine, and shared by nowplaying (loop state) and np_display
(rendering the mosaic). The daemon flips to idle after a run of recognition
misses; this module owns the small bit of state that backs that screen.
"""
import math

RECENT_MAX = 10          # album covers kept for the 3x3 mosaic — one more than the
                         # 9 cells on purpose: when a track is playing its tile is
                         # pulled out to the now-playing strip, so the spare backfills
                         # the gap and the grid still shows a full 9 (np_display caps
                         # the draw at 9; mosaic_entries supplies up to 9 after the drop)
IDLE_BREATH_SECONDS = 3   # period of the "listening…" pulse, in seconds


def _album_key(info):
    """Identity for mosaic dedup: an album (per artist) when known, else the track
    itself. Album-keyed so several tracks off one record collapse to a single
    cover tile instead of repeating the same artwork; singles (no album) fall back
    to title so they still tile. Case/space-normalized."""
    artist = (info.get("artist") or "").strip().lower()
    album = (info.get("album") or "").strip().lower()
    if album:
        return ("album", artist, album)
    return ("track", artist, (info.get("title") or "").strip().lower())


def _heard_ident(info):
    """The minimal identity used to match a heard track against an album's
    tracklist later: its Apple id (== iTunes trackId) and title."""
    return {"apple_id": info.get("apple_id"), "title": info.get("title")}


def _same_heard(a, b):
    """Two heard identities are the same track: by Apple id when both have one,
    else by case/space-normalized title (so re-hearing one track doesn't pile up
    duplicates in the heard list)."""
    if a.get("apple_id") and b.get("apple_id"):
        return str(a["apple_id"]) == str(b["apple_id"])
    return (a.get("title") or "").strip().lower() == (b.get("title") or "").strip().lower()


def _add_heard(info, ident):
    """Record `ident` in `info`'s accumulated 'heard' list (de-duped). The list
    lives on the tile's representative info dict, so np_store persists it for free
    and the detail page can highlight every heard track off the album."""
    heard = info.setdefault("heard", [])
    if not any(_same_heard(h, ident) for h in heard):
        heard.append(ident)


def remember(recent, info, art, cap=RECENT_MAX):
    """Push a just-recognized (info, art) onto the newest-first `recent` ring.

    Mutates `recent` in place — the daemon keeps one module-level list, the only
    state it holds across identifies. No-ops on a missing info or a None cover
    (the placeholder render path) so the mosaic only ever holds real art. Dedups
    by album (see _album_key): a track from an album already in the ring moves
    that album's existing tile to the top rather than adding a duplicate cover
    (so a song spanning several identifies, or another track off the same record,
    never repeats the artwork). The moved tile keeps its first-seen (info, art) —
    so persisted covers don't churn — but every distinct heard track is recorded
    on that tile's 'heard' list (see _add_heard), so the album-detail page can
    highlight all of them, not just the first. A brand-new album inserts a tile;
    trims to `cap`.
    """
    if not info or art is None:
        return
    key = _album_key(info)
    ident = _heard_ident(info)
    for idx, (existing, _art) in enumerate(recent):
        if _album_key(existing) == key:
            _add_heard(existing, ident)             # note this track as heard
            if idx:
                recent.insert(0, recent.pop(idx))   # move existing tile to top
            return
    _add_heard(info, ident)
    recent.insert(0, (info, art))
    del recent[cap:]


def mosaic_entries(recent, info=None):
    """The newest-first (info, art) pairs that back the idle mosaic, in the exact
    order/length the tiles are drawn. When `info` is the now-playing track and it
    owns the newest tile (same album, by _album_key), drop that tile so the
    now-playing strip on the recently-played screen doesn't show the same cover
    twice. With no `info` the whole ring tiles. The daemon hit-tests a tapped tile
    against this list so tile N always maps to the album under it — sharing one
    source of truth with mosaic_arts (which is just the covers from here)."""
    if info and recent and _album_key(recent[0][0]) == _album_key(info):
        return recent[1:]
    return list(recent)


def mosaic_arts(recent, info=None):
    """Newest-first covers for the idle mosaic — the covers of mosaic_entries (see
    there for the now-playing-tile drop). np_display tiles these."""
    return [a for _, a in mosaic_entries(recent, info)]


def idle_level(now, period=IDLE_BREATH_SECONDS):
    """A 0..1 "breath" for the idle pulse: a sine of `period` seconds driven by a
    monotonic clock `now`. 0.5 at rest, swinging to 1.0 (quarter period) and 0.0
    (three-quarter). This is the Tier-1 synthetic animation; a future Tier-2
    (real mic RMS sampled between identifies) feeds this same 0..1 contract, so
    the render path never changes — only what produces `level` does.
    """
    return 0.5 + 0.5 * math.sin(now * 2 * math.pi / period)
