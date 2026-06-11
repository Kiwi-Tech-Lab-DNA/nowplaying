#!/usr/bin/env python3
"""On-Pi song recognition.

Capture a few seconds from the USB mic via ALSA `arecord`, recognize it
with shazamio (pure-Python Shazam), and return the same info dict shape as
songid.extract() — so np_display/np_show render it unchanged.
"""
import asyncio
import json
import os
import re
import subprocess
import tempfile
import threading
import time
import urllib.parse
import urllib.request
from pathlib import Path

import np_album
import np_config
import np_progress
import np_silence

# Card NAME, not number, so it survives onboard-audio blacklisting (see config.toml
# [audio]). Env wins for one-off calibration, then config.toml, then the product
# default (the Adafruit Mini USB mic enumerates as ALSA card "Device").
MIC = os.environ.get("NP_MIC") or np_config.get(
    "audio", "mic", default="plughw:CARD=Device,DEV=0")

# Best-effort exact song length, cached so repeat identifies of the same track
# don't re-hit Apple. Key: apple_id, else "artist|title". Value: seconds or None.
_DURATION_CACHE = {}
_DURATION_TIMEOUT = 4  # seconds; never block recognition on this lookup

# Album tracklists for the detail page, cached the same way (the page is only
# opened by hand, so a hit is common). Key: apple_id, else "artist|title".
# Value: list[track dict] or None (offline / not found — drawn as "unavailable").
_TRACKLIST_CACHE = {}

# Time-synced lyrics (LRC) for Display 2's one-word lyrics mode, cached per track.
# Key: "artist|title". Value: the raw synced-LRC string, or None (no match — the
# panel falls back to the spectrum). Fetched from LRCLIB, best-effort like the
# duration/tracklist lookups above.
_LYRICS_CACHE = {}
# LRCLIB is slow and flaky from the Pi (often 6-8s, or a timeout), so the fetch
# runs in a BACKGROUND thread (prefetch_lyrics) — never on the recognize→render
# path — and a generous timeout is fine since nothing waits on it.
_LYRICS_TIMEOUT = 10
_LRCLIB = "https://lrclib.net/api/"
# NetEase Cloud Music: unofficial, but its 'yrc' lyrics carry per-WORD timing —
# exact karaoke data the one-word display wants (no interpolation). Tried first;
# LRCLIB (line-level) is the fallback. Needs a Referer header or it 400s.
_NETEASE = "https://music.163.com/api/"
_NETEASE_HEADERS = {"User-Agent": "Mozilla/5.0", "Referer": "https://music.163.com"}
_LYRICS_LOCK = threading.Lock()
_LYRICS_INFLIGHT = set()     # track keys with a fetch thread running (de-dupe)


def _gain_card():
    """ALSA card id to apply capture gain to. An explicit CARD= in the mic string
    wins; but when the mic is an asound.conf alias (e.g. "shared_mic", which has no
    CARD=), parse the first capture card from `arecord -l` so the gain lands on the
    real hardware regardless of which USB mic this box has (C-Media "Device", BRIO,
    …). Falls back to "Device" (the product mic) if detection fails."""
    if "CARD=" in MIC:
        return MIC.split("CARD=", 1)[1].split(",", 1)[0]
    try:
        out = subprocess.run(["arecord", "-l"], capture_output=True, text=True,
                             check=False, timeout=4).stdout
        m = re.search(r"^card \d+: (\S+)", out, re.MULTILINE)
        if m:
            return m.group(1)
    except Exception:
        pass
    return "Device"


def set_capture_gain():
    """Raise the mic's ALSA capture level at startup, from config.toml [audio].

    C-Media USB mics (the product mic) power up near 0% capture gain, which the
    daemon hears as silence — it then parks in the silence-gated "room silent"
    state and never identifies. ALSA mixer state isn't persisted across a reboot
    or re-plug, so we re-apply on every start. Best-effort: a wrong control name
    or missing amixer must degrade to a no-op, never stop the daemon launching.
    """
    gain = np_config.get("audio", "mic_gain", default="100%")
    if not gain:                          # "" explicitly disables mixer management
        return
    control = np_config.get("audio", "mic_control", default="Mic")
    card = _gain_card()
    try:
        r = subprocess.run(["amixer", "-c", card, "sset", control, str(gain)],
                           capture_output=True, text=True, check=False)
        if r.returncode == 0:
            print(f"mic gain: set {control} on card {card} to {gain}")
        else:
            print(f"mic gain: amixer returned {r.returncode} ({r.stderr.strip()})")
    except Exception as e:
        print("mic gain: skipped (amixer failed):", e)


def capture(seconds, path):
    """Capture `seconds` of mic audio to a WAV at `path`. Timeout-bounded: a
    wedged arecord (USB mic drop mid-capture, ALSA stall) must not hang the
    daemon's listen thread forever — on timeout run() kills the child and we
    return with no/partial file, which identify() treats as a miss."""
    try:
        subprocess.run(
            ["arecord", "-D", MIC, "-f", "S16_LE", "-r", "44100", "-c", "1",
             "-d", str(seconds), str(path)],
            capture_output=True, text=True, check=False, timeout=seconds + 5,
        )
    except subprocess.TimeoutExpired:
        print(f"capture: arecord hung past {seconds}s window — killed")


_PCM_RATE = 44100


def capture_pcm(seconds):
    """Capture a short mono S16_LE clip from the mic to memory, raw bytes.

    Used by the silence probe between identifies, so it skips the WAV file/header
    (arecord -t raw to stdout) — np_silence.rms_s16le reads the bytes directly.
    Sized with --samples, not -d, because arecord's -d is whole-seconds only and
    the probe wants a sub-second window. Best-effort: returns b"" on any arecord
    failure so a flaky mic degrades the stopped-song probe into a no-op rather
    than throwing into the loop.
    """
    samples = max(1, int(seconds * _PCM_RATE))
    try:
        out = subprocess.run(
            ["arecord", "-D", MIC, "-t", "raw", "-f", "S16_LE",
             "-r", str(_PCM_RATE), "-c", "1", "--samples", str(samples)],
            capture_output=True, check=False, timeout=seconds + 3,
        )
        return out.stdout or b""
    except Exception as e:
        print("pcm capture failed:", e)
        return b""


def apple_music_id(track):
    for action in ((track.get("hub") or {}).get("actions") or []):
        if action.get("type") == "applemusicplay" and action.get("id"):
            return str(action["id"])
    return None


def match_offset(track_json):
    """Seconds into the track where Shazam matched the clip (or None).

    This is the position at the *start* of the captured window, so the daemon
    seeds the live progress bar with it + the capture/lookup elapsed time.
    """
    for m in ((track_json or {}).get("matches") or []):
        off = m.get("offset")
        if isinstance(off, (int, float)):
            return float(off)
    return None


def extract(track_json):
    """Pull title/artist/album/year/artwork out of a Shazam response."""
    track = (track_json or {}).get("track")
    if not track:
        return None
    images = track.get("images") or {}
    info = {
        "title": track.get("title"),
        "artist": track.get("subtitle"),
        "album": None,
        "year": None,
        "url": track.get("url"),
        "artwork": images.get("coverarthq") or images.get("coverart"),
        "apple_id": apple_music_id(track),
        "offset": match_offset(track_json),
    }
    for section in track.get("sections", []):
        for md in section.get("metadata", []) or []:
            key = (md.get("title") or "").lower()
            if key == "album":
                info["album"] = md.get("text")
            elif key in ("released", "year"):
                info["year"] = md.get("text")
    return info


def _itunes_json(url):
    req = urllib.request.Request(url, headers={"User-Agent": "now-playing/1.0"})
    with urllib.request.urlopen(req, timeout=_DURATION_TIMEOUT) as r:
        return json.loads(r.read().decode("utf-8"))


def _track_millis(url):
    """trackTimeMillis of the first iTunes result, or None. Never raises."""
    try:
        results = (_itunes_json(url).get("results") or [])
        return results[0].get("trackTimeMillis") if results else None
    except Exception:  # network/JSON/timeout — all best-effort
        return None


def lookup_duration(apple_id, artist, title):
    """Best-effort exact song length in seconds (or None).

    Tries an exact Apple Music lookup by adamId first; if that yields no usable
    length (the Shazam id sometimes points at a release/collection, not a single
    song with a trackTimeMillis), falls back to an iTunes text search by
    artist + title. Cached; never raises — a miss just leaves the bar showing
    position only. (The web app does id-only; the fallback is added here because
    real Shazam ids miss often enough on the Pi to matter.)
    """
    key = apple_id or f"{artist}|{title}"
    if key in _DURATION_CACHE:
        return _DURATION_CACHE[key]

    ms = None
    if apple_id:
        ms = _track_millis("https://itunes.apple.com/lookup?id="
                           + urllib.parse.quote(apple_id))
    if np_progress.clamp_duration(ms) is None and (artist or title):
        term = urllib.parse.quote(f"{artist or ''} {title or ''}".strip())
        ms = _track_millis(f"https://itunes.apple.com/search?term={term}"
                           "&entity=song&limit=1")

    secs = np_progress.clamp_duration(ms)
    _DURATION_CACHE[key] = secs
    return secs


def _lrclib_json(url):
    req = urllib.request.Request(
        url, headers={"User-Agent": "now-playing/1.0 (https://github.com/now-playing)"})
    with urllib.request.urlopen(req, timeout=_LYRICS_TIMEOUT) as r:
        return json.loads(r.read().decode("utf-8"))


def _title_variants(title):
    """Title strings to try against LRCLIB, best first: the title as-is, then with
    a trailing parenthetical/bracketed qualifier stripped. Shazam often tags a
    track '... (Remastered 2011)' / '(Live)' / '(Instrumental)', which won't match
    LRCLIB's bare title — so a miss on the full title retries on the stripped one."""
    variants = [title]
    stripped = re.sub(r"\s*[\(\[][^\(\[]*[\)\]]\s*$", "", title or "").strip()
    if stripped and stripped != title:
        variants.append(stripped)
    return variants


def _lrclib_search(artist, title, duration):
    """Synced LRC for one artist+title via LRCLIB search, or None. Prefers the
    closest-duration result when `duration` is known (LRCLIB hosts several versions
    of a song). Never raises — all best-effort."""
    try:
        q = urllib.parse.urlencode({"track_name": title or "",
                                    "artist_name": artist or ""})
        results = _lrclib_json(_LRCLIB + "search?" + q)
        cands = [r for r in (results or []) if r.get("syncedLyrics")]
        if cands and duration:
            cands.sort(key=lambda r: abs((r.get("duration") or 0) - duration))
        return cands[0].get("syncedLyrics") if cands else None
    except Exception as e:        # network / JSON / timeout — all best-effort
        print("lyrics lookup failed:", e)
        return None


def _netease_json(url):
    req = urllib.request.Request(url, headers=_NETEASE_HEADERS)
    with urllib.request.urlopen(req, timeout=_LYRICS_TIMEOUT) as r:
        return json.loads(r.read().decode("utf-8"))


def _norm_title(t):
    """Lowercased title with any '(Live)'/'(Remastered…)' qualifier and punctuation
    stripped — for loosely matching a Shazam title to a NetEase search result."""
    t = re.sub(r"[\(\[].*?[\)\]]", "", t or "").lower()
    return re.sub(r"[^a-z0-9 ]", "", t).strip()


def _netease_word_lyrics(artist, title, duration):
    """NetEase word-level 'yrc' lyrics for a track, or None. Searches by
    artist+title, keeps results whose (normalized) title matches, prefers the
    closest duration, and returns that song's yrc if it has one. Best-effort —
    never raises (a failure just falls through to LRCLIB)."""
    try:
        q = urllib.parse.quote(f"{artist or ''} {title or ''}".strip())
        data = _netease_json(_NETEASE + f"search/get?s={q}&type=1&limit=10")
        songs = ((data.get("result") or {}).get("songs")) or []
        want = _norm_title(title)
        cands = [s for s in songs
                 if want and want in _norm_title(s.get("name"))] or songs
        if duration:
            cands.sort(key=lambda s: abs((s.get("duration") or 0) / 1000.0 - duration))
        # Try the best few duration-matches and take the first that actually has a
        # yrc — different releases of a song (e.g. an "Album Version") share a
        # duration but only some carry word-level timing.
        for s in cands[:4]:
            sid = s.get("id")
            if not sid:
                continue
            ly = _netease_json(_NETEASE + f"song/lyric/v1?id={sid}&lv=1&yv=1")
            yrc = (ly.get("yrc") or {}).get("lyric")
            if yrc:
                return yrc
        return None
    except Exception as e:        # network / JSON / timeout — all best-effort
        print("netease lyrics failed:", e)
        return None


def lookup_lyrics(artist, title, album=None, duration=None):
    """Best-effort time-synced lyrics for a heard track (or None).

    Prefers NetEase word-level 'yrc' (exact per-word timing — the ideal for the
    one-word display); falls back to LRCLIB line-level (trying the title as-is then
    with a '(Remastered…)'-style qualifier stripped). Returns the raw lyrics string
    (np_lyrics auto-detects yrc vs LRC). Cached per track and never raises: a total
    miss just leaves Display 2's lyrics mode on its spectrum fallback. `album` is
    unused for now (search keys on artist+title), kept for signature symmetry."""
    if not title:
        return None
    key = f"{artist}|{title}"
    if key in _LYRICS_CACHE:
        return _LYRICS_CACHE[key]
    lyrics = _netease_word_lyrics(artist, title, duration)
    if not lyrics:                               # no word-level → LRCLIB line-level
        for tname in _title_variants(title):
            lyrics = _lrclib_search(artist, tname, duration)
            if lyrics:
                break
    _LYRICS_CACHE[key] = lyrics
    return lyrics


def cached_lyrics(artist, title):
    """The track's synced LRC if already fetched, else None — NEVER blocks or
    fetches. (None covers both 'not fetched yet' and 'fetched, no match'; either
    way Display 2's lyrics mode shows its spectrum fallback.) The daemon reads this
    when writing the lyrics sync file, so a slow LRCLIB can't stall the card."""
    return _LYRICS_CACHE.get(f"{artist}|{title}")


def prefetch_lyrics(artist, title, album=None, duration=None):
    """Start a background LRCLIB fetch for a track (if not already cached or in
    flight) and return immediately. Keeps the slow/flaky lookup off the
    recognize→render path; cached_lyrics() picks up the result once it lands."""
    if not title:
        return
    key = f"{artist}|{title}"
    with _LYRICS_LOCK:
        if key in _LYRICS_CACHE or key in _LYRICS_INFLIGHT:
            return
        _LYRICS_INFLIGHT.add(key)

    def _worker():
        try:
            lookup_lyrics(artist, title, album, duration)   # fills _LYRICS_CACHE
        finally:
            with _LYRICS_LOCK:
                _LYRICS_INFLIGHT.discard(key)

    threading.Thread(target=_worker, daemon=True).start()


def _lookup(params):
    """One itunes.apple.com query -> parsed JSON, or {} on any failure. Never
    raises — every tracklist hop is best-effort, a miss just means no tracklist."""
    try:
        return _itunes_json("https://itunes.apple.com/" + params)
    except Exception as e:        # network / JSON / timeout — all best-effort
        print("itunes lookup failed:", e)
        return {}


def _resolve_collection_id(apple_id, artist, title):
    """The Apple Music collection (album) id for a heard track, or None.

    Shazam's apple_id is usually a song adamId, but sometimes already a
    collection (the quirk lookup_duration documents). So: look the id up; if it's
    a collection use it directly, if it's a song follow its collectionId; and if
    the id resolves nothing, fall back to a song search by artist+title (the same
    fallback lookup_duration uses). Each hop is guarded — returns None on a total
    miss rather than raising."""
    if apple_id:
        results = _lookup("lookup?id=" + urllib.parse.quote(str(apple_id))).get("results") or []
        if results:
            first = results[0]
            if first.get("wrapperType") == "collection":
                return first.get("collectionId") or apple_id
            if first.get("collectionId"):
                return first.get("collectionId")
    if artist or title:
        term = urllib.parse.quote(f"{artist or ''} {title or ''}".strip())
        return np_album.collection_id(
            _lookup(f"search?term={term}&entity=song&limit=1"))
    return None


def lookup_tracklist(apple_id, artist, title):
    """Best-effort album tracklist for a heard track, or None.

    Resolves the track to its album, then fetches the album's songs and parses
    them via np_album.parse_tracklist. Cached (the detail page reopens often) and
    never raises — a None result is the page's "Tracklist unavailable" case.
    `entity=song` is required: a bare collection lookup returns only the album
    row, not its tracks."""
    key = apple_id or f"{artist}|{title}"
    if key in _TRACKLIST_CACHE:
        return _TRACKLIST_CACHE[key]
    tracks = None
    try:
        coll_id = _resolve_collection_id(apple_id, artist, title)
        if coll_id:
            parsed = np_album.parse_tracklist(
                _lookup("lookup?id=" + urllib.parse.quote(str(coll_id)) + "&entity=song"))
            tracks = parsed or None
    except Exception as e:        # defensive: the page must never crash the loop
        print("tracklist lookup failed:", e)
        tracks = None
    _TRACKLIST_CACHE[key] = tracks
    return tracks


async def _recognize(path):
    from shazamio import Shazam  # imported lazily: only the Pi has it installed
    sh = Shazam()
    if hasattr(sh, "recognize"):
        return await sh.recognize(str(path))
    return await sh.recognize_song(str(path))


def identify(seconds=8):
    with tempfile.TemporaryDirectory() as tmp:
        wav = Path(tmp) / "clip.wav"
        # Shazam's match offset is the track position at the START of the captured
        # window, so the daemon needs this instant — not when the whole identify
        # (capture + roundtrip, or a retried long listen) returns — to seed the
        # progress bar and the lyrics anchor without running fast.
        captured_at = time.monotonic()
        capture(seconds, wav)
        if not wav.exists() or wav.stat().st_size < 1000:
            return None
        info = extract(asyncio.run(_recognize(wav)))
        if info and info.get("title"):
            info["captured_at"] = captured_at
            info["duration"] = lookup_duration(
                info.get("apple_id"), info.get("artist"), info.get("title"))
            # Kick off the synced-lyrics fetch in the background (Display 2's lyrics
            # mode) — never block the card on slow/flaky LRCLIB. The daemon reads
            # recognizer.cached_lyrics() when it writes the lyrics sync file.
            prefetch_lyrics(info.get("artist"), info.get("title"),
                            info.get("album"), info.get("duration"))
        return info


def identify_listening(short_seconds, long_seconds, retries, audible_floor):
    """Identify from the mic, listening longer on a hard track — like the phone
    app, which keeps listening on dense, heavily-produced songs.

    First a short clip, so an easy track matches fast (and a mid-song change is
    caught quickly). On a miss, re-listen with a longer clip up to `retries`
    times — but only while the mic clearly hears sound (RMS above `audible_floor`;
    a quiet room has nothing to match, so we don't burn Shazam calls re-listening
    into silence). Verified need: a 10s room-mic clip of some Devin Townsend
    tracks won't fingerprint, an ~18s one will. Returns the info dict, or None.
    """
    info = identify(short_seconds)
    if info and info.get("title"):
        return info
    for _ in range(max(0, retries)):
        # An empty probe (mic read failed) must count as AUDIBLE so a flaky mic
        # degrades to retrying, never to a phantom "quiet room" skip — the same
        # convention as the daemon's idle probe.
        pcm = capture_pcm(0.7)
        if pcm and np_silence.rms_s16le(pcm) <= audible_floor:
            return None              # quiet room — nothing to match, don't retry
        info = identify(long_seconds)
        if info and info.get("title"):
            return info
    return None


if __name__ == "__main__":
    import json
    import sys
    secs = int(sys.argv[1]) if len(sys.argv) > 1 else 8
    print(f"… listening on the BRIO for {secs}s", file=sys.stderr)
    info = identify(secs)
    print(json.dumps(info, indent=2, ensure_ascii=False) if info else "No match")
