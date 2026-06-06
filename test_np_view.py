"""Tests for the pure view-toggle logic (np_view)."""
import np_view as v


# ---- screen() picks the right card from (view, idle, has_track) ----

def test_cold_start_shows_now_placeholder():
    # no track yet, not idle → the NOW-PLAYING "Listening…" placeholder, whatever
    # the stale view flag says.
    assert v.screen(v.VIEW_NOW, idle=False, has_track=False) == v.VIEW_NOW
    assert v.screen(v.VIEW_RECENT, idle=False, has_track=False) == v.VIEW_NOW


def test_idle_always_recent():
    # stopped music forces the recently-played screen regardless of view.
    assert v.screen(v.VIEW_NOW, idle=True, has_track=True) == v.VIEW_RECENT
    assert v.screen(v.VIEW_RECENT, idle=True, has_track=False) == v.VIEW_RECENT


def test_playing_follows_view():
    assert v.screen(v.VIEW_NOW, idle=False, has_track=True) == v.VIEW_NOW
    assert v.screen(v.VIEW_RECENT, idle=False, has_track=True) == v.VIEW_RECENT


# ---- tab_action(): tapping a header tab selects that view ----

def test_tab_action_selects_the_tapped_view():
    assert v.tab_action("now") == v.VIEW_NOW
    assert v.tab_action("recent") == v.VIEW_RECENT


# ---- strip_action(): tapping the now-strip flips back to the full card ----

def test_strip_flips_back_to_now_when_strip_is_up():
    # the strip is only drawn on the recently-played screen during playback;
    # tapping it returns to the full NOW-PLAYING card.
    assert v.strip_action(v.VIEW_RECENT, idle=False, has_track=True) == v.VIEW_NOW


def test_strip_noop_when_no_strip():
    # anywhere the strip isn't drawn, a strip tap can't happen — and is a no-op.
    assert v.strip_action(v.VIEW_NOW, idle=False, has_track=True) == v.VIEW_NOW
    assert v.strip_action(v.VIEW_RECENT, idle=True, has_track=True) == v.VIEW_RECENT
    assert v.strip_action(v.VIEW_RECENT, idle=False, has_track=False) == v.VIEW_RECENT


# ---- shows_now_strip(): the compact strip replaces the pulse in one state only ----

def test_now_strip_only_on_recent_while_playing():
    assert v.shows_now_strip(v.VIEW_RECENT, idle=False, has_track=True) is True
    assert v.shows_now_strip(v.VIEW_NOW, idle=False, has_track=True) is False
    assert v.shows_now_strip(v.VIEW_RECENT, idle=True, has_track=True) is False
    assert v.shows_now_strip(v.VIEW_RECENT, idle=False, has_track=False) is False
