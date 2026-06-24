# On-chip GEQ DSP — Board 1 (the LedFx-look spectrum)

**Status:** SHIPPED + verified on hardware 2026-06-23 (Doug: "looks great, lock it").
**Implements:** ADR 0001 (`docs/adr/0001-onchip-ledfx-dsp-port.md`).
**Seam:** `postProcessFFTResults()` in WLED-MM's vendored
`wled-audioreactive/audio_reactive.h`, behind `#define LFX_DSP 1`. Vendored copy +
apply/build/flash notes: `firmware/board1/wled-mm/`.

> **The plan was "port LedFx's DSP chain verbatim." That failed on WLED's input and we
> ended up somewhere different and better.** This doc records the FINAL design and *why*
> the literal LedFx chain didn't work — so nobody re-derives the dead ends. The original
> LedFx transcription (mel_gain / common_filter / db_spl, with citations) is in git
> history of this file if needed.

---

## The final design — per-band "energy above a slow mean"

Per audio frame, for each of the 16 GEQ bands `i`:

```
v       = fftCalc[i] * pink[i] * downscale          # WLED conditioning, kept
mean[i] = ExpFilter(v, alpha=LFX_MEAN_ALPHA)        # SLOW symmetric mean (~8s), per band
ratio   = v / max(mean[i], LFX_PEAK_FLOOR)          # how far above its own baseline
out     = clamp((ratio - LFX_LIFT) * LFX_SENS, 0,1) # rest dark, climb on a beat
if i is the top band: out *= LFX_TOP_ATTEN          # tame the constant Nyquist artifact
out     = gravity_smooth(out)                       # fast rise / slow fall ExpFilter
out     = max(out, LFX_REST)                         # resting bottom row, always on
fftResult[i] = round(out * 255)
silence (!noiseGateOpen): ratio forced 0 -> every bar sits flat at LFX_REST
```

Fix `fftResult[]` once and **every** spectrum effect inherits the look — the mountain
preset uses fx 230 (Equalizer LF), but stock GEQ (fx 139) etc. all benefit. No per-effect
work, exactly as ADR 0001 intended.

### Why "ratio over a slow mean" is the whole trick

A bar shows `v` relative to that band's **slowly-adapting baseline**. A drum hit pushes
`v` far above the mean → tall bar; between hits `v ≈ mean` → bar rests low. The mean is
slow (~8 s), so it barely moves on any single transient — which is what makes the beat
*visible* and kills the pumping that every faster reference caused (see dead ends below).

## Tuning knobs (final calibrated values — top of `postProcessFFTResults`)

| macro | value | role |
|---|---|---|
| `LFX_MEAN_ALPHA` | 0.003 | per-band mean time constant (~8 s). Slow ⇒ no pumping. |
| `LFX_PEAK_FLOOR` | 40.0 | min mean (raw-v units) → suppresses dead bands' noise. |
| `LFX_LIFT` | 0.8 | ratio below this ⇒ dark (bars rest low between beats). |
| `LFX_SENS` | 1.2 | how hard a bar climbs above the mean. |
| `LFX_SMOOTH_RISE` / `LFX_SMOOTH_DECAY` | 0.90 / 0.35 | gravity: fast pop up, glide down. |
| `LFX_REST` | 0.04 | resting baseline ≈ 1 bottom row, **always on** (LedFx look). |
| `LFX_TOP_ROLLOFF` / `LFX_TOP_ATTEN` | 1 / 0.50 | top band carries a constant artifact; attenuate it. |
| `soundSquelch` (runtime, not a macro) | 40 | RMS silence gate; below this the gate closes. |

The `ExpFilter` primitive (`s = a·v + (1−a)·s`, `a = rise if v>s else decay`) and the
`#if LFX_DSP … #else <stock WLED> #endif` wrapper are unchanged from the first cut.

## Dead ends (why the literal LedFx chain failed — do not retry these)

1. **Power curve (`x^1.96`) on raw bands → treble annihilated.** WLED's `fftCalc` bands
   span ~200:1 (bass≈1000, treble≈5); squaring expands that to 40000:1. LedFx only gets
   away with it because its *filterbank* pre-normalizes bands to ~[0,1] first. We have no
   such filterbank, so any power curve on raw bands kills the highs.
2. **`mel_gain` (a single global divisor) → AGC "pumping."** Any shared divisor driven by
   the loudest band means every beat (kick spikes the max) ducks *all other* bands. Reads
   as "all bars drop on the beat." Slowing its rise only reduced it; the coupling is
   structural. **No shared global gain.**
3. **Per-band rolling PEAK normalize → snap-duck + flat beats.** A broadband snap spikes
   every band's peak (fast rise), so for ~0.5 s afterward every band is divided by the
   inflated peak → all bars sink. And a band's own beat raises its peak in lockstep → the
   bar never rises → no visible beat. The slow **mean** (not peak) is what fixed both.
4. **LedFx's slow time constants froze the bars.** `mel_gain` decay 0.01 holds the ceiling
   ~5 s, so after any loud moment everything stayed suppressed. On-chip needs fast recovery.
5. **`common_filter`/`diff_filter` transient pair → "random sparkle."** Disabled
   (`LFX_USE_COMMON_DIFF 0`).
6. **Silence gating on a frequency-domain level is fooled by a constant Nyquist artifact.**
   The top FFT bin carries a fixed ~3321 spike (I2S-mic/HUB75 noise) — *higher* than most
   music — so a `rawMax` gate never closes. The robust gate is WLED's **time-domain RMS**
   `noiseGateOpen` (squelch 40); a single low-energy bin can't hold it open.

## Open / deferred

- **Mean-vs-silence edge:** the baseline is always on, including true silence (a calm flat
  line). Doug approved this; if a fully-dark idle is wanted later, gate `LFX_REST` on a
  music-present signal better than the binary RMS gate.
- **Persistence:** the edited file is under `.pio/libdeps/`; re-apply from
  `firmware/board1/wled-mm/` after a `pio` dep refresh (README there).
- **A/B oracle** (wired Adalight vs host LedFx) was never stood up — we tuned by eye +
  serial telemetry against the panel instead, which converged fine. The oracle remains
  available if a closer match to a specific LedFx preset is wanted.
</content>
