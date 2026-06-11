#!/usr/bin/env python3
"""Pure lyrics renderer for Display 2 — the LED-matrix one-word-at-a-time mode.

The visualizer can show a song's lyrics as single words flashing in time with
the music (mode np_control.LYRICS_MODE). This module is the stdlib-only half of
that: LRC parsing, the per-word timing model, the bitmap word font + centered
render, and the JSON sync-file format — so it's unit-testable on any machine, the
same pure-vs-IO split as np_clock/np_control vs np_matrix (np_matrix owns the mic,
the panel, and the wall clock; it polls load_sync() and draws render()).

Why a word-timing MODEL: free synced lyrics (LRCLIB) are timestamped per *line*,
not per *word*. To flash one word at a time we interpolate within each line —
spread its words across the line's window, weighted by word length so longer
words hold the screen longer. It's an estimate (±, like the progress bar), not
true karaoke timing, but reads as "in time with the music". Instrumental gaps /
line slack fall out for free: word_at() returns None between a line's last word
and the next line, so the caller draws black.

render() returns the SAME framebuffer contract as np_viz/np_clock: a bytearray of
length w*h*3, row-major from the TOP-LEFT, so it drops straight into a PIL Image.

    python3 np_lyrics.py "HELLO"                      # ASCII preview to stdout
    NP_PNG=/tmp/word.png python3 np_lyrics.py LOVE     # off-Pi visual preview
"""
import bisect
import json
import os
import re
import sys
import zlib

# Panel default geometry (overridable per call). Matches np_viz's 64x32 but kept
# local so lyrics has no dependency on the visualizer module (np_clock's posture).
WIDTH = 64
HEIGHT = 32

# Warm near-white words on black — bright and bold so a single word reads across a
# room. Floats 0..1; brightness folds in at draw (matching the panel-wide dim).
COLOR = (1.0, 0.95, 0.82)
BG = (0.0, 0.0, 0.0)

GLYPH_H = 5          # every glyph is 5 rows tall
CHAR_GAP = 1         # blank columns between glyphs, in font units (scaled at draw)

# A compact uppercase bitmap font — A-Z, 0-9, and the punctuation lyric words use.
# Each row is a string of '1' (lit) / '0' (dark); a glyph's width = len of a row,
# so glyphs are variable-width (M/W are 5 wide, the rest 3, the apostrophe 1).
# Lowercase is uppercased and unknown characters are dropped at render time.
FONT = {
    "A": ("010", "101", "111", "101", "101"),
    "B": ("110", "101", "110", "101", "110"),
    "C": ("011", "100", "100", "100", "011"),
    "D": ("110", "101", "101", "101", "110"),
    "E": ("111", "100", "110", "100", "111"),
    "F": ("111", "100", "110", "100", "100"),
    "G": ("011", "100", "101", "101", "011"),
    "H": ("101", "101", "111", "101", "101"),
    "I": ("111", "010", "010", "010", "111"),
    "J": ("001", "001", "001", "101", "010"),
    "K": ("101", "110", "100", "110", "101"),
    "L": ("100", "100", "100", "100", "111"),
    "M": ("10001", "11011", "10101", "10001", "10001"),
    "N": ("1001", "1101", "1011", "1001", "1001"),
    "O": ("010", "101", "101", "101", "010"),
    "P": ("110", "101", "110", "100", "100"),
    "Q": ("010", "101", "101", "011", "001"),
    "R": ("110", "101", "110", "101", "101"),
    "S": ("011", "100", "010", "001", "110"),
    "T": ("111", "010", "010", "010", "010"),
    "U": ("101", "101", "101", "101", "111"),
    "V": ("101", "101", "101", "101", "010"),
    "W": ("10001", "10001", "10101", "11011", "10001"),
    "X": ("101", "101", "010", "101", "101"),
    "Y": ("101", "101", "010", "010", "010"),
    "Z": ("111", "001", "010", "100", "111"),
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
    "'": ("1", "1", "0", "0", "0"),
    ":": ("0", "1", "0", "1", "0"),   # used by the M:SS debug position overlay
    "-": ("000", "000", "111", "000", "000"),
    "!": ("1", "1", "1", "0", "1"),
    "?": ("110", "001", "010", "000", "010"),
    ".": ("0", "0", "0", "0", "1"),
    ",": ("0", "0", "0", "1", "1"),
}


# --- LRC parsing ------------------------------------------------------------

# One timestamp tag, [mm:ss] or [mm:ss.xx] (xx = hundredths/thousandths). A line
# may carry several (the same lyric shown at multiple times); each becomes an
# entry. Metadata tags like [ar:...] have a non-numeric "minute" and are skipped.
_TS = re.compile(r"\[(\d+):(\d{1,2}(?:\.\d+)?)\]")


def parse_lrc(text):
    """Parse LRC `text` into time-sorted [(seconds, line_text), …].

    Keeps lines with EMPTY text (an instrumental marker in LRC) — word_timeline
    uses them as the end of the previous line's singing window. A line with no
    valid timestamp (plain metadata, or non-LRC plain lyrics) is dropped. Never
    raises: anything unparseable just yields fewer entries."""
    out = []
    for raw in (text or "").splitlines():
        stamps = list(_TS.finditer(raw))
        if not stamps:
            continue
        words = raw[stamps[-1].end():].strip()
        for m in stamps:
            secs = int(m.group(1)) * 60 + float(m.group(2))
            out.append((secs, words))
    out.sort(key=lambda e: e[0])
    return out


# Timing-model tunables. Words flow from a line's LRC timestamp at a natural
# SINGING PACE — a per-word base + per-character time — rather than stretching to
# fill the whole gap to the next line (lines are usually sung in a quick burst,
# then a pause). WORD_BASE/SEC_PER_CHAR set that pace; MIN_WORD floors a tiny word
# so it still registers; MAX_LINE_SPAN caps a very long line; FINAL_LINE_SPAN is
# the assumed window of the last line. When a line's words finish before the next
# line, the remaining gap is wordless (→ the ribbon / black).
WORD_BASE = 0.12         # seconds of screen time every word gets…
SEC_PER_CHAR = 0.06      # …plus this per character (longer words hold longer)
MIN_WORD = 0.18
MAX_LINE_SPAN = 8.0
FINAL_LINE_SPAN = 4.0


def word_timeline(lines, *, duration=None, word_base=WORD_BASE,
                  sec_per_char=SEC_PER_CHAR, min_word=MIN_WORD,
                  max_line_span=MAX_LINE_SPAN, final_line_span=FINAL_LINE_SPAN):
    """Turn parsed `lines` into [(start, end, word), …] for one-word display.

    Each word's *natural* duration is `word_base + sec_per_char*len(word)` (floored
    at `min_word`) — so a line flows at a roughly constant singing/speaking pace
    from its LRC timestamp `t_i`. If that natural run is shorter than the gap to
    the next line (the common case — a line sung, then a pause), the words finish
    early and the rest of the gap is wordless (the ribbon shows). If the run would
    overflow the gap (or `max_line_span`), it's compressed uniformly to fit. The
    last line uses `final_line_span` (or the song end, if `duration` is sooner).
    Returns a time-sorted list; gaps between a line's last word and the next line
    are simply absent (→ ribbon/black)."""
    out = []
    n = len(lines)
    for i, (t_i, text) in enumerate(lines):
        words = text.split()
        if not words:
            continue                       # instrumental marker — no words to show
        if i + 1 < n:
            gap = lines[i + 1][0] - t_i
        elif duration:
            gap = min(final_line_span, float(duration) - t_i)
        else:
            gap = final_line_span
        if gap <= 0:
            # real-world LRC carries duplicate (or decreasing) timestamps — e.g.
            # overlapping/backing-vocal lines sharing one time. Don't drop the
            # line: give it the capped natural window instead (the sort at the
            # end keeps the result time-ordered either way).
            gap = max_line_span
        durs = [max(min_word, word_base + sec_per_char * len(w)) for w in words]
        natural = sum(durs)
        budget = min(gap, max_line_span)
        scale = budget / natural if natural > budget else 1.0   # compress only if needed
        t = t_i
        for w, d in zip(words, durs):
            d *= scale
            out.append((t, t + d, w))
            t += d
    out.sort(key=lambda e: e[0])
    return out


# --- NetEase 'yrc' word-level lyrics (exact per-word timing, no interpolation) --

# A yrc lyric line is "[lineStartMs,lineDurMs](wStartMs,wDurMs,0)word (…)word …".
# Credit lines come as JSON ({"t":..,"c":[{"tx":..}]}) and don't match these.
_YRC_LINE = re.compile(r"^\s*\[(\d+),(\d+)\]")
_YRC_WORD = re.compile(r"\((\d+),(\d+),\d+\)([^()]*)")
YRC_GAP = 1.2            # max seconds a word lingers past its sung end before the
                         # ribbon takes over (a long break after a line goes wordless)


def is_yrc(text):
    """True if `text` is NetEase word-level 'yrc' (has inline per-word timing tags)
    rather than line-level LRC — the format switch build_timeline uses. A line
    must carry BOTH the [startMs,durMs] line header and a word tag: an LRC lyric
    whose *text* merely contains a "(12,34,0)"-shaped literal must not route the
    whole file to the yrc parser (it would parse to garbage timing)."""
    for ln in (text or "").splitlines():
        if _YRC_LINE.match(ln) and _YRC_WORD.search(ln):
            return True
    return False


def parse_yrc(text):
    """NetEase 'yrc' → time-sorted [(start_s, sung_end_s, word), …] with EXACT
    per-word timing (ms → s). Non-timing lines (JSON-form credits) are skipped."""
    out = []
    for ln in (text or "").splitlines():
        if not _YRC_LINE.match(ln):
            continue
        for m in _YRC_WORD.finditer(ln):
            start = int(m.group(1)) / 1000.0
            end = start + int(m.group(2)) / 1000.0
            word = m.group(3).strip()
            if word:
                out.append((start, end, word))
    out.sort(key=lambda e: e[0])
    return out


def word_timeline_yrc(text, *, min_word=MIN_WORD, yrc_gap=YRC_GAP):
    """Display timeline from NetEase 'yrc' word timings. Each word shows from its
    sung start and holds until the next word (contiguous within a line — no flicker),
    but never more than `yrc_gap` past its own sung end, so a long instrumental break
    after a line becomes a wordless gap (the ribbon) instead of a frozen word."""
    raw = parse_yrc(text)
    n = len(raw)
    out = []
    for i, (start, sung_end, word) in enumerate(raw):
        nxt = raw[i + 1][0] if i + 1 < n else sung_end + yrc_gap
        end = min(nxt, sung_end + yrc_gap)
        if end - start < min_word:          # keep a very short word readable
            end = start + min_word
        out.append((start, end, word))
    return out


def build_timeline(lyrics, *, duration=None):
    """Build a one-word display timeline from either NetEase word-level 'yrc' (exact
    per-word timing — preferred) or line-level LRC (words interpolated at a natural
    singing pace). Auto-detects the format. The single entry point LyricsFace uses."""
    if is_yrc(lyrics):
        return word_timeline_yrc(lyrics)
    return word_timeline(parse_lrc(lyrics), duration=duration)


def word_at(timeline, t, starts=None):
    """The word to show at position `t` seconds, or None if `t` falls in a gap
    (before the first word, between a line's last word and the next, or past the
    end). `timeline` is word_timeline()'s output (sorted by start). Callers on a
    per-frame path should pass `starts` — the precomputed `[e[0] for e in
    timeline]` — so a long timeline isn't rebuilt into a list every frame."""
    if t is None or not timeline:
        return None
    if starts is None:
        starts = [e[0] for e in timeline]
    i = bisect.bisect_right(starts, t) - 1
    if i < 0:
        return None
    start, end, word = timeline[i]
    return word if start <= t < end else None


# --- per-word color ---------------------------------------------------------

def _hsv2rgb(h, s, v):
    """HSV→RGB, all 0..1 (a local copy of np_viz.hsv2rgb so np_lyrics stays
    standalone)."""
    def chan(n):
        return min(1.0, max(0.0, abs(((h * 6.0 + n) % 6.0) - 3.0) - 1.0))
    return tuple(v * (1.0 + (chan(n) - 1.0) * s) for n in (0.0, 4.0, 2.0))


def word_color(word):
    """A vivid, deterministic color (RGB floats 0..1) for `word`: the word hashes
    to a hue, so the same word is always the same color but adjacent words differ —
    'random'-looking yet stable (and unit-testable). Uses a stable CRC, not Python's
    per-run-salted hash(). An empty/blank word falls back to the default COLOR."""
    if not word or not word.strip():
        return COLOR
    hue = (zlib.crc32(word.upper().encode("utf-8")) & 0xFFFFFFFF) / 2 ** 32
    return _hsv2rgb(hue, 0.85, 1.0)        # high value/sat: bright + colorful on LEDs


# --- bitmap word render (np_clock's renderer, generalized to the word font) --

def _glyphs(word):
    """The drawable glyph tuples for `word`: uppercased, unknown chars dropped."""
    return [FONT[c] for c in word.upper() if c in FONT]


def _fit_scale(glyphs, w, h):
    """Largest integer scale at which `glyphs` fit w x h: GLYPH_H*scale <= h and
    the total (glyph widths + scaled gaps) <= w. Floored at 1 so a too-long word
    still draws (centered, clipping at the edges) rather than vanishing."""
    if not glyphs:
        return 1
    base = sum(len(g[0]) for g in glyphs) + CHAR_GAP * (len(glyphs) - 1)
    return max(1, min(w // base if base else w, h // GLYPH_H))


def layout(glyphs, w=WIDTH, h=HEIGHT, scale=None):
    """Geometry for drawing `glyphs`: (scale, x0, y0, total_w), centered on the
    panel. Pure, so the centering/auto-scale is unit-testable."""
    if scale is None:
        scale = _fit_scale(glyphs, w, h)
    base = sum(len(g[0]) for g in glyphs) + CHAR_GAP * (len(glyphs) - 1)
    total = base * scale
    x0 = (w - total) // 2
    y0 = (h - GLYPH_H * scale) // 2
    return scale, x0, y0, total


def render(word, *, w=WIDTH, h=HEIGHT, scale=None, color=COLOR, bg=BG,
           brightness=1.0):
    """Render `word` centered, auto-scaled, to a w*h*3 RGB framebuffer.

    Uppercased; characters absent from FONT are dropped. An empty/blank word (or
    one with no drawable glyphs) yields a black frame — the gap case. `brightness`
    (0..1) dims the color to match the visualizer's software brightness. Returns a
    bytearray, row-major from the top-left (np_viz/np_clock's contract)."""
    def to_bytes(rgb):
        return tuple(min(255, max(0, int(c * brightness * 255.0 + 0.5))) for c in rgb)

    cr, cg, cb = to_bytes(color)
    br, bgc, bb = to_bytes(bg)
    buf = bytearray(w * h * 3)
    if (br, bgc, bb) != (0, 0, 0):
        for i in range(0, len(buf), 3):
            buf[i], buf[i + 1], buf[i + 2] = br, bgc, bb

    glyphs = _glyphs(word or "")
    if not glyphs:
        return buf
    scale, cx, y0, _ = layout(glyphs, w, h, scale)
    for glyph in glyphs:
        width = len(glyph[0])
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
        cx += (width + CHAR_GAP) * scale
    return buf


# --- sync file: the main Pi -> panel Pi lyrics channel ----------------------

# The daemon (Display 1) writes this per identify; the LAN sync mirrors it to the
# panel Pi, where np_matrix's LyricsFace polls it (json + os only — no PIL/numpy,
# the np_control posture). `pos` is the track position (seconds) at write time, so
# the panel re-anchors its own clock on every fresh write (drift can't accumulate).
SYNC_FILE = "lyrics.json"


def sync_payload(info, pos, written=None):
    """Build the lyrics-sync dict from an identify's `info` + track `pos` (seconds,
    or None if unknown). `info["lyrics"]` is the raw synced-LRC string the
    recognizer attached (or falsy → no lyrics, panel falls back to the spectrum).
    `written` is the wall-clock epoch when `pos` was true (the daemon passes
    time.time(); kept a parameter so this stays pure) — the panel adds the file's
    age to `pos` on read, compensating the LAN-sync + poll latency that would
    otherwise lag every word, and uses it to spot a re-identify that landed on
    the same offset. Optional: an absent/None `written` reads as 0 latency."""
    info = info or {}
    return {
        "title": info.get("title"),
        "artist": info.get("artist"),
        "duration": info.get("duration"),
        "pos": pos,
        "written": written,
        "lyrics": info.get("lyrics") or "",
    }


def save_sync(dirpath, payload):
    """Atomically write `payload` to SYNC_FILE in `dirpath`. True on success, False
    (logged) on no dir or any IO error — best-effort like np_control.save, so a
    read-only/absent layer can't crash the daemon."""
    if not dirpath:
        return False
    try:
        tmp = os.path.join(dirpath, SYNC_FILE + ".tmp")
        with open(tmp, "w") as f:
            json.dump(payload, f)
            f.flush()
            os.fsync(f.fileno())   # hard-power-cut safety; see np_store.save_recent
        os.replace(tmp, os.path.join(dirpath, SYNC_FILE))
        return True
    except (OSError, ValueError) as e:
        print("lyrics sync save failed:", e)
        return False


def load_sync(dirpath):
    """The lyrics-sync dict from SYNC_FILE in `dirpath`, or None on a missing
    dir/file, unreadable file, or bad JSON. Never raises."""
    if not dirpath:
        return None
    try:
        with open(os.path.join(dirpath, SYNC_FILE)) as f:
            data = json.load(f)
    except (OSError, ValueError):
        return None
    return data if isinstance(data, dict) else None


# --- off-Pi preview ---------------------------------------------------------

def _png_preview(path, word):
    from PIL import Image
    buf = render(word, w=WIDTH, h=HEIGHT)
    img = Image.frombytes("RGB", (WIDTH, HEIGHT), bytes(buf))
    img = img.resize((WIDTH * 8, HEIGHT * 8), Image.NEAREST)
    img.save(path)
    print(f"wrote {path} ({word!r})")


def _ascii_preview(word):
    buf = render(word)
    for py in range(HEIGHT):
        row = "".join("#" if buf[(py * WIDTH + px) * 3] else " " for px in range(WIDTH))
        print(row)


def main():
    word = sys.argv[1] if len(sys.argv) > 1 else "LYRICS"
    png = os.environ.get("NP_PNG")
    if png:
        _png_preview(png, word)
    else:
        _ascii_preview(word)


if __name__ == "__main__":
    sys.exit(main())
