// The live `GET /nowplaying` snapshot, as a fixed-size / trivially-copyable struct.
//
// Shape = the verified live API (docs/issues/board2/README.md "Contract corrections",
// 2026-06-24), NOT the older design summaries:
//   { state, track_id, title, artist, album, cover_url, duration_s, position_s,
//     lyrics_available (bool), recent: [ { id, cover_url } ] }
// Track fields are null unless state == "playing". There is NO anchor_epoch_ms —
// position_s is recomputed server-side each request, so we stamp `received_ms`
// (local millis() at receipt) and b2-05 interpolates the progress bar from that.
//
// Fixed char buffers (no String/heap) so the net task can hand a whole snapshot to
// the UI task by value through a FreeRTOS queue with no shared ownership. b2-03+
// render straight from this struct.

#pragma once

#include <stdint.h>
#include <string.h>

struct NpRecentTile {
  char id[24];          // Apple track/album id -> GET /album/{id} on tap (b2-07)
  char cover_url[256];  // cloudinary fetch URLs run ~206 chars — don't undersize
};

struct NowPlaying {
  char  state[12];      // "idle" | "playing" | "setup"

  // Track fields — populated only when state == "playing", else empty strings.
  char  track_id[24];
  char  title[128];
  char  artist[128];
  char  album[128];
  char  cover_url[256];

  bool  has_duration;   // duration_s / position_s are nullable in the contract
  float duration_s;     // valid only if has_duration
  bool  has_position;
  float position_s;     // valid only if has_position; re-anchored every poll

  bool  lyrics_available;

  uint8_t      recent_count;
  NpRecentTile recent[8];

  uint32_t received_ms; // millis() when this snapshot was received (b2-05 anchor)
};

static inline bool np_is_playing(const NowPlaying &np) {
  return strcmp(np.state, "playing") == 0;
}
