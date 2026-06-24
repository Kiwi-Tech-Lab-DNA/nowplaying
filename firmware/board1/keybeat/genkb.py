import os, json
from PIL import Image, ImageSequence, ImageEnhance

SRC = "/home/doug/Code/LedFx/ledfx_assets/gifs"
OUT = "kb_assets"
W, H = 64, 32

# (out_name, src_file, beat_frames, brightness, ping_pong, skip_frames, fit)
# fit: "contain" (aspect, letterbox) or "fill" (stretch to 64x32)
PRESETS = [
 ("blade.gif",   "blade.webp",  "0 10 20 30 40 54 65 75 83 92 103 110 120 130 140 150 159 170 178 188 198 213 222 225 228 231", 1.00, False, "",  "contain"),
 ("bruces1.gif", "bruces1.gif", "0 12 20 30 41 57 72 82 96 107 119 127", 0.79, True,  "", "contain"),
 ("bumble.gif",  "bumble.gif",  "0 9 19 29 39 49 57", 0.79, True,  "", "contain"),
 ("moonman.gif", "moonman.gif", "0 7 13", 1.00, True,  "", "contain"),
 ("snoopy.gif",  "snoopy.gif",  "7 17 27 36 45", 1.00, False, "1", "fill"),
 ("zilla1.gif",  "zilla1.gif",  "2 7 10 15 21", 0.79, False, "", "contain"),
]

def parse_ints(s):
    return sorted({int(x) for x in s.split()}) if s.strip() else []

def adjust_beats(beats, skips):
    # LedFx algorithm: remove skipped frames, shift beat indices
    beats = list(beats)
    for skip_index in reversed(skips):
        for bi in range(len(beats)-1, -1, -1):
            if beats[bi] > skip_index:
                beats[bi] -= 1
            elif beats[bi] == skip_index:
                del beats[bi]
    return beats

def fit_frame(im, mode):
    im = im.convert("RGB")
    canvas = Image.new("RGB", (W, H), (0,0,0))
    if mode == "fill":
        canvas.paste(im.resize((W, H), Image.LANCZOS), (0,0))
    else:  # contain
        scale = min(W/im.width, H/im.height)
        nw, nh = max(1,int(im.width*scale)), max(1,int(im.height*scale))
        r = im.resize((nw, nh), Image.LANCZOS)
        canvas.paste(r, ((W-nw)//2, (H-nh)//2))
    return canvas

manifest = []
for out_name, src, beat_s, bright, ping_pong, skip_s, fit in PRESETS:
    im = Image.open(os.path.join(SRC, src))
    frames = [f.copy() for f in ImageSequence.Iterator(im)]
    n0 = len(frames)
    skips = parse_ints(skip_s)
    beats = parse_ints(beat_s)
    # bake skip
    kept = [f for i,f in enumerate(frames) if i not in skips]
    beats = adjust_beats(beats, skips)
    # process frames: fit + brightness
    out_frames = []
    for f in kept:
        ff = fit_frame(f, fit)
        if abs(bright-1.0) > 1e-3:
            ff = ImageEnhance.Brightness(ff).enhance(bright)
        out_frames.append(ff)
    # save 64x32 gif, palette per-frame to keep colors
    out_path = os.path.join(OUT, out_name)
    out_frames[0].save(out_path, save_all=True, append_images=out_frames[1:],
                       duration=80, loop=0, disposal=2, optimize=False)
    # sidecar
    kb_path = out_path + ".kb"
    with open(kb_path, "w") as fh:
        fh.write(" ".join(str(b) for b in beats) + "\n")
        fh.write(f"{1 if ping_pong else 0} 0\n")  # pingpong halfbeat
    sz = os.path.getsize(out_path)
    manifest.append(dict(name=out_name, frames=len(out_frames), src_frames=n0,
                         beat_frames=beats, ping_pong=ping_pong, gif_bytes=sz))
    print(f"{out_name:14s} frames {n0}->{len(out_frames)}  beats={beats}  pp={ping_pong}  {sz//1024}KB")

json.dump(manifest, open(os.path.join(OUT,"manifest.json"),"w"), indent=2)
print("\nTotal gif bytes:", sum(m['gif_bytes'] for m in manifest)//1024, "KB")
