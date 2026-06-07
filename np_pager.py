#!/usr/bin/env python3
"""Pure paging + swipe-gesture logic for the recently-played mosaic.

Dependency-free (no PIL/numpy/evdev), like np_idle / np_view / np_progress, so the
"which page of covers, and did that touch mean a swipe or a tap" decisions are
unit-testable on any machine and shared by the daemon (page state + touch dispatch)
and np_display (drawing the page + its dots).

The recently-played screen tiles covers nine-at-a-time (a 3x3 grid). Once the box
has remembered more albums than fit one grid, the user swipes the grid left/right
to page through them. This module windows np_idle's newest-first entries into pages
and classifies a touch's start->end delta into a swipe direction (or a tap). It's
all plain arithmetic over a count and a canvas-space delta — np_idle owns the ring,
np_display owns the pixels, this owns the paging math between them.
"""

PER_PAGE = 9          # covers per mosaic page (the 3x3 grid; == np_display MOSAIC_COLS**2)
SWIPE_MIN_DX = 60     # min horizontal travel (CANVAS px) for a drag to count as a page
                      # swipe instead of a tap; below this (or mostly-vertical) it's a tap


def page_count(n, per_page=PER_PAGE):
    """How many pages `n` entries fill — at least 1 (an empty ring still has a
    page 0 to draw its 'no music yet' placeholder on)."""
    if n <= 0:
        return 1
    return (n + per_page - 1) // per_page


def clamp_page(page, n, per_page=PER_PAGE):
    """`page` forced into [0, page_count-1]. The ring shrinks (covers pruned at the
    cap) or the now-strip tile-drop changes the count between renders, so the held
    page index is re-clamped each draw rather than tracked exactly."""
    return max(0, min(page, page_count(n, per_page) - 1))


def page_slice(items, page, per_page=PER_PAGE):
    """The sublist of `items` on `page` (clamped first). Newest-first in, so page 0
    is the most-recent `per_page`. A short/empty tail just yields fewer (or no)
    items, which np_display tiles into the front of the grid."""
    p = clamp_page(page, len(items), per_page)
    return items[p * per_page:(p + 1) * per_page]


def step(page, direction, n, per_page=PER_PAGE):
    """New clamped page after a 'next'/'prev' swipe over `n` entries. 'next' goes
    one page older (the swipe-left direction), 'prev' one page newer; both clamp at
    the ends, so swiping past the last/first page is a harmless no-op."""
    delta = 1 if direction == "next" else -1
    return clamp_page(page + delta, n, per_page)


def gesture(dx, dy, min_dx=SWIPE_MIN_DX):
    """Classify a touch's start->end CANVAS-space delta: 'next' (swiped left, dx<0 →
    older covers), 'prev' (swiped right, dx>0 → newer), or None (a tap — too little
    horizontal travel, or mostly vertical). Horizontal must dominate, so a sloppy
    vertical drag never pages."""
    if abs(dx) >= min_dx and abs(dx) >= abs(dy):
        return "next" if dx < 0 else "prev"
    return None
