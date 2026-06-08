#!/usr/bin/env python3
"""LED-matrix spectrum visualizer — heavy IO half (Display 2).

mic (arecord) -> numpy FFT -> np_viz (pure render) -> HUB75 panel via
hzeller `rpi-rgb-led-matrix`. This is the quarantined-IO counterpart to the
pure, unit-tested np_viz: numpy, the rgbmatrix C-extension, PIL, and ALSA all
live here, so np_viz stays runnable on any machine (the same split as
np_display vs np_progress).

Like recognizer's lazy shazamio import, numpy and rgbmatrix are imported only
when actually used, so this module (and its NP_PNG preview) imports fine on a
host that has neither.

Run:
    python3 np_matrix.py                       # drive the panel from the mic
    NP_PNG=/tmp/viz.png python3 np_matrix.py    # off-Pi: contact sheet of all
                                                # 10 modes from a demo spectrum
    NP_VIZ_MODE=6 NP_PNG=/tmp/viz.png python3 np_matrix.py   # just one mode

The FFT half mirrors the browser AnalyserNode the songid visualizer used: a
Blackman window, magnitude normalised by FFT size, EMA-smoothed by
`smoothing`, then dB-scaled between `min_db`/`max_db` to the 0..1 the shader's
texture carried — so np_viz sees the same spectrum shape it did in the browser.
"""
import os
import subprocess
import sys
import time

import np_config
import np_viz

FFT_SIZE = 2048          # matches viz.js; 44.1k/2048 -> ~21Hz bins, 1024 of them
SAMPLE_RATE = 44100


# --- spectrum: mic -> 0..1 per-FFT-bin magnitudes (numpy) -------------------

class Spectrum:
    """Streams raw mono PCM from the mic and turns each FFT_SIZE window into a
    0..1 magnitude array shaped like the browser's getByteFrequencyData."""

    def __init__(self, mic, smoothing=0.6, min_db=-100.0, max_db=-30.0):
        import numpy as np                       # lazy: host preview needs none
        self.np = np
        self.window = np.blackman(FFT_SIZE)
        self.smoothing = smoothing
        self.min_db, self.max_db = min_db, max_db
        self.smooth = np.zeros(FFT_SIZE // 2 + 1)
        # Persistent arecord reading raw little-endian S16 mono to stdout.
        self.proc = subprocess.Popen(
            ["arecord", "-D", mic, "-t", "raw", "-f", "S16_LE",
             "-r", str(SAMPLE_RATE), "-c", "1", "-q"],
            stdout=subprocess.PIPE)
        self._bytes_per_frame = FFT_SIZE * 2     # 16-bit mono

    def read(self):
        """Next spectrum as a python list of 0..1 magnitudes (bass->treble),
        or None if the mic stream ended."""
        np = self.np
        raw = self.proc.stdout.read(self._bytes_per_frame)
        if len(raw) < self._bytes_per_frame:
            return None
        samples = np.frombuffer(raw, dtype="<i2").astype(np.float32) / 32768.0
        mag = np.abs(np.fft.rfft(samples * self.window)) / FFT_SIZE
        # EMA smoothing in the magnitude domain, like AnalyserNode.
        self.smooth = self.smoothing * self.smooth + (1.0 - self.smoothing) * mag
        with np.errstate(divide="ignore"):
            db = 20.0 * np.log10(self.smooth + 1e-12)
        norm = np.clip((db - self.min_db) / (self.max_db - self.min_db), 0.0, 1.0)
        return norm.tolist()

    def close(self):
        try:
            self.proc.terminate()
        except Exception:
            pass


# --- config -----------------------------------------------------------------

def _cfg():
    """Visualizer settings from config.toml [visualizer], with np_viz defaults."""
    g = lambda *p, **k: np_config.get("visualizer", *p, **k)
    return dict(
        mode=int(os.environ.get("NP_VIZ_MODE", g("mode", default=np_viz.MODE_DEFAULT))),
        gain=float(g("gain", default=1.0)),
        brightness=float(g("brightness", default=1.0)),
        fps=float(g("fps", default=30.0)),
        rows=int(g("rows", default=np_viz.HEIGHT)),
        cols=int(g("cols", default=np_viz.WIDTH)),
        chain=int(g("chain", default=1)),
        parallel=int(g("parallel", default=1)),
        mapping=g("gpio_mapping", default="adafruit-hat"),
        slowdown=int(g("slowdown_gpio", default=2)),
        pwm_bits=int(g("pwm_bits", default=11)),
        hw_brightness=int(g("hw_brightness", default=70)),
        drop_privileges=bool(g("drop_privileges", default=False)),
    )


# --- off-Pi preview: contact sheet of all modes -----------------------------

def _png_preview(path):
    """Render every mode (or just NP_VIZ_MODE) from a demo spectrum to a single
    labelled PNG — the off-Pi visual check, mirroring np_display's NP_PNG path.
    Needs only PIL + np_viz (no numpy, no mic, no matrix)."""
    from PIL import Image, ImageDraw
    cfg = _cfg()
    levels = np_viz.log_gravity(
        [v for v in np_viz.demo_spectrum()], out_sz=np_viz.AUDIO_SZ)
    modes = [cfg["mode"]] if "NP_VIZ_MODE" in os.environ else list(np_viz.MODE_NAMES)
    scale, pad, label_h = 6, 8, 14
    cw, ch = np_viz.WIDTH * scale, np_viz.HEIGHT * scale
    ncol = 2 if len(modes) > 1 else 1
    nrow = (len(modes) + ncol - 1) // ncol
    sheet = Image.new("RGB", (ncol * (cw + pad) + pad,
                              nrow * (ch + label_h + pad) + pad), (20, 20, 20))
    draw = ImageDraw.Draw(sheet)
    for i, m in enumerate(modes):
        buf = np_viz.render(levels, mode=m, gain=cfg["gain"],
                            brightness=cfg["brightness"])
        tile = Image.frombytes("RGB", (np_viz.WIDTH, np_viz.HEIGHT), bytes(buf))
        tile = tile.resize((cw, ch), Image.NEAREST)
        c, r = i % ncol, i // ncol
        x = pad + c * (cw + pad)
        y = pad + r * (ch + label_h + pad)
        draw.text((x, y), f"{m}: {np_viz.MODE_NAMES[m]}", fill=(200, 200, 200))
        sheet.paste(tile, (x, y + label_h))
    sheet.save(path)
    print(f"wrote {path} ({len(modes)} mode(s))")


# --- live: drive the panel --------------------------------------------------

def _run_panel():
    from rgbmatrix import RGBMatrix, RGBMatrixOptions
    from PIL import Image
    cfg = _cfg()
    opts = RGBMatrixOptions()
    opts.rows, opts.cols = cfg["rows"], cfg["cols"]
    opts.chain_length, opts.parallel = cfg["chain"], cfg["parallel"]
    opts.hardware_mapping = cfg["mapping"]
    opts.gpio_slowdown = cfg["slowdown"]
    opts.pwm_bits = cfg["pwm_bits"]
    opts.brightness = cfg["hw_brightness"]
    # rgb-matrix drops root to user `daemon` after GPIO init by default. That
    # would leave our post-init arecord (and Mode 10's art-file reads) running as
    # `daemon`, which isn't in the audio group — the mic open then fails with
    # "Cannot get card index". Keep privileges; this is a dedicated appliance proc.
    opts.drop_privileges = 1 if cfg["drop_privileges"] else 0
    matrix = RGBMatrix(options=opts)
    canvas = matrix.CreateFrameCanvas()

    mic = np_config.get("audio", "mic", default="plughw:CARD=Device,DEV=0")
    spec = Spectrum(mic)
    levels = [0.0] * np_viz.AUDIO_SZ
    frame_dt = 1.0 / max(cfg["fps"], 1.0)
    print(f"visualizer up: mode {cfg['mode']} ({np_viz.MODE_NAMES[cfg['mode']]}), "
          f"{cfg['cols']}x{cfg['rows']} via {cfg['mapping']}")
    try:
        while True:
            t0 = time.monotonic()
            freq = spec.read()
            if freq is None:
                break
            levels = np_viz.log_gravity(freq, prev=levels)
            buf = np_viz.render(levels, mode=cfg["mode"], gain=cfg["gain"],
                               brightness=cfg["brightness"],
                               w=cfg["cols"], h=cfg["rows"])
            img = Image.frombytes("RGB", (cfg["cols"], cfg["rows"]), bytes(buf))
            canvas.SetImage(img)
            canvas = matrix.SwapOnVSync(canvas)
            time.sleep(max(0.0, frame_dt - (time.monotonic() - t0)))
    finally:
        spec.close()


def main():
    png = os.environ.get("NP_PNG")
    if png:
        _png_preview(png)
    else:
        _run_panel()


if __name__ == "__main__":
    sys.exit(main())
