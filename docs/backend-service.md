# Backend service — the appliance talks only to OUR API

Decided direction (2026-06-11): sold units make API calls **only to a service
Doug operates**; every third-party dependency (recognition, metadata, lyrics)
lives server-side where it can be swapped, cached, killed, or licensed without
touching a shipped SD card. This implements the `hardware-bom.md` must-fix
("license a real recognition API… route it through Doug's backend proxy so no
API key ships on an extractable SD") and supersedes the appliance's direct
vendor calls for product units. Personal/dev units may keep direct mode behind
config.

## Why this wins

- **Dep control** — shazamio/NetEase/LRCLIB/iTunes break on a vendor's whim.
  Server-side, a breakage is one deploy to fix, for the whole fleet at once;
  appliance-side it's N SD cards (or a recall).
- **No secrets on the device** — vendor API keys stay on the server. Devices
  get per-unit tokens that can be rate-limited and revoked individually.
- **Fleet-wide cache** — popular tracks resolve from cache (recognition can't
  cache, but duration/tracklist/lyrics/art all can, keyed by track). Vendor
  costs grow slower than the fleet.
- **The subscription is enforceable** — "includes 1 year of service" pricing
  (see the pricing discussion) needs a service to subscribe to. Token expiry =
  the business model, not just auth.
- **One round trip** — today an identify can be 4+ vendor calls from the Pi
  (Shazam, iTunes ×2, NetEase, LRCLIB). The service fans out/caches and the
  Pi gets one response.

## API contract (v1)

Auth: `Authorization: Bearer <device-token>` on everything. Versioned path.

- `POST /v1/identify` — body: the captured clip (mono S16LE WAV or raw PCM +
  rate; ~10–18s, well under 1MB). Response is **exactly the recognizer info
  dict the daemon already consumes**, so the appliance change is minimal:

  ```json
  {
    "title": "...", "artist": "...", "album": "...", "year": "...",
    "artwork": "https://api.../v1/art/<id>",   // proxied through us
    "apple_id": "...",                          // or null
    "offset": 42.5,                             // position at clip START, or null
    "duration": 225,                            // seconds, or null
    "lyrics": "<yrc or LRC string>"             // or null; format auto-detected
  }
  ```

  `offset` semantics match `recognizer.match_offset` (track position at the
  start of the captured window) — ACRCloud's `play_offset_ms` / AudD's
  `timecode` map onto it. Returning lyrics inline (cache-hit case) removes the
  panel's wait-for-bg-fetch; a `null` with `"lyrics_pending": true` lets the
  daemon keep its existing late-push poll.

- `GET /v1/lyrics?artist=&title=&duration=` — for the late-arriving case.
- `GET /v1/tracklist?apple_id=|artist=&title=` — the detail page.
- `GET /v1/art/<id>` — art proxy (so device never fetches vendor CDNs).
- `GET /v1/health` — also returns `min_supported_version` so old firmware can
  show "update me" instead of mysteriously failing.

## Server internals

Small Python service (FastAPI), one box or Fly.io/Railway tier (~$5–10/mo),
SQLite (or Postgres later) for the cache + device registry.

Provider abstraction, one interface per concern, vendors swappable by config:
- **recognize**: shazamio (phase 1, free, same dep but now server-side) →
  AudD or ACRCloud (phase 2, licensed, before money changes hands).
- **metadata** (duration/tracklist): iTunes lookup (current logic, ported) →
  whatever the licensed recognizer bundles.
- **lyrics**: NetEase yrc → LRCLIB (current chain, ported) → Musixmatch
  richsync when licensed (word-level, the Lyrics-mode ideal).

Port the *logic and tests* from `recognizer.py` — `_title_variants`,
`_norm_title`, candidate selection, the caches — they're already
network-isolated enough to lift.

**Known risk (phase 1):** shazamio from a datacenter IP may be throttled or
blocked sooner than from residential IPs. Acceptable for dev; it's one more
reason phase 2 (licensed) gates any sold unit, per the BOM must-fix.

**Privacy posture:** clips of room audio already leave the house today (to
Shazam); under our service they hit our box first. Policy: clips are processed
and discarded, never stored; only track metadata is cached. Write this down
publicly when units sell.

## Appliance changes (deliberately tiny)

- `config.toml [service] url = "", token = ""` — empty url = today's direct
  mode (dev rigs unchanged). `np_config` handles absence.
- `recognizer.py`: when `[service] url` is set, `identify()` POSTs the WAV to
  `/v1/identify` instead of shazamio, and `lookup_lyrics`/`lookup_tracklist`
  hit the service. Everything downstream — `captured_at` anchoring, lyrics
  sync file, caches, the daemon loop — is untouched because the response is
  the same info dict.
- Timeouts/best-effort posture identical to today: service down ⇒ identify
  miss ⇒ the loop's existing retry/idle behavior. The appliance must keep
  degrading gracefully offline (clock, idle mosaic, spectrum all run local).

## Phases

1. **Stand it up with current providers** (shazamio/NetEase/LRCLIB server-side,
   iTunes port): zero licensing cost, immediate dep-control + cache win, and
   the appliance client lands behind the config flag.
2. **License recognition** (AudD or ACRCloud trade study: price/track-offset
   quality/lyrics bundling) — gate for selling units.
3. **Device tokens + per-unit registry** — gate for the record-store batch;
   enables "1 year included" and revocation.
4. Later, if wanted: richsync lyrics, fleet config push, update channel.
