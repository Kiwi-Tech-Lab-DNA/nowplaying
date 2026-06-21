#!/usr/bin/env python3
"""On-Pi now-playing appliance.

Loop: capture from the USB mic -> recognize (shazamio) -> render album art +
title/artist/album/year to the 5" panel. A background thread watches the touch
panel; tapping the RE-CHECK button forces an immediate re-identification.
"""
import io
import os
import queue
import subprocess
import threading
import time
import urllib.request

import evdev
from evdev import ecodes
from PIL import Image

import np_change
import np_config
import np_control
import np_display
import np_idle
import np_lyrics
import np_pager
import np_progress
import np_setup
import np_silence
import np_store
import np_view
import recognizer

POLL_SECONDS = 25       # fallback re-identify cadence when no duration is known
# Identify listen windows — see config.toml [identify]. Short first listen for the
# common easy case; a longer "listen harder" window for re-listens on a miss and
# for idle re-acquisition, so dense tracks that a 10s clip can't fingerprint still
# get caught. Defaults resolved at import; edit config.toml + redeploy to retune.
CAPTURE_SECONDS = np_config.get_int("identify", "capture_seconds", default=10)
LONG_CAPTURE_SECONDS = np_config.get_int("identify", "long_capture_seconds",
                                         default=18)
IDENTIFY_RETRIES = max(0, np_config.get_int("identify", "retries", default=1))
IDLE_AFTER = 3          # consecutive identify misses before the no-music screen
IDLE_POLL_SECONDS = 20  # re-identify cadence while idle, so resumed music is caught
DETAIL_DISMISS_SECONDS = 30  # auto-close the album-detail page if untouched, so
                             # the appliance always returns to its live loop
TICK_SECONDS = 1.0      # progress-bar redraw cadence between identifications
TRANSITION_BEAT = 0.5   # minimum time the "NEW TRACK…" beat shows before the card
                        # swaps to the new song, so an A→B change reads as a
                        # deliberate hand-off instead of an instant framebuffer cut
                        # (the album-art fetch usually fills most of this anyway)
MIN_REMAINING = 20      # never re-identify sooner than this (matches the web app)
POST_SONG_MARGIN = 2    # wait this long past a song's end before re-identifying
WAIT_CAP = 120          # never park the duration-aware wait longer than this, so a
                        # mid-song change (or stop) the change/silence probes miss
                        # is still caught within ~2 min regardless of song length.
                        # Backstop only — the spectral probe normally catches a
                        # real skip in ~6s; this just bounds the worst case at the
                        # cost of ~1 extra identify every 2 min on a long track.
SETUP_POLL_SECONDS = 1.5  # how often the OFFLINE setup screen re-checks for WiFi
CONNECTING_GRACE = 3    # keep showing "Connecting…" this many polls through a
                        # brief disconnected blip while comitup swaps AP→client
CONNECTED_DWELL = 2.5   # how long the "Connected!" confirmation holds on screen
NET_CHECK_SECONDS = 3   # while a song plays, re-check connectivity this often so
                        # a WiFi drop flips back to setup within seconds, not a
                        # whole song (the inner wait deadline can be minutes long)
OFFLINE_CONFIRM = 2     # require this many consecutive offline reads before
                        # flipping to setup, so a momentary blip doesn't flicker
PROBE_SECONDS = 20      # while a song plays, re-probe *real* internet reachability
                        # (the HTTP-204 check below) at most this often — much
                        # slower than the uplink-glyph refresh so a down probe's
                        # timeout can't stutter the animation every frame; it only
                        # drives the cosmetic glyph, so it has no urgency.
DOWN_CONFIRM = 2        # consecutive probe failures before the glyph shows "down"
                        # (mirrors OFFLINE_CONFIRM — one blip shouldn't flip it)
PROBE_TIMEOUT = 2       # a down probe blocks the loop at most this long, once per
                        # PROBE_SECONDS
# A generic HTTP-204 reachability endpoint (returns 204 No Content when the box
# can really reach the internet). Used ONLY to disambiguate NM's ambiguous
# 'limited' for the uplink glyph — never feeds online(), so a transient ISP blip
# degrades the glyph but never bounces a configured box to the setup QR.
PROBE_URL = os.environ.get("NP_PROBE_URL",
                           "https://connectivitycheck.gstatic.com/generate_204")

# Fallback AP name for the setup screen when the live hotspot SSID can't be read
# from NetworkManager (see get_ap_ssid). NP_AP_SSID also lets the setup card be
# previewed off the hotspot with a realistic name.
AP_SSID = os.environ.get("NP_AP_SSID", "Now Playing")

# Detection tuning — read from config.toml (same file on every device, no env;
# see np_config). Each falls back to the pure helper's own module default, so a
# missing/partial config still runs. Edit config.toml + redeploy to retune.
CHANGE_DELTA = np_config.get_float("detection", "change", "delta",
                                   default=np_change.CHANGE_DELTA)
CHANGE_NEEDED = max(1, np_config.get_int("detection", "change", "needed",
                                         default=np_change.CHANGE_NEEDED))
SILENCE_RMS = np_config.get_float("detection", "silence", "rms",
                                  default=np_silence.SILENCE_RMS)
SILENCE_HOLD_SECONDS = np_config.get_float("detection", "silence", "hold_seconds",
                                           default=np_silence.SILENCE_HOLD_SECONDS)
# Per-probe debug logging (off by default — ~1 line/3s/song). Flip in config's
# [debug] table to calibrate the thresholds above against real tracks in
# journalctl: watch RMS for the silence floor, spectral distance for the change
# delta (low through one song, jumping when you skip to another).
SILENCE_DEBUG = bool(np_config.get("debug", "silence", default=False))
CHANGE_DEBUG = bool(np_config.get("debug", "change", default=False))

# Touch events, posted by the touch thread and drained by the wait loop. Each item
# is a region/gesture name: "button" (always RE-CHECK, also the detail page's BACK),
# "tab_now"/"tab_recent" (select a header tab), "strip" (tap the now-playing strip
# → the playing album's detail page), "tile_<n>" (tap mosaic cell n → open that
# album's detail page, recently-played screen only), or "swipe_next"/"swipe_prev"
# (a horizontal drag → page the recently-played mosaic to older/newer covers). A
# queue (not a bare Event) so the loop can tell the events apart and wake promptly
# on any — a view/page change must re-render without re-identifying.
taps = queue.Queue()

# Newest-first [(info, art), …] of recognized tracks, for the idle mosaic. The
# only state the daemon keeps across identifies (in-memory; not reboot-survived).
recent = []

# Display 2 (LED visualizer) live controls. The daemon owns this state and is the
# sole writer; it hands changes to the separate visualizer process by writing the
# np_control file the viz polls. Seeded in main() from the persisted file (falling
# back to config.toml's [visualizer] defaults). `_viz_dir` is where the file lives
# (np_store's state dir). `_viz_open` gates touch routing while the controls page
# is up, so its own ‹/›/−/+ buttons aren't read as live-screen taps.
viz_control = None
_viz_dir = None
_viz_open = threading.Event()

# Knob-feedback toast. The physical knobs are read by the SEPARATE visualizer
# process (np_matrix.KnobReader), which has no way to reach Display 1 except the
# control file it already writes. `_viz_watch` notices those writes and raises a
# transient toast — {state, until} — that `paint()` overlays for TOAST_SECONDS.
# 0 disables the feature (the watcher never starts).
TOAST_SECONDS = np_config.get_float("visualizer", "knob_toast_seconds", default=20.0)
VIZ_WATCH_SECONDS = 0.25  # how often the watcher polls the control + nav files
# {state, until, axis, source}: the control state to overlay, when it expires, the
# axis the toast is about, and what raised it — "turn" (a knob turn, the dismissable
# case) or "toggle" (our own clock toggle, see _viz_watch). A *press* of the matching
# knob dismisses only a "turn" toast; a press during a "toggle" toast toggles again.
_toast = {"state": None, "until": 0.0, "axis": None, "source": None}

# The viz mode to return to when a mode-knob press toggles the clock OFF again — the
# mode that was showing when a press first switched Display 2 to the clock. Kept fresh
# as the last NON-clock mode the panel was in (seeded at boot, updated on every knob
# turn) so toggling back lands on a real visualization however the clock was reached.
_clock_return_mode = None


def _viz_defaults():
    """The control state to fall back to when no control file is saved yet: the
    config.toml [visualizer] values, normalized into range by np_control."""
    return np_control.clamp_state({
        "mode": np_config.get("visualizer", "mode", default=np_control.DEFAULTS["mode"]),
        "gain": np_config.get("visualizer", "gain", default=np_control.DEFAULTS["gain"]),
        "brightness": np_config.get("visualizer", "brightness",
                                    default=np_control.DEFAULTS["brightness"]),
    })


def _general():
    """(state, connectivity) from one `nmcli -t -f STATE,CONNECTIVITY g` read,
    ('', '') on error. CONNECTIVITY reports real internet reachability (STATE
    says 'connected' even on a captive/limited link); STATE distinguishes the
    'connecting' handoff so the panel can show a CONNECTING screen."""
    try:
        out = subprocess.run(["nmcli", "-t", "-f", "STATE,CONNECTIVITY", "g"],
                             capture_output=True, text=True, timeout=5)
        return np_setup.parse_general(out.stdout)
    except Exception as e:
        print("nmcli check failed:", e)
        return "", ""


def online():
    """True when the box should run the now-playing loop (vs the setup screen).

    NP_FORCE_SETUP pins it offline for previewing the setup card. Otherwise the
    decision is NM connectivity (see np_setup.is_online): 'full' is online; the
    common false-negative 'limited' is trusted only on a real client/ethernet
    uplink (not the comitup AP, which also reports 'limited'); else offline.
    """
    if np_setup.force_setup(os.environ):
        return False
    conn = _general()[1]
    if (conn or "").strip().lower() != "limited":
        return np_setup.is_online(conn, False, None)   # full / none / portal: decisive
    # 'limited' is ambiguous — look at the uplink shape to tell a working wifi
    # (NM mis-reporting) apart from the comitup hotspot.
    active = _nmcli(["-t", "-f", "NAME,TYPE,DEVICE", "connection", "show", "--active"])
    wifi = np_setup.ap_conn_from_nmcli(active)
    mode = _nmcli(["-g", "802-11-wireless.mode", "connection", "show", wifi]).strip() if wifi else None
    return np_setup.is_online(conn, np_setup.has_ethernet(active), mode)


def _nmcli(args):
    """Run an (always non-root) nmcli read and return stdout, '' on error."""
    try:
        out = subprocess.run(["nmcli", *args],
                             capture_output=True, text=True, timeout=5)
        return out.stdout
    except Exception as e:
        print("nmcli read failed:", e)
        return ""


def get_wifi_ssid():
    """SSID of the active 802-11-wireless connection, or None.

    In HOTSPOT that's the comitup AP (named NowPlaying-<nnn>-0000 but broadcasting
    the clean NowPlaying-<nnn> ssid — we read the ssid field, never the NAME);
    once joined it's the user's network. Returns None when no wireless connection
    is active (e.g. wired-only). All reads are non-root.
    """
    name = np_setup.ap_conn_from_nmcli(
        _nmcli(["-t", "-f", "NAME,TYPE,DEVICE", "connection", "show", "--active"]))
    if name:
        ssid = _nmcli(["-g", "802-11-wireless.ssid", "connection", "show", name]).strip()
        if ssid:
            return ssid
    return None


def net_kind():
    """Which uplink glyph the now-playing card should show: 'wifi', 'eth', or
    None. One non-root nmcli read of the active connections → has_ethernet / any
    active wifi → np_setup.net_icon (ethernet wins when both). Cheap enough to
    refresh on the existing NET_CHECK cadence; '' on nmcli error → None glyph."""
    active = _nmcli(["-t", "-f", "NAME,TYPE,DEVICE", "connection", "show", "--active"])
    wifi = np_setup.ap_conn_from_nmcli(active)
    mode = _nmcli(["-g", "802-11-wireless.mode", "connection", "show", wifi]).strip() if wifi else None
    has_wifi = np_setup.is_client_wifi(mode)   # the comitup AP (mode 'ap') is not an uplink
    return np_setup.net_icon(np_setup.has_ethernet(active), has_wifi)


def probe_204(url=PROBE_URL, timeout=PROBE_TIMEOUT):
    """True if the generic HTTP-204 endpoint confirms real internet reachability.

    A successful 204 means the box can actually reach the internet; any failure
    (timeout, DNS, connection refused, a non-204 captive-portal redirect) is a
    clean False so the caller can debounce. Never raises — like the glyph loader,
    it must never throw into the render loop. This drives the uplink glyph's
    'down' state only; it is deliberately NOT consulted by online()."""
    try:
        req = urllib.request.Request(url, headers={"User-Agent": "now-playing/1.0"})
        with urllib.request.urlopen(req, timeout=timeout) as r:
            return r.status == 204
    except Exception as e:
        print("reachability probe failed:", e)
        return False


def get_ap_ssid():
    """The setup QR's SSID: the active hotspot ssid, or the NP_AP_SSID/'Now
    Playing' fallback when the hotspot isn't up yet."""
    return get_wifi_ssid() or AP_SSID


def _dispatch_tap(x, y):
    """Route a tap at panel (x, y) to its zone's queue item — the zones are
    disjoint, so the first hit wins. A no-op when the tap lands outside every
    zone (bare mosaic gaps, dead margins)."""
    if np_display.in_button(x, y):
        taps.put("button")
    elif np_display.in_viz_button(x, y):       # bottom-left chip → Display 2 controls
        taps.put("viz")
    elif np_display.in_strip(x, y):
        taps.put("strip")
    else:
        tab = np_display.header_tab(x, y)       # 'now' | 'recent' | None
        if tab:
            taps.put("tab_" + tab)
        else:
            cell = np_display.mosaic_cell(x, y)  # 0..8, or None off-grid
            if cell is not None:
                taps.put(f"tile_{cell}")


def _swipe(down, up):
    """A page swipe ('swipe_next'/'swipe_prev') from a touch's down→up *panel*
    points, or None when the drag is really a tap. The delta is measured in CANVAS
    space (the user-facing axis, post-rotation) so a left/right drag on the visible
    portrait screen pages the mosaic regardless of how the panel is mounted."""
    cx0, cy0 = np_display.panel_to_canvas(*down)
    cx1, cy1 = np_display.panel_to_canvas(*up)
    direction = np_pager.gesture(cx1 - cx0, cy1 - cy0)
    return ("swipe_" + direction) if direction else None


def _find_touch_device():
    """The touchscreen, located by capability (EV_ABS with ABS_X/ABS_Y) rather
    than a fixed /dev/input/eventN. USB devices renumber the event nodes — the
    C-Media USB mic registers an HID keyboard and grabs event0, pushing the panel
    to event1 — so a hardcoded path silently binds to the wrong device and touch
    goes dead. Falls back to event0 if nothing advertises absolute axes."""
    for path in evdev.list_devices():
        try:
            dev = evdev.InputDevice(path)
        except Exception:
            continue
        abs_codes = [c if isinstance(c, int) else c[0]
                     for c in dev.capabilities().get(ecodes.EV_ABS, [])]
        if ecodes.ABS_X in abs_codes and ecodes.ABS_Y in abs_codes:
            print(f"touch: using {path} ({dev.name})")
            return dev
        dev.close()
    print("touch: no ABS device found; falling back to event0")
    return evdev.InputDevice("/dev/input/event0")


def touch_listener():
    # Outer retry loop: the touch panel can vanish mid-session (USB renumbering,
    # a cable blip) — read_loop() then raises OSError. Without the retry the
    # daemon thread would die silently and touch would stay dead until a service
    # restart (the process itself never crashes, so Restart=always can't help).
    while True:
        try:
            dev = _find_touch_device()
        except Exception as e:
            print("touch: no device:", e)
            time.sleep(5)
            continue
        x = y = None
        down = None                              # finger-down point (panel px)
        try:
            for ev in dev.read_loop():
                if ev.type == ecodes.EV_ABS:
                    if ev.code in (ecodes.ABS_X, ecodes.ABS_MT_POSITION_X):
                        x = ev.value
                    elif ev.code in (ecodes.ABS_Y, ecodes.ABS_MT_POSITION_Y):
                        y = ev.value
                elif ev.type == ecodes.EV_KEY and ev.code == ecodes.BTN_TOUCH:
                    if ev.value == 1:            # finger down: remember the start
                        down = (x, y) if x is not None and y is not None else None
                    elif ev.value == 0 and down is not None:  # finger up: swipe or tap?
                        up = (x, y) if x is not None and y is not None else down
                        if _viz_open.is_set():   # the Display 2 controls page owns the
                            action = np_display.viz_control_hit(*down)  # screen → its zones
                            if action:           # (swipes ignored while it's up)
                                taps.put("viz_" + action)
                        else:
                            swipe = _swipe(down, up)  # classify the whole drag on release,
                            if swipe:            # so a horizontal drag pages instead
                                taps.put(swipe)  # of opening whatever tile it began on
                            else:
                                _dispatch_tap(*down)
                        down = None
        except OSError as e:
            print("touch: device lost, re-acquiring:", e)
            time.sleep(2)


def _mtime(path):
    """The file's mtime, or None when it doesn't exist yet (no control file on a
    fresh box) — the watcher's change signal."""
    try:
        return os.stat(path).st_mtime
    except OSError:
        return None


def _active_toast():
    """The viz-control state to overlay as a knob-feedback toast right now, or None
    once it has lingered TOAST_SECONDS past the last knob turn (so the next ~1Hz
    repaint clears it)."""
    if _toast["state"] is not None and time.monotonic() < _toast["until"]:
        return _toast["state"]
    return None


def _changed_axis(prev, new):
    """Which control axis a write moved — the knob the user is adjusting — by
    diffing the prior and new state. mode/gain/brightness ARE the axis names, so a
    changed field is the axis. None when nothing changed (a no-op write)."""
    for axis in ("mode", "gain", "brightness"):
        if (prev or {}).get(axis) != (new or {}).get(axis):
            return axis
    return None


def _viz_watch():
    """Bridge the physical knobs (read by the SEPARATE visualizer process) to
    Display 1. Two back-channel files in the shared state dir:

    - viz_control.json — the daemon is the only OTHER writer, and only from the
      controls modal (_viz_open); a change while that modal is closed is a knob
      TURN. Raise the toast (and track which axis moved) and refresh the daemon's
      in-memory `viz_control` so opening the controls page later isn't stale.
    - viz_nav.json — a knob PRESS the viz process writes (KnobReader). The mode
      knob's press is overloaded: while a *mode* TURN toast is up (the user is
      actively turning mode) a press dismisses it early; otherwise a mode press
      TOGGLES the Clock face — on→remember the current mode and show the clock,
      off→restore that remembered mode (an easy "show me the time" and back, without
      spinning through the modes). A gain/brightness press only dismisses its own
      turn toast; any other press is ignored (reserved).

    Mirrors touch_listener: a tiny poll thread that wakes the main loop via `taps`."""
    global viz_control, _clock_return_mode
    d = _viz_dir or np_store.state_dir()
    path = os.path.join(d, np_control.CONTROL_FILE)
    nav_path = os.path.join(d, np_control.NAV_FILE)
    ledfx_path = os.path.join(d, np_control.LEDFX_TOAST_FILE)
    last = _mtime(path)
    nav_last = _mtime(nav_path)
    ledfx_last = _mtime(ledfx_path)
    prev = dict(viz_control or {})
    while True:
        time.sleep(VIZ_WATCH_SECONDS)
        # ---- a knob turn (control file changed) → toast ----
        mt = _mtime(path)
        if mt != last:
            last = mt
            new = np_control.load(d, viz_control)
            if _viz_open.is_set():
                prev = dict(new)          # our own modal writes — track, don't toast
            else:
                viz_control = new
                axis = _changed_axis(prev, new)
                prev = dict(new)
                if new.get("mode") != np_control.CLOCK_MODE:   # remember the last
                    _clock_return_mode = new["mode"]           # real viz mode to
                                                               # toggle back to
                _toast["state"] = new
                if axis:
                    _toast["axis"] = axis
                _toast["source"] = "turn"     # a press of this knob dismisses it
                _toast["until"] = time.monotonic() + TOAST_SECONDS
                taps.put("toast")         # wake the loop to paint the toast promptly
        # ---- a knob press (nav file changed) → dismiss, or jump to the clock ----
        nm = _mtime(nav_path)
        if nm != nav_last:
            nav_last = nm
            nav = np_control.load_nav(d)
            axis = nav.get("axis") if nav else None
            if axis and _active_toast() is not None and axis == _toast.get("axis") \
                    and _toast.get("source") == "turn":
                _toast["until"] = 0.0     # press of the just-TURNED knob → dismiss now
                taps.put("toast")         # repaint to clear it
            elif axis == "mode":
                # Mode press that isn't dismissing a turn toast → TOGGLE the clock.
                # On a viz mode: remember it and switch Display 2 to the clock. On
                # the clock: switch back to the remembered mode (the last real viz
                # mode, or MODE_DEFAULT if we have none). We write viz_control (the
                # viz process polls it) and raise our own "toggle" toast, then resync
                # last/prev so the turn-watcher above doesn't re-toast our own write.
                cur = np_control.clamp_state(viz_control)
                if cur["mode"] == np_control.CLOCK_MODE:
                    target = _clock_return_mode or np_control.DEFAULTS["mode"]
                    if target == np_control.CLOCK_MODE:       # guard a clock default
                        target = np_control.DEFAULTS["mode"]
                else:
                    _clock_return_mode = cur["mode"]
                    target = np_control.CLOCK_MODE
                viz_control = dict(cur, mode=target)
                np_control.save(d, viz_control)
                last = _mtime(path)
                prev = dict(viz_control)
                _toast["state"] = viz_control
                _toast["axis"] = "mode"
                _toast["source"] = "toggle"   # a following press toggles, not dismiss
                _toast["until"] = time.monotonic() + TOAST_SECONDS
                taps.put("toast")
        # ---- a LedFx knob turn (ledfx_knobs.py wrote its toast file) → toast ----
        # The HUB75 panel runs LedFx now, so its knobs are read by ledfx_knobs.py,
        # not the viz process; it drops a self-describing payload (look label +
        # brightness/gain) here on each turn. We just overlay it — there's no nav
        # back-channel (no press dismissal), so it auto-expires after TOAST_SECONDS.
        et = _mtime(ledfx_path)
        if et != ledfx_last:
            ledfx_last = et
            if not _viz_open.is_set():        # the touch controls page owns the toast
                payload = np_control.load_ledfx_toast(d)
                if payload:
                    _toast["state"] = payload
                    _toast["axis"] = payload.get("axis")
                    _toast["source"] = "turn"
                    _toast["until"] = time.monotonic() + TOAST_SECONDS
                    taps.put("toast")


def load_art(url):
    if not url:
        return None
    try:
        req = urllib.request.Request(url, headers={"User-Agent": "now-playing/1.0"})
        with urllib.request.urlopen(req, timeout=12) as r:
            return Image.open(io.BytesIO(r.read())).convert("RGB")
    except Exception as e:
        print("art load failed:", e)
        return None


def render(info, art, status=None, position=None, duration=None, net=None, toast=None):
    if info:
        np_display.show(info.get("title") or "Unknown", info.get("artist") or "",
                        album=info.get("album"), year=info.get("year"),
                        art=art, status=status, position=position, duration=duration,
                        net=net, toast=toast)
    else:
        np_display.show("Listening…", "tap RE-CHECK to identify",
                        art=None, status=status, net=net, toast=toast)


def _detail_screen(entry):
    """Modal album-detail page for one (info, art) entry: a larger cover + the
    album's tracklist (heard track highlighted), reachable by tapping a tile on the
    recently-played mosaic — or its now-playing strip, which opens the detail page
    for the album currently playing.

    Renders immediately for instant feedback, then fetches the tracklist (blocking
    but short + cached; None → the card's 'unavailable' note). Stays up until the
    BACK button (the bottom-button zone, posting 'button') is tapped or
    DETAIL_DISMISS_SECONDS pass untouched; tab/strip/other-tile taps are ignored.
    Identification is paused for its lifetime — the caller's loop is parked here —
    which is intended (the user is reading a tracklist, not listening)."""
    info, art = entry
    np_display.show_detail(info, art, None)        # instant feedback while we fetch
    tracks = recognizer.lookup_tracklist(
        info.get("apple_id"), info.get("artist"), info.get("title"))
    np_display.show_detail(info, art, tracks)
    deadline = time.monotonic() + DETAIL_DISMISS_SECONDS
    while True:
        left = deadline - time.monotonic()
        if left <= 0:
            return                                 # auto-dismiss back to the mosaic
        try:
            region = taps.get(timeout=left)
        except queue.Empty:
            return
        if region == "button":                     # '‹ BACK' → mosaic
            return
        # tab / strip / other tile taps are ignored; stay on the detail page


def _viz_controls_screen():
    """Modal Display 2 (LED visualizer) controls page, parked on like _detail_screen.

    Routes its own ‹/›/−/+ buttons to live mode / brightness / mic-sensitivity
    changes: each tap updates the daemon's in-memory `viz_control` and rewrites the
    np_control file the separate visualizer process polls (so the LED panel reacts
    within its poll interval, no redeploy). Dismiss is the bottom '‹ BACK' button
    (posted as 'viz_back') or DETAIL_DISMISS_SECONDS untouched; each adjustment
    resets that idle timer so it stays up while in use. `_viz_open` is held for the
    page's lifetime so touch_listener routes taps through np_display.viz_control_hit
    instead of the live-screen zones. Identification is paused meanwhile (the user
    is adjusting the panel, not listening) — intended, same as the detail page."""
    global viz_control
    _viz_open.set()
    try:
        np_display.show_viz_controls(viz_control)
        deadline = time.monotonic() + DETAIL_DISMISS_SECONDS
        while True:
            left = deadline - time.monotonic()
            if left <= 0:
                return                              # auto-dismiss back to the card
            try:
                region = taps.get(timeout=left)
            except queue.Empty:
                return
            if region == "viz_back":                # '‹ BACK' → card
                return
            if region.startswith("viz_"):
                action = region[len("viz_"):]
                if action in np_control.ACTIONS:
                    # reload-before-apply: another writer (the physical knobs, on
                    # a single-Pi build) may have changed the file since we loaded
                    # it — re-read so a touch tap can't clobber a knob turn with
                    # stale state. Shrinks the lost-update window to milliseconds.
                    viz_control = np_control.load(
                        _viz_dir or np_store.state_dir(), viz_control)
                    viz_control = np_control.apply_action(viz_control, action)
                    np_control.save(_viz_dir or np_store.state_dir(), viz_control)
                    np_display.show_viz_controls(viz_control)
                    deadline = time.monotonic() + DETAIL_DISMISS_SECONDS  # keep up while used
            # nothing else can arrive while _viz_open routes taps here
    finally:
        _viz_open.clear()


def setup_loop():
    """OFFLINE: show the join-me QR, flip to a 'Connecting…' card the moment the
    user submits creds (comitup leaves HOTSPOT), then hold a 'Connected!' beat
    once we're online — so onboarding gives feedback instead of a frozen QR."""
    ap_ssid = get_ap_ssid()
    print(f"offline → setup screen (AP {ap_ssid!r})")
    grace = 0
    while not online():
        state, conn = _general()
        phase = np_setup.nm_phase(conn, state)
        if phase == np_setup.PHASE_CONNECTING:
            grace = CONNECTING_GRACE
        elif grace > 0:
            grace -= 1
        if phase == np_setup.PHASE_CONNECTING or grace > 0:
            np_display.show_connecting()
        else:
            ap_ssid = get_ap_ssid()   # AP name may resolve a beat after boot
            np_display.show_setup(ap_ssid, status="WAITING FOR WIFI")
        time.sleep(SETUP_POLL_SECONDS)
    print("online → now-playing")
    np_display.show_connected(get_wifi_ssid())
    time.sleep(CONNECTED_DWELL)


def _write_lyrics_sync(info, pos):
    """Write Display 2's lyrics sync file for `info` at track position `pos`, using
    the BACKGROUND-fetched lyrics (recognizer.cached_lyrics — None until the LRCLIB
    fetch lands, so this never blocks). Returns the lyrics string written, so the
    caller can re-write once when lyrics arrive mid-song."""
    lrc = recognizer.cached_lyrics((info or {}).get("artist"), (info or {}).get("title"))
    np_lyrics.save_sync(_viz_dir or np_store.state_dir(),
                        np_lyrics.sync_payload(dict(info or {}, lyrics=lrc), pos,
                                               written=time.time()))
    return lrc


def now_playing_loop():
    """ONLINE: the identify→render loop. Returns when connectivity drops (moved
    house / changed password) so the top-level machine flips back to setup."""
    info, art = None, None
    pos = dur = 0.0
    playing = False
    idle = False
    view = np_view.VIEW_NOW   # the screen the user chose to look at; only matters
                              # while a track plays (idle forces RECENTLY-PLAYED)
    page = 0                  # which mosaic page the recently-played screen shows;
                              # swipes step it, a new track resets it to 0 (newest)
    misses = 0
    lyrics_sig = None          # the lyrics string last written to the sync file for
                               # the current track (None until the bg fetch lands)
    lyr_anchor = None          # the track position last written to the sync file…
    lyr_anchor_t = 0.0         # …and the monotonic instant it was true, so a late
                               # lyrics push can re-anchor without relying on `pos`
                               # (which doesn't advance for duration-less tracks)
    strikes = 0
    down_strikes = 0
    idle_quiet = False        # while idle, is the room currently silent? gates the
                              # Shazam poll (a quiet room has nothing to identify) and
                              # tracks the silent⇄audible edge for a single log line
    detail_shown = False      # an album page was opened during the last listen →
                              # that capture is stale, so the loop re-identifies
    silence_needed = np_silence.needed_samples(   # consecutive quiet probes = stop
        hold_seconds=SILENCE_HOLD_SECONDS)

    def still_online():
        """online() with debounce: one full read clears it; only OFFLINE_CONFIRM
        consecutive offline reads count as really gone (avoids blip flicker)."""
        nonlocal strikes
        if online():
            strikes = 0
            return True
        strikes += 1
        return strikes < OFFLINE_CONFIRM

    def reachable():
        """Debounced internet reachability for the uplink glyph ONLY — never
        online(), so a transient outage degrades the glyph but can't bounce a
        configured box to the setup QR. Probe ONLY on NM 'limited' (full /
        none / portal are already decisive); DOWN_CONFIRM consecutive failures
        confirm a 'down' glyph and any success (or a non-limited read) clears it.
        Synchronous, but called on the slow PROBE_SECONDS cadence with a short
        timeout, so an outage adds a brief stutter only every PROBE_SECONDS."""
        nonlocal down_strikes
        if not np_setup.should_probe(_general()[1]):
            down_strikes = 0
            return True
        if probe_204():
            down_strikes = 0
        else:
            down_strikes += 1
        return down_strikes < DOWN_CONFIRM

    def recent_entries():
        """The newest-first (info, art) entries backing the recently-played mosaic
        right now — the now-playing tile dropped when its strip is up. One source of
        truth that paint() pages over and tile/swipe taps resolve against, so the
        drawn tiles and the tap targets can never drift."""
        has_track = info is not None
        drop = info if np_view.shows_now_strip(view, idle, has_track) else None
        return np_idle.mosaic_entries(recent, drop)

    def paint(status=None):
        """The single render funnel: pick the screen from (view, idle, has-track)
        and draw it. NOW-PLAYING is the full card (or the cold-start 'Listening…'
        placeholder); RECENTLY-PLAYED is the mosaic, carrying either the breathing
        pulse or — when the user flipped here mid-song — a compact now-playing
        strip (tap it to flip back). The strip's track is dropped from the mosaic
        so its cover never shows twice. The mosaic shows one 9-cover `page` of the
        ring (swipe to page), with dots when there's more than one. `recent`, `net`,
        and the breath are read live each call so the screen stays fresh between
        identifies. `status` surfaces the LISTENING/NEW TRACK pill in the button
        footprint."""
        nonlocal page
        has_track = info is not None
        toast = _active_toast()
        if np_view.screen(view, idle, has_track) == np_view.VIEW_NOW:
            render(info, art, status=status,
                   position=pos if playing else None,
                   duration=dur if playing else None, net=net, toast=toast)
        else:
            now = ((info, art, pos if playing else None, dur if playing else None)
                   if np_view.shows_now_strip(view, idle, has_track) else None)
            entries = recent_entries()
            page = np_pager.clamp_page(page, len(entries))   # ring/strip may have shrunk it
            pages = np_pager.page_count(len(entries))
            arts = [a for _, a in np_pager.page_slice(entries, page)]
            np_display.show_idle(arts, level=np_idle.idle_level(time.monotonic()),
                                 net=net, status=status, now=now,
                                 page=page, pages=pages, toast=toast)

    def handle_tap(region):
        """Service one touch region/gesture against the current view; returns
        'recheck' when it's the RE-CHECK button (caller should re-identify now), else
        'view' (a tab/strip/tile tap or a page swipe, already handled here). Shared
        by the inter-identify wait AND the live-listen pump, so a tile/strip tap (or
        a swipe) lands the moment it's touched — even mid-capture — instead of
        waiting for the listen to finish. Sets `detail_shown` when it opens a modal
        so a stale post-modal capture can be dropped."""
        nonlocal view, detail_shown, page
        has_track = info is not None
        if region == "toast":                       # a knob turn raised a toast →
            return "view"                           # just repaint (paint reads _active_toast)
        if region == "viz":                         # chip → Display 2 controls (modal)
            detail_shown = True                     # parked the loop → drop the capture
            _viz_controls_screen()                  # this listen began alongside
            return "view"
        if region in ("tab_now", "tab_recent"):    # select a tab (re-renders)
            view = np_view.tab_action(region[4:])
            return "view"
        if region in ("swipe_next", "swipe_prev"):  # page the recently-played mosaic
            # only meaningful on the recently-played screen; a swipe on the full
            # card is a harmless no-op re-render.
            if np_view.screen(view, idle, has_track) == np_view.VIEW_RECENT:
                page = np_pager.step(page, region[6:], len(recent_entries()))
            return "view"
        if region == "strip":                       # now-strip → its tracklist
            # the strip stands in for the playing album (whose mosaic tile is
            # dropped while the strip is up), so this is the only way to reach that
            # album's detail page. Flipping back to the full card is the NOW tab.
            if np_view.shows_now_strip(view, idle, has_track):
                detail_shown = True
                _detail_screen((info, art))         # modal
            return "view"
        if region.startswith("tile_"):              # mosaic tile → album detail
            # resolve the tile against the SAME entries paint() drew, offset by the
            # current page (the now-playing tile is dropped during the strip,
            # shifting indices — recent_entries() owns that).
            if np_view.screen(view, idle, has_track) == np_view.VIEW_RECENT:
                entries = recent_entries()
                n = page * np_pager.PER_PAGE + int(region[5:])
                if n < len(entries):
                    detail_shown = True
                    _detail_screen(entries[n])      # modal
            return "view"
        if region == "button":
            return "recheck"                        # RE-CHECK → re-identify now
        # anything else is a stale item (e.g. a viz_* queued in the beat between a
        # modal returning and _viz_open clearing) — ignore it rather than burning
        # a spurious Shazam call on it.
        return "view"

    def listen(fn):
        """Run a blocking identify `fn` in a worker thread while keeping the UI
        live: animate the LISTENING screen and service taps until it finishes, so
        the mosaic never freezes during the ~Ns capture (the reported bug — a tile
        tap used to sit dead until 'listening' was done). Only the worker touches
        the mic, so there's no arecord contention. Returns fn()'s result; RE-CHECK
        taps are ignored (we're already listening)."""
        nonlocal detail_shown
        detail_shown = False
        result = {"new": None}
        def worker():
            try:
                result["new"] = fn()
            except Exception as e:
                print("identify error:", e)
                result["new"] = None
        t = threading.Thread(target=worker, daemon=True)
        t.start()
        while t.is_alive():
            paint(status="LISTENING…")              # animates the pulse/bar + pill
            try:
                region = taps.get(timeout=TICK_SECONDS)
            except queue.Empty:
                continue
            handle_tap(region)
        t.join()
        return result["new"]

    reach = reachable()
    net = np_setup.net_glyph(net_kind(), reach)
    while still_online():
        net = np_setup.net_glyph(net_kind(), reach)
        # ---- identify (runs in a worker; the UI stays live for taps) ----
        req_start = time.monotonic()
        if idle:
            # A truly silent room has nothing to recognize, so don't burn a Shazam
            # call into it — gate the network identify behind a cheap *local* mic
            # probe (the same np_silence machinery the wait loop uses). Below the
            # audible floor: skip the call, just keep probing cheaply until sound
            # returns. This is what stops an overnight-silent box from polling
            # Shazam every ~20s forever. Speech-safe: idle flips on recognition
            # *misses*, not silence, so a talking-head video (audible, non-music)
            # stays above the floor and keeps polling exactly as before — only a
            # genuinely quiet room pauses. An empty probe (mic read failed) counts
            # as audible so a flaky mic degrades to polling, never phantom-silence.
            pcm = recognizer.capture_pcm(np_silence.SILENCE_SAMPLE_SECONDS)
            quiet = bool(pcm) and np_silence.is_silence(
                np_silence.rms_s16le(pcm), floor=SILENCE_RMS)
            if quiet != idle_quiet:                # log only the silent⇄audible edge
                print("idle: room went silent → pausing Shazam polls until sound returns"
                      if quiet else "idle: sound is back → resuming identify")
                idle_quiet = quiet
            if quiet:
                detail_shown = False               # no capture ran → nothing stale
                new = None                         # treated as a miss; stays idle
            else:
                # re-acquiring from silence: one longer listen, so a dense track
                # that a short clip can't fingerprint is still caught — same poll
                # cadence as before, just a longer window (no extra Shazam calls).
                new = listen(lambda: recognizer.identify(LONG_CAPTURE_SECONDS))
        else:
            # short listen first (fast, common case); on a miss while audio is
            # playing, re-listen longer like the phone app does on hard tracks.
            new = listen(lambda: recognizer.identify_listening(
                CAPTURE_SECONDS, LONG_CAPTURE_SECONDS, IDENTIFY_RETRIES,
                SILENCE_RMS))
        if detail_shown:
            # the user opened an album page mid-listen; this capture may be many
            # seconds stale now → drop it and re-identify fresh next iteration.
            continue
        if new and new.get("title"):
            # were we showing an actual song card (vs idle/first play)? decides
            # whether the swap gets the brief "NEW TRACK…" hand-off beat below.
            was_showing_song = not idle and info is not None
            if idle:
                view = np_view.VIEW_NOW       # music resumed after a stop → snap
                                              # back to the full card for the new song
            misses, idle = 0, False           # music is back → leave idle
            idle_quiet = False                # reset the silent-room edge tracker
            changed = (new.get("title"), new.get("artist")) != \
                      ((info or {}).get("title"), (info or {}).get("artist"))
            if changed:
                # smooth the A→B swap: hold a "NEW TRACK…" beat on the old card
                # while the new art loads (the fetch fills most of the beat), so
                # the change reads as a hand-off, not an instant framebuffer cut.
                beat_start = None
                if was_showing_song:
                    render(info, art, status="NEW TRACK…",
                           position=pos if playing else None,
                           duration=dur if playing else None, net=net)
                    beat_start = time.monotonic()
                art = load_art(new.get("artwork"))
                info = new
                np_idle.remember(recent, info, art)   # feed the idle mosaic
                np_store.save_recent(recent)          # survive a reboot
                page = 0                              # newest album back on page 0
                print(f"now playing: {info.get('title')} - {info.get('artist')} "
                      f"(dur={new.get('duration')} off={new.get('offset')})")
                if beat_start is not None:             # keep the beat visible even
                    dwell = TRANSITION_BEAT - (time.monotonic() - beat_start)
                    if dwell > 0:                      # if the art loaded instantly
                        time.sleep(dwell)
            # (re-)sync the live progress estimate from this match. Elapsed time is
            # measured from the START of the successful capture window (the match
            # offset's reference point) — NOT from req_start, which predates any
            # failed short listen on the retry path and would run the bar (and the
            # lyrics) ~10-15s fast on every hard track.
            anchor = new.get("captured_at") or req_start
            dur = float(new.get("duration") or 0)
            off = new.get("offset")
            if dur and off is not None:
                pos = np_progress.live_position(off, dur, time.monotonic() - anchor)
                playing = True
            elif dur:
                if changed or not playing:
                    pos = 0.0             # new track, unknown position
                else:
                    # same track, just no offset this round — keep the live
                    # estimate (advanced across the listen) instead of snapping
                    # the bar back to 0:00 mid-song.
                    pos = np_progress.live_position(
                        pos, dur, time.monotonic() - req_start)
                playing = True
            else:
                playing = False               # no duration → no bar this round
            # Hand the synced lyrics + current track position to Display 2's lyrics
            # mode (a separate Pi, via the LAN sync). The match offset is the true
            # position at capture start, so we anchor on offset+elapsed regardless
            # of whether we have a duration; the panel re-anchors its own clock on
            # each fresh write, so its word timing can't drift over a long song.
            lyr_pos = (off + (time.monotonic() - anchor)) if off is not None \
                else (pos if playing else None)
            lyrics_sig = _write_lyrics_sync(new, lyr_pos)
            lyr_anchor, lyr_anchor_t = lyr_pos, time.monotonic()
        else:
            # ---- a miss: debounce a run of them into the no-music screen ----
            if playing and dur:
                # the bar otherwise loses the whole listen window (the wait loop
                # resets `last` below), falling further behind on every miss.
                pos = np_progress.live_position(pos, dur,
                                                time.monotonic() - req_start)
            misses += 1
            if not idle and misses >= IDLE_AFTER:
                idle, playing = True, False   # stop ticking the last song's bar
                page = 0                      # land the recent screen on newest

        # ---- how long until the next identify ----
        if idle:
            wait_total = IDLE_POLL_SECONDS
        elif playing and dur:
            wait_total = min(max(dur - pos, MIN_REMAINING) + POST_SONG_MARGIN,
                             WAIT_CAP)
        else:
            wait_total = POLL_SECONDS

        # ---- animate the bar until the deadline, a tap, a drop, or song end ----
        deadline = time.monotonic() + wait_total
        last = time.monotonic()
        next_net = last + NET_CHECK_SECONDS
        next_probe = last + PROBE_SECONDS
        next_silence = last + np_silence.SILENCE_CHECK_SECONDS
        next_lyrics = last + 2.0   # poll the bg lyrics fetch; push once it lands
        silent_runs = 0
        change_ref = None       # this song's spectral fingerprint (first probe)
        change_runs = 0         # consecutive probes that look like a different song
        while True:
            now = time.monotonic()
            if playing and dur:
                pos = np_progress.live_position(pos, dur, now - last)
            last = now
            paint()                           # redraw the current screen (animates
                                              # the bar / breathes the pulse)
            if info is not None and not idle and lyrics_sig is None \
                    and now >= next_lyrics:
                next_lyrics = now + 2.0        # bg lyrics fetch landed mid-song?
                lrc = recognizer.cached_lyrics(
                    (info or {}).get("artist"), (info or {}).get("title"))
                if lrc is not None:            # → push it to Display 2 once, now
                    # advance the last written anchor rather than reading `pos`
                    # (which is 0/stale for a track with no known duration).
                    cur = (lyr_anchor + (now - lyr_anchor_t)) \
                        if lyr_anchor is not None else None
                    lyrics_sig = _write_lyrics_sync(info, cur)
            if now >= next_probe:             # confirmed ISP outage? → 'down' glyph
                next_probe = now + PROBE_SECONDS
                reach = reachable()
                net = np_setup.net_glyph(net_kind(), reach)
            if now >= next_net:               # WiFi dropped mid-song? → setup screen
                next_net = now + NET_CHECK_SECONDS
                net = np_setup.net_glyph(net_kind(), reach)  # keep the glyph fresh
                if not still_online():
                    return
            # song actually stopped? sustained room silence breaks the long
            # duration wait early so the bar stops advancing on a dead song.
            # Only while a known-duration song is "playing" (the stale-card case);
            # speech isn't silent, so this never trips on a talking head — and
            # idle still flips on recognition misses below, never on silence.
            if playing and dur and not idle and now >= next_silence:
                next_silence = now + np_silence.SILENCE_CHECK_SECONDS
                pcm = recognizer.capture_pcm(np_silence.SILENCE_SAMPLE_SECONDS)
                if pcm:                       # empty = capture failed → skip, never
                    level = np_silence.rms_s16le(pcm)   # phantom-silence a live song
                    if SILENCE_DEBUG:
                        print(f"silence probe rms={level:.0f} "
                              f"(floor={SILENCE_RMS:.0f}, "
                              f"run {silent_runs}/{silence_needed})")
                    if np_silence.is_silence(level, floor=SILENCE_RMS):
                        silent_runs += 1
                        if silent_runs >= silence_needed:
                            print(f"silence (rms={level:.0f}) held "
                                  f"~{SILENCE_HOLD_SECONDS:.0f}s → re-identifying"
                                  f" '{(info or {}).get('title')}'")
                            playing = False   # stop ticking a stopped song's bar
                            misses = IDLE_AFTER - 1   # sustained silence already
                            break             # proved it stopped — one confirming
                                              # miss flips to idle (speech still 3)
                    else:
                        silent_runs = 0
                    # a different *song* mid-stream (no silent gap)? a jump in the
                    # audio's spectral shape vs this song's first probe breaks the
                    # long duration wait early, so an A→B crossfade swaps the card
                    # in ~seconds instead of after A's full remaining length. Same
                    # pcm as the silence probe — one mic read, two analyses. We
                    # only re-identify; identify itself decides if it's truly a new
                    # track (card swaps) or the same one (a harmless no-op that
                    # also re-syncs the bar), so a false fire costs one shazamio
                    # call and nothing visible.
                    feat = np_change.features(pcm)
                    if feat is not None:
                        if change_ref is None:
                            change_ref = feat
                        else:
                            dist = np_change.distance(change_ref, feat)
                            if CHANGE_DEBUG:
                                print(f"change probe dist={dist:.3f} "
                                      f"(delta={CHANGE_DELTA:.3f}, "
                                      f"run {change_runs}/{CHANGE_NEEDED})")
                            if np_change.is_change(dist, threshold=CHANGE_DELTA):
                                change_runs += 1
                                if change_runs >= CHANGE_NEEDED:
                                    print(f"audio shape changed (dist={dist:.2f})"
                                          f" → re-identifying "
                                          f"'{(info or {}).get('title')}'")
                                    break
                            else:
                                change_runs = 0
            left = deadline - time.monotonic()
            if left <= 0:
                break
            try:                              # sleep until the next tick or a tap
                region = taps.get(timeout=min(TICK_SECONDS, left))
            except queue.Empty:
                continue
            if handle_tap(region) == "recheck":   # button → re-identify now
                break
            # tab/strip/tile were serviced (view change or a modal) → keep waiting


def main():
    global viz_control, _viz_dir, _clock_return_mode
    recognizer.set_capture_gain()             # USB mic powers up muted; un-mute it
    _viz_dir = np_store.state_dir()           # where the LED-control file lives
    viz_control = np_control.load(_viz_dir, _viz_defaults())   # persisted, else config
    if viz_control.get("mode") != np_control.CLOCK_MODE:       # seed the clock-toggle
        _clock_return_mode = viz_control["mode"]               # return target
    threading.Thread(target=touch_listener, daemon=True).start()
    if TOAST_SECONDS > 0:                      # watch for physical-knob writes →
        threading.Thread(target=_viz_watch, daemon=True).start()   # Display 1 toast
    recent[:] = np_store.load_recent()        # repopulate the mosaic from last run
    print(f"now-playing daemon up ({len(recent)} recent covers restored); "
          f"viz controls: {viz_control}")
    while True:                               # OFFLINE ⇄ ONLINE
        if not online():
            setup_loop()                      # blocks until WiFi is up
        now_playing_loop()                    # returns if WiFi later drops


if __name__ == "__main__":
    main()
