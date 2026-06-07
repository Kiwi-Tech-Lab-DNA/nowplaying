#!/usr/bin/env python3
"""Pure helpers for the album-detail page: parse an iTunes lookup response into
an ordered tracklist, find the heard track, and pick the visible window when a
long album won't fit on screen.

Deliberately dependency-free (stdlib only, like np_progress / np_silence) so the
parse/index/window math is unit-testable on any machine. The HTTP that fetches
the JSON lives in recognizer (reusing its iTunes plumbing); the framebuffer that
draws the rows lives in np_display. This module is just the logic in between.

iTunes Lookup shape (https://itunes.apple.com/lookup?id=<collectionId>&entity=song):
a `results` list whose first entry is the collection and the rest are its tracks,
each a dict with wrapperType=="track", trackName, trackNumber, discNumber,
trackTimeMillis, trackId, collectionId.
"""


def _norm_title(text):
    """Lowercase, keep only alphanumerics — so 'Get Lucky' matches
    'Get Lucky (feat. Pharrell Williams)' as a prefix and punctuation/spacing
    differences between Shazam and iTunes titles don't block a match."""
    return "".join(c for c in (text or "").lower() if c.isalnum())


def parse_tracklist(lookup_json):
    """An iTunes collection lookup -> ordered list of track dicts, [] if none.

    Keeps only wrapperType=='track' results and sorts by (disc, track number) so
    multi-disc albums come out in play order regardless of the API's ordering.
    Each row is {"num", "disc", "title", "millis", "track_id"}; missing numbers
    sort as 0 and never raise.
    """
    results = (lookup_json or {}).get("results") or []
    tracks = []
    for r in results:
        if r.get("wrapperType") != "track":
            continue
        tracks.append({
            "num": r.get("trackNumber"),
            "disc": r.get("discNumber"),
            "title": r.get("trackName"),
            "millis": r.get("trackTimeMillis"),
            "track_id": r.get("trackId"),
        })
    tracks.sort(key=lambda t: ((t["disc"] or 1), (t["num"] or 0)))
    return tracks


def collection_id(lookup_json):
    """collectionId of the first result (a song or collection lookup both carry
    it), or None. Used to resolve a single song -> its album before fetching the
    full tracklist."""
    results = (lookup_json or {}).get("results") or []
    if not results:
        return None
    return results[0].get("collectionId")


def heard_index(tracks, heard_title, heard_track_id=None):
    """Index of the heard track in `tracks`, or None.

    Prefer an exact trackId match (the Shazam apple_id == iTunes trackId) so a
    'feat.' suffix or punctuation mismatch in the title can't miss; otherwise
    fall back to a normalized-title match, exact first then prefix-either-way
    (Shazam often drops the '(feat. …)' iTunes keeps).
    """
    if heard_track_id is not None:
        hid = str(heard_track_id)
        for i, t in enumerate(tracks):
            if t.get("track_id") is not None and str(t["track_id"]) == hid:
                return i
    want = _norm_title(heard_title)
    if not want:
        return None
    for i, t in enumerate(tracks):           # exact normalized match wins
        if _norm_title(t.get("title")) == want:
            return i
    for i, t in enumerate(tracks):           # then either-way prefix (feat. etc.)
        got = _norm_title(t.get("title"))
        if got and (got.startswith(want) or want.startswith(got)):
            return i
    return None


def heard_indices(tracks, heard):
    """The indices in `tracks` of every track the listener has heard off this
    album, sorted ascending. `heard` is an iterable of identity dicts shaped
    {'apple_id', 'title'} (the daemon accumulates one per distinct heard track);
    each is matched through heard_index (track_id first, then title), and the
    matches are de-duped — so the detail page highlights all heard tracks, not
    just the last one. Empty/None `heard` → []."""
    out = set()
    for h in (heard or []):
        i = heard_index(tracks, (h or {}).get("title"), (h or {}).get("apple_id"))
        if i is not None:
            out.add(i)
    return sorted(out)


def tracklist_window(n_tracks, heard_idx, max_rows):
    """Pick the visible slice of a tracklist that fits `max_rows` rows.

    Returns (start, end, more_after): the half-open row range to draw and the
    count of tracks hidden *after* it (for a '…+N more' line). When the whole
    list fits, that's the whole list and more_after==0. When it doesn't, the
    window slides down only as far as needed to keep the heard track visible
    (placing it on the last row), so the album's opening tracks stay on screen
    whenever possible; the shown track numbers make any skipped head obvious.
    """
    if max_rows <= 0 or n_tracks <= 0:
        return (0, 0, 0)
    if n_tracks <= max_rows:
        return (0, n_tracks, 0)
    start = 0
    if heard_idx is not None and heard_idx >= max_rows:
        start = min(heard_idx - max_rows + 1, n_tracks - max_rows)
        start = max(0, start)
    end = start + max_rows
    return (start, end, n_tracks - end)
