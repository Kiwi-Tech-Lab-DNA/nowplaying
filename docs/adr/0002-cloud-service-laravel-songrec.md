# Cloud recognition service: Laravel API + `songrec` binary, not Python + shazamio

**Status:** accepted (2026-06-24) — refines `docs/backend-service.md` and
`docs/esp32-appliance-design.md` §3 (which assumed a FastAPI app reusing the
Python `recognizer.py` / `np_*` modules directly). Governs ESP32-migration Phase 1
(the cloud service), built as the fresh sibling repo `~/Code/nowplaying-cloud`.

## Context

Phase 1 stands up the multi-tenant cloud "brain": `POST /ingest` (Board 1 uploads
a mic WAV), `GET /nowplaying` / `GET /album/{id}` / `GET /lyrics` (Board 2 + Board 1
read state). The handoff and design docs framed this as *"mostly porting
already-tested Python"* — import `recognizer.py` + `np_idle`/`np_silence`/
`np_setup`/`np_progress`/`np_album` into a FastAPI app. That premise rested on the
recognizer being Python-locked (shazamio is a Python-only library).

Two facts overturned it:

1. **The house infra is Laravel-first.** `kiwi-tech-lab-infra`'s provisioner has a
   first-class Laravel profile; its Dockerfile template bakes `artisan queue:work`
   into supervisor; Postgres 16 + Redis are available at `10.0.0.2`; the team runs
   ~a dozen Laravel apps already. A Python service rides the generic "nextjs"
   HTTP profile instead (proven — see below — but off the golden path, no
   first-class queue).
2. **Recognition is a subprocess, not a language lock-in.** The deployed `songid`
   service (`songid.kiwitechlab.net`, Python, live since 2026-06-04) recognizes by
   shelling out to the **`songrec`** binary (Rust Shazam client), *not* shazamio —
   and **`songrec` emits the exact same Shazam JSON `recognizer.py` already parses**
   (verified: both read `matches[].offset`, `track.title/subtitle/hub.actions/
   images/sections`). `songrec 0.7.3` is installed locally and containerizes
   cleanly (songid's two-stage `rust:1-trixie` build).

So the choice is no longer "Python or no recognition." It's "which API framework,
given recognition is a binary shell-out either way."

## Decision

**Build the cloud service in Laravel. Recognize via the `songrec` binary. Treat the
Python `recognizer.py` / `np_*` modules as a *port specification*, not a runtime
dependency.**

- **API/auth/state/queue/multi-tenancy = Laravel** (house standard): Sanctum tokens
  on a `Device` model (the tenant), Eloquent on SQLite (local) / Postgres (prod),
  the `database` queue for the metadata worker, Traefik HTTPS via the provisioner.
- **Recognition = `songrec audio-file-to-recognized-song <wav>`**, shelled out, its
  Shazam JSON parsed in PHP. Containerized by lifting songid's headless-`songrec`
  build stage verbatim (keep its build-time `songrec --help || exit 1` assertion;
  add an acceptance gate that `songrec` recognizes a fixture WAV *inside* the
  container).
- **The Python modules become the spec the PHP port is tested against:**
  `recognizer.extract`/`match_offset`/`apple_music_id`/`lookup_*`, `np_idle`'s
  miss-counting + `_album_key` dedup, `np_album.parse_tracklist`, `np_progress`'s
  position math. Only `np_idle` logic ports server-side; **`np_silence` and
  `np_setup` do not** (silence-gating lives on Board 1; onboarding lives on the
  boards). The room-silence "stopped" signal becomes a server-side **freshness
  timeout** (no `/ingest` for `T`s ⇒ `playing` folds into `idle`).

## Constraints captured (the rejected alternatives)

- **Python + FastAPI (direct module reuse)** — rejected despite least new code.
  songid already proves a Python service deploys on kiwi, and direct reuse is real,
  but it forgoes the house queue/Sanctum/Eloquent conveniences the fleet will want
  for years. The reuse win shrank once `songrec` made recognition language-agnostic.
- **shazamio** — dropped in favor of `songrec`. This also retires
  `backend-service.md`'s flagged risk that *shazamio from a datacenter IP may be
  throttled/blocked* — songid has run `songrec` server-side for weeks.
- **Hybrid (Laravel API + Python recognition sidecar)** — rejected as needless ops:
  if recognition is just a binary, Laravel shells to it directly; a sidecar only
  pays off to avoid re-porting metadata/lyrics, which is bounded, well-referenced
  work (two reference parsers exist).

## Consequences

- The handoff's *"mostly porting tested code"* is **false for Phase 1**: it is a
  **re-implementation in PHP, tested against the Python modules + songid as twin
  references.** Budget for re-porting + re-writing tests (Pest), not lift-and-shift.
- **`match_offset` works** (the progress bar + lyrics anchor depend on it):
  `songrec` returns `matches[].offset` exactly like shazamio.
- **`recognizer.py` / `np_*` stay the canonical reference** in this repo; the Pi
  appliance keeps using them unchanged. The cloud repo is separate and PHP.
- Cover art is delivered via **Cloudinary** fetch/transform URLs (server constructs
  them; Apple CDN hidden behind Cloudinary) — not a self-hosted art proxy. Captured
  in the Phase-1 PRD, not its own ADR (reversible: swap image host).
- **E2E must be green locally before any deploy** (`php artisan serve` + SQLite +
  local `songrec` + a fixture WAV → `curl /ingest` → `/nowplaying`/`/lyrics`).
