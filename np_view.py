#!/usr/bin/env python3
"""Pure logic for the manual NOW-PLAYING ⇄ RECENTLY-PLAYED view toggle.

Dependency-free (no PIL/numpy/evdev), like np_progress / np_idle / np_setup, so
the decision of *what to draw and what a tap means* is unit-testable on any
machine and shared by the daemon (loop state) and np_display (which screen to
compose). The daemon owns one `view` flag — the user's chosen screen — while the
auto `idle` flag (a run of recognition misses) still says whether music is on.
This module reconciles the two:

- music stopped (idle)        → always the RECENTLY-PLAYED screen
- no track yet (cold start)   → the NOW-PLAYING "Listening…" placeholder
- a track is playing          → whichever screen the user last chose (`view`)

The header is a two-tab bar — NOW PLAYING (left) and RECENTLY PLAYED (right), the
active one drawn blue — and tapping a tab selects that view. On the recently-
played screen during playback a compact now-playing strip replaces the
"listening" pulse, and tapping that strip jumps back to the full card. The bottom
button is always RE-CHECK (re-identify), on every screen.
"""

VIEW_NOW = "now"        # the full now-playing card
VIEW_RECENT = "recent"  # the recently-played mosaic (+ optional now-playing strip)


def _playing(idle, has_track):
    """True when a real current track is screen-worthy: music isn't auto-idle and
    we actually have an identified song. The single predicate the tabs, the screen
    pick, and the now-strip all hinge on."""
    return (not idle) and has_track


def screen(view, idle, has_track):
    """Which screen to actually draw, reconciling the user's `view` with the auto
    state: stopped music forces RECENTLY-PLAYED; a cold start (no track) shows the
    NOW-PLAYING placeholder; only mid-playback does the user's `view` win."""
    if not _playing(idle, has_track):
        return VIEW_RECENT if idle else VIEW_NOW
    return view


def tab_action(tab):
    """New `view` after tapping a header tab. `tab` is 'now' or 'recent' and just
    selects that view directly. When music is stopped, screen() still forces
    RECENTLY-PLAYED, so a 'now' tap merely pre-selects the card for when music
    resumes — never an error."""
    return VIEW_NOW if tab == "now" else VIEW_RECENT


def strip_action(view, idle, has_track):
    """New `view` after a tap on the now-playing strip — flips back to the full
    card. The strip is only drawn (and only hittable) on the recently-played
    screen during playback, so anywhere else this is a no-op."""
    return VIEW_NOW if shows_now_strip(view, idle, has_track) else view


def shows_now_strip(view, idle, has_track):
    """True when the recently-played screen should carry the compact now-playing
    strip (and drop the 'listening' pulse): a track is playing but the user is
    looking at the recently-played view."""
    return _playing(idle, has_track) and view == VIEW_RECENT
