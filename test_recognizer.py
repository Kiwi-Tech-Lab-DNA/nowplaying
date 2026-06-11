#!/usr/bin/env python3
"""Tests for recognizer parsing + duration lookup (no shazamio/network needed).

shazamio is imported lazily inside _recognize(), so importing recognizer here is
safe on a machine without it; lookup_duration's only network call (_itunes_json)
is monkeypatched.
"""
import recognizer as r


# A minimal slice of a real Shazam response.
TRACK_JSON = {
    "matches": [{"id": "x", "offset": 42.5, "timeskew": 0.0}],
    "track": {
        "title": "Get Lucky",
        "subtitle": "Daft Punk",
        "url": "https://www.shazam.com/track/...",
        "images": {"coverart": "http://art/lo.jpg", "coverarthq": "http://art/hi.jpg"},
        "hub": {"actions": [{"type": "applemusicplay", "id": 697194953}]},
        "sections": [{"metadata": [
            {"title": "Album", "text": "Random Access Memories"},
            {"title": "Released", "text": "2013"},
        ]}],
    },
}


def test_extract_pulls_offset_and_apple_id():
    info = r.extract(TRACK_JSON)
    assert info["title"] == "Get Lucky"
    assert info["artist"] == "Daft Punk"
    assert info["album"] == "Random Access Memories"
    assert info["year"] == "2013"
    assert info["apple_id"] == "697194953"
    assert info["offset"] == 42.5
    assert info["artwork"] == "http://art/hi.jpg"   # prefers hq


def test_extract_offset_absent():
    info = r.extract({"track": {"title": "X", "subtitle": "Y"}})
    assert info["offset"] is None


def test_extract_no_track():
    assert r.extract({}) is None
    assert r.extract(None) is None


# The real network function, restored after every stubbing test — otherwise the
# stub leaks for the rest of the pytest session and any later-collected test that
# exercises lookup_duration/lookup_tracklist silently runs against it.
_REAL_ITUNES = r._itunes_json


def _restoring(fn):
    """Decorator: run the test, then put _itunes_json + the duration cache back.
    Plain try/finally (not a pytest fixture) so the stdlib __main__ runner below
    gets the same hygiene."""
    def wrapper():
        try:
            fn()
        finally:
            r._itunes_json = _REAL_ITUNES
            r._DURATION_CACHE.clear()
    wrapper.__name__ = fn.__name__
    return wrapper


def _stub_itunes(monkeyed):
    """Replace _itunes_json with a recorder returning a canned payload."""
    calls = []

    def fake(url):
        calls.append(url)
        return monkeyed
    r._itunes_json = fake
    r._DURATION_CACHE.clear()
    return calls


@_restoring
def test_lookup_duration_by_apple_id():
    calls = _stub_itunes({"results": [{"trackTimeMillis": 225000}]})
    assert r.lookup_duration("697194953", "Daft Punk", "Get Lucky") == 225
    assert "lookup?id=697194953" in calls[0]


@_restoring
def test_lookup_duration_text_search_fallback():
    calls = _stub_itunes({"results": [{"trackTimeMillis": 200000}]})
    assert r.lookup_duration(None, "Daft Punk", "Get Lucky") == 200
    assert "search?term=" in calls[0]


@_restoring
def test_lookup_duration_falls_back_when_apple_id_misses():
    """Real-Pi case: the Shazam adamId lookup returns no trackTimeMillis, so the
    text search must still resolve the length."""
    calls = []

    def fake(url):
        calls.append(url)
        if "lookup?id=" in url:
            return {"results": [{"wrapperType": "collection"}]}  # no trackTimeMillis
        return {"results": [{"trackTimeMillis": 365000}]}
    r._itunes_json = fake
    r._DURATION_CACHE.clear()
    assert r.lookup_duration("123", "Deftones", "Tempest") == 365
    assert "lookup?id=123" in calls[0] and "search?term=" in calls[1]


@_restoring
def test_lookup_duration_caches():
    calls = _stub_itunes({"results": [{"trackTimeMillis": 225000}]})
    r.lookup_duration("abc", "A", "B")
    r.lookup_duration("abc", "A", "B")
    assert len(calls) == 1                      # second call served from cache


@_restoring
def test_lookup_duration_rejects_implausible():
    _stub_itunes({"results": [{"trackTimeMillis": 5000}]})   # 5s preview
    assert r.lookup_duration("z1", "A", "B") is None


@_restoring
def test_lookup_duration_never_raises():
    def boom(url):
        raise OSError("network down")
    r._itunes_json = boom
    r._DURATION_CACHE.clear()
    assert r.lookup_duration("z2", "A", "B") is None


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
