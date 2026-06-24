# Now-Playing appliance

A standalone "now playing" desk appliance: a room mic hears music, the song is
recognized, and cover art + a synced spectrum/lyrics visualization are rendered on
local displays. Currently a Raspberry Pi; being migrated to two ESP32-S3 boards
(see `docs/esp32-appliance-design.md`). This glossary covers terms specific to the
**Board 1 viz / LedFx-look** work; see `docs/adr/` for decisions.

## Language

**On-chip**:
Rendering and audio analysis running on the ESP32-S3 itself, with no external
computer in the signal path. The product goal.
_Avoid_: standalone (overloaded), local.

**Host LedFx**:
Real LedFx running on a separate computer (a PC or Pi), used **only at the bench**
for authoring looks and as an A/B reference — never shipped in the product.
_Avoid_: cloud LedFx (a rejected architecture, not this).

**The look**:
The visual output aesthetic, as opposed to the UI or the effect code. The thing
being matched to LedFx. Splits into spectrum/EQ looks (fixed by the DSP port) and
GIF looks (independent of it).

**DSP pipeline** (a.k.a. the audio-analysis pipeline):
LedFx's shared audio processing — the source of its visual quality, distinct from
its (trivial) effect draw code. The thing being ported on-chip.

**Per-band adaptive AGC**:
Dividing each spectrum band by its own slow-decaying rolling peak so quiet sounds
still fill the bars and the spectrum stays balanced. LedFx's `mel_gain`. The fix
for WLED's "bass drowns treble".
_Avoid_: AGC (unqualified — WLED's global volume AGC is a different, weaker thing).

**db_spl gate** (hard silence gate):
Zeroing the entire spectrum below a loudness threshold so bars rest flat in a quiet
room. A hard gate, unlike WLED's soft `soundSquelch`.

**Melbank**:
The perceptually/log-spaced set of frequency bands fed to a visualization. WLED's
`fftResult[]` (16 GEQ bands) is its rough equivalent.

**A/B oracle** (the rig):
The wired Adalight setup (host LedFx serial → USB → WLED serial-in → same panel)
used to compare on-chip output against LedFx output without wifi contention.

**Gifplayer / Keybeat2d**:
Two LedFx GIF-based effects. Gifplayer maps to WLED-MM's stock "Image" effect
(exists today); Keybeat2d is a GIF whose frames advance on the detected beat
(`samplePeak`) — a small new on-chip effect. Neither needs the DSP port.

## Example dialogue

> **Dev:** Will porting the DSP pipeline make Keybeat2d look right?
> **Doug:** No — Keybeat2d is a GIF look, it doesn't touch the melbank. The DSP
> port is for the spectrum/EQ looks. Keybeat2d just needs beat detection, which
> WLED already has.
> **Dev:** And to check the spectrum port matches LedFx?
> **Doug:** A/B it on the oracle — wired Adalight, host LedFx vs on-chip, same
> panel. No wifi, so the comparison is clean.
