#!/usr/bin/env python3
"""Now-playing framebuffer display: portrait album-art card + re-check button.

Library:  np_display.show(title, artist, album=, year=, art=PILImage, status=)
Touch:    np_display.in_button / in_strip (panel_x, panel_y) -> bool; header_tab -> 'now'|'recent'|None  (panel 800x480)
Run:      python3 np_display.py ["Title"] ["Artist"]
Rotate:   NP_ROTATE=90 (default, CW) or 270 (CCW) to match the physical mount.
"""
import mmap
import os, sys, hashlib
import time
import numpy as np
from PIL import Image, ImageDraw, ImageFont

import np_album
import np_control
import np_pager
import np_progress
import np_setup
import np_viz

FB = "/dev/fb0"
PANEL_W, PANEL_H = 800, 480
ROTATE = int(os.environ.get("NP_ROTATE", "90"))
CANVAS_W, CANVAS_H = PANEL_H, PANEL_W            # portrait design canvas 480x800
FONT_DIR = os.environ.get("NP_FONT_DIR", "/usr/share/fonts/truetype/dejavu")
# Status glyphs (wifi/eth) live alongside the code; deploy.sh/provision.sh ship
# the assets/ dir next to the .py files. NP_ICON_DIR overrides for off-Pi previews.
ICON_DIR = os.environ.get("NP_ICON_DIR",
                          os.path.join(os.path.dirname(os.path.abspath(__file__)), "assets"))
NET_ICON_H = 28                                  # uplink glyph display height, CANVAS px
NET_ICON_FILL = (150, 150, 150)                  # tint (slightly brighter than the label)
NET_ICON_DOWN_FILL = (90, 90, 90)                # dimmer tint for a confirmed outage
                                                 # ('-off' glyph): slash shape + dim
PROGRESS_Y = 676                                 # progress row top, CANVAS coords
BUTTON = (80, 712, 400, 772)                     # bottom button, CANVAS coords
VIZ_BUTTON = (8, 712, 74, 772)                   # bottom-left chip → the Display 2
                                                 # (LED visualizer) controls page.
                                                 # Disjoint from BUTTON (x>=80), the
                                                 # net corner (right), the now-strip
                                                 # and mosaic (higher up).
# Controls-page touch zones (CANVAS coords). Big (~88px) targets either side of a
# centered readout; BACK reuses the bottom BUTTON. viz_control_hit maps them to the
# np_control action names; compose_viz_controls draws them.
VIZ_MODE_PREV   = (40, 176, 104, 268)        # narrower than the −/+ steppers so the
VIZ_MODE_NEXT   = (376, 176, 440, 268)        # mode name has room between the arrows
VIZ_BRIGHT_DOWN = (40, 346, 128, 438)
VIZ_BRIGHT_UP   = (352, 346, 440, 438)
VIZ_GAIN_DOWN   = (40, 516, 128, 608)
VIZ_GAIN_UP     = (352, 516, 440, 608)
# Knob-feedback toast (CANVAS coords). A transient banner raised on the live card
# when a *physical knob* moves Display 2's mode/brightness/gain — the panel is its
# own display, so the now-playing screen is the only place that feedback can show.
# Deliberately kept ABOVE both animated bands (_PULSE_BAND 566, _PROGRESS_BAND 672)
# so it bakes into the cached canvas and the ~1Hz band-patch tick never clobbers it
# — and a knob turn costs no per-tick full recompose that would disturb Display 2's
# HUB75 refresh through the shared L2 (see docs/flicker-single-pi-investigation.md).
TOAST_MARGIN = 24
TOAST_TOP, TOAST_BOTTOM = 84, 248
HEADER_H = 68                                    # header tab-bar height; a tap in
                                                 # this top strip selects the NOW
                                                 # PLAYING (left) or RECENTLY
                                                 # PLAYED (right) tab — see header_tab
TAB_ACTIVE = (150, 170, 205)                     # blue (matches the progress bar):
                                                 # the tab/screen you're looking at
TAB_INACTIVE = (110, 110, 110)                   # dim grey: the other tab

def font(name, size):
    return ImageFont.truetype(os.path.join(FONT_DIR, name), size)

_icon_cache = {}

def net_icon_img(net):
    """The uplink status glyph for `net`, tinted and scaled to NET_ICON_H, cached.

    `net` is 'wifi'|'eth' for a healthy uplink, or 'wifi-off'|'eth-off' for a
    confirmed internet outage (drawn dimmer — NET_ICON_DOWN_FILL — and with the
    slashed asset where one exists). An '-off' key prefers its slashed PNG
    (wifi-off.png) but falls back to the plain icon dimmed, so ethernet — which
    ships no slashed variant — still degrades visibly.

    The committed PNGs are black-on-transparent (see assets/render-icons.sh); we
    keep only their alpha and recolour it, so the source colour is irrelevant.
    Returns None on a missing/bad asset — a status glyph must never crash the
    render loop. None caches too (no repeated disk hits)."""
    if net in _icon_cache:
        return _icon_cache[net]
    down = net.endswith("-off")
    fill = NET_ICON_DOWN_FILL if down else NET_ICON_FILL
    # the slashed '-off' asset first, then the plain icon dimmed as a fallback
    names = [net] + ([net[:-len("-off")]] if down else [])
    img = None
    for name in names:
        try:
            src = Image.open(os.path.join(ICON_DIR, f"{name}.png")).convert("RGBA")
            w = max(1, round(src.width * NET_ICON_H / src.height))
            src = src.resize((w, NET_ICON_H), Image.LANCZOS)
            img = Image.new("RGBA", src.size, fill + (0,))
            img.putalpha(src.split()[-1])
            break
        except Exception as e:
            print("net icon load failed:", e)
    _icon_cache[net] = img
    return img

def placeholder_art(text, size):
    h = hashlib.md5(text.encode()).digest()
    img = Image.new("RGB", (size, size), (h[0]//2+35, h[1]//2+35, h[2]//2+35))
    d = ImageDraw.Draw(img)
    initials = "".join(w[0] for w in text.split()[:2]).upper() or "?"
    f = font("DejaVuSans-Bold.ttf", int(size*0.42))
    bb = d.textbbox((0,0), initials, font=f)
    d.text(((size-(bb[2]-bb[0]))/2-bb[0], (size-(bb[3]-bb[1]))/2-bb[1]),
           initials, font=f, fill=(255,255,255))
    return img

def wrap(draw, text, fnt, max_w):
    lines, cur = [], ""
    for w in (text or "").split():
        t = (cur+" "+w).strip()
        if draw.textlength(t, font=fnt) <= max_w:
            cur = t
        else:
            if cur: lines.append(cur)
            cur = w
    if cur: lines.append(cur)
    return lines

def _center(d, y, text, fnt, fill):
    d.text(((CANVAS_W - d.textlength(text, font=fnt))/2, y), text, font=fnt, fill=fill)

def _header(img, d, active, m=40):
    """The top tab bar — NOW PLAYING (left) and RECENTLY PLAYED (right) — shared by
    the now-playing and recently-played cards so both wear the same chrome. The
    active tab is blue (matching the progress bar), the other dim. `active` is
    'now' or 'recent': the card being drawn is itself the active tab. Tapping a tab
    selects that view (see header_tab); the uplink glyph lives bottom-right now."""
    lf = font("DejaVuSans-Bold.ttf", 20)
    d.text((m, 28), "NOW PLAYING", font=lf,
           fill=TAB_ACTIVE if active == "now" else TAB_INACTIVE)
    rt = "RECENTLY PLAYED"
    d.text((CANVAS_W - m - d.textlength(rt, font=lf), 28), rt, font=lf,
           fill=TAB_ACTIVE if active == "recent" else TAB_INACTIVE)

def _net_corner(img, net, m=24, cy=742):
    """The uplink glyph in the bottom-right corner, level with the button. Shared
    by the now-playing and recently-played cards; no-ops without a glyph."""
    icon = net_icon_img(net) if net else None
    if icon is not None:
        img.paste(icon, (CANVAS_W - m - icon.width, cy - icon.height//2), icon)

def _button(d, status=None, label="RE-CHECK"):
    """The bottom button, or a status pill in its footprint while busy. Shared by
    the now-playing and recently-played cards. `label` is the idle caption —
    "RE-CHECK" normally, "NOW PLAYING" on the recently-played card during playback
    (a tap flips back to the full card); a `status` pill overrides it while busy."""
    x0,y0,x1,y1 = BUTTON
    busy = status is not None
    d.rounded_rectangle(BUTTON, radius=14, fill=(28,28,30),
                        outline=(70,70,78) if busy else (95,95,102), width=2)
    label = status if busy else label
    lf = font("DejaVuSans-Bold.ttf", 24)
    d.text(((x0+x1)/2 - d.textlength(label, font=lf)/2, (y0+y1)/2 - 16),
           label, font=lf, fill=(150,170,205) if busy else (215,215,215))

def _viz_chip(img, d):
    """A small tappable chip in the bottom-left corner — a 3x3 LED-grid glyph that
    opens the Display 2 (LED visualizer) controls page. Mirrors the uplink glyph's
    corner placement; shared by the now-playing and recently-played cards."""
    x0, y0, x1, y1 = VIZ_BUTTON
    d.rounded_rectangle(VIZ_BUTTON, radius=12, fill=(24, 24, 26),
                        outline=(70, 70, 78), width=2)
    cx, cy = (x0 + x1) / 2, (y0 + y1) / 2
    gap, r = 13, 3                                # 3x3 dots, evoking the LED matrix
    for ry in (-1, 0, 1):
        for rx in (-1, 0, 1):
            px, py = cx + rx * gap, cy + ry * gap
            d.ellipse((px - r, py - r, px + r, py + r), fill=(150, 150, 150))

def _ctl_btn(d, region, glyph):
    """A square stepper button (the ‹ › − + targets on the controls page) with a
    centred glyph. textbbox-centred so the off-baseline glyphs sit true."""
    x0, y0, x1, y1 = region
    d.rounded_rectangle(region, radius=14, fill=(28, 28, 30),
                        outline=(95, 95, 102), width=2)
    f = font("DejaVuSans-Bold.ttf", 44)
    bb = d.textbbox((0, 0), glyph, font=f)
    d.text(((x0 + x1) / 2 - (bb[2] - bb[0]) / 2 - bb[0],
            (y0 + y1) / 2 - (bb[3] - bb[1]) / 2 - bb[1]),
           glyph, font=f, fill=(215, 215, 215))

def _ctl_bar(d, cy, frac, label):
    """A horizontal level bar (brightness / sensitivity) between the −/+ buttons,
    filled to `frac` (0..1), with `label` (e.g. '70%' / '1.5×') centred beneath."""
    bx0, bx1 = 150, 330
    frac = max(0.0, min(1.0, frac))
    d.rounded_rectangle((bx0, cy - 6, bx1, cy + 6), radius=6, fill=(55, 55, 60))
    if frac > 0:
        d.rounded_rectangle((bx0, cy - 6, bx0 + (bx1 - bx0) * frac, cy + 6),
                            radius=6, fill=(150, 170, 205))
    _center(d, cy + 16, label, font("DejaVuSans.ttf", 20), (170, 170, 170))

def _toast_bar(d, cy, frac, cap, value):
    """One labelled level row inside the knob toast: a fixed-width `cap` on the
    left, a horizontal bar filled to `frac` (0..1) in the middle, and the `value`
    readout on the right — the compact twin of _ctl_bar for the overlay."""
    lx = TOAST_MARGIN + 22
    bx0 = lx + 92
    bx1 = CANVAS_W - TOAST_MARGIN - 78
    d.text((lx, cy - 11), cap, font=font("DejaVuSans-Bold.ttf", 15), fill=(120, 130, 150))
    frac = max(0.0, min(1.0, frac))
    d.rounded_rectangle((bx0, cy - 5, bx1, cy + 5), radius=5, fill=(55, 55, 60))
    if frac > 0:
        d.rounded_rectangle((bx0, cy - 5, bx0 + (bx1 - bx0) * frac, cy + 5),
                            radius=5, fill=(150, 170, 205))
    d.text((bx1 + 12, cy - 12), value, font=font("DejaVuSans.ttf", 19), fill=(200, 200, 200))

def _draw_toast(d, state):
    """Overlay the Display-2 controls (mode / brightness / gain) as an opaque top
    banner. `state` is a knob-feedback dict in one of two shapes: a legacy
    np_control viz state ({mode,gain,brightness}, mode an np_viz int) or a LedFx
    knob payload (a text `label` for the current look + its own gain range, written
    by ledfx_knobs.py). Drawn last so it sits over the card; geometry is pinned
    between TOAST_TOP/BOTTOM, clear of the animated bands, so it survives the
    per-tick band patch untouched."""
    gain = float(state.get("gain", 1.0))
    bright = float(state.get("brightness", 1.0))
    x0, x1 = TOAST_MARGIN, CANVAS_W - TOAST_MARGIN
    d.rounded_rectangle((x0, TOAST_TOP, x1, TOAST_BOTTOM), radius=18,
                        fill=(20, 20, 24), outline=(95, 95, 102), width=2)
    d.text((x0 + 22, TOAST_TOP + 14), "DISPLAY 2",
           font=font("DejaVuSans-Bold.ttf", 16), fill=(120, 130, 150))
    if "label" in state:                       # LedFx look — no np_viz mode int
        title = str(state.get("label") or "")
        gmin, gmax = float(state.get("gain_min", 0.0)), float(state.get("gain_max", 5.0))
        gcap, gval = "GAIN", f"{gain:g}"
    else:                                       # legacy np_control viz state
        mode = int(state.get("mode", np_viz.MODE_DEFAULT))
        title = f"{mode} · {np_control.mode_name(mode)}"
        gmin, gmax = np_control.GAIN_MIN, np_control.GAIN_MAX
        gcap, gval = "MIC", f"{gain:g}×"
    nf = font("DejaVuSans-Bold.ttf", 30)
    name = _ellipsize(d, title, nf, x1 - x0 - 44)
    d.text((x0 + 22, TOAST_TOP + 38), name, font=nf, fill=(255, 255, 255))
    span = gmax - gmin
    _toast_bar(d, TOAST_TOP + 112, bright, "BRIGHT", f"{round(bright * 100)}%")
    _toast_bar(d, TOAST_TOP + 146,
               (gain - gmin) / span if span else 0.0, gcap, gval)

def draw_progress(d, position, duration):
    """A thin track-progress bar with elapsed / total times, on one row:
        m:ss [=========------] m:ss
    Drawn only when a duration is known; position may be None (unknown yet)."""
    if not duration or duration <= 0:
        return
    m = 40
    tf = font("DejaVuSans.ttf", 18)
    elapsed = position if position is not None else 0
    left, right = np_progress.fmt_time(elapsed), np_progress.fmt_time(duration)
    ty = PROGRESS_Y
    d.text((m, ty), left, font=tf, fill=(150,150,150))
    rw = d.textlength(right, font=tf)
    d.text((CANVAS_W - m - rw, ty), right, font=tf, fill=(150,150,150))
    # bar sits between the two times, vertically centred on the text row
    bx0 = m + d.textlength(left, font=tf) + 14
    bx1 = CANVAS_W - m - rw - 14
    by = ty + 11
    if bx1 - bx0 > 8:
        d.rounded_rectangle((bx0, by-3, bx1, by+3), radius=3, fill=(55,55,60))
        frac = max(0.0, min(elapsed / duration, 1.0)) if position is not None else 0.0
        if frac > 0:
            d.rounded_rectangle((bx0, by-3, bx0 + (bx1-bx0)*frac, by+3),
                                radius=3, fill=(150,170,205))

def compose(title, artist, album=None, year=None, art=None, status=None,
            position=None, duration=None, net=None, toast=None):
    img = Image.new("RGB", (CANVAS_W, CANVAS_H), (0,0,0))
    d = ImageDraw.Draw(img)
    m = 40
    _header(img, d, "now")
    art_size = CANVAS_W - 2*m
    art = placeholder_art(f"{artist} {title}", art_size) if art is None \
          else art.convert("RGB").resize((art_size, art_size))
    img.paste(art, (m, 72))
    y = 72 + art_size + 34
    tf = font("DejaVuSans-Bold.ttf", 38)
    for line in wrap(d, title, tf, CANVAS_W-2*m)[:2]:
        _center(d, y, line, tf, (255,255,255)); y += 46
    y += 6
    af = font("DejaVuSans.ttf", 28)
    for line in wrap(d, artist, af, CANVAS_W-2*m)[:1]:
        _center(d, y, line, af, (185,185,185)); y += 34
    sub = album or ""
    if year: sub = f"{sub} ({year})" if sub else f"({year})"
    if sub:
        sf = font("DejaVuSans.ttf", 22)
        for line in wrap(d, sub, sf, CANVAS_W-2*m)[:1]:
            _center(d, y, line, sf, (125,125,125)); y += 28
    # track progress (only when a duration was resolved)
    draw_progress(d, position, duration)
    # re-check button (or a status while busy)
    _button(d, status)
    _net_corner(img, net)
    _viz_chip(img, d)
    if toast is not None:
        _draw_toast(d, toast)
    return img

def _qr_image(data, box_px):
    """Render `data` to a crisp black-on-white QR sized to box_px square.

    qrcode is imported lazily: only the appliance image installs it (it's in
    requirements.txt), mirroring recognizer's lazy shazamio import. NEAREST keeps
    the modules sharp when scaling the small QR matrix up to the panel.
    """
    import qrcode
    qr = qrcode.QRCode(border=2, error_correction=qrcode.constants.ERROR_CORRECT_M)
    qr.add_data(data)
    qr.make(fit=True)
    img = qr.make_image(fill_color="black", back_color="white").convert("RGB")
    return img.resize((box_px, box_px), Image.NEAREST)

def compose_setup(ap_ssid, status=None):
    """The OFFLINE/onboarding card: heading, a WiFi-join QR for the open setup
    AP, and a one-line instruction. A phone scanning the QR auto-joins
    `ap_ssid`, then the captive portal pops to pick the real WiFi. `status` is
    the live onboarding state (e.g. comitup's), shown where RE-CHECK usually is.
    """
    img = Image.new("RGB", (CANVAS_W, CANVAS_H), (0,0,0))
    d = ImageDraw.Draw(img)
    m = 40
    d.text((m, 28), "SET ME UP", font=font("DejaVuSans-Bold.ttf", 20), fill=(110,110,110))
    box = CANVAS_W - 2*m
    qr_top = 96
    img.paste(_qr_image(np_setup.wifi_join_payload(ap_ssid), box), (m, qr_top))
    y = qr_top + box + 32
    sf = font("DejaVuSans.ttf", 24)
    for line in wrap(d, "Scan with your phone, then pick your WiFi", sf, CANVAS_W-2*m)[:2]:
        _center(d, y, line, sf, (200,200,200)); y += 30
    y += 12
    # the network name itself, for anyone joining by hand instead of scanning
    _center(d, y, ap_ssid, font("DejaVuSans-Bold.ttf", 26), (150,170,205))
    # fallback for phones that don't auto-pop the captive portal (very common):
    # comitup always serves it at this fixed AP gateway IP.
    y += 40
    _center(d, y, "No setup page? Open  10.41.0.1", font("DejaVuSans.ttf", 19), (115,115,115))
    # live onboarding status pill, in the RE-CHECK button's footprint
    if status:
        x0,y0,x1,y1 = BUTTON
        d.rounded_rectangle(BUTTON, radius=14, fill=(28,28,30), outline=(70,70,78), width=2)
        lf = font("DejaVuSans-Bold.ttf", 22)
        d.text(((x0+x1)/2 - d.textlength(status, font=lf)/2, (y0+y1)/2 - 15),
               status, font=lf, fill=(150,170,205))
    return img

def compose_connecting(ssid=None):
    """Shown the moment the captive portal submits WiFi creds: the QR is gone
    and a big 'Connecting…' tells the user the box took their network, so they
    aren't left staring at the join-me QR during comitup's ~20s handoff."""
    img = Image.new("RGB", (CANVAS_W, CANVAS_H), (0,0,0))
    d = ImageDraw.Draw(img)
    d.text((40, 28), "SET ME UP", font=font("DejaVuSans-Bold.ttf", 20), fill=(110,110,110))
    _center(d, 322, "Connecting…", font("DejaVuSans-Bold.ttf", 50), (255,255,255))
    sub = f"joining {ssid}" if ssid else "joining your WiFi"
    _center(d, 398, sub, font("DejaVuSans.ttf", 26), (170,170,170))
    _center(d, 446, "this takes a few seconds", font("DejaVuSans.ttf", 20), (110,110,110))
    return img

def compose_connected(ssid=None):
    """The hold-a-beat confirmation between onboarding and the now-playing loop:
    a green check + 'Connected!' so the user gets unambiguous success feedback
    before the LISTENING… card appears."""
    img = Image.new("RGB", (CANVAS_W, CANVAS_H), (0,0,0))
    d = ImageDraw.Draw(img)
    cx, cy, r = CANVAS_W//2, 300, 58
    g = (90,200,120)
    d.ellipse((cx-r, cy-r, cx+r, cy+r), outline=g, width=6)
    d.line((cx-28, cy+2, cx-8, cy+24), fill=g, width=8)
    d.line((cx-8, cy+24, cx+30, cy-24), fill=g, width=8)
    _center(d, cy+r+28, "Connected!", font("DejaVuSans-Bold.ttf", 46), (255,255,255))
    sub = f"on {ssid}" if ssid else "you're online"
    _center(d, cy+r+92, sub, font("DejaVuSans.ttf", 24), (170,170,170))
    return img

MOSAIC_TOP = 92          # mosaic grid top, CANVAS coords (just below the header)
PULSE_Y = 588            # centre of the breathing dot, CANVAS coords
STRIP_TOP = 540          # now-playing strip top (replaces the pulse), CANVAS coords
STRIP_THUMB = 100        # strip album thumbnail size, CANVAS px
STRIP = (0, STRIP_TOP - 16, CANVAS_W, STRIP_TOP + STRIP_THUMB + 32)  # now-strip tap
                         # zone (flips back to NOW PLAYING) — full width, a generous
                         # band around the thumbnail + mini progress bar

MOSAIC_COLS = 3          # 3x3 grid of recent covers (one page; swipe for more)
MOSAIC_M = 40            # left/right margin, CANVAS px (matches the cards' `m`)
MOSAIC_GAP = 12          # gap between cells, CANVAS px
PAGE_DOTS_Y = 518        # centre of the page-indicator dot row, in the gap between the
                         # mosaic's bottom and the pulse/now-strip, CANVAS coords
PAGE_DOT_R = 4           # page-dot radius, CANVAS px
PAGE_DOT_GAP = 18        # centre-to-centre spacing between page dots, CANVAS px

def _mosaic_cell_rect(n, top=MOSAIC_TOP, cols=MOSAIC_COLS, m=MOSAIC_M, gap=MOSAIC_GAP):
    """(x0,y0,x1,y1) of tile index `n` (row-major, newest-first) in the mosaic
    grid. The single source of cell geometry, shared by render and hit-test
    (mosaic_cell) so the drawn tiles and the tap targets can never drift."""
    cell = (CANVAS_W - 2*m - (cols-1)*gap) // cols
    r, c = divmod(n, cols)
    x = m + c*(cell+gap)
    y = top + r*(cell+gap)
    return (x, y, x+cell, y+cell)

def _mosaic(img, arts, top=MOSAIC_TOP, cols=MOSAIC_COLS, m=MOSAIC_M, gap=MOSAIC_GAP):
    """Tile up to cols*cols covers into a square grid from `top`, newest first.
    Cells are sized to fill the canvas width; a short list just leaves the tail
    of the grid empty. Returns the y just below the last drawn row."""
    shown = arts[:cols*cols]
    for n, art in enumerate(shown):
        x0, y0, x1, y1 = _mosaic_cell_rect(n, top, cols, m, gap)
        img.paste(art.convert("RGB").resize((x1-x0, y1-y0)), (x0, y0))
    cell = (CANVAS_W - 2*m - (cols-1)*gap) // cols
    rows = (len(shown) + cols - 1) // cols
    return top + rows*(cell+gap)

def mosaic_cell(fx, fy):
    """Which mosaic tile (0..8, row-major) a panel touch falls in, or None if it's
    outside every cell (gaps included). Pure geometry over all 9 cells — the daemon
    validates the index against how many covers are actually drawn (and only acts
    on the recently-played screen). Mirrors in_button / in_strip (panel coords)."""
    cx, cy = panel_to_canvas(fx, fy)
    for n in range(MOSAIC_COLS*MOSAIC_COLS):
        x0, y0, x1, y1 = _mosaic_cell_rect(n)
        if x0 <= cx <= x1 and y0 <= cy <= y1:
            return n
    return None

def _page_dots(d, page, pages, y=PAGE_DOTS_Y):
    """A centred row of dots — one per mosaic page, the current one blue — so the
    swipeable recently-played screen shows where you are and how many pages there
    are. No-op for a single page (nothing to swipe), so a box with <=9 albums looks
    exactly as before."""
    if pages <= 1:
        return
    span = (pages - 1) * PAGE_DOT_GAP
    x0 = CANVAS_W / 2 - span / 2
    for i in range(pages):
        cx = x0 + i * PAGE_DOT_GAP
        fill = TAB_ACTIVE if i == page else (80, 80, 86)
        d.ellipse((cx - PAGE_DOT_R, y - PAGE_DOT_R, cx + PAGE_DOT_R, y + PAGE_DOT_R),
                  fill=fill)

def _pulse(d, level):
    """A soft dot that grows and brightens with `level` (0..1) plus a caption, so
    the idle screen visibly breathes and never reads as frozen — the same cue
    whether the room is silent or a talking-head video is playing non-music."""
    lv = max(0.0, min(1.0, level))
    r = 6 + 12*lv
    cx = CANVAS_W // 2
    v = int(70 + 150*lv)
    d.ellipse((cx-r, PULSE_Y-r, cx+r, PULSE_Y+r), fill=(v, v, min(255, int(v*1.15))))
    _center(d, PULSE_Y + 26, "Listening for music…", font("DejaVuSans.ttf", 22), (150,150,150))

def _now_strip(img, d, info, art, position=None, duration=None, m=40):
    """A compact now-playing banner — thumbnail + title/artist + mini progress —
    drawn in the pulse's footprint on the recently-played card while a track is
    actually playing (the user flipped here from the full card). Reuses the same
    placeholder art and progress styling as the full card, scaled down."""
    info = info or {}
    title = info.get("title") or "Unknown"
    artist = info.get("artist") or ""
    thumb = (placeholder_art(f"{artist} {title}", STRIP_THUMB) if art is None
             else art.convert("RGB").resize((STRIP_THUMB, STRIP_THUMB)))
    img.paste(thumb, (m, STRIP_TOP))
    tx = m + STRIP_THUMB + 18
    tw = CANVAS_W - m - tx
    d.text((tx, STRIP_TOP + 2), "NOW PLAYING",
           font=font("DejaVuSans-Bold.ttf", 15), fill=(120,140,175))
    ty = STRIP_TOP + 26
    tf = font("DejaVuSans-Bold.ttf", 26)
    for line in wrap(d, title, tf, tw)[:1]:
        d.text((tx, ty), line, font=tf, fill=(255,255,255)); ty += 32
    af = font("DejaVuSans.ttf", 20)
    for line in wrap(d, artist, af, tw)[:1]:
        d.text((tx, ty), line, font=af, fill=(180,180,180))
    # mini progress bar spanning the strip's full width, just under the thumbnail
    if duration and duration > 0:
        by = STRIP_TOP + STRIP_THUMB + 16
        bx0, bx1 = m, CANVAS_W - m
        d.rounded_rectangle((bx0, by-3, bx1, by+3), radius=3, fill=(55,55,60))
        frac = max(0.0, min((position or 0)/duration, 1.0)) if position is not None else 0.0
        if frac > 0:
            d.rounded_rectangle((bx0, by-3, bx0 + (bx1-bx0)*frac, by+3),
                                radius=3, fill=(150,170,205))

def compose_idle(arts, level=0.0, net=None, status=None, now=None, page=0, pages=1,
                 toast=None):
    """The RECENTLY PLAYED card: a mosaic of recent covers over the same header +
    uplink glyph as the now-playing card. `arts` is the newest-first PIL covers for
    the *current page* (None entries dropped); when empty a placeholder explains the
    blank panel. `page`/`pages` drive the page-indicator dots — a row only drawn when
    there's more than one page (the box has remembered >9 albums and the user can
    swipe the mosaic to reach older ones).

    Below the mosaic it shows one of two things:
    - the breathing 'listening' pulse (`level` 0..1) when no music is playing, or
    - a compact now-playing strip when `now` is given (the user flipped here while
      a track plays) — `now` is (info, art, position, duration). Tapping the strip
      flips back to the full card; the bottom button stays RE-CHECK.
    A `status` pill replaces the button during a capture."""
    img = Image.new("RGB", (CANVAS_W, CANVAS_H), (0,0,0))
    d = ImageDraw.Draw(img)
    _header(img, d, "recent")
    arts = [a for a in (arts or []) if a is not None]
    if arts:
        _mosaic(img, arts)
        _page_dots(d, page, pages)
    else:
        _center(d, 300, "No music yet", font("DejaVuSans-Bold.ttf", 30), (180,180,180))
        _center(d, 348, "covers you hear will collect here",
                font("DejaVuSans.ttf", 20), (110,110,110))
    if now is not None:
        _now_strip(img, d, *now)
    else:
        _pulse(d, level)
    _button(d, status)
    _net_corner(img, net)
    _viz_chip(img, d)
    if toast is not None:
        _draw_toast(d, toast)
    return img

# --- Display 2 (LED visualizer) controls page ---
def compose_viz_controls(state):
    """The modal that drives the LED visualizer (Display 2): step the mode, dim the
    panel, and change its mic sensitivity (the visualizer gain). `state` is an
    np_control dict {mode,gain,brightness}; the daemon owns it and is the only
    writer, so the values shown here are the source of truth (no read-back from the
    viz process). The ‹/›/−/+ targets and the bottom '‹ BACK' map to viz_control_hit;
    each tap re-renders with the new state."""
    img = Image.new("RGB", (CANVAS_W, CANVAS_H), (0, 0, 0))
    d = ImageDraw.Draw(img)
    m = 40
    d.text((m, 28), "DISPLAY 2", font=font("DejaVuSans-Bold.ttf", 20), fill=(110, 110, 110))
    _center(d, 62, "LED Visualizer", font("DejaVuSans-Bold.ttf", 30), (235, 240, 255))

    mode = int(state.get("mode", np_viz.MODE_DEFAULT))
    gain = float(state.get("gain", 1.0))
    bright = float(state.get("brightness", 1.0))

    d.text((m, 150), "MODE", font=font("DejaVuSans-Bold.ttf", 18), fill=(130, 140, 160))
    _ctl_btn(d, VIZ_MODE_PREV, "‹")
    _ctl_btn(d, VIZ_MODE_NEXT, "›")
    nf = font("DejaVuSans-Bold.ttf", 22)         # fits the longest name in the gap
    name = _ellipsize(d, f"{mode} · {np_control.mode_name(mode)}", nf, 256)
    _center(d, 210, name, nf, (255, 255, 255))

    d.text((m, 320), "BRIGHTNESS", font=font("DejaVuSans-Bold.ttf", 18), fill=(130, 140, 160))
    _ctl_btn(d, VIZ_BRIGHT_DOWN, "−")
    _ctl_btn(d, VIZ_BRIGHT_UP, "+")
    _ctl_bar(d, 392, bright, f"{round(bright * 100)}%")

    d.text((m, 490), "MIC SENSITIVITY", font=font("DejaVuSans-Bold.ttf", 18), fill=(130, 140, 160))
    _ctl_btn(d, VIZ_GAIN_DOWN, "−")
    _ctl_btn(d, VIZ_GAIN_UP, "+")
    span = np_control.GAIN_MAX - np_control.GAIN_MIN
    _ctl_bar(d, 562, (gain - np_control.GAIN_MIN) / span if span else 0.0, f"{gain:g}×")

    _button(d, label="‹ BACK")
    return img

# --- album detail page (drill-down from a tapped recently-played tile) ---
DETAIL_COVER_PX = 150               # small header cover edge, CANVAS px
DETAIL_BODY_TOP = 250               # tracklist body top (below the cover header)
DETAIL_ROW_H = 30                   # tracklist row pitch, CANVAS px

def _ellipsize(d, text, fnt, max_w):
    """`text` clipped with a trailing … so it fits max_w px (whole-char clip)."""
    if d.textlength(text, font=fnt) <= max_w:
        return text
    while text and d.textlength(text + "…", font=fnt) > max_w:
        text = text[:-1]
    return (text + "…") if text else "…"

def compose_detail(info, art, tracks):
    """The album-detail card: a small cover + album/artist/year header, then the
    numbered tracklist with the heard track highlighted (a '▸' marker, brighter),
    a '…+N more' line when a long album is windowed, and a '‹ BACK' button in the
    bottom-button footprint. `tracks` is np_album's parsed list, or None when it
    couldn't be fetched (offline / not found) — then the body shows a centred
    'Tracklist unavailable' note. Dismiss is the bottom button (it posts the same
    'button' tap the loop already knows), so the page needs no new touch zone."""
    img = Image.new("RGB", (CANVAS_W, CANVAS_H), (0,0,0))
    d = ImageDraw.Draw(img)
    m = 40
    d.text((m, 28), "ALBUM", font=font("DejaVuSans-Bold.ttf", 20), fill=(110,110,110))
    title = info.get("title") or ""
    artist = info.get("artist") or ""
    album = info.get("album") or ""
    # small cover, top-left
    cover_top = 72
    cover = placeholder_art(f"{artist} {album or title}", DETAIL_COVER_PX) if art is None \
            else art.convert("RGB").resize((DETAIL_COVER_PX, DETAIL_COVER_PX))
    img.paste(cover, (m, cover_top))
    # album / artist / year, to the right of the cover
    tx = m + DETAIL_COVER_PX + 20
    tw = CANVAS_W - tx - m
    ty = cover_top + 4
    af = font("DejaVuSans-Bold.ttf", 26)
    for line in wrap(d, album or title, af, tw)[:2]:
        d.text((tx, ty), line, font=af, fill=(255,255,255)); ty += 32
    ty += 4
    for line in wrap(d, artist, font("DejaVuSans.ttf", 22), tw)[:1]:
        d.text((tx, ty), line, font=font("DejaVuSans.ttf", 22), fill=(185,185,185)); ty += 28
    if info.get("year"):
        d.text((tx, ty), str(info.get("year")), font=font("DejaVuSans.ttf", 20),
               fill=(125,125,125))
    # body
    if tracks is None:
        _center(d, 420, "Tracklist unavailable",
                font("DejaVuSans-Bold.ttf", 26), (160,160,160))
        _center(d, 462, "no internet, or no match found",
                font("DejaVuSans.ttf", 18), (110,110,110))
    else:
        _draw_tracklist(d, info, tracks)
    _button(d, label="‹ BACK")
    return img

def _heard_idents(info):
    """Heard-track identities for this album: the accumulated 'heard' list
    (np_idle.remember builds it), falling back to the tile's own track for older
    persisted entries saved before the list existed."""
    return info.get("heard") or [{"apple_id": info.get("apple_id"),
                                  "title": info.get("title")}]

def _draw_tracklist(d, info, tracks):
    """Numbered track rows from DETAIL_BODY_TOP down to the button, every heard
    track highlighted, windowed (with a '…+N more' tail) when the album is long."""
    body_bottom = BUTTON[1] - 16
    fits = max(1, (body_bottom - DETAIL_BODY_TOP) // DETAIL_ROW_H)
    heard = set(np_album.heard_indices(tracks, _heard_idents(info)))
    # anchor the window (when truncating) on the first heard track so at least it
    # stays visible; most albums fit and aren't windowed at all.
    anchor = min(heard) if heard else None
    # reserve a row for the '…+N more' tail when the list won't fully fit
    rows = fits if len(tracks) <= fits else fits - 1
    start, end, more_after = np_album.tracklist_window(len(tracks), anchor, rows)
    tf = font("DejaVuSans.ttf", 22)
    nf = font("DejaVuSans-Bold.ttf", 22)
    nx = 40 + 24                     # number/title column (after the ▸ gutter)
    y = DETAIL_BODY_TOP
    for i in range(start, end):
        t = tracks[i]
        num = t.get("num")
        label = f"{num:>2}.  {t.get('title') or ''}" if num else (t.get("title") or "")
        is_heard = (i in heard)
        rf = nf if is_heard else tf
        if is_heard:
            d.text((40, y), "▸", font=rf, fill=(150,170,205))
        d.text((nx, y), _ellipsize(d, label, rf, CANVAS_W - nx - 40), font=rf,
               fill=(235,240,255) if is_heard else (185,185,185))
        y += DETAIL_ROW_H
    if more_after > 0:
        d.text((nx, y), f"…+{more_after} more", font=font("DejaVuSans.ttf", 20),
               fill=(110,110,110))

# Flicker-aware framebuffer writer. On a single-board build, Display 2's HUB75
# refresh is CPU bit-banged and every burst of memory-bus traffic from an fb0
# write disturbs it (see docs/flicker-single-pi-investigation.md). So instead of
# rewriting the whole 768KB frame each tick, keep the previous RGB565 frame and
# write only the contiguous band of rows that actually changed — the 1Hz
# progress-bar/pulse tick becomes a few-KB write. Full frames (track change,
# screen switch) are paced in row chunks with tiny sleeps so the burst stays
# below the contention threshold instead of one long memcpy.
_FB_CHUNK_ROWS = 48        # rows per chunk on big writes (48*1600B = 76.8KB)
_FB_CHUNK_PAUSE = 0.002    # seconds between chunks (full frame ≈ +18ms latency)
_fb_mm = None              # mmap of /dev/fb0 (opened once)
_fb_last = None            # previous RGB565 frame (h, w) — the diff baseline


def _fb_write_box(rgb565, r0, r1, c0, c1):
    """Write the [r0:r1, c0:c1] box of the RGB565 frame into the fb mmap,
    pausing every _FB_CHUNK_ROWS rows to pace the bus burst. The column slice
    matters as much as the row band: the portrait canvas is rotated 90° onto
    the panel, so a horizontal canvas element (the progress bar) lands as a
    VERTICAL panel strip — hundreds of rows but few columns. A row-band-only
    diff degenerates to nearly the full frame there; the box stays small."""
    if os.environ.get("NP_FB_OFF"):            # diagnostics: all compose/pack
        return 0                               # work runs, zero fb traffic
    w = rgb565.shape[1]
    row_bytes = w * 2
    if (c0, c1) == (0, w):                     # full-width: bulk row chunks
        for start in range(r0, r1, _FB_CHUNK_ROWS):
            end = min(start + _FB_CHUNK_ROWS, r1)
            _fb_mm[start * row_bytes:end * row_bytes] = rgb565[start:end].tobytes()
            if end < r1:
                time.sleep(_FB_CHUNK_PAUSE)
        return (r1 - r0) * row_bytes
    b0, b1 = c0 * 2, c1 * 2                    # narrow box: per-row column slice
    for r in range(r0, r1):
        off = r * row_bytes
        _fb_mm[off + b0:off + b1] = rgb565[r, c0:c1].tobytes()
        if (r - r0) % _FB_CHUNK_ROWS == _FB_CHUNK_ROWS - 1:
            time.sleep(_FB_CHUNK_PAUSE)
    return (r1 - r0) * (b1 - b0)


def _pack565(img):
    a = np.asarray(img, dtype=np.uint16)
    return ((((a[:,:,0]>>3)&0x1F)<<11) | (((a[:,:,1]>>2)&0x3F)<<5) | ((a[:,:,2]>>3)&0x1F)).astype("<u2")


def to_fb(img, band=None):
    global _fb_mm, _fb_last
    # Band fast path: the caller patched only canvas rows [band) on a cached
    # canvas (show()/show_idle cache hit). Rotating + packing the WHOLE frame
    # per tick is ~3-4MB of memory traffic — the kind of per-second burst the
    # single-board build can't afford — so crop just the band strip, rotate and
    # pack that (~30 rows), splice it into the cached packed frame, and write
    # only its panel columns. Falls through to the full path on any miss.
    if band is not None and ROTATE == 90 and _fb_mm is not None \
            and _fb_last is not None and _fb_last.shape == (PANEL_H, PANEL_W):
        y0, y1 = band
        strip = img.crop((0, y0, CANVAS_W, y1)).rotate(-90, expand=True)
        # canvas rows y0..y1 land on panel columns PANEL_W-y1 .. PANEL_W-y0
        # (clockwise rotate: panel_x = PANEL_W-1-canvas_y, panel_y = canvas_x)
        px0, px1 = PANEL_W - y1, PANEL_W - y0
        _fb_last[:, px0:px1] = _pack565(strip)
        try:
            wrote = _fb_write_box(_fb_last, 0, PANEL_H, px0, px1)
            if wrote and os.environ.get("NP_FB_DEBUG"):
                print(f"fb band write: {wrote} bytes")
            return
        except OSError as e:
            print("fb band write failed; falling back to full:", e)
            _fb_mm, _fb_last = None, None
    if ROTATE == 90:   img = img.rotate(-90, expand=True)   # clockwise
    elif ROTATE == 270: img = img.rotate(90, expand=True)   # counter-clockwise
    if img.size != (PANEL_W, PANEL_H):
        raise ValueError(f"frame {img.size} != {(PANEL_W, PANEL_H)}")
    rgb565 = _pack565(img)
    try:
        if _fb_mm is None:
            fd = os.open(FB, os.O_RDWR)
            try:
                _fb_mm = mmap.mmap(fd, rgb565.nbytes)
            finally:
                os.close(fd)
        wrote = 0
        if _fb_last is not None and _fb_last.shape == rgb565.shape:
            diff = rgb565 != _fb_last
            rows = np.flatnonzero(diff.any(axis=1))
            if rows.size:
                cols = np.flatnonzero(diff.any(axis=0))
                wrote = _fb_write_box(rgb565, int(rows[0]), int(rows[-1]) + 1,
                                      int(cols[0]), int(cols[-1]) + 1)
        else:
            wrote = _fb_write_box(rgb565, 0, rgb565.shape[0], 0, rgb565.shape[1])
        _fb_last = rgb565
        if wrote and os.environ.get("NP_FB_DEBUG"):
            print(f"fb write: {wrote} bytes")
    except OSError as e:
        # mmap path unavailable (odd fb driver, permissions) — fall back to the
        # original full-frame write so the card still renders.
        print("fb mmap write failed; falling back to full write:", e)
        _fb_mm, _fb_last = None, None
        with open(FB, "wb") as f:
            f.write(rgb565.tobytes())

# Per-tick band patching. The daemon redraws ~1x/s to animate the progress bar
# (full card) or the breathing pulse (idle mosaic). Recomposing the whole canvas
# each tick is ~100ms of PIL allocation/copy churn — and on a single-board build
# that burst alone disturbs the HUB75 bit-bang via the shared L2 (proven with fb
# writes at zero; see docs/flicker-single-pi-investigation.md). So cache the
# composed canvas keyed on everything EXCEPT the animated element, and per tick
# clear + redraw only that element's row band in place (~2ms, no allocations).
# Any other change (track, status, net, page…) misses the key -> full compose.
_PROGRESS_BAND = (672, 706)     # rows spanning draw_progress's text + bar
_PULSE_BAND = (566, 640)        # rows spanning the breathing dot + its caption
_show_cache = {"key": None, "img": None}
_idle_cache = {"key": None, "img": None}


def _patched(cache, key, full_compose, band, redraw):
    """(canvas, hit) for this tick: on a cache hit, patch `band` (clear +
    `redraw`) on the cached image in place; else run `full_compose` and cache."""
    if cache["key"] == key and cache["img"] is not None:
        img = cache["img"]
        d = ImageDraw.Draw(img)
        d.rectangle((0, band[0], CANVAS_W, band[1]), fill=(0, 0, 0))
        redraw(d)
        return img, True
    img = full_compose()
    cache["key"], cache["img"] = key, img
    return img, False


def _toast_key(toast):
    """The cache-key fingerprint of a toast: its visible values (so a changed
    knob value forces a full recompose) or None when no toast is up."""
    if not toast:
        return None
    return (toast.get("mode"), toast.get("label"),
            toast.get("gain"), toast.get("brightness"))

def show(title, artist, album=None, year=None, art=None, status=None,
         position=None, duration=None, net=None, toast=None):
    key = ("now", title, artist, album, year, id(art), status, net, duration,
           _toast_key(toast))
    img, hit = _patched(
        _show_cache, key,
        lambda: compose(title, artist, album, year, art, status, position,
                        duration, net, toast=toast),
        _PROGRESS_BAND, lambda d: draw_progress(d, position, duration))
    to_fb(img, band=_PROGRESS_BAND if hit else None)

def show_setup(ap_ssid, status=None):
    to_fb(compose_setup(ap_ssid, status))

def show_connecting(ssid=None):
    to_fb(compose_connecting(ssid))

def show_connected(ssid=None):
    to_fb(compose_connected(ssid))

def show_idle(arts, level=0.0, net=None, status=None, now=None, page=0, pages=1,
              toast=None):
    if now is not None:
        # now-strip variant: its mini progress bar sits inside the strip's own
        # footprint, not a clean band — and this screen only shows when the user
        # flips to RECENT mid-song, so the full recompose stays acceptable.
        to_fb(compose_idle(arts, level, net, status, now=now, page=page,
                           pages=pages, toast=toast))
        return
    key = ("idle", tuple(id(a) for a in (arts or [])), net, status, page, pages,
           _toast_key(toast))
    img, hit = _patched(
        _idle_cache, key,
        lambda: compose_idle(arts, level, net, status, now=None, page=page,
                             pages=pages, toast=toast),
        _PULSE_BAND, lambda d: _pulse(d, level))
    to_fb(img, band=_PULSE_BAND if hit else None)

def show_detail(info, art, tracks):
    to_fb(compose_detail(info, art, tracks))

def show_viz_controls(state):
    to_fb(compose_viz_controls(state))

def panel_to_canvas(fx, fy):
    """Map a touch point in panel pixels (800x480) to portrait canvas (480x800)."""
    if ROTATE == 90:
        return fy, (CANVAS_H - 1 - fx)
    if ROTATE == 270:
        return (CANVAS_W - 1 - fy), fx
    return fx, fy

def _in_region(fx, fy, region):
    cx, cy = panel_to_canvas(fx, fy)
    x0,y0,x1,y1 = region
    return x0 <= cx <= x1 and y0 <= cy <= y1

def in_button(fx, fy):
    return _in_region(fx, fy, BUTTON)

def in_viz_button(fx, fy):
    """A tap on the bottom-left chip → open the Display 2 controls page. Disjoint
    from in_button / in_strip / header_tab / mosaic_cell, so it slots into the
    daemon's first-hit-wins tap dispatch."""
    return _in_region(fx, fy, VIZ_BUTTON)

def viz_control_hit(fx, fy):
    """Which controls-page action a panel tap requests: an np_control action name
    ('mode_prev'|'mode_next'|'bright_down'|'bright_up'|'gain_down'|'gain_up'),
    'back' (the bottom button), or None outside every target. Only meaningful while
    the controls page is up — the daemon routes taps here then (see touch_listener)."""
    cx, cy = panel_to_canvas(fx, fy)
    for region, action in ((VIZ_MODE_PREV, "mode_prev"), (VIZ_MODE_NEXT, "mode_next"),
                           (VIZ_BRIGHT_DOWN, "bright_down"), (VIZ_BRIGHT_UP, "bright_up"),
                           (VIZ_GAIN_DOWN, "gain_down"), (VIZ_GAIN_UP, "gain_up"),
                           (BUTTON, "back")):
        x0, y0, x1, y1 = region
        if x0 <= cx <= x1 and y0 <= cy <= y1:
            return action
    return None

def header_tab(fx, fy):
    """Which header tab a tap hits: 'now' (left half) or 'recent' (right half),
    or None outside the top tab-bar strip. Split down the middle, so each tab has
    a generous half-width target."""
    cx, cy = panel_to_canvas(fx, fy)
    if not (0 <= cy <= HEADER_H):
        return None
    return "now" if cx < CANVAS_W // 2 else "recent"

def in_strip(fx, fy):
    """A tap on the now-playing strip (only drawn on the recently-played screen
    during playback) — flips back to the full NOW PLAYING card. Disjoint from the
    header and button zones."""
    return _in_region(fx, fy, STRIP)

if __name__ == "__main__":
    title  = sys.argv[1] if len(sys.argv) > 1 else "Get Lucky"
    artist = sys.argv[2] if len(sys.argv) > 2 else "Daft Punk"
    # NP_PNG=path renders the portrait canvas to a file instead of /dev/fb0
    # (handy for eyeballing layout off the Pi). NP_FORCE_SETUP previews the
    # OFFLINE setup/QR card; NP_IDLE previews the no-music mosaic.
    out = os.environ.get("NP_PNG")
    # NP_NET=wifi|eth|wifi-off|eth-off|off previews the top-right uplink glyph
    # (default wifi; '-off' = confirmed-outage variant, 'off'/'none' = no glyph).
    # No radio off-Pi, so this is the only way to eyeball each variant.
    net = (os.environ.get("NP_NET", "wifi") or "").strip().lower() or None
    if net in ("off", "none"):
        net = None
    # NP_TOAST=<mode> overlays the knob-feedback toast (Display 2 mode + levels) on
    # the now-playing card or idle mosaic, to eyeball the banner off-Pi. gain and
    # brightness are fixed dummies (same as NP_VIZCTL).
    toast = None
    if os.environ.get("NP_TOAST"):
        toast = np_control.clamp_state(
            {"mode": int(os.environ["NP_TOAST"]), "gain": 1.5, "brightness": 0.7})
    if np_setup.force_setup(os.environ):
        img = compose_setup(os.environ.get("NP_AP_SSID", "Now Playing 042"),
                            status="WAITING FOR WIFI")
        what = "setup card"
    elif os.environ.get("NP_IDLE"):
        # NP_IDLE=<n> previews the idle mosaic with n dummy covers (NP_IDLE=0 →
        # the empty-panel placeholder). NP_PAGE=<p> previews a later swipe page (the
        # page dots show position once n>9). The pulse is frozen mid-breath here
        # since a PNG can't animate; on the panel idle_level() drives it live.
        try:
            count = int(os.environ.get("NP_IDLE"))
        except ValueError:
            count = 5
        # enough distinct dummy covers to fill several pages (cycled past 9)
        titles = ["Get Lucky / Daft Punk", "Black Star / Radiohead",
                  "Teardrop / Massive Attack", "Redbone / Childish Gambino",
                  "Svefn-g-englar / Sigur Rós", "Glory Box / Portishead",
                  "Roygbiv / Boards of Canada", "Avril 14th / Aphex Twin",
                  "Strobe / deadmau5"]
        all_arts = [placeholder_art(f"{titles[i % len(titles)]} #{i}", 300)
                    for i in range(count)]
        page = int(os.environ.get("NP_PAGE", "0") or "0")
        pages = np_pager.page_count(len(all_arts))
        arts = np_pager.page_slice(all_arts, page)
        page = np_pager.clamp_page(page, len(all_arts))
        # NP_NOW previews the recently-played card *while a track plays*: the
        # compact now-playing strip replaces the pulse (tap the strip to flip back
        # to the full card; the button stays RE-CHECK).
        if os.environ.get("NP_NOW"):
            now = ({"title": title, "artist": artist}, placeholder_art(f"{artist} {title}", 300),
                   83, 225)
            img = compose_idle(arts, net=net, now=now, page=page, pages=pages, toast=toast)
            what = f"recently-played + now strip ({len(all_arts)} covers, page {page+1}/{pages})"
        else:
            img = compose_idle(arts, level=0.85, net=net, page=page, pages=pages, toast=toast)
            what = f"idle mosaic ({len(all_arts)} covers, page {page+1}/{pages})"
    elif os.environ.get("NP_DETAIL"):
        # NP_DETAIL previews the album-detail drill-down. NP_DETAIL=none|0 forces
        # the "Tracklist unavailable" fallback; any other value shows a dummy album
        # (16 tracks, so the …+N more truncation is exercised) with the heard track
        # matched by track_id to the apple_id (the feat.-suffix case).
        info = {"title": "Get Lucky", "artist": "Daft Punk",
                "album": "Random Access Memories", "year": "2013",
                "apple_id": "1440857789",
                # several heard tracks (by track_id) → all highlighted
                "heard": [{"apple_id": "1440857789", "title": "Get Lucky"},
                          {"apple_id": "1440857785", "title": "Within"},
                          {"apple_id": "1440857783", "title": "The Game of Love"}]}
        names = ["Give Life Back to Music", "The Game of Love", "Giorgio by Moroder",
                 "Within", "Instant Crush (feat. Julian Casablancas)",
                 "Lose Yourself to Dance", "Touch (feat. Paul Williams)",
                 "Get Lucky (feat. Pharrell Williams & Nile Rodgers)", "Beyond",
                 "Motherboard", "Fragments of Time", "Doin' It Right", "Contact",
                 "Horizon", "GLBTM (Studio Outtakes)", "Touch (Reprise)"]
        tracks = [{"num": i+1, "disc": 1, "title": t, "millis": 0,
                   "track_id": 1440857781 + i + 1} for i, t in enumerate(names)]
        if os.environ.get("NP_DETAIL", "").strip().lower() in ("none", "0"):
            tracks = None
        img = compose_detail(info, None, tracks)
        what = "album detail" + (" (no tracklist)" if tracks is None else "")
    elif os.environ.get("NP_VIZCTL"):
        # NP_VIZCTL previews the Display 2 controls page. NP_VIZ_MODE picks the
        # shown mode (default 10); gain/brightness are fixed dummies for the mock.
        state = {"mode": int(os.environ.get("NP_VIZ_MODE", "10")),
                 "gain": 1.5, "brightness": 0.7}
        img = compose_viz_controls(state)
        what = f"viz controls (mode {state['mode']})"
    else:
        img = compose(title, artist, album="Random Access Memories", year="2013",
                      position=83, duration=225, net=net, toast=toast)
        what = f"{title!r} - {artist!r}"
    if out:
        img.save(out)
        print(f"wrote {out}  ({img.size[0]}x{img.size[1]} portrait canvas)")
    else:
        to_fb(img)
        print(f"displayed {what}  (ROTATE={ROTATE})")
