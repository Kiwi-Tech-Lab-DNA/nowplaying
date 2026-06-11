#!/usr/bin/env python3
"""Single source of truth for on-device tuning, read from config.toml.

Every appliance ships the *same* config.toml (deploy.sh copies it); edit a value
and redeploy to retune — no per-box environment variables. This module loads it
once at import and hands callers a nested `get()` with a default.

Robustness is the point: a missing file, a missing key, or malformed TOML all
fall back to the caller's `default` (or {} for the whole file), so a fat-fingered
edit on a live box degrades to built-in defaults instead of crashing the loop —
the same best-effort posture as the rest of the daemon. Callers pass each pure
helper's own module default as `default=`, so config.toml only ever *overrides*.
"""
import os

try:
    import tomllib
except ModuleNotFoundError:               # py<3.11 (not the appliance, but dev)
    tomllib = None


def load(path):
    """Parse a TOML file to a dict; {} on missing file, no tomllib, or any parse
    error (logged). Never raises — config problems must not take down the loop."""
    if tomllib is None:
        return {}
    try:
        with open(path, "rb") as f:
            return tomllib.load(f)
    except FileNotFoundError:
        return {}
    except Exception as e:
        print("config: using defaults (load failed):", e)
        return {}


def lookup(cfg, *path, default=None):
    """Walk `path` through nested dict `cfg`; return `default` the moment a key is
    missing or a level isn't a dict. Pure — the unit-testable core of get()."""
    cur = cfg
    for key in path:
        if isinstance(cur, dict) and key in cur:
            cur = cur[key]
        else:
            return default
    return cur


_PATH = os.path.join(os.path.dirname(os.path.abspath(__file__)), "config.toml")
_CFG = load(_PATH)


def get(*path, default=None):
    """Value at `path` in config.toml, else `default`. E.g.
    get('detection', 'change', 'delta', default=0.18)."""
    return lookup(_CFG, *path, default=default)


def coerce(value, kind, default):
    """`value` as `kind` (int/float/…), else `default` (logged). Pure — the
    unit-testable core of get_int/get_float. This is what makes the module's
    never-crash promise hold for *typed* knobs too: a valid-TOML but wrong-typed
    value (`capture_seconds = "10s"`) must degrade to the built-in default, not
    raise ValueError at daemon import and crash-loop the service."""
    try:
        return kind(value)
    except (TypeError, ValueError):
        print(f"config: using default {default!r} (can't read {value!r} as "
              f"{kind.__name__})")
        return default


def get_int(*path, default):
    """Like get(), but coerced to int — falls back to `default` on a mis-typed
    value instead of raising."""
    return coerce(get(*path, default=default), int, default)


def get_float(*path, default):
    """Like get(), but coerced to float — falls back to `default` on a mis-typed
    value instead of raising."""
    return coerce(get(*path, default=default), float, default)
