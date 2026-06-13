#!/usr/bin/env python3
"""Pure clock renderer for Display 2 — the LED-matrix clock face.

A selectable Display-2 face (np_control.CLOCK_MODE): np_matrix draws it instead
of the spectrum whenever the user picks "Clock" — mode 0 in the cycle, the
controls page, or a press of the mode knob (it is NOT auto-shown on silence; a
quiet room keeps the visualizer running). This module is the stdlib-only render
half of that clock — a tiny bitmap font, the 12h/24h text formatting, and a
centered, auto-scaled draw to a flat RGB framebuffer — so it's unit-testable on
any machine, the same pure-vs-IO split as np_viz vs np_matrix (np_matrix owns the
wall clock + panel).

render() returns the SAME framebuffer contract as np_viz.render: a bytearray of
length w*h*3, row-major from the TOP-LEFT, so it drops straight into a PIL Image
or rgb-matrix SetImage with no extra handling.

    python3 np_clock.py                         # print a sample to stdout
    NP_PNG=/tmp/clock.png python3 np_clock.py 9:08   # off-Pi visual preview
"""
import os
import sys

# Panel default geometry (overridable per call). Matches np_viz's 64x32, but kept
# local so the clock has no dependency on the visualizer module.
WIDTH = 64
HEIGHT = 32

# Warm amber digits on black — easy to read across a room, in keeping with the
# ember palette the visualizer leans on. Floats 0..1; brightness folds in at draw.
COLOR = (1.0, 0.50, 0.12)
BG = (0.0, 0.0, 0.0)

GLYPH_H = 5          # every glyph is 5 rows tall
CHAR_GAP = 2         # blank columns between glyphs, in final (post-scale) pixels

# A compact 3x5 (colon 1x5) bitmap font — just the glyphs a HH:MM clock needs.
# Each row is a string of '1' (lit) / '0' (dark); width = len of a row.
FONT = {
    "0": ("111", "101", "101", "101", "111"),
    "1": ("010", "110", "010", "010", "111"),
    "2": ("111", "001", "111", "100", "111"),
    "3": ("111", "001", "111", "001", "111"),
    "4": ("101", "101", "111", "001", "001"),
    "5": ("111", "100", "111", "001", "111"),
    "6": ("111", "100", "111", "101", "111"),
    "7": ("111", "001", "001", "001", "001"),
    "8": ("111", "101", "111", "101", "111"),
    "9": ("111", "101", "111", "001", "111"),
    ":": ("0", "1", "0", "1", "0"),
}


def clock_text(hour24, minute, fmt24=False):
    """Format a 24h `hour24`/`minute` as the string the clock draws.

    fmt24=False -> 12-hour with no leading zero on the hour (0:xx and 12:xx both
    render as 12, 13:xx as 1), e.g. "9:05", "12:30". fmt24=True -> zero-padded
    24-hour, e.g. "09:05", "21:30". No AM/PM marker (no room for it at this size).
    """
    if fmt24:
        return f"{hour24 % 24:02d}:{minute:02d}"
    h12 = hour24 % 12 or 12
    return f"{h12}:{minute:02d}"


def _fit_scale(w, h, sample="88:88"):
    """Largest integer scale at which `sample` (the widest clock, two-digit hour)
    fits in w x h: glyph height GLYPH_H*scale <= h and total width <= w."""
    base = sum(len(FONT[c][0]) for c in sample)
    gaps = CHAR_GAP * (len(sample) - 1)
    s = max(1, h // GLYPH_H)
    while s > 1 and base * s + gaps > w:
        s -= 1
    return s


def layout(text, w=WIDTH, h=HEIGHT, scale=None):
    """Geometry for drawing `text`: (scale, x0, y0, total_w). x0/y0 center the
    block on the panel. Pure, so the centering is unit-testable. `scale` defaults
    to the largest that fits a two-digit-hour clock (so 9:05 and 12:05 share a
    size and the digits don't jump as the hour gains a digit)."""
    if scale is None:
        scale = _fit_scale(w, h)
    total = sum(len(FONT[c][0]) * scale for c in text) + CHAR_GAP * (len(text) - 1)
    x0 = (w - total) // 2
    y0 = (h - GLYPH_H * scale) // 2
    return scale, x0, y0, total


def render(text, *, w=WIDTH, h=HEIGHT, scale=None, colon_on=True,
           color=COLOR, bg=BG, brightness=1.0):
    """Render `text` (digits and ':') centered to a w*h*3 RGB framebuffer.

    `colon_on` False blanks the colon while keeping its width reserved, so a
    blinking colon never shifts the digits. `brightness` (0..1) dims the color,
    matching the visualizer's software brightness so the two displays agree.
    Returns a bytearray, row-major from the top-left (np_viz.render's contract).
    """
    def to_bytes(rgb):
        return tuple(min(255, max(0, int(c * brightness * 255.0 + 0.5))) for c in rgb)

    cr, cg, cb = to_bytes(color)
    br, bgc, bb = to_bytes(bg)
    buf = bytearray(w * h * 3)
    if (br, bgc, bb) != (0, 0, 0):
        for i in range(0, len(buf), 3):
            buf[i], buf[i + 1], buf[i + 2] = br, bgc, bb

    scale, cx, y0, _ = layout(text, w, h, scale)
    for ch in text:
        glyph = FONT[ch]
        width = len(glyph[0])
        if not (ch == ":" and not colon_on):
            for ry in range(GLYPH_H):
                bits = glyph[ry]
                for rx in range(width):
                    if bits[rx] != "1":
                        continue
                    for dy in range(scale):
                        py = y0 + ry * scale + dy
                        if not 0 <= py < h:
                            continue
                        rowbase = py * w * 3
                        for dx in range(scale):
                            px = cx + rx * scale + dx
                            if 0 <= px < w:
                                i = rowbase + px * 3
                                buf[i], buf[i + 1], buf[i + 2] = cr, cg, cb
        cx += width * scale + CHAR_GAP
    return buf


def _png_preview(path, text):
    """Upscaled PNG of one clock face — the off-Pi visual check (mirrors the
    NP_PNG path in np_display / np_matrix). Needs only PIL."""
    from PIL import Image
    buf = render(text, w=WIDTH, h=HEIGHT)
    img = Image.frombytes("RGB", (WIDTH, HEIGHT), bytes(buf))
    img = img.resize((WIDTH * 8, HEIGHT * 8), Image.NEAREST)
    img.save(path)
    print(f"wrote {path} ({text!r})")


def _ascii_preview(text):
    """Render `text` and print it as ASCII so the layout is visible with no deps."""
    buf = render(text)
    for py in range(HEIGHT):
        row = "".join("#" if buf[(py * WIDTH + px) * 3] else " " for px in range(WIDTH))
        print(row)


def main():
    text = sys.argv[1] if len(sys.argv) > 1 else "12:08"
    png = os.environ.get("NP_PNG")
    if png:
        _png_preview(png, text)
    else:
        _ascii_preview(text)


if __name__ == "__main__":
    sys.exit(main())
