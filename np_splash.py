#!/usr/bin/env python3
"""Boot splash for the now-playing appliance.

Paints a single "warming up" frame to the panel so the ~30s cold boot is never a
blank screen. Run once at boot by a oneshot unit ordered after
nowplaying-prep (which frees the framebuffer) and before nowplaying (the app),
which overwrites it with the first real frame.

Reuses np_display for canvas size, fonts, centring, and the /dev/fb0 + rotation
path — this module only decides what the splash says.
"""
import os

from PIL import Image, ImageDraw

import np_display as D


def compose_splash(message="Warming up…", sub="now playing"):
    img = Image.new("RGB", (D.CANVAS_W, D.CANVAS_H), (0, 0, 0))
    d = ImageDraw.Draw(img)
    D._center(d, 28, "NOW PLAYING", D.font("DejaVuSans-Bold.ttf", 20), (110, 110, 110))
    D._center(d, D.CANVAS_H // 2 - 30, message, D.font("DejaVuSans-Bold.ttf", 44),
              (215, 215, 215))
    D._center(d, D.CANVAS_H // 2 + 28, sub, D.font("DejaVuSans.ttf", 24),
              (130, 130, 130))
    return img


if __name__ == "__main__":
    img = compose_splash()
    # NP_PNG=path renders to a file instead of /dev/fb0 (off-Pi preview).
    out = os.environ.get("NP_PNG")
    if out:
        img.save(out)
        print(f"wrote {out}  ({img.size[0]}x{img.size[1]} portrait canvas)")
    else:
        D.to_fb(img)
        print(f"displayed splash  (ROTATE={D.ROTATE})")
