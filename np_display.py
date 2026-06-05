#!/usr/bin/env python3
"""Now-playing framebuffer display: portrait album-art card + re-check button.

Library:  np_display.show(title, artist, album=, year=, art=PILImage, status=)
Touch:    np_display.in_button(panel_x, panel_y) -> bool  (panel coords 800x480)
Run:      python3 np_display.py ["Title"] ["Artist"]
Rotate:   NP_ROTATE=90 (default, CW) or 270 (CCW) to match the physical mount.
"""
import os, sys, hashlib
import numpy as np
from PIL import Image, ImageDraw, ImageFont

FB = "/dev/fb0"
PANEL_W, PANEL_H = 800, 480
ROTATE = int(os.environ.get("NP_ROTATE", "90"))
CANVAS_W, CANVAS_H = PANEL_H, PANEL_W            # portrait design canvas 480x800
FONT_DIR = "/usr/share/fonts/truetype/dejavu"
BUTTON = (80, 706, 400, 770)                     # re-check button, CANVAS coords

def font(name, size):
    return ImageFont.truetype(os.path.join(FONT_DIR, name), size)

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

def compose(title, artist, album=None, year=None, art=None, status=None):
    img = Image.new("RGB", (CANVAS_W, CANVAS_H), (0,0,0))
    d = ImageDraw.Draw(img)
    m = 40
    d.text((m, 28), "NOW PLAYING", font=font("DejaVuSans-Bold.ttf", 20), fill=(110,110,110))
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
    # re-check button (or a status while busy)
    x0,y0,x1,y1 = BUTTON
    busy = status is not None
    d.rounded_rectangle(BUTTON, radius=14, fill=(28,28,30),
                        outline=(70,70,78) if busy else (95,95,102), width=2)
    label = status if busy else "RE-CHECK"
    lf = font("DejaVuSans-Bold.ttf", 24)
    d.text(((x0+x1)/2 - d.textlength(label, font=lf)/2, (y0+y1)/2 - 16),
           label, font=lf, fill=(150,170,205) if busy else (215,215,215))
    return img

def to_fb(img):
    if ROTATE == 90:   img = img.rotate(-90, expand=True)   # clockwise
    elif ROTATE == 270: img = img.rotate(90, expand=True)   # counter-clockwise
    if img.size != (PANEL_W, PANEL_H):
        raise ValueError(f"frame {img.size} != {(PANEL_W, PANEL_H)}")
    a = np.asarray(img, dtype=np.uint16)
    rgb565 = ((((a[:,:,0]>>3)&0x1F)<<11) | (((a[:,:,1]>>2)&0x3F)<<5) | ((a[:,:,2]>>3)&0x1F)).astype("<u2")
    with open(FB, "wb") as f:
        f.write(rgb565.tobytes())

def show(title, artist, album=None, year=None, art=None, status=None):
    to_fb(compose(title, artist, album, year, art, status))

def panel_to_canvas(fx, fy):
    """Map a touch point in panel pixels (800x480) to portrait canvas (480x800)."""
    if ROTATE == 90:
        return fy, (CANVAS_H - 1 - fx)
    if ROTATE == 270:
        return (CANVAS_W - 1 - fy), fx
    return fx, fy

def in_button(fx, fy):
    cx, cy = panel_to_canvas(fx, fy)
    x0,y0,x1,y1 = BUTTON
    return x0 <= cx <= x1 and y0 <= cy <= y1

if __name__ == "__main__":
    title  = sys.argv[1] if len(sys.argv) > 1 else "Get Lucky"
    artist = sys.argv[2] if len(sys.argv) > 2 else "Daft Punk"
    show(title, artist, album="Random Access Memories", year="2013")
    print(f"displayed {title!r} - {artist!r}  (ROTATE={ROTATE})")
