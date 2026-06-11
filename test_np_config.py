#!/usr/bin/env python3
"""Tests for np_config: the pure nested lookup + the file loader's fallbacks.

The robustness contract — missing key, missing file, malformed TOML all fall
back rather than raise — is what keeps a bad config.toml from crashing the loop,
so it's pinned here. Tests use temp files and plain dicts (no real config.toml),
so they don't break when the shipped config is retuned.
"""
import os
import sys
import tempfile

import np_config as c


def test_lookup_navigates_nested():
    cfg = {"detection": {"change": {"delta": 0.25}}}
    assert c.lookup(cfg, "detection", "change", "delta") == 0.25


def test_lookup_missing_key_returns_default():
    cfg = {"detection": {"change": {}}}
    assert c.lookup(cfg, "detection", "change", "delta", default=0.18) == 0.18
    assert c.lookup(cfg, "nope", default=42) == 42


def test_lookup_non_dict_level_returns_default():
    # a scalar where a sub-table was expected -> default, not a crash
    cfg = {"detection": 5}
    assert c.lookup(cfg, "detection", "change", default="d") == "d"


def test_lookup_empty_config_returns_default():
    assert c.lookup({}, "anything", default=7) == 7


def test_load_parses_a_real_file():
    with tempfile.NamedTemporaryFile("w", suffix=".toml", delete=False) as f:
        f.write("[detection.change]\ndelta = 0.31\nneeded = 3\n")
        path = f.name
    try:
        cfg = c.load(path)
        assert c.lookup(cfg, "detection", "change", "delta") == 0.31
        assert c.lookup(cfg, "detection", "change", "needed") == 3
    finally:
        os.unlink(path)


def test_load_missing_file_is_empty_dict():
    assert c.load("/no/such/config.toml") == {}


def test_load_malformed_falls_back_to_empty():
    with tempfile.NamedTemporaryFile("w", suffix=".toml", delete=False) as f:
        f.write("this is = = not valid toml [[[")
        path = f.name
    try:
        assert c.load(path) == {}        # logged + empty, never raises
    finally:
        os.unlink(path)


def test_coerce_valid_and_mistyped():
    # the never-crash promise must hold for TYPED knobs too: a valid-TOML but
    # wrong-typed value ("10s") degrades to the default instead of raising
    # ValueError at daemon import (which would crash-loop the service)
    assert c.coerce("10", int, 99) == 10
    assert c.coerce(10.0, int, 99) == 10
    assert c.coerce("0.25", float, 1.0) == 0.25
    assert c.coerce("10s", int, 99) == 99
    assert c.coerce(None, float, 1.5) == 1.5
    assert c.coerce({"nested": 1}, int, 7) == 7


def test_get_int_float_fall_back_on_missing_key():
    # missing path -> default flows through the coercion unchanged
    assert c.get_int("no", "such", "key", default=42) == 42
    assert c.get_float("no", "such", "key", default=0.5) == 0.5


if __name__ == "__main__":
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
