# Board 1 — Keybeat 2D (beat-synced GIF) assets

The **Keybeat 2D** effect (WLED **fx 231**, "Keybeat 2D ☾") is an on-chip port of LedFx's
Keybeat2d: it plays a GIF whose key frames are locked to the music's beat. The effect *code*
lives in the WLED-MM fork (`~/Code/WLED-MM` branch `mdev`, commit adding
`wled00/keybeat_loader.cpp` + the FX.cpp/FX.h/FX_fcn.cpp/fcn_declare.h hooks). This folder
holds the **nowplaying-side assets** that effect needs, which are *not* in the fork.

Six of LedFx's 14 Keybeat2d presets are ported: **Blade, Bruce, Bumble, Moonman, Snoopy,
Zilla** (WLED presets **10–15**).

## How the effect works (why these files exist)

- The GIF decoder is **sequential-only**, but beat-locked playback needs **random** frame
  access (jump back to an early key frame on loop). So on load the effect **pre-decodes every
  frame into a PSRAM RGB565 buffer** and indexes it — no file IO on the render path. (The S3
  has 8 MB PSRAM; the biggest preset, Blade, is 233 frames ≈ 1 MB.)
- A WLED segment has nowhere to hold a long `beat_frames` string, so per-GIF beat data travels
  in a **sidecar text file `/<gif>.kb`** uploaded next to the GIF:
  ```
  line 1: beat_frames        e.g. "2 7 10 15 21"   (space separated; may be empty)
  line 2: <ping_pong> <half_beat>   e.g. "1 0"      (0/1; half_beat currently unused)
  line 3: frame count        e.g. "23"             (lets the loader size PSRAM in one pass)
  ```
- **Beat sync is a phase-locked tempo oscillator**, not per-peak stepping. WLED's
  AudioReactive `samplePeak` is *onset* detection (fires several times per beat on dense
  music), so stepping on every peak looked "super fast" and chased off-beats. Instead a tempo
  oscillator free-runs and steps key frames on its *predicted* beat; peaks only correct
  tempo/phase when they land near an expected beat. Freezes on silence; reacquires tempo if
  lock is lost. The **"Auto"** checkbox (o1) injects a steady self-test beat (animates with no
  audio); the **Speed** slider (sx) scales tempo. Tunables are the `KB_*` macros + the lock
  window in `keybeat_loader.cpp`.

## Assets

`assets/` holds the 6 pre-converted **64×32 GIFs** (LedFx ships some as `.webp`, which the
on-chip decoder can't read, and full-size frames blow up PSRAM — so everything is pre-sized to
the panel) plus their `.kb` sidecars. `manifest.json` records frame counts + final beat_frames.

`genkb.py` regenerates them from the LedFx asset folder
(`~/Code/LedFx/ledfx_assets/gifs/`): it fits each source to 64×32 (contain/fill per the LedFx
preset's `keep_aspect`/`force_fit`), bakes brightness + `skip_frames`, adjusts `beat_frames`
for skipped frames, and clamps indices to the saved frame count. Run with
`uv run --with pillow python3 genkb.py` (writes to `kb_assets/`).

`presets-keybeat.json` is the 6 WLED preset entries (keys 10–15). Merge into the board's
`/presets.json` — **don't overwrite preset 3 ("mountain", fx 230)**, the shipped boot look.

## Deploy to the board

```bash
IP=wled.local   # ≈ 192.168.1.117 (DHCP — re-check)
# 1) upload GIFs + sidecars to LittleFS root
for f in assets/*.gif assets/*.kb; do
  curl -s -F "data=@$f;filename=/$(basename $f)" "http://$IP/edit" -o /dev/null -w "$f %{http_code}\n"
done
# 2) merge presets-keybeat.json into /presets.json (preserve existing keys, esp. "3"),
#    then re-upload presets.json via http://$IP/edit
# 3) flash the fork firmware that contains fx 231:
#    cd ~/Code/WLED-MM && ~/.local/bin/pio run -e board1 -t upload   # /dev/ttyACM0
```

Activate one without a preset:
```bash
curl -s "http://$IP/json/state" -X POST -H 'Content-Type: application/json' \
  -d '{"on":true,"bri":180,"seg":[{"id":0,"fx":231,"n":"zilla1.gif","sx":128,"o1":false}]}'
```
`n` = segment name = the GIF filename (and the loader reads `/<n>.kb` beside it). `o1`=Auto
test beat. Restore the shipped look with `{"ps":3}`.
