#!/usr/bin/env python3
"""Tests for np_lyrics: LRC parsing, the per-word timing model, word_at gap
boundaries, the bitmap word render (centering/auto-scale/brightness), and the
sync-file round-trip. Pure — no PIL, no panel, no Pi.
"""
import np_lyrics as nl


def _lit(buf):
    """Count lit (non-black) pixels in a w*h*3 framebuffer."""
    return sum(1 for i in range(0, len(buf), 3)
               if buf[i] or buf[i + 1] or buf[i + 2])


# --- LRC parsing ------------------------------------------------------------

def test_parse_basic_lines_sorted():
    lrc = "[00:31.80]second\n[00:27.30]first\n"
    assert nl.parse_lrc(lrc) == [(27.30, "first"), (31.80, "second")]


def test_parse_skips_metadata_and_keeps_empty_markers():
    lrc = "[ar:Some Artist]\n[ti:A Song]\n[00:10.00]words\n[00:14.00]\n"
    # metadata (non-timestamp) dropped; the empty line at 14s kept as a marker.
    assert nl.parse_lrc(lrc) == [(10.0, "words"), (14.0, "")]


def test_parse_multiple_timestamps_per_line():
    lrc = "[00:05.00][01:05.00]chorus\n"
    assert nl.parse_lrc(lrc) == [(5.0, "chorus"), (65.0, "chorus")]


def test_parse_minute_carry_and_no_fraction():
    assert nl.parse_lrc("[02:05]hi\n") == [(125.0, "hi")]


def test_parse_garbage_is_empty():
    assert nl.parse_lrc("not an lrc file\njust text") == []
    assert nl.parse_lrc("") == []
    assert nl.parse_lrc(None) == []


# --- timing model -----------------------------------------------------------

def test_timeline_spreads_words_across_line_window():
    lines = [(10.0, "a bb cc"), (16.0, "")]   # 6s window, equal-ish weights
    tl = nl.word_timeline(lines)
    assert [w for _, _, w in tl] == ["a", "bb", "cc"]
    # first word starts at the line time, last word ends within the window
    assert tl[0][0] == 10.0
    assert tl[-1][1] <= 16.0


def test_timeline_weights_longer_words_longer():
    lines = [(0.0, "I understand"), (10.0, "")]
    tl = nl.word_timeline(lines, min_word=0.0)
    short = tl[0][1] - tl[0][0]      # "I"
    long = tl[1][1] - tl[1][0]       # "understand"
    assert long > short


def test_words_flow_at_natural_pace_not_stretched_to_gap():
    # a short line before a LONG gap is sung in a quick burst, NOT stretched across
    # the whole gap — so it finishes early and the rest of the gap is wordless.
    tl = nl.word_timeline([(0.0, "two words"), (20.0, "next")])
    assert nl.word_at(tl, 0.0) == "two"     # the line starts on its LRC timestamp
    assert nl.word_at(tl, 3.0) is None      # but is finished long before the gap ends
    assert nl.word_at(tl, 10.0) is None     # deep in the gap → nothing (ribbon)


def test_fast_line_compresses_to_fit_gap():
    # many words crammed into a tiny gap compress to fit (can't keep min_word each)
    tl = nl.word_timeline([(0.0, "a a a a a a a a"), (1.0, "x")], min_word=0.18)
    assert tl[7][1] <= 1.0 + 1e-9           # the line finishes within its 1s window


def test_timeline_caps_long_gap_so_tail_is_black():
    # A line followed by a 30s instrumental gap: words must finish within
    # MAX_LINE_SPAN, leaving the rest of the gap wordless (black).
    lines = [(0.0, "one two"), (30.0, "next")]
    tl = nl.word_timeline(lines)
    assert tl[1][1] <= nl.MAX_LINE_SPAN + 1e-9
    assert nl.word_at(tl, 20.0) is None       # deep in the gap


def test_timeline_skips_instrumental_marker_lines():
    lines = [(0.0, ""), (5.0, "hi"), (8.0, "")]
    tl = nl.word_timeline(lines)
    assert [w for _, _, w in tl] == ["hi"]


def test_timeline_final_line_uses_final_span():
    tl = nl.word_timeline([(0.0, "end")], final_line_span=4.0)
    assert tl[0][0] == 0.0
    assert tl[0][1] <= 4.0


def test_timeline_final_line_bounded_by_duration():
    tl = nl.word_timeline([(100.0, "fin")], duration=101.0, final_line_span=10.0)
    assert tl[0][1] <= 101.0


def test_min_word_floors_short_words():
    # a 1-char word's natural pace is tiny; min_word floors it when there's room
    tl = nl.word_timeline([(0.0, "a"), (10.0, "")], min_word=0.18)
    assert tl[0][1] - tl[0][0] >= 0.18 - 1e-9


# --- word_at boundaries -----------------------------------------------------

# --- NetEase yrc (word-level) ----------------------------------------------

YRC = ('{"t":0,"c":[{"tx":"作词: X"}]}\n'   # JSON credit line — skipped
       '[51480,2550](51480,570,0)wants (52050,240,0)to (52290,540,0)bring '
       '(52830,180,0)me (53010,1020,0)down\n')


def test_is_yrc_detects_word_timing():
    assert nl.is_yrc(YRC)
    assert not nl.is_yrc("[00:35.43]Gravity is working against me")
    assert not nl.is_yrc("")


def test_is_yrc_not_fooled_by_tuple_shaped_lyric_text():
    # an LRC lyric whose TEXT contains a "(12,34,0)x"-shaped literal must stay
    # LRC — routing it to the yrc parser would yield garbage timing
    lrc = "[00:10.00]counting (12,34,0)down the days\n[00:14.00]next line"
    assert not nl.is_yrc(lrc)
    tl = nl.build_timeline(lrc)
    assert "days" in [w for _, _, w in tl]         # parsed as LRC words


def test_parse_yrc_exact_word_timing():
    raw = nl.parse_yrc(YRC)
    assert [w for _, _, w in raw] == ["wants", "to", "bring", "me", "down"]
    s, e, w = raw[0]
    assert w == "wants"
    assert abs(s - 51.480) < 1e-9 and abs(e - (51.480 + 0.570)) < 1e-9   # ms→s, start+dur


def test_parse_yrc_skips_credit_json_lines():
    assert all("X" not in w for _, _, w in nl.parse_yrc(YRC))


def test_word_timeline_yrc_holds_word_until_the_next():
    tl = nl.word_timeline_yrc(YRC)
    # within a line, each word holds until the next begins (contiguous, no flicker)
    assert tl[0][1] <= tl[1][0] + 1e-9
    assert tl[0][0] == 51.48


def test_word_timeline_yrc_long_gap_becomes_wordless():
    txt = "[0,500](0,300,0)hi\n[10000,500](10000,300,0)bye\n"
    tl = nl.word_timeline_yrc(txt)
    assert tl[0][1] <= 0.3 + nl.YRC_GAP + 1e-9     # "hi" doesn't linger across 10s
    assert nl.word_at(tl, 5.0) is None             # deep in the gap → ribbon


def test_build_timeline_dispatches_on_format():
    yrc = nl.build_timeline(YRC)
    assert [w for _, _, w in yrc] == ["wants", "to", "bring", "me", "down"]
    lrc = nl.build_timeline("[00:10.00]hello world\n[00:14.00]\n")
    assert [w for _, _, w in lrc] == ["hello", "world"]


def test_word_at_picks_the_current_word():
    tl = [(1.0, 2.0, "hello"), (2.0, 3.0, "world")]
    assert nl.word_at(tl, 1.5) == "hello"
    assert nl.word_at(tl, 2.0) == "world"      # [start, end): 2.0 is world's
    assert nl.word_at(tl, 2.9) == "world"


def test_word_at_gaps_return_none():
    tl = [(1.0, 2.0, "hi"), (5.0, 6.0, "bye")]
    assert nl.word_at(tl, 0.5) is None         # before the first word
    assert nl.word_at(tl, 3.0) is None         # in the gap
    assert nl.word_at(tl, 6.0) is None         # past the end (end is exclusive)
    assert nl.word_at(tl, None) is None
    assert nl.word_at([], 1.0) is None


def test_word_at_precomputed_starts_matches():
    # the per-frame caller passes a cached starts list — same answers as without
    tl = [(1.0, 2.0, "hi"), (2.0, 3.0, "yo"), (5.0, 6.0, "bye")]
    starts = [e[0] for e in tl]
    for t in (0.0, 1.5, 2.0, 4.0, 5.5, 7.0):
        assert nl.word_at(tl, t, starts=starts) == nl.word_at(tl, t)


def test_duplicate_line_timestamps_keep_both_lines():
    # real-world LRC: overlapping/backing-vocal lines share one timestamp; the
    # first line used to be silently dropped (gap <= 0)
    tl = nl.word_timeline(nl.parse_lrc("[00:10.00]first line\n[00:10.00]second one\n"))
    words = [w for _, _, w in tl]
    assert "first" in words and "second" in words


def test_yrc_min_word_floor_overlap_next_word_wins_at_its_start():
    # two words 0.05s apart: the first gets floored to MIN_WORD and overlaps the
    # second's start — the SECOND must show at its own start time (bisect_right
    # picks the later entry), pinning that accident as the contract
    txt = "[0,500](0,50,0)be(50,300,0)cause\n"
    tl = nl.word_timeline_yrc(txt)
    assert tl[0][1] > tl[1][0]                     # the floor created an overlap
    assert nl.word_at(tl, 0.06) == "cause"         # later word wins at its start


# --- render -----------------------------------------------------------------

def test_render_returns_full_framebuffer():
    buf = nl.render("LOVE")
    assert len(buf) == nl.WIDTH * nl.HEIGHT * 3
    assert isinstance(buf, bytearray)


def test_render_lights_something():
    assert _lit(nl.render("LOVE")) > 0


def test_empty_word_is_black():
    assert _lit(nl.render("")) == 0
    assert _lit(nl.render("   ")) == 0


def test_unknown_chars_dropped_not_crash():
    # an emoji / unsupported glyph renders as nothing extra, never raises
    assert _lit(nl.render("OK✓")) == _lit(nl.render("OK"))


def test_lowercase_is_uppercased():
    assert nl.render("love") == nl.render("LOVE")


def test_brightness_zero_is_black():
    assert _lit(nl.render("LOVE", brightness=0.0)) == 0


def test_render_centers_and_fits_within_bounds():
    glyphs = nl._glyphs("HELLO")
    scale, x0, y0, total = nl.layout(glyphs)
    assert x0 >= 0 and y0 >= 0
    assert total <= nl.WIDTH
    assert y0 + nl.GLYPH_H * scale <= nl.HEIGHT


def test_shorter_word_scales_up_larger():
    # a 1-char word fits at a bigger scale than a long word
    s_short = nl.layout(nl._glyphs("I"))[0]
    s_long = nl.layout(nl._glyphs("UNDERSTANDING"))[0]
    assert s_short > s_long


def test_word_color_is_deterministic_and_varied():
    # same word → same color (stable across runs, not Python's salted hash())
    assert nl.word_color("bicycle") == nl.word_color("bicycle")
    # different words → different colors (vivid, hash-spread hues)
    colors = {nl.word_color(w) for w in ("bicycle", "race", "want", "ride", "my")}
    assert len(colors) >= 4
    # every channel is a valid 0..1 float
    r, g, b = nl.word_color("bicycle")
    assert all(0.0 <= c <= 1.0 for c in (r, g, b))


def test_word_color_empty_falls_back_to_default():
    assert nl.word_color("") == nl.COLOR
    assert nl.word_color("   ") == nl.COLOR


def test_word_color_case_insensitive():
    assert nl.word_color("Bicycle") == nl.word_color("bicycle")


def test_too_long_word_still_draws_at_scale_one():
    glyphs = nl._glyphs("SUPERCALIFRAGILISTIC")
    scale, *_ = nl.layout(glyphs)
    assert scale == 1
    assert _lit(nl.render("SUPERCALIFRAGILISTIC")) > 0     # clips, but draws


# --- sync file --------------------------------------------------------------

def test_sync_payload_shape():
    info = {"title": "T", "artist": "A", "duration": 200, "lyrics": "[00:01]hi"}
    p = nl.sync_payload(info, 12.5, written=1000.0)
    assert p == {"title": "T", "artist": "A", "duration": 200,
                 "pos": 12.5, "written": 1000.0, "lyrics": "[00:01]hi"}
    # `written` is optional (an old-format writer) — reads as None, not missing
    assert nl.sync_payload(info, 12.5)["written"] is None


def test_sync_payload_missing_lyrics_is_empty_string():
    assert nl.sync_payload({"title": "T"}, None)["lyrics"] == ""
    assert nl.sync_payload(None, None)["lyrics"] == ""


def test_sync_save_load_round_trip(tmp_path):
    p = nl.sync_payload({"title": "T", "artist": "A", "lyrics": "x"}, 3.0)
    assert nl.save_sync(str(tmp_path), p) is True
    assert nl.load_sync(str(tmp_path)) == p


def test_sync_load_missing_is_none():
    assert nl.load_sync("/nonexistent/dir/xyz") is None
    assert nl.load_sync(None) is None
    assert nl.save_sync(None, {}) is False


def test_font_covers_az_09():
    for ch in "ABCDEFGHIJKLMNOPQRSTUVWXYZ0123456789":
        assert ch in nl.FONT
        assert len(nl.FONT[ch]) == nl.GLYPH_H
        assert all(len(r) == len(nl.FONT[ch][0]) for r in nl.FONT[ch])


if __name__ == "__main__":
    import sys
    fns = [v for k, v in sorted(globals().items())
           if k.startswith("test_") and callable(v)]
    failed = 0
    for fn in fns:
        try:
            n = fn.__code__.co_argcount
            if n and "tmp_path" in fn.__code__.co_varnames:
                import tempfile
                with tempfile.TemporaryDirectory() as d:
                    import pathlib
                    fn(pathlib.Path(d))
            else:
                fn()
            print(f"  ok  {fn.__name__}")
        except AssertionError as e:
            failed += 1
            print(f"FAIL  {fn.__name__}: {e}")
    print(f"\n{len(fns) - failed}/{len(fns)} passed")
    sys.exit(1 if failed else 0)
