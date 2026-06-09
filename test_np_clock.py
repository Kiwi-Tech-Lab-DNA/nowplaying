#!/usr/bin/env python3
"""Tests for np_clock: 12h/24h formatting, layout centering, and the framebuffer
render (blinking colon, brightness, dimensions). Pure — no PIL, no panel, no Pi.
"""
import np_clock as nc


def _lit(buf):
    """Count lit (non-black) pixels in a w*h*3 framebuffer."""
    return sum(1 for i in range(0, len(buf), 3)
               if buf[i] or buf[i + 1] or buf[i + 2])


def test_clock_text_12h_no_leading_zero():
    assert nc.clock_text(9, 5) == "9:05"
    assert nc.clock_text(13, 30) == "1:30"
    assert nc.clock_text(12, 0) == "12:00"     # noon stays 12
    assert nc.clock_text(0, 0) == "12:00"      # midnight is 12, not 0
    assert nc.clock_text(23, 59) == "11:59"


def test_clock_text_24h_zero_padded():
    assert nc.clock_text(9, 5, fmt24=True) == "09:05"
    assert nc.clock_text(13, 30, fmt24=True) == "13:30"
    assert nc.clock_text(0, 0, fmt24=True) == "00:00"
    assert nc.clock_text(23, 59, fmt24=True) == "23:59"


def test_render_returns_full_framebuffer():
    buf = nc.render("12:00")
    assert len(buf) == nc.WIDTH * nc.HEIGHT * 3
    assert isinstance(buf, bytearray)


def test_render_lights_something():
    assert _lit(nc.render("12:34")) > 0


def test_blinking_colon_only_changes_the_colon():
    on = nc.render("12:34", colon_on=True)
    off = nc.render("12:34", colon_on=False)
    # Colon off lights strictly fewer pixels (the two dots), and the difference
    # is exactly the colon dots — every digit pixel is identical either way.
    assert _lit(on) > _lit(off)
    diff = sum(1 for i in range(0, len(on), 3)
               if (on[i] or on[i + 1] or on[i + 2]) !=
                  (off[i] or off[i + 1] or off[i + 2]))
    # colon ":" is two 1-wide dots, scaled — at the auto scale that's 2*scale^2.
    scale, *_ = nc.layout("12:34")
    assert diff == 2 * scale * scale


def test_brightness_zero_is_black():
    assert _lit(nc.render("12:34", brightness=0.0)) == 0


def test_render_stays_within_bounds_for_widest_text():
    # The widest clock (two-digit hour) must fit the panel at the auto scale.
    scale, x0, y0, total = nc.layout("88:88")
    assert x0 >= 0 and y0 >= 0
    assert total <= nc.WIDTH
    assert y0 + nc.GLYPH_H * scale <= nc.HEIGHT


def test_layout_centers_narrower_text_further_right():
    # A 1-digit-hour clock is narrower, so it starts further from the left edge.
    _, x_wide, _, _ = nc.layout("12:00")
    _, x_narrow, _, _ = nc.layout("9:00")
    assert x_narrow > x_wide


def test_font_covers_every_clock_glyph():
    for ch in "0123456789:":
        assert ch in nc.FONT
        assert len(nc.FONT[ch]) == nc.GLYPH_H


if __name__ == "__main__":
    import sys
    fns = [v for k, v in sorted(globals().items()) if k.startswith("test_")]
    failed = 0
    for fn in fns:
        try:
            fn()
            print(f"  ok  {fn.__name__}")
        except AssertionError as e:
            failed += 1
            print(f"FAIL  {fn.__name__}: {e}")
    print(f"\n{len(fns) - failed}/{len(fns)} passed")
    sys.exit(1 if failed else 0)
