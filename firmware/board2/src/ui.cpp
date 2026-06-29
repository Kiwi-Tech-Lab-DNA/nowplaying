// Board 2 UI layer — extracted from main.cpp (step 1). Pure LVGL; the few hardware
// calls (millis/log/free/psram/album-request) go through ui_platform.h so this file
// compiles BOTH on the device firmware and the desktop SDL sim. Behaviour is identical
// to the pre-extraction main.cpp — this was a move, not a rewrite.
#include "ui.h"
#include "ui_platform.h"
#include <string.h>
#include <stdio.h>
#include <stdlib.h>

volatile bool     g_recheck_request  = false;  // UI button -> UART task sends a RECHECK frame
volatile uint32_t g_recheck_optim_ms = 0;      // ui_millis() of the tap; drives the optimistic "LISTENING…"
volatile uint32_t g_ear_last_ms      = 0;      // ui_millis() of the last inbound HEARTBEAT (0 = never heard)
#define EAR_TIMEOUT_MS    3000    // ~3 missed 1 Hz heartbeats -> the ear (Board 1) is considered down
#define RECHECK_OPTIM_MS  12000   // hold "LISTENING…" this long after a tap (a capture+recognize budget)

// b2-13 v2 knob toast: the UART task records the latest inbound KNOB_EVENT here; the UI task
// renders it (LVGL is single-threaded). g_knob_seq bumps per event so the UI task spots a new
// one even if id/value/flags repeat (same knob turned twice the same way).
volatile uint32_t g_knob_seq   = 0;
volatile uint8_t  g_knob_id    = 0;   // 0=mode, 1=bright, 2=gain
volatile int16_t  g_knob_val   = 0;   // new accumulated level/position from Board 1
volatile uint8_t  g_knob_flags = 0;   // bit0 = press
#define KNOB_TOAST_MS     1800    // hold the knob toast this long after the last event
#define MODE_LOOK_COUNT   7       // # of looks Board 1's mode knob cycles (6 Keybeat GIFs + Mountain)
                                  // ponytail: mirrors Board 1's preset cycle; a drift only mis-labels, never crashes

static lv_obj_t *card_playing = nullptr;
lv_obj_t *card_idle    = nullptr;
static lv_obj_t *card_setup   = nullptr;
static lv_obj_t *lbl_title = nullptr, *lbl_artist = nullptr, *lbl_album = nullptr;

// b2-04 cover slot on the playing card: the decoded album art (cover_img) OR a
// placeholder square (cover_ph) — exactly one visible. cover_dsc is static because
// LVGL keeps the pointer we hand it (lv_image_set_src does not copy the descriptor);
// cur_cover_buf is the PSRAM buffer currently bound, freed on the next swap.
static lv_obj_t      *cover_img = nullptr, *cover_ph = nullptr;
static lv_image_dsc_t cover_dsc;
static uint16_t      *cur_cover_buf = nullptr;

// b2-05 progress bar: an lv_bar with elapsed (left) / total (right) time labels on the
// playing card. The bar advances every UI tick by interpolating LOCALLY between polls,
// then re-snaps to the server on each poll — we never integrate our own play-clock.
static lv_obj_t *prog_bar = nullptr, *lbl_elapsed = nullptr, *lbl_total = nullptr;

// UI-side mirror of the latest poll, used to interpolate the bar between snapshots.
// position_s is server-relative and recomputed every poll (no anchor), so we store it
// with the local ui_millis() at receipt and add only the elapsed-since-receipt term; a
// fresh poll overwrites both wholesale (re-snap), never accumulating across polls.
static bool     prog_playing    = false;   // current card is a playing track?
static bool     prog_has_dur    = false;   // duration known? false -> indeterminate (no fraction)
static float    prog_server_pos = 0.0f;    // position_s from the last poll
static float    prog_duration   = 0.0f;    // duration_s from the last poll (valid iff prog_has_dur)
static uint32_t prog_recv_ms    = 0;       // ui_millis() at that poll's receipt (the local anchor)
static char     prog_track_id[24] = {0};   // detect a track change -> snap, don't tween from old pos

// b2-12 mini now-playing strip on the RECENTLY screen (card_idle). The Pi showed a compact
// now-playing banner on its recently-played view while a track was playing (np_display _now_strip);
// this is that, ported. Shown ONLY while playing AND the user is on RECENTLY (apply_view); a
// floating bottom strip with a small cover, "NOW PLAYING" label, title/artist, and a thin progress
// bar. Tapping it flips back to NOW PLAYING. The cover REUSES the full card's decoded buffer
// (cover_dsc) — no second fetch/decode — so it's refreshed whenever the card cover rebinds. The
// progress bar mirrors the card bar off the same interpolation state (progress_render drives both).
static lv_obj_t *mini_strip     = nullptr;   // floating bottom container (hidden unless shown)
static lv_obj_t *mini_cover_img = nullptr;   // small cover (shares cover_dsc with the card cover)
static lv_obj_t *mini_cover_ph  = nullptr;   // placeholder square (no decoded cover yet)
static lv_obj_t *mini_title     = nullptr;   // track title (1 line, ellipsized)
static lv_obj_t *mini_artist    = nullptr;   // artist (1 line, ellipsized)
static lv_obj_t *mini_prog_bar  = nullptr;   // thin progress bar (mirrors prog_bar)

// b2-13 RE-CHECK / listening button (floating bottom of card_playing). The dot is a tri-state
// listening indicator driven by the Board 1 heartbeat (green alive / red down / grey unknown);
// the label is "RE-CHECK", flipping to "LISTENING…" for RECHECK_OPTIM_MS after a tap. recheck_ui_tick
// repaints only on a real state change — a steady (non-breathing) dot, deliberately, so it doesn't
// add to this RGB panel's whole-screen-per-write flicker. (Animated breath = a later flicker-checked step.)
static lv_obj_t *recheck_btn = nullptr;   // floating pill
static lv_obj_t *recheck_dot = nullptr;   // listening indicator
static lv_obj_t *recheck_lbl = nullptr;   // "RE-CHECK" / "LISTENING…"

static lv_obj_t *knob_toast      = nullptr;   // b2-13 v2 floating knob toast (top layer)
static lv_obj_t *knob_toast_name = nullptr;   // "BRIGHTNESS"
static lv_obj_t *knob_toast_val  = nullptr;   // "24" / "press"

// b2-13 v2 link-state cues. ear_banner: a top-layer "ear down" banner shown when the Board 1
// heartbeat goes stale (earst==2). idle_listen: a floating "Listening for music…" pill on the
// idle card so a blank-but-working device reads as listening, not dead. Both repaint only on a
// real state change (the RGB panel flickers the whole FB on any write — same rule as the dot).
static lv_obj_t *ear_banner  = nullptr;   // top-layer "ear down" banner
static lv_obj_t *idle_listen = nullptr;   // floating "Listening…" pill on card_idle

// b2-06 idle mosaic widgets + state. The grid holds exactly MOSAIC_PER_PAGE cells; a
// page just re-fills the same cells, so at most MOSAIC_PER_PAGE decoded tile buffers are
// alive (PSRAM-bounded regardless of recent[] length). tile_buf[] are the bound PSRAM
// buffers (freed on swap, UI task only). The net task fetches/decodes tiles and hands
// them over via tile_queue (a TileMsg per slot).
static lv_obj_t      *mosaic_grid  = nullptr;            // the 3x3 tile container
static lv_obj_t      *mosaic_empty = nullptr;            // "No recent tracks" (recent_count==0)
static lv_obj_t      *mosaic_dots  = nullptr;            // pagination dot row
static lv_obj_t      *dot[MOSAIC_MAX_PAGES] = {nullptr}; // the dots themselves
static lv_obj_t      *tile_cell[MOSAIC_PER_PAGE] = {nullptr};  // clickable placeholder square
static lv_obj_t      *tile_img[MOSAIC_PER_PAGE]  = {nullptr};  // decoded art (hidden until bound)
static lv_image_dsc_t tile_dsc[MOSAIC_PER_PAGE];
static uint16_t      *tile_buf[MOSAIC_PER_PAGE]  = {nullptr};
static char           ui_slot_id[MOSAIC_PER_PAGE][24] = {{0}};  // tapped-tile id, by visible slot

// Mosaic paging. ui_recent_count/ui_page_count are UI-derived from the latest snapshot;
// g_mosaic_page is the visible page, written ONLY by the UI task (swipe / dot tap) and
// read by the net task to know which slots to load. Single-byte volatile = atomic enough
// across cores on this MCU.
static uint8_t          ui_recent_count = 0;
static uint8_t          ui_page_count   = 1;
static NowPlaying       ui_np;                 // UI mirror of the last snapshot (for re-paging between polls)
volatile uint8_t g_mosaic_page  = 0;

// b2-07 album detail. A 4th card, shown by NAVIGATION (a tap) rather than by the poll's
// server-derived state. The poll keeps running underneath: render_now_playing still parses
// every snapshot and records the card it *would* show in g_active_card, but skips the actual
// show_card while g_album_open so the album screen isn't clobbered every ~4 s. Back clears
// the flag and restores g_active_card. ui_track_id is the now-playing track id (set each
// playing snapshot) so a tap on the card cover knows which album to open.
static lv_obj_t      *card_album        = nullptr;  // the detail screen
static lv_obj_t      *album_cover_img   = nullptr;  // header album art (decoded)
static lv_obj_t      *album_cover_ph    = nullptr;  // header placeholder square
static lv_obj_t      *lbl_album_title   = nullptr;  // album title (header)
static lv_obj_t      *lbl_album_artist  = nullptr;  // album artist (header)
static lv_obj_t      *album_list        = nullptr;  // scrollable tracklist container
static lv_obj_t      *lbl_album_loading = nullptr;  // "Loading…" until the fetch lands
static lv_obj_t      *lbl_album_unavail = nullptr;  // "Tracklist unavailable" (miss path)
static lv_image_dsc_t album_cover_dsc;
static uint16_t      *cur_album_cover_buf = nullptr;          // bound header-art buffer (UI frees on swap)
static char           ui_track_id[24] = {0};                  // current playing track id (for the cover tap)
static lv_obj_t      *g_active_card  = nullptr;               // card the last snapshot would show (restored on back)
volatile bool  g_album_open   = false;                 // album detail visible? gates the poll's show_card

// b2-09 two-tab header (NOW PLAYING | RECENTLY). The user-chosen view persists while playing —
// like the Pi's np_view — so the ~4 s poll won't yank you off the mosaic. While the mosaic is
// the active card (state idle, OR playing + VIEW_RECENT) g_show_mosaic tells the net task to keep
// the visible page's tiles loaded (service_mosaic), exactly as the idle state did before.
enum { VIEW_NOW = 0, VIEW_RECENT = 1 };
volatile uint8_t g_user_view   = VIEW_NOW;   // tab selection; honoured only while playing
volatile bool    g_show_mosaic = false;      // net task: load tiles whenever the mosaic shows
// One header per card it sits on (the cards are separate full-screen panels): [0]=card_playing,
// [1]=card_idle. style_tabs recolors both copies so the highlight stays in sync.
static lv_obj_t *tab_now_cell[2] = {nullptr, nullptr};
static lv_obj_t *tab_rec_cell[2] = {nullptr, nullptr};
static lv_obj_t *tab_now_lbl[2]  = {nullptr, nullptr};
static lv_obj_t *tab_rec_lbl[2]  = {nullptr, nullptr};

volatile int8_t g_swipe_request = 0;            // -1 prev page, +1 next page, 0 none

// A full-screen panel (one per card state), borderless, non-scrolling.
static lv_obj_t *make_card(uint32_t bg) {
  lv_obj_t *p = lv_obj_create(lv_screen_active());
  lv_obj_set_size(p, LV_PCT(100), LV_PCT(100));
  lv_obj_center(p);
  lv_obj_set_style_bg_color(p, lv_color_hex(bg), 0);
  lv_obj_set_style_border_width(p, 0, 0);
  lv_obj_set_style_radius(p, 0, 0);
  lv_obj_set_style_pad_all(p, 24, 0);
  lv_obj_clear_flag(p, LV_OBJ_FLAG_SCROLLABLE);
  return p;
}

// A wrapping, centered label that fills the card width.
static lv_obj_t *card_label(lv_obj_t *parent, const lv_font_t *font, uint32_t color, int pad_top) {
  lv_obj_t *l = lv_label_create(parent);
  lv_obj_set_style_text_font(l, font, 0);
  lv_obj_set_style_text_color(l, lv_color_hex(color), 0);
  lv_obj_set_style_text_align(l, LV_TEXT_ALIGN_CENTER, 0);
  lv_label_set_long_mode(l, LV_LABEL_LONG_WRAP);
  lv_obj_set_width(l, LV_PCT(100));
  lv_obj_set_style_pad_top(l, pad_top, 0);
  lv_label_set_text(l, "");
  return l;
}

// ---------------------------------------------------------------------------
// b2-06 idle mosaic — grid layout, paging, and tap (all UI task).
// ---------------------------------------------------------------------------
static void open_album(const char *id);                     // b2-07 nav -> album detail
void close_album(void);                              // b2-07 back -> prior card
static void build_tab_header(lv_obj_t *parent, int idx);    // b2-09 two-tab header
static void apply_view(const NowPlaying &np);               // b2-09 pick + show the active card

// Apply the current page (g_mosaic_page) to the widgets WITHOUT touching the decoded
// art: set each slot's tappable id from recent[], update the dot row, and toggle the
// empty-state label. Art is filled separately by the net task (ui_apply_tile). Cheap +
// idempotent — called on a fresh idle snapshot and on every page change.
static void mosaic_apply_page() {
  uint8_t page = g_mosaic_page;
  bool empty = (ui_recent_count == 0);
  if (mosaic_empty) (empty ? lv_obj_remove_flag : lv_obj_add_flag)(mosaic_empty, LV_OBJ_FLAG_HIDDEN);
  if (mosaic_grid)  (empty ? lv_obj_add_flag : lv_obj_remove_flag)(mosaic_grid,  LV_OBJ_FLAG_HIDDEN);
  if (mosaic_dots)  (empty ? lv_obj_add_flag : lv_obj_remove_flag)(mosaic_dots,  LV_OBJ_FLAG_HIDDEN);

  for (int slot = 0; slot < MOSAIC_PER_PAGE; slot++) {
    int idx = page * MOSAIC_PER_PAGE + slot;
    if (idx < ui_recent_count) {
      cpystr(ui_slot_id[slot], ui_np.recent[idx].id, sizeof(ui_slot_id[slot]));
      lv_obj_set_style_opa(tile_cell[slot], LV_OPA_COVER, 0);
      lv_obj_add_flag(tile_cell[slot], LV_OBJ_FLAG_CLICKABLE);
    } else {
      // Empty slot on a partial last page: keep the cell in the flex layout (don't HIDE it)
      // so the grid stays a fixed 3×3 and the real tiles keep their columns — that left-
      // aligns a partial bottom row. Just make it invisible + untappable.
      ui_slot_id[slot][0] = '\0';
      lv_obj_set_style_opa(tile_cell[slot], LV_OPA_TRANSP, 0);
      lv_obj_remove_flag(tile_cell[slot], LV_OBJ_FLAG_CLICKABLE);
    }
  }

  // Dots: show one per page, highlight the current. Hidden when a single page.
  for (int p = 0; p < MOSAIC_MAX_PAGES; p++) {
    if (!dot[p]) continue;
    if (p < ui_page_count && ui_page_count > 1) {
      lv_obj_remove_flag(dot[p], LV_OBJ_FLAG_HIDDEN);
      lv_obj_set_style_bg_color(dot[p], lv_color_hex(p == page ? 0x9AD1FF : 0x3A434D), 0);
    } else {
      lv_obj_add_flag(dot[p], LV_OBJ_FLAG_HIDDEN);
    }
  }
}

// Unbind + free every decoded tile buffer back to the placeholder (UI task owns these).
// Called on a page change (stale art must not linger on the reused cells) and when we
// leave idle (reclaim PSRAM; the net task reloads on return). Idempotent.
static void mosaic_clear_images() {
  for (int slot = 0; slot < MOSAIC_PER_PAGE; slot++) {
    if (tile_img[slot]) {
      lv_image_set_src(tile_img[slot], NULL);
      lv_obj_add_flag(tile_img[slot], LV_OBJ_FLAG_HIDDEN);
    }
    if (tile_buf[slot]) { ui_free(tile_buf[slot]); tile_buf[slot] = nullptr; }
  }
}

// Jump to page p (clamped). Clears the old page's art so the net task re-fills the cells
// for the new page; refreshes ids + dots immediately so a tap right after the swipe is
// correct even before the art arrives.
void mosaic_set_page(int p) {
  if (ui_page_count < 1) ui_page_count = 1;
  if (p < 0) p = 0;
  if (p > ui_page_count - 1) p = ui_page_count - 1;
  if ((uint8_t)p == g_mosaic_page) return;
  g_mosaic_page = (uint8_t)p;
  mosaic_clear_images();
  mosaic_apply_page();
  ui_logf("[mosaic] page -> %d/%d\n", (int)g_mosaic_page + 1, ui_page_count);
}

// Tap a tile -> open album detail for its Apple id (b2-07). Ignores empty slots (a page's
// trailing blanks have no id).
static void tile_tap_cb(lv_event_t *e) {
  // Suppress the tap if this release was actually a swipe. LVGL fires CLICKED on the
  // press-START tile even when the finger dragged across it (our cells are non-scrollable,
  // so motion doesn't cancel the click). lv_touch_read_cb sets g_swipe_request on the same
  // release read, synchronously before LVGL dispatches this CLICKED — so a non-zero flag
  // here means "that was a page swipe, not a tap." (ui_task clears it right after.)
  if (g_swipe_request) return;
  int slot = (int)(intptr_t)lv_event_get_user_data(e);
  if (slot < 0 || slot >= MOSAIC_PER_PAGE) return;
  if (ui_slot_id[slot][0] == '\0') return;
  ui_logf("[mosaic] tap slot %d (page %d) -> album id %s\n",
                slot, (int)g_mosaic_page + 1, ui_slot_id[slot]);
  open_album(ui_slot_id[slot]);
}

// Tap the now-playing card cover -> open the current track's album (b2-07). Bound to both
// the decoded cover image and its placeholder square (exactly one is visible at a time).
static void cover_tap_cb(lv_event_t *e) {
  if (g_swipe_request) return;               // a swipe over the cover isn't a tap
  if (ui_track_id[0] == '\0') return;        // nothing playing -> nothing to open
  ui_logf("[card] cover tap -> album id %s\n", ui_track_id);
  open_album(ui_track_id);
}

// Tap a pagination dot -> jump straight to that page.
static void dot_tap_cb(lv_event_t *e) {
  mosaic_set_page((int)(intptr_t)lv_event_get_user_data(e));
}

// Swipe paging is handled by self-detection in lv_touch_read_cb / ui_task (see
// g_swipe_request) rather than LVGL's LV_EVENT_GESTURE — the accumulator was unreliable on
// this GT911. The GESTURE_BUBBLE flags on the tiles are now harmless no-ops kept for clarity.
// Snap paging, not free scroll: each page settle redraws the grid once, keeping the RGB-panel
// tearing (b2-11) to a single flick per page.

// Refresh the mosaic from a fresh idle snapshot: mirror it for between-poll re-paging,
// recompute the page count, clamp the current page, then apply ids/dots. Art follows
// from the net task.
static void mosaic_on_snapshot(const NowPlaying &np) {
  ui_np = np;                                  // retain for swipe re-paging between polls
  ui_recent_count = np.recent_count;
  ui_page_count = (ui_recent_count + MOSAIC_PER_PAGE - 1) / MOSAIC_PER_PAGE;
  if (ui_page_count < 1) ui_page_count = 1;
  if (g_mosaic_page > ui_page_count - 1) { g_mosaic_page = ui_page_count - 1; mosaic_clear_images(); }
  mosaic_apply_page();
}

// b2-07 back affordance: tap the ‹ button to leave album detail. Suppressed if this
// release was actually a swipe (the swipe handler in ui_task does the close instead) —
// same guard the mosaic tiles use, so a swipe-back doesn't also fire a stray button tap.
static void back_tap_cb(lv_event_t *e) {
  if (g_swipe_request) return;
  close_album();
}

// Reset the album card to its LOADING state: header text cleared, cover -> placeholder,
// tracklist emptied, "Loading…" shown. Called the instant a tap opens the card, before the
// fetch lands, so the screen is never blank or stale-from-the-last-album. UI task only.
static void album_show_loading() {
  if (lbl_album_title)  lv_label_set_text(lbl_album_title, "");
  if (lbl_album_artist) lv_label_set_text(lbl_album_artist, "");
  if (album_list)        { lv_obj_clean(album_list); lv_obj_add_flag(album_list, LV_OBJ_FLAG_HIDDEN); }
  if (lbl_album_unavail) lv_obj_add_flag(lbl_album_unavail, LV_OBJ_FLAG_HIDDEN);
  if (lbl_album_loading) lv_obj_remove_flag(lbl_album_loading, LV_OBJ_FLAG_HIDDEN);
  // Drop any previously-bound header art back to the placeholder (and reclaim its PSRAM).
  if (album_cover_img) lv_image_set_src(album_cover_img, NULL);
  if (cur_album_cover_buf) { ui_free(cur_album_cover_buf); cur_album_cover_buf = nullptr; }
  if (album_cover_img) lv_obj_add_flag(album_cover_img, LV_OBJ_FLAG_HIDDEN);
  if (album_cover_ph)  lv_obj_remove_flag(album_cover_ph, LV_OBJ_FLAG_HIDDEN);
}

// b2-12 mini-strip dimensions. Thumb is a touch smaller than the Pi's 100 px so the strip
// (cover + 6 px bar + bottom margin) clears the 3x3 mosaic above it on the 800-tall portrait.
#define MINI_THUMB 84

// A tap anywhere on the mini strip flips to the full NOW PLAYING card — the Pi's in_strip
// behaviour. Same swipe guard as the tabs (a page-swipe that grazes the strip mustn't tap).
static void mini_strip_cb(lv_event_t *e) {
  if (g_swipe_request) return;
  g_user_view = VIEW_NOW;
  apply_view(ui_np);
  ui_logf("[mini] strip tap -> NOW PLAYING\n");
}

// Build the compact now-playing strip on card_idle: [cover | NOW PLAYING / title / artist] over
// a thin progress bar. FLOATING so it's out of the mosaic's flex flow (no layout shift on the
// grid) and pinned to the card bottom. Hidden until apply_view shows it (playing + RECENTLY view).
static void build_mini_strip(lv_obj_t *parent) {
  mini_strip = lv_obj_create(parent);
  lv_obj_set_width(mini_strip, LV_PCT(100));
  lv_obj_set_height(mini_strip, LV_SIZE_CONTENT);
  lv_obj_add_flag(mini_strip, LV_OBJ_FLAG_FLOATING);          // ignored by the card's flex layout
  lv_obj_align(mini_strip, LV_ALIGN_BOTTOM_MID, 0, 0);
  lv_obj_set_style_bg_color(mini_strip, lv_color_hex(0x14181D), 0);
  lv_obj_set_style_bg_opa(mini_strip, LV_OPA_COVER, 0);
  lv_obj_set_style_border_width(mini_strip, 0, 0);
  lv_obj_set_style_radius(mini_strip, 12, 0);
  lv_obj_set_style_pad_all(mini_strip, 12, 0);
  lv_obj_set_style_pad_row(mini_strip, 10, 0);
  lv_obj_clear_flag(mini_strip, LV_OBJ_FLAG_SCROLLABLE);
  lv_obj_add_flag(mini_strip, LV_OBJ_FLAG_CLICKABLE);
  lv_obj_add_flag(mini_strip, LV_OBJ_FLAG_GESTURE_BUBBLE);    // a swipe still pages the mosaic
  lv_obj_add_event_cb(mini_strip, mini_strip_cb, LV_EVENT_CLICKED, NULL);
  lv_obj_set_flex_flow(mini_strip, LV_FLEX_FLOW_COLUMN);
  lv_obj_set_flex_align(mini_strip, LV_FLEX_ALIGN_START, LV_FLEX_ALIGN_START, LV_FLEX_ALIGN_START);
  lv_obj_add_flag(mini_strip, LV_OBJ_FLAG_HIDDEN);

  // Row: cover (img over placeholder, exactly one shown) + a text column.
  lv_obj_t *row = lv_obj_create(mini_strip);
  lv_obj_set_width(row, LV_PCT(100));
  lv_obj_set_height(row, LV_SIZE_CONTENT);
  lv_obj_set_style_bg_opa(row, LV_OPA_TRANSP, 0);
  lv_obj_set_style_border_width(row, 0, 0);
  lv_obj_set_style_pad_all(row, 0, 0);
  lv_obj_set_style_pad_column(row, 14, 0);
  lv_obj_clear_flag(row, LV_OBJ_FLAG_SCROLLABLE);
  lv_obj_add_flag(row, LV_OBJ_FLAG_EVENT_BUBBLE);            // taps fall through to the strip
  lv_obj_add_flag(row, LV_OBJ_FLAG_GESTURE_BUBBLE);
  lv_obj_set_flex_flow(row, LV_FLEX_FLOW_ROW);
  lv_obj_set_flex_align(row, LV_FLEX_ALIGN_START, LV_FLEX_ALIGN_CENTER, LV_FLEX_ALIGN_CENTER);

  mini_cover_img = lv_image_create(row);
  lv_obj_set_size(mini_cover_img, MINI_THUMB, MINI_THUMB);
  lv_image_set_inner_align(mini_cover_img, LV_IMAGE_ALIGN_COVER);   // scale the card-sized art down
  lv_obj_add_flag(mini_cover_img, LV_OBJ_FLAG_HIDDEN);
  lv_obj_add_flag(mini_cover_img, LV_OBJ_FLAG_EVENT_BUBBLE);
  lv_obj_add_flag(mini_cover_img, LV_OBJ_FLAG_GESTURE_BUBBLE);

  mini_cover_ph = lv_obj_create(row);
  lv_obj_set_size(mini_cover_ph, MINI_THUMB, MINI_THUMB);
  lv_obj_set_style_bg_color(mini_cover_ph, lv_color_hex(0x1A2026), 0);
  lv_obj_set_style_border_width(mini_cover_ph, 0, 0);
  lv_obj_set_style_radius(mini_cover_ph, 8, 0);
  lv_obj_clear_flag(mini_cover_ph, LV_OBJ_FLAG_SCROLLABLE);
  lv_obj_add_flag(mini_cover_ph, LV_OBJ_FLAG_EVENT_BUBBLE);
  lv_obj_add_flag(mini_cover_ph, LV_OBJ_FLAG_GESTURE_BUBBLE);
  lv_obj_t *mini_ph_icon = lv_label_create(mini_cover_ph);
  lv_obj_set_style_text_font(mini_ph_icon, &lv_font_montserrat_28, 0);
  lv_obj_set_style_text_color(mini_ph_icon, lv_color_hex(0x3A434D), 0);
  lv_label_set_text(mini_ph_icon, LV_SYMBOL_AUDIO);
  lv_obj_center(mini_ph_icon);

  // Text column (grows to fill the row width so the 1-line labels ellipsize cleanly).
  lv_obj_t *txt = lv_obj_create(row);
  lv_obj_set_height(txt, LV_SIZE_CONTENT);
  lv_obj_set_flex_grow(txt, 1);
  lv_obj_set_style_bg_opa(txt, LV_OPA_TRANSP, 0);
  lv_obj_set_style_border_width(txt, 0, 0);
  lv_obj_set_style_pad_all(txt, 0, 0);
  lv_obj_set_style_pad_row(txt, 2, 0);
  lv_obj_clear_flag(txt, LV_OBJ_FLAG_SCROLLABLE);
  lv_obj_add_flag(txt, LV_OBJ_FLAG_EVENT_BUBBLE);
  lv_obj_add_flag(txt, LV_OBJ_FLAG_GESTURE_BUBBLE);
  lv_obj_set_flex_flow(txt, LV_FLEX_FLOW_COLUMN);
  lv_obj_set_flex_align(txt, LV_FLEX_ALIGN_CENTER, LV_FLEX_ALIGN_START, LV_FLEX_ALIGN_START);

  lv_obj_t *now_lbl = lv_label_create(txt);
  lv_obj_set_style_text_font(now_lbl, LV_FONT_DEFAULT, 0);
  lv_obj_set_style_text_color(now_lbl, lv_color_hex(0x9AD1FF), 0);
  lv_label_set_text(now_lbl, "NOW PLAYING");
  lv_obj_add_flag(now_lbl, LV_OBJ_FLAG_EVENT_BUBBLE);

  mini_title = lv_label_create(txt);
  lv_obj_set_width(mini_title, LV_PCT(100));
  lv_label_set_long_mode(mini_title, LV_LABEL_LONG_DOT);     // 1 line, ellipsized
  lv_obj_set_style_text_font(mini_title, &lv_font_montserrat_28, 0);
  lv_obj_set_style_text_color(mini_title, lv_color_hex(0xF2F2F2), 0);
  lv_label_set_text(mini_title, "");
  lv_obj_add_flag(mini_title, LV_OBJ_FLAG_EVENT_BUBBLE);

  mini_artist = lv_label_create(txt);
  lv_obj_set_width(mini_artist, LV_PCT(100));
  lv_label_set_long_mode(mini_artist, LV_LABEL_LONG_DOT);
  lv_obj_set_style_text_color(mini_artist, lv_color_hex(0xC8CDD3), 0);
  lv_label_set_text(mini_artist, "");
  lv_obj_add_flag(mini_artist, LV_OBJ_FLAG_EVENT_BUBBLE);

  // Thin progress bar under the row — same look + value resolution as the card bar.
  mini_prog_bar = lv_bar_create(mini_strip);
  lv_obj_set_width(mini_prog_bar, LV_PCT(100));
  lv_obj_set_height(mini_prog_bar, 6);
  lv_bar_set_range(mini_prog_bar, 0, PROG_BAR_STEPS);
  lv_bar_set_value(mini_prog_bar, 0, LV_ANIM_OFF);
  lv_obj_set_style_radius(mini_prog_bar, 3, 0);
  lv_obj_set_style_radius(mini_prog_bar, 3, LV_PART_INDICATOR);
  lv_obj_set_style_bg_color(mini_prog_bar, lv_color_hex(0x1A2026), 0);
  lv_obj_set_style_bg_color(mini_prog_bar, lv_color_hex(0x9AD1FF), LV_PART_INDICATOR);
  lv_obj_add_flag(mini_prog_bar, LV_OBJ_FLAG_EVENT_BUBBLE);
}

// Mirror the card cover's current binding onto the mini strip (UI task). The mini image shares
// the card's decoded buffer via cover_dsc (no copy), so this just re-points it — called after the
// card cover (re)binds. Set src NULL first so LVGL drops any decode cached against the OLD buffer
// (cover_dsc is reused in place, so the pointer alone wouldn't invalidate). cur_cover_buf == the
// live buffer (null on a failed/placeholder cover) -> show the placeholder square instead.
static void mini_cover_refresh() {
  if (!mini_cover_img) return;
  lv_image_set_src(mini_cover_img, NULL);
  if (cur_cover_buf) {
    lv_image_set_src(mini_cover_img, &cover_dsc);
    lv_obj_remove_flag(mini_cover_img, LV_OBJ_FLAG_HIDDEN);
    lv_obj_add_flag(mini_cover_ph, LV_OBJ_FLAG_HIDDEN);
  } else {
    lv_obj_add_flag(mini_cover_img, LV_OBJ_FLAG_HIDDEN);
    lv_obj_remove_flag(mini_cover_ph, LV_OBJ_FLAG_HIDDEN);
  }
}

// b2-13 v2 idle "Listening for music…" pill, floating at the bottom of the idle card so a working
// but empty device reads as listening, not dead. Compact + bottom-pinned so it sits below the
// pagination dots. Mutually exclusive with the mini strip (mini = playing+RECENTLY; this = idle),
// so they never collide. TAPPABLE: it's the idle screen's RE-CHECK affordance — a tap fires the
// same recheck_btn_cb (RECHECK frame -> Board 1 re-ingests). recheck_ui_tick flips the copy to
// "Checking for music…" during the optimistic window.
static lv_obj_t *idle_listen_dot = nullptr;
static lv_obj_t *idle_listen_lbl = nullptr;
static void recheck_btn_cb(lv_event_t *e);   // shared RE-CHECK tap handler, defined below
static void build_idle_listen(lv_obj_t *parent) {
  idle_listen = lv_obj_create(parent);
  lv_obj_set_height(idle_listen, LV_SIZE_CONTENT);
  lv_obj_set_width(idle_listen, LV_SIZE_CONTENT);
  lv_obj_add_flag(idle_listen, LV_OBJ_FLAG_FLOATING);
  lv_obj_align(idle_listen, LV_ALIGN_BOTTOM_MID, 0, -8);
  lv_obj_set_style_bg_color(idle_listen, lv_color_hex(0x14181D), 0);
  lv_obj_set_style_bg_opa(idle_listen, LV_OPA_COVER, 0);
  lv_obj_set_style_border_width(idle_listen, 2, 0);
  lv_obj_set_style_border_color(idle_listen, lv_color_hex(0x2A3540), 0);
  lv_obj_set_style_radius(idle_listen, 14, 0);
  lv_obj_set_style_pad_hor(idle_listen, 16, 0);
  lv_obj_set_style_pad_ver(idle_listen, 10, 0);
  lv_obj_set_style_pad_column(idle_listen, 10, 0);
  lv_obj_clear_flag(idle_listen, LV_OBJ_FLAG_SCROLLABLE);
  lv_obj_add_flag(idle_listen, LV_OBJ_FLAG_CLICKABLE);       // tap -> re-check (same as the playing pill)
  lv_obj_add_flag(idle_listen, LV_OBJ_FLAG_GESTURE_BUBBLE);  // a swipe still pages the mosaic
  lv_obj_set_ext_click_area(idle_listen, 26);                // bottom-edge pill — extend the tap target
  lv_obj_add_event_cb(idle_listen, recheck_btn_cb, LV_EVENT_CLICKED, NULL);
  lv_obj_add_flag(idle_listen, LV_OBJ_FLAG_HIDDEN);
  lv_obj_set_flex_flow(idle_listen, LV_FLEX_FLOW_ROW);
  lv_obj_set_flex_align(idle_listen, LV_FLEX_ALIGN_CENTER, LV_FLEX_ALIGN_CENTER, LV_FLEX_ALIGN_CENTER);

  idle_listen_dot = lv_obj_create(idle_listen);
  lv_obj_set_size(idle_listen_dot, 12, 12);
  lv_obj_set_style_radius(idle_listen_dot, LV_RADIUS_CIRCLE, 0);
  lv_obj_set_style_border_width(idle_listen_dot, 0, 0);
  lv_obj_set_style_bg_color(idle_listen_dot, lv_color_hex(0x9AD1FF), 0);   // accent (static — flicker rule)
  lv_obj_clear_flag(idle_listen_dot, LV_OBJ_FLAG_SCROLLABLE);
  lv_obj_add_flag(idle_listen_dot, LV_OBJ_FLAG_EVENT_BUBBLE);              // taps fall through to the pill

  idle_listen_lbl = lv_label_create(idle_listen);
  lv_obj_set_style_text_font(idle_listen_lbl, LV_FONT_DEFAULT, 0);
  lv_obj_set_style_text_color(idle_listen_lbl, lv_color_hex(0x9AD1FF), 0);
  lv_label_set_text(idle_listen_lbl, "Listening for music...");   // ASCII dots: montserrat_14 has no … glyph
  lv_obj_add_flag(idle_listen_lbl, LV_OBJ_FLAG_EVENT_BUBBLE);
}

// Show/hide the idle listening pill. Guarded like the mini strip (no no-op invalidation).
static void set_idle_listen_visible(bool vis) {
  if (!idle_listen) return;
  static int last = -1;
  if ((int)vis == last) return;
  last = vis;
  if (vis) lv_obj_remove_flag(idle_listen, LV_OBJ_FLAG_HIDDEN);
  else     lv_obj_add_flag(idle_listen, LV_OBJ_FLAG_HIDDEN);
}

// Show/hide the mini strip. Guarded so it only touches LVGL on the actual flip (re-hiding an
// already-hidden object every ~4 s poll would needlessly invalidate this flicker-prone RGB panel).
static void set_mini_strip_visible(bool vis) {
  if (!mini_strip) return;
  static int last = -1;
  if ((int)vis == last) return;
  last = vis;
  if (vis) lv_obj_remove_flag(mini_strip, LV_OBJ_FLAG_HIDDEN);
  else     lv_obj_add_flag(mini_strip, LV_OBJ_FLAG_HIDDEN);
}

// b2-13 RE-CHECK button tap: ask the UART task to send a RECHECK frame (Board 1 re-ingests) and
// start the optimistic "LISTENING…" window. Same swipe guard as the tabs/strip — a page-swipe that
// grazes the button must not also fire it.
static void recheck_btn_cb(lv_event_t *e) {
  if (g_swipe_request) return;
  g_recheck_request  = true;
  g_recheck_optim_ms = ui_millis();
  ui_logf("[recheck] button tap -> RECHECK requested\n");
}

// Floating bottom pill on card_playing: [listening dot] RE-CHECK. FLOATING so it pins to the card
// bottom without disturbing the centered cover/title/progress column above it.
static void build_recheck_button(lv_obj_t *parent) {
  recheck_btn = lv_obj_create(parent);
  lv_obj_set_size(recheck_btn, 220, 56);
  lv_obj_add_flag(recheck_btn, LV_OBJ_FLAG_FLOATING);
  lv_obj_align(recheck_btn, LV_ALIGN_BOTTOM_MID, 0, -12);
  lv_obj_set_style_bg_color(recheck_btn, lv_color_hex(0x1C1C1E), 0);
  lv_obj_set_style_bg_opa(recheck_btn, LV_OPA_COVER, 0);
  lv_obj_set_style_border_width(recheck_btn, 2, 0);
  lv_obj_set_style_border_color(recheck_btn, lv_color_hex(0x5F5F66), 0);
  lv_obj_set_style_radius(recheck_btn, 14, 0);
  lv_obj_set_style_pad_all(recheck_btn, 0, 0);
  lv_obj_set_style_pad_column(recheck_btn, 12, 0);
  lv_obj_clear_flag(recheck_btn, LV_OBJ_FLAG_SCROLLABLE);
  lv_obj_add_flag(recheck_btn, LV_OBJ_FLAG_CLICKABLE);
  lv_obj_add_flag(recheck_btn, LV_OBJ_FLAG_GESTURE_BUBBLE);   // a swipe still pages the mosaic underneath
  lv_obj_set_ext_click_area(recheck_btn, 26);                 // taps graze ~26 px above the pill — extend the target
  lv_obj_add_event_cb(recheck_btn, recheck_btn_cb, LV_EVENT_CLICKED, NULL);
  lv_obj_set_flex_flow(recheck_btn, LV_FLEX_FLOW_ROW);
  lv_obj_set_flex_align(recheck_btn, LV_FLEX_ALIGN_CENTER, LV_FLEX_ALIGN_CENTER, LV_FLEX_ALIGN_CENTER);

  recheck_dot = lv_obj_create(recheck_btn);
  lv_obj_set_size(recheck_dot, 14, 14);
  lv_obj_set_style_radius(recheck_dot, LV_RADIUS_CIRCLE, 0);
  lv_obj_set_style_border_width(recheck_dot, 0, 0);
  lv_obj_set_style_bg_color(recheck_dot, lv_color_hex(0x6B7480), 0);   // grey: unknown until first heartbeat
  lv_obj_clear_flag(recheck_dot, LV_OBJ_FLAG_SCROLLABLE);
  lv_obj_add_flag(recheck_dot, LV_OBJ_FLAG_EVENT_BUBBLE);              // taps fall through to the pill

  recheck_lbl = lv_label_create(recheck_btn);
  lv_obj_set_style_text_font(recheck_lbl, &lv_font_montserrat_28, 0);
  lv_obj_set_style_text_color(recheck_lbl, lv_color_hex(0xE2E2E2), 0);
  lv_label_set_text(recheck_lbl, "RE-CHECK");
  lv_obj_add_flag(recheck_lbl, LV_OBJ_FLAG_EVENT_BUBBLE);
}

static void ear_banner_set_down(bool down);   // defined with build_ear_banner, below

// Per-tick (UI task): reflect the optimistic LISTENING… window and the heartbeat-derived ear state
// on the button. Guarded — repaints only when the label or dot state actually changes (no per-tick
// invalidation of this flicker-prone panel).
void recheck_ui_tick() {
  if (!recheck_btn) return;
  uint32_t now = ui_millis();
  bool listening = g_recheck_optim_ms && (now - g_recheck_optim_ms < RECHECK_OPTIM_MS);
  static int last_listening = -1;
  if ((int)listening != last_listening) {
    last_listening = listening;
    lv_label_set_text(recheck_lbl, listening ? "LISTENING..." : "RE-CHECK");   // ASCII dots: built-in montserrat has no … glyph
    lv_obj_set_style_text_color(recheck_lbl, lv_color_hex(listening ? 0x9AD1FF : 0xE2E2E2), 0);
    // The idle pill is the idle-screen RE-CHECK affordance — give it the same optimistic feedback.
    if (idle_listen_lbl) lv_label_set_text(idle_listen_lbl, listening ? "Checking for music..." : "Listening for music...");
  }
  // 0 = unknown (never heard a heartbeat), 1 = alive (fresh), 2 = down (was heard, now stale).
  int earst = (g_ear_last_ms == 0) ? 0 : ((now - g_ear_last_ms < EAR_TIMEOUT_MS) ? 1 : 2);
  static int last_earst = -1;
  if (earst != last_earst) {
    last_earst = earst;
    uint32_t c = (earst == 1) ? 0x6FE08A : (earst == 2) ? 0xE0524A : 0x6B7480;  // green / red / grey
    lv_obj_set_style_bg_color(recheck_dot, lv_color_hex(c), 0);
    ear_banner_set_down(earst == 2);   // top-layer "ear offline" banner tracks the same state
  }
}

// b2-13 v2 knob toast. A floating card on the TOP layer so it overlays whatever card is up
// (playing/idle/album) and survives screen swaps. lv_obj_create is non-clickable by default,
// so it never steals a touch from the RE-CHECK pill below. Built once, hidden until an event.
static void build_knob_toast() {
  knob_toast = lv_obj_create(lv_layer_top());
  lv_obj_set_size(knob_toast, 300, 100);
  lv_obj_align(knob_toast, LV_ALIGN_TOP_MID, 0, 28);
  lv_obj_set_style_bg_color(knob_toast, lv_color_hex(0x111418), 0);
  lv_obj_set_style_bg_opa(knob_toast, LV_OPA_90, 0);
  lv_obj_set_style_border_width(knob_toast, 2, 0);
  lv_obj_set_style_border_color(knob_toast, lv_color_hex(0x5F5F66), 0);
  lv_obj_set_style_radius(knob_toast, 16, 0);
  lv_obj_set_style_pad_all(knob_toast, 8, 0);
  lv_obj_clear_flag(knob_toast, LV_OBJ_FLAG_SCROLLABLE);
  lv_obj_add_flag(knob_toast, LV_OBJ_FLAG_HIDDEN);
  lv_obj_set_flex_flow(knob_toast, LV_FLEX_FLOW_COLUMN);
  lv_obj_set_flex_align(knob_toast, LV_FLEX_ALIGN_CENTER, LV_FLEX_ALIGN_CENTER, LV_FLEX_ALIGN_CENTER);

  knob_toast_name = lv_label_create(knob_toast);
  lv_obj_set_style_text_font(knob_toast_name, &lv_font_montserrat_28, 0);
  lv_obj_set_style_text_color(knob_toast_name, lv_color_hex(0xFFFFFF), 0);
  lv_label_set_text(knob_toast_name, "");

  knob_toast_val = lv_label_create(knob_toast);
  lv_obj_set_style_text_font(knob_toast_val, LV_FONT_DEFAULT, 0);   // montserrat_14
  lv_obj_set_style_text_color(knob_toast_val, lv_color_hex(0x9AD1FF), 0);
  lv_label_set_text(knob_toast_val, "");
}

// Per-tick (UI task): show the toast on a fresh KNOB_EVENT, auto-dismiss after KNOB_TOAST_MS.
void knob_toast_tick() {
  if (!knob_toast) return;
  static uint32_t last_seq = 0;
  static uint32_t shown_at = 0;
  uint32_t seq = g_knob_seq;
  if (seq != last_seq) {
    last_seq = seq;
    uint8_t id = g_knob_id, fl = g_knob_flags; int16_t v = g_knob_val;
    static const char *NAME[3] = {"MODE", "BRIGHTNESS", "GAIN"};
    lv_label_set_text(knob_toast_name, id < 3 ? NAME[id] : "KNOB");
    if (fl & 0x01) {
      lv_label_set_text(knob_toast_val, "press");
    } else {
      char b[20];
      // MODE is a discrete look index (0-based from Board 1), not a magnitude — show "look N/total".
      // bright/gain are 0-based levels (never negative).
      if (id == 0) snprintf(b, sizeof b, "look %d/%d", (int)v + 1, MODE_LOOK_COUNT);
      else         snprintf(b, sizeof b, "level %d", (int)v);
      lv_label_set_text(knob_toast_val, b);
    }
    lv_obj_clear_flag(knob_toast, LV_OBJ_FLAG_HIDDEN);
    lv_obj_move_foreground(knob_toast);
    shown_at = ui_millis();
  }
  if (shown_at && (ui_millis() - shown_at >= KNOB_TOAST_MS)) {
    shown_at = 0;
    lv_obj_add_flag(knob_toast, LV_OBJ_FLAG_HIDDEN);
  }
}

// b2-13 v2 "ear down" banner. A top-layer pill (overlays every card) shown only when the Board 1
// heartbeat goes stale. Built once, hidden until recheck_ui_tick flips it on earst==2. Non-clickable
// (lv_obj_create default) so it never steals a touch. Knob toasts can't co-occur with it — knobs
// ride the same UART as the heartbeat, so if the ear is down no knob events arrive.
static void build_ear_banner() {
  ear_banner = lv_obj_create(lv_layer_top());
  lv_obj_set_size(ear_banner, 340, 64);
  lv_obj_align(ear_banner, LV_ALIGN_TOP_MID, 0, 28);
  lv_obj_set_style_bg_color(ear_banner, lv_color_hex(0x2A0F0E), 0);   // deep red wash
  lv_obj_set_style_bg_opa(ear_banner, LV_OPA_90, 0);
  lv_obj_set_style_border_width(ear_banner, 2, 0);
  lv_obj_set_style_border_color(ear_banner, lv_color_hex(0xE0524A), 0);
  lv_obj_set_style_radius(ear_banner, 16, 0);
  lv_obj_set_style_pad_all(ear_banner, 8, 0);
  lv_obj_clear_flag(ear_banner, LV_OBJ_FLAG_SCROLLABLE);
  lv_obj_add_flag(ear_banner, LV_OBJ_FLAG_HIDDEN);
  lv_obj_set_flex_flow(ear_banner, LV_FLEX_FLOW_ROW);
  lv_obj_set_flex_align(ear_banner, LV_FLEX_ALIGN_CENTER, LV_FLEX_ALIGN_CENTER, LV_FLEX_ALIGN_CENTER);

  lv_obj_t *lbl = lv_label_create(ear_banner);
  lv_obj_set_style_text_font(lbl, &lv_font_montserrat_28, 0);
  lv_obj_set_style_text_color(lbl, lv_color_hex(0xFFC9C5), 0);
  lv_label_set_text(lbl, LV_SYMBOL_WARNING "  Ear offline");
}

// Reflect ear liveness on the banner. Guarded by the caller (only called on an earst change).
static void ear_banner_set_down(bool down) {
  if (!ear_banner) return;
  if (down) { lv_obj_clear_flag(ear_banner, LV_OBJ_FLAG_HIDDEN); lv_obj_move_foreground(ear_banner); }
  else      { lv_obj_add_flag(ear_banner, LV_OBJ_FLAG_HIDDEN); }
}

void build_ui() {
  lv_obj_set_style_bg_color(lv_screen_active(), lv_color_hex(0x0B0E11), 0);

  // --- playing: a top tab header, then cover art LEFT | title/artist/album/progress RIGHT ---
  // Landscape (800x480): the cover and metadata sit side-by-side so a 300 px cover and the
  // text both fit the short 480 height (a vertical stack would overflow).
  card_playing = make_card(0x0B0E11);
  lv_obj_set_flex_flow(card_playing, LV_FLEX_FLOW_COLUMN);
  lv_obj_set_flex_align(card_playing, LV_FLEX_ALIGN_START, LV_FLEX_ALIGN_CENTER, LV_FLEX_ALIGN_CENTER);
  build_tab_header(card_playing, 0);   // b2-09 NOW PLAYING | RECENTLY tabs, pinned at the top

  // The card content lives in a grow container BELOW the header. It's a ROW: the cover slot
  // on the left, a metadata COLUMN (title/artist/album/progress) on the right, both centered
  // in the remaining height.
  lv_obj_t *play_content = lv_obj_create(card_playing);
  lv_obj_set_width(play_content, LV_PCT(100));
  lv_obj_set_flex_grow(play_content, 1);
  lv_obj_set_style_bg_opa(play_content, LV_OPA_TRANSP, 0);
  lv_obj_set_style_border_width(play_content, 0, 0);
  lv_obj_set_style_pad_all(play_content, 0, 0);
  lv_obj_set_style_pad_column(play_content, 28, 0);   // gap between cover and metadata
  lv_obj_clear_flag(play_content, LV_OBJ_FLAG_SCROLLABLE);
  lv_obj_set_flex_flow(play_content, LV_FLEX_FLOW_ROW);
  lv_obj_set_flex_align(play_content, LV_FLEX_ALIGN_CENTER, LV_FLEX_ALIGN_CENTER, LV_FLEX_ALIGN_CENTER);

  // Cover slot (b2-04), left. The image starts hidden (no art yet); the placeholder square
  // shows until a cover decodes — so the card is never blank, even mid-fetch or on a failed
  // cover. Exactly one of {cover_img, cover_ph} is visible, so the hidden one drops out of
  // the row layout and the cover occupies a single left column.
  cover_img = lv_image_create(play_content);
  lv_obj_add_flag(cover_img, LV_OBJ_FLAG_HIDDEN);
  lv_obj_add_flag(cover_img, LV_OBJ_FLAG_CLICKABLE);       // tap the art -> album detail (b2-07)
  lv_obj_add_event_cb(cover_img, cover_tap_cb, LV_EVENT_CLICKED, NULL);

  cover_ph = lv_obj_create(play_content);
  lv_obj_set_size(cover_ph, 300, 300);
  lv_obj_set_style_bg_color(cover_ph, lv_color_hex(0x1A2026), 0);
  lv_obj_set_style_border_width(cover_ph, 0, 0);
  lv_obj_set_style_radius(cover_ph, 12, 0);
  lv_obj_clear_flag(cover_ph, LV_OBJ_FLAG_SCROLLABLE);
  lv_obj_add_flag(cover_ph, LV_OBJ_FLAG_CLICKABLE);        // tappable even before art decodes
  lv_obj_add_event_cb(cover_ph, cover_tap_cb, LV_EVENT_CLICKED, NULL);
  lv_obj_t *ph_icon = lv_label_create(cover_ph);
  lv_obj_set_style_text_font(ph_icon, &lv_font_montserrat_40, 0);
  lv_obj_set_style_text_color(ph_icon, lv_color_hex(0x3A434D), 0);
  lv_label_set_text(ph_icon, LV_SYMBOL_AUDIO);
  lv_obj_center(ph_icon);

  // Metadata column (right): title / artist / album / progress, stacked, filling the width
  // left of the cover.
  lv_obj_t *meta_col = lv_obj_create(play_content);
  lv_obj_set_height(meta_col, LV_PCT(100));
  lv_obj_set_flex_grow(meta_col, 1);
  lv_obj_set_style_bg_opa(meta_col, LV_OPA_TRANSP, 0);
  lv_obj_set_style_border_width(meta_col, 0, 0);
  lv_obj_set_style_pad_all(meta_col, 0, 0);
  lv_obj_clear_flag(meta_col, LV_OBJ_FLAG_SCROLLABLE);
  lv_obj_set_flex_flow(meta_col, LV_FLEX_FLOW_COLUMN);
  lv_obj_set_flex_align(meta_col, LV_FLEX_ALIGN_CENTER, LV_FLEX_ALIGN_CENTER, LV_FLEX_ALIGN_CENTER);

  lbl_title  = card_label(meta_col, &lv_font_montserrat_40, 0xF2F2F2, 0);
  lbl_artist = card_label(meta_col, &lv_font_montserrat_28, 0x9AD1FF, 14);
  lbl_album  = card_label(meta_col, LV_FONT_DEFAULT,        0x6B7480, 6);

  // --- progress bar + elapsed/total time (b2-05) -----------------------------
  // A transparent column: a thin lv_bar on top, then a full-width row with the
  // elapsed time pinned left and the total pinned right (target visual design).
  lv_obj_t *prog_box = lv_obj_create(meta_col);
  lv_obj_set_width(prog_box, LV_PCT(100));
  lv_obj_set_height(prog_box, LV_SIZE_CONTENT);
  lv_obj_set_style_bg_opa(prog_box, LV_OPA_TRANSP, 0);
  lv_obj_set_style_border_width(prog_box, 0, 0);
  lv_obj_set_style_pad_all(prog_box, 0, 0);
  lv_obj_set_style_pad_top(prog_box, 22, 0);
  lv_obj_clear_flag(prog_box, LV_OBJ_FLAG_SCROLLABLE);
  lv_obj_set_flex_flow(prog_box, LV_FLEX_FLOW_COLUMN);
  lv_obj_set_flex_align(prog_box, LV_FLEX_ALIGN_CENTER, LV_FLEX_ALIGN_CENTER, LV_FLEX_ALIGN_CENTER);

  prog_bar = lv_bar_create(prog_box);
  lv_obj_set_width(prog_bar, LV_PCT(100));
  lv_obj_set_height(prog_bar, 6);
  // Range == the bar's pixel width (~432 px on the 480-wide card). Matching the value
  // resolution to pixels means lv_bar_set_value only changes — and only flushes — when the
  // indicator actually moves a pixel (~1.3x/s for a 5-min track), instead of ~4x/s with a
  // 0..1000 range. On this RGB panel every framebuffer write flickers the whole screen
  // (LCD DMA vs PSRAM contention), so fewer no-op-looking redraws == far less flicker.
  lv_bar_set_range(prog_bar, 0, PROG_BAR_STEPS);
  lv_bar_set_value(prog_bar, 0, LV_ANIM_OFF);
  lv_obj_set_style_radius(prog_bar, 3, 0);
  lv_obj_set_style_radius(prog_bar, 3, LV_PART_INDICATOR);
  lv_obj_set_style_bg_color(prog_bar, lv_color_hex(0x1A2026), 0);                    // track
  lv_obj_set_style_bg_color(prog_bar, lv_color_hex(0x9AD1FF), LV_PART_INDICATOR);    // fill (accent)

  lv_obj_t *time_row = lv_obj_create(prog_box);
  lv_obj_set_width(time_row, LV_PCT(100));
  lv_obj_set_height(time_row, LV_SIZE_CONTENT);
  lv_obj_set_style_bg_opa(time_row, LV_OPA_TRANSP, 0);
  lv_obj_set_style_border_width(time_row, 0, 0);
  lv_obj_set_style_pad_all(time_row, 0, 0);
  lv_obj_set_style_pad_top(time_row, 6, 0);
  lv_obj_clear_flag(time_row, LV_OBJ_FLAG_SCROLLABLE);
  lv_obj_set_flex_flow(time_row, LV_FLEX_FLOW_ROW);
  lv_obj_set_flex_align(time_row, LV_FLEX_ALIGN_SPACE_BETWEEN, LV_FLEX_ALIGN_CENTER, LV_FLEX_ALIGN_CENTER);

  // Fixed-width, edge-aligned time labels. The width is FIXED (not content-sized) on
  // purpose: the elapsed text changes width every second (proportional-font digits), and
  // a content-sized label would re-run the flex layout each tick — that reflow propagates
  // up to the center-aligned card column and visibly jitters the cover/title. A fixed
  // width pins the geometry so a text change only repaints the label itself.
  lbl_elapsed = lv_label_create(time_row);
  lv_obj_set_width(lbl_elapsed, 84);
  lv_obj_set_style_text_align(lbl_elapsed, LV_TEXT_ALIGN_LEFT, 0);
  lv_obj_set_style_text_color(lbl_elapsed, lv_color_hex(0x9AD1FF), 0);
  lv_label_set_text(lbl_elapsed, "0:00");

  lbl_total = lv_label_create(time_row);
  lv_obj_set_width(lbl_total, 84);
  lv_obj_set_style_text_align(lbl_total, LV_TEXT_ALIGN_RIGHT, 0);
  lv_obj_set_style_text_color(lbl_total, lv_color_hex(0x6B7480), 0);
  lv_label_set_text(lbl_total, "--:--");

  // b2-13 RE-CHECK / listening pill, floating at the bottom of the now-playing card.
  build_recheck_button(card_playing);

  // --- idle: the RECENTLY PLAYED mosaic (b2-06) ---
  // A column: header, the 3x3 cover grid (or an empty-state label), and a pagination
  // dot row. Tiles are cover-only (the contract gives recent[] as {id, cover_url}); tap
  // -> album detail (b2-07). Paging is snap (swipe / dot tap), not free scroll, to keep
  // the RGB-panel tearing (b2-11) to one flick per page.
  card_idle = make_card(0x0B0E11);
  lv_obj_set_flex_flow(card_idle, LV_FLEX_FLOW_COLUMN);
  lv_obj_set_flex_align(card_idle, LV_FLEX_ALIGN_START, LV_FLEX_ALIGN_CENTER, LV_FLEX_ALIGN_CENTER);

  build_tab_header(card_idle, 1);   // b2-09 NOW PLAYING | RECENTLY tabs (replaces the static title)

  // Empty state (recent_count == 0) — hidden unless there's nothing to show.
  mosaic_empty = lv_label_create(card_idle);
  lv_obj_set_style_text_font(mosaic_empty, &lv_font_montserrat_28, 0);
  lv_obj_set_style_text_color(mosaic_empty, lv_color_hex(0x6B7480), 0);
  lv_label_set_text(mosaic_empty, LV_SYMBOL_AUDIO "  Nothing played yet");
  lv_obj_add_flag(mosaic_empty, LV_OBJ_FLAG_HIDDEN);

  // The tile grid: flex-wrap so 3 fit per row, space-evenly across the card width.
  mosaic_grid = lv_obj_create(card_idle);
  lv_obj_set_width(mosaic_grid, LV_PCT(100));
  lv_obj_set_height(mosaic_grid, LV_SIZE_CONTENT);
  lv_obj_set_style_bg_opa(mosaic_grid, LV_OPA_TRANSP, 0);
  lv_obj_set_style_border_width(mosaic_grid, 0, 0);
  lv_obj_set_style_pad_all(mosaic_grid, 0, 0);
  lv_obj_set_style_pad_row(mosaic_grid, 12, 0);
  lv_obj_clear_flag(mosaic_grid, LV_OBJ_FLAG_SCROLLABLE);
  lv_obj_add_flag(mosaic_grid, LV_OBJ_FLAG_GESTURE_BUBBLE);   // pass swipes up to card_idle
  lv_obj_set_flex_flow(mosaic_grid, LV_FLEX_FLOW_ROW_WRAP);
  // SPACE_EVENLY spreads a FULL row of 3 across the width. Empty cells on a partial last
  // page are kept in the layout (invisible, see mosaic_apply_page) rather than hidden, so
  // the grid stays a fixed 3×3 and the few real tiles keep their columns — a partial bottom
  // row therefore stays LEFT-aligned under the row above (hiding them let flex recentre the
  // remaining tiles, which read as centered).
  lv_obj_set_flex_align(mosaic_grid, LV_FLEX_ALIGN_SPACE_EVENLY, LV_FLEX_ALIGN_CENTER, LV_FLEX_ALIGN_CENTER);

  for (int slot = 0; slot < MOSAIC_PER_PAGE; slot++) {
    // Each cell is a clickable rounded square (the placeholder look) that clips its art.
    lv_obj_t *cell = lv_obj_create(mosaic_grid);
    lv_obj_set_size(cell, TILE_PX, TILE_PX);
    lv_obj_set_style_bg_color(cell, lv_color_hex(0x1A2026), 0);
    lv_obj_set_style_border_width(cell, 0, 0);
    lv_obj_set_style_radius(cell, 10, 0);
    lv_obj_set_style_pad_all(cell, 0, 0);
    lv_obj_clear_flag(cell, LV_OBJ_FLAG_SCROLLABLE);
    lv_obj_add_flag(cell, LV_OBJ_FLAG_CLICKABLE);
    lv_obj_add_flag(cell, LV_OBJ_FLAG_GESTURE_BUBBLE);   // let swipes reach card_idle
    lv_obj_set_user_data(cell, (void *)(intptr_t)slot);
    lv_obj_add_event_cb(cell, tile_tap_cb, LV_EVENT_CLICKED, (void *)(intptr_t)slot);

    lv_obj_t *g = lv_label_create(cell);                 // ♪ placeholder glyph
    lv_obj_set_style_text_font(g, &lv_font_montserrat_28, 0);
    lv_obj_set_style_text_color(g, lv_color_hex(0x3A434D), 0);
    lv_label_set_text(g, LV_SYMBOL_AUDIO);
    lv_obj_center(g);
    lv_obj_add_flag(g, LV_OBJ_FLAG_EVENT_BUBBLE);        // taps fall through to the cell
    lv_obj_add_flag(g, LV_OBJ_FLAG_GESTURE_BUBBLE);      // ...and swipes up to card_idle

    tile_img[slot] = lv_image_create(cell);              // decoded art (hidden until bound)
    lv_obj_set_size(tile_img[slot], TILE_PX, TILE_PX);
    lv_image_set_inner_align(tile_img[slot], LV_IMAGE_ALIGN_COVER);  // fill the cell, keep aspect
    lv_obj_center(tile_img[slot]);
    lv_obj_add_flag(tile_img[slot], LV_OBJ_FLAG_HIDDEN);
    lv_obj_add_flag(tile_img[slot], LV_OBJ_FLAG_EVENT_BUBBLE);
    lv_obj_add_flag(tile_img[slot], LV_OBJ_FLAG_GESTURE_BUBBLE);   // swipe on art -> card_idle
    tile_cell[slot] = cell;
  }

  // Pagination dots (one per page, current highlighted) — the old np_pager affordance.
  mosaic_dots = lv_obj_create(card_idle);
  lv_obj_set_width(mosaic_dots, LV_SIZE_CONTENT);
  lv_obj_set_height(mosaic_dots, LV_SIZE_CONTENT);
  lv_obj_set_style_bg_opa(mosaic_dots, LV_OPA_TRANSP, 0);
  lv_obj_set_style_border_width(mosaic_dots, 0, 0);
  lv_obj_set_style_pad_all(mosaic_dots, 0, 0);
  lv_obj_set_style_pad_top(mosaic_dots, 28, 0);
  lv_obj_set_style_pad_column(mosaic_dots, 28, 0);
  lv_obj_clear_flag(mosaic_dots, LV_OBJ_FLAG_SCROLLABLE);
  lv_obj_add_flag(mosaic_dots, LV_OBJ_FLAG_GESTURE_BUBBLE);   // pass swipes up to card_idle
  lv_obj_set_flex_flow(mosaic_dots, LV_FLEX_FLOW_ROW);
  lv_obj_set_flex_align(mosaic_dots, LV_FLEX_ALIGN_CENTER, LV_FLEX_ALIGN_CENTER, LV_FLEX_ALIGN_CENTER);
  for (int p = 0; p < MOSAIC_MAX_PAGES; p++) {
    dot[p] = lv_obj_create(mosaic_dots);
    lv_obj_set_size(dot[p], 14, 14);
    lv_obj_set_style_radius(dot[p], 7, 0);
    lv_obj_set_style_border_width(dot[p], 0, 0);
    lv_obj_set_style_bg_color(dot[p], lv_color_hex(0x3A434D), 0);
    lv_obj_clear_flag(dot[p], LV_OBJ_FLAG_SCROLLABLE);
    lv_obj_add_flag(dot[p], LV_OBJ_FLAG_CLICKABLE);
    lv_obj_add_flag(dot[p], LV_OBJ_FLAG_GESTURE_BUBBLE);
    // The dots are small but paging by tapping them must be reliable, so extend each one's
    // clickable area well beyond the visible circle (a ~50 px tap target) — taps are exact
    // (calibrated), so this is the dependable paging path even when a swipe is finicky.
    lv_obj_set_ext_click_area(dot[p], 18);
    lv_obj_add_event_cb(dot[p], dot_tap_cb, LV_EVENT_CLICKED, (void *)(intptr_t)p);
    lv_obj_add_flag(dot[p], LV_OBJ_FLAG_HIDDEN);
  }
  mosaic_apply_page();   // initial: empty until the first idle snapshot fills recent[]

  // b2-12 the compact now-playing strip, pinned to the bottom of the recently screen (floating,
  // so it doesn't disturb the mosaic above). Hidden until apply_view shows it (playing + RECENTLY).
  build_mini_strip(card_idle);

  // b2-13 v2 idle "Listening for music…" pill (shown by apply_view when idle, i.e. not playing).
  build_idle_listen(card_idle);

  // --- setup placeholder (real onboarding is b2-10) ---
  card_setup = make_card(0x16140B);
  lv_obj_t *setup_lbl = lv_label_create(card_setup);
  lv_obj_set_style_text_font(setup_lbl, &lv_font_montserrat_28, 0);
  lv_obj_set_style_text_color(setup_lbl, lv_color_hex(0xE6C200), 0);
  lv_label_set_text(setup_lbl, LV_SYMBOL_SETTINGS "  Setup");
  lv_obj_center(setup_lbl);

  // --- album detail (b2-07): ‹ back | cover + title/artist header | scrollable tracklist ---
  // Navigation-driven (a tap opens it), not state-driven — see g_album_open. Column layout:
  // a top bar with the back button, a small album cover, the title/artist, then the tracklist
  // (or "Tracklist unavailable" on a miss, "Loading…" until the fetch lands).
  card_album = make_card(0x0B0E11);
  lv_obj_set_flex_flow(card_album, LV_FLEX_FLOW_COLUMN);
  lv_obj_set_flex_align(card_album, LV_FLEX_ALIGN_START, LV_FLEX_ALIGN_CENTER, LV_FLEX_ALIGN_CENTER);

  // Top bar: the ‹ back button, left-aligned. A real tap target (taps are calibrated/reliable
  // on this panel — see the dot-tap rationale); a right-swipe is the bonus path (ui_task).
  lv_obj_t *album_bar = lv_obj_create(card_album);
  lv_obj_set_width(album_bar, LV_PCT(100));
  lv_obj_set_height(album_bar, LV_SIZE_CONTENT);
  lv_obj_set_style_bg_opa(album_bar, LV_OPA_TRANSP, 0);
  lv_obj_set_style_border_width(album_bar, 0, 0);
  lv_obj_set_style_pad_all(album_bar, 0, 0);
  lv_obj_set_style_pad_bottom(album_bar, 10, 0);
  lv_obj_clear_flag(album_bar, LV_OBJ_FLAG_SCROLLABLE);
  lv_obj_set_flex_flow(album_bar, LV_FLEX_FLOW_ROW);
  lv_obj_set_flex_align(album_bar, LV_FLEX_ALIGN_START, LV_FLEX_ALIGN_CENTER, LV_FLEX_ALIGN_CENTER);

  lv_obj_t *back_btn = lv_button_create(album_bar);
  lv_obj_set_style_bg_color(back_btn, lv_color_hex(0x1A2026), 0);
  lv_obj_set_style_radius(back_btn, 8, 0);
  lv_obj_set_style_pad_hor(back_btn, 16, 0);
  lv_obj_set_style_pad_ver(back_btn, 10, 0);
  lv_obj_set_ext_click_area(back_btn, 12);
  lv_obj_add_flag(back_btn, LV_OBJ_FLAG_GESTURE_BUBBLE);
  lv_obj_add_event_cb(back_btn, back_tap_cb, LV_EVENT_CLICKED, NULL);
  lv_obj_t *back_lbl = lv_label_create(back_btn);
  lv_obj_set_style_text_font(back_lbl, &lv_font_montserrat_28, 0);
  lv_obj_set_style_text_color(back_lbl, lv_color_hex(0x9AD1FF), 0);
  lv_label_set_text(back_lbl, LV_SYMBOL_LEFT "  Back");

  // Header album cover (decoded art over a placeholder square — exactly one visible, like
  // the now-playing card's cover). Smaller than the card cover: it's a header, not the focus.
  album_cover_img = lv_image_create(card_album);
  lv_image_set_inner_align(album_cover_img, LV_IMAGE_ALIGN_CONTAIN);
  lv_obj_add_flag(album_cover_img, LV_OBJ_FLAG_HIDDEN);

  album_cover_ph = lv_obj_create(card_album);
  lv_obj_set_size(album_cover_ph, 180, 180);
  lv_obj_set_style_bg_color(album_cover_ph, lv_color_hex(0x1A2026), 0);
  lv_obj_set_style_border_width(album_cover_ph, 0, 0);
  lv_obj_set_style_radius(album_cover_ph, 10, 0);
  lv_obj_clear_flag(album_cover_ph, LV_OBJ_FLAG_SCROLLABLE);
  lv_obj_t *album_ph_icon = lv_label_create(album_cover_ph);
  lv_obj_set_style_text_font(album_ph_icon, &lv_font_montserrat_40, 0);
  lv_obj_set_style_text_color(album_ph_icon, lv_color_hex(0x3A434D), 0);
  lv_label_set_text(album_ph_icon, LV_SYMBOL_AUDIO);
  lv_obj_center(album_ph_icon);

  lbl_album_title  = card_label(card_album, &lv_font_montserrat_28, 0xF2F2F2, 12);
  lbl_album_artist = card_label(card_album, LV_FONT_DEFAULT,        0x9AD1FF, 4);

  // "Loading…" (shown until the fetch lands) and "Tracklist unavailable" (the miss path,
  // exactly like the Pi card). Exactly one of {loading, unavailable, list} is visible.
  lbl_album_loading = card_label(card_album, LV_FONT_DEFAULT, 0x6B7480, 24);
  lv_label_set_text(lbl_album_loading, LV_SYMBOL_REFRESH "  Loading...");
  lv_obj_add_flag(lbl_album_loading, LV_OBJ_FLAG_HIDDEN);

  lbl_album_unavail = card_label(card_album, &lv_font_montserrat_28, 0x6B7480, 24);
  lv_label_set_text(lbl_album_unavail, "Tracklist unavailable");
  lv_obj_add_flag(lbl_album_unavail, LV_OBJ_FLAG_HIDDEN);

  // Scrollable tracklist. A vertical-flex container that grows to fill the rest of the card
  // (flex_grow=1). It scrolls when the list is longer than a screenful — see the b2-11 note
  // in the Result block: free scroll TEARS on this single-framebuffer RGB panel, accepted for
  // this slice (the bounce-buffer fix is platform work). Rows are (re)built per album open.
  album_list = lv_obj_create(card_album);
  lv_obj_set_width(album_list, LV_PCT(100));
  lv_obj_set_flex_grow(album_list, 1);
  lv_obj_set_style_bg_opa(album_list, LV_OPA_TRANSP, 0);
  lv_obj_set_style_border_width(album_list, 0, 0);
  lv_obj_set_style_pad_all(album_list, 0, 0);
  lv_obj_set_style_pad_top(album_list, 16, 0);
  lv_obj_set_style_pad_row(album_list, 2, 0);
  lv_obj_set_flex_flow(album_list, LV_FLEX_FLOW_COLUMN);
  lv_obj_add_flag(album_list, LV_OBJ_FLAG_HIDDEN);

  // b2-13 v2: the knob toast + ear-down banner live on the top layer (overlay every card), built last.
  build_knob_toast();
  build_ear_banner();
}

// Show exactly one card state; hide the others.
void show_card(lv_obj_t *which) {
  lv_obj_t *cards[] = { card_playing, card_idle, card_setup, card_album };
  for (lv_obj_t *c : cards) {
    if (c == which) lv_obj_remove_flag(c, LV_OBJ_FLAG_HIDDEN);
    else            lv_obj_add_flag(c, LV_OBJ_FLAG_HIDDEN);
  }
}

// b2-09 two-tab header. A tap sets g_user_view and re-applies the view off the last snapshot
// (ui_np) so the switch is instant — no wait for the next ~4 s poll. The swipe guard mirrors the
// mosaic tiles': a page-swipe that grazes the header must not also fire a tab tap.
static void tab_now_cb(lv_event_t *e) {
  if (g_swipe_request) return;
  g_user_view = VIEW_NOW;
  apply_view(ui_np);
  ui_logf("[tab] NOW PLAYING\n");
}
static void tab_recent_cb(lv_event_t *e) {
  if (g_swipe_request) return;
  g_user_view = VIEW_RECENT;
  apply_view(ui_np);
  ui_logf("[tab] RECENTLY\n");
}

// One tab cell: a clickable half-width box with a centered label and a permanent (initially
// invisible) bottom underline — style_tabs only recolors it, so toggling the highlight never
// changes geometry (no layout shift / extra flicker on this RGB panel). Inactive look by default.
static void make_tab(lv_obj_t *row, const char *txt, lv_event_cb_t cb,
                     lv_obj_t **cell_ref, lv_obj_t **lbl_ref) {
  lv_obj_t *cell = lv_obj_create(row);
  lv_obj_set_width(cell, LV_PCT(50));
  lv_obj_set_height(cell, LV_SIZE_CONTENT);
  lv_obj_set_style_bg_opa(cell, LV_OPA_TRANSP, 0);
  lv_obj_set_style_radius(cell, 0, 0);
  lv_obj_set_style_pad_top(cell, 0, 0);
  lv_obj_set_style_pad_bottom(cell, 8, 0);
  lv_obj_set_style_border_side(cell, LV_BORDER_SIDE_BOTTOM, 0);
  lv_obj_set_style_border_width(cell, 3, 0);                          // constant width...
  lv_obj_set_style_border_color(cell, lv_color_hex(0x0B0E11), 0);     // ...invisible (= card bg) until active
  lv_obj_clear_flag(cell, LV_OBJ_FLAG_SCROLLABLE);
  lv_obj_add_flag(cell, LV_OBJ_FLAG_CLICKABLE);
  lv_obj_add_flag(cell, LV_OBJ_FLAG_GESTURE_BUBBLE);                  // let a swipe reach the card
  lv_obj_add_event_cb(cell, cb, LV_EVENT_CLICKED, NULL);
  lv_obj_t *l = lv_label_create(cell);
  lv_obj_set_style_text_font(l, &lv_font_montserrat_28, 0);
  lv_obj_set_style_text_color(l, lv_color_hex(0x6B7480), 0);          // inactive grey by default
  lv_label_set_text(l, txt);
  lv_obj_center(l);
  *cell_ref = cell; *lbl_ref = l;
}

static void build_tab_header(lv_obj_t *parent, int idx) {
  lv_obj_t *row = lv_obj_create(parent);
  lv_obj_set_width(row, LV_PCT(100));
  lv_obj_set_height(row, LV_SIZE_CONTENT);
  lv_obj_set_style_bg_opa(row, LV_OPA_TRANSP, 0);
  lv_obj_set_style_border_width(row, 0, 0);
  lv_obj_set_style_pad_all(row, 0, 0);
  lv_obj_set_style_pad_bottom(row, 16, 0);
  lv_obj_clear_flag(row, LV_OBJ_FLAG_SCROLLABLE);
  lv_obj_add_flag(row, LV_OBJ_FLAG_GESTURE_BUBBLE);
  lv_obj_set_flex_flow(row, LV_FLEX_FLOW_ROW);
  lv_obj_set_flex_align(row, LV_FLEX_ALIGN_CENTER, LV_FLEX_ALIGN_CENTER, LV_FLEX_ALIGN_CENTER);
  make_tab(row, "NOW PLAYING", tab_now_cb,    &tab_now_cell[idx], &tab_now_lbl[idx]);
  make_tab(row, "RECENTLY",    tab_recent_cb, &tab_rec_cell[idx], &tab_rec_lbl[idx]);
  // The NOW PLAYING tab only exists when something is playing — there's nothing to switch to
  // otherwise (and a dead tab reads as broken). Hidden by default; apply_view reveals it on a
  // playing snapshot. With it hidden, the lone RECENTLY tab centers as a plain section title.
  lv_obj_add_flag(tab_now_cell[idx], LV_OBJ_FLAG_HIDDEN);
}

// Show/hide the NOW PLAYING tab on BOTH header copies at once (only one card is visible at a
// time, but keeping them in lock-step means a tab-back lands on a correct header). The lone
// RECENTLY tab (NOW hidden / idle) reads as the full "RECENTLY PLAYED" section title; paired with
// NOW it's shortened to "RECENTLY" so two tabs fit the 480-wide header. Guarded so it only touches
// LVGL when the playing/idle state actually flips — re-setting a label every ~4 s poll flickers
// this RGB panel (same discipline as the now-playing text guards).
static void set_now_tab_visible(bool vis) {
  static int last = -1;
  if ((int)vis == last) return;
  last = vis;
  for (int i = 0; i < 2; i++) {
    if (tab_now_cell[i]) {
      if (vis) lv_obj_remove_flag(tab_now_cell[i], LV_OBJ_FLAG_HIDDEN);
      else     lv_obj_add_flag(tab_now_cell[i], LV_OBJ_FLAG_HIDDEN);
    }
    // The cell clips its label, so the lone title needs the full header width to fit "RECENTLY
    // PLAYED"; paired with NOW it shares the row at half width (where the short "RECENTLY" fits).
    if (tab_rec_cell[i]) lv_obj_set_width(tab_rec_cell[i], vis ? LV_PCT(50) : LV_PCT(100));
    if (tab_rec_lbl[i])  lv_label_set_text(tab_rec_lbl[i], vis ? "RECENTLY" : "RECENTLY PLAYED");
  }
}

// Highlight the tab matching the shown card on BOTH header copies. Guarded so it only repaints
// when the active view actually flips (every redraw flickers this RGB panel). card_playing -> NOW;
// card_idle -> RECENTLY; the setup/album cards have no header, so leave the tabs as-is.
static void style_tabs(lv_obj_t *active_card) {
  int active = (active_card == card_playing) ? VIEW_NOW
             : (active_card == card_idle)    ? VIEW_RECENT : -1;
  if (active < 0) return;
  static int last_active = -2;
  if (active == last_active) return;
  last_active = active;
  for (int i = 0; i < 2; i++) {
    bool now_on = (active == VIEW_NOW), rec_on = (active == VIEW_RECENT);
    uint32_t on_txt = 0x9AD1FF, off_txt = 0x6B7480, on_bar = 0x9AD1FF, off_bar = 0x0B0E11;
    if (tab_now_lbl[i])  lv_obj_set_style_text_color(tab_now_lbl[i], lv_color_hex(now_on ? on_txt : off_txt), 0);
    if (tab_rec_lbl[i])  lv_obj_set_style_text_color(tab_rec_lbl[i], lv_color_hex(rec_on ? on_txt : off_txt), 0);
    if (tab_now_cell[i]) lv_obj_set_style_border_color(tab_now_cell[i], lv_color_hex(now_on ? on_bar : off_bar), 0);
    if (tab_rec_cell[i]) lv_obj_set_style_border_color(tab_rec_cell[i], lv_color_hex(rec_on ? on_bar : off_bar), 0);
  }
}

// b2-09 pick the active card from state + the user's tab choice, populate/free the mosaic to
// match, toggle the NOW PLAYING tab (only meaningful while playing), highlight the active tab,
// and show it (unless album detail is up — it overrides). Called every poll (render_now_playing)
// AND on a tab tap (off ui_np), so a view switch is instant and the choice survives the ~4 s poll.
// Keeps ui_np fresh so a between-poll tab tap has the latest recent[].
static void apply_view(const NowPlaying &np) {
  ui_np = np;
  bool playing = np_is_playing(np);
  lv_obj_t *want;
  if (playing)                              want = (g_user_view == VIEW_RECENT) ? card_idle : card_playing;
  else if (strcmp(np.state, "setup") == 0)  want = card_setup;
  else                                      want = card_idle;   // idle -> always the mosaic (Pi parity)

  // The NOW PLAYING tab is present only while something plays — so it's never a dead tap, and
  // when nothing plays the mosaic stands alone (idle naturally forces card_idle above).
  set_now_tab_visible(playing);

  g_active_card = want;
  if (want == card_idle) { g_show_mosaic = true;  mosaic_on_snapshot(np); }
  else                   { g_show_mosaic = false; mosaic_clear_images();  }
  style_tabs(want);
  // b2-12: the mini now-playing strip rides the recently screen only while a track is playing
  // (Pi's shows_now_strip = playing && VIEW_RECENT). card_idle is shown either because the user
  // tabbed to RECENTLY mid-song (playing -> strip) or because the server is idle (no strip).
  set_mini_strip_visible(want == card_idle && playing);
  // The idle listening pill rides card_idle only when nothing is playing (idle stands alone). When a
  // track plays and the user tabbed to RECENTLY the mini strip takes the bottom slot instead.
  set_idle_listen_visible(want == card_idle && !playing);
  if (!g_album_open) show_card(want);
}

// Open the album detail for `id` (UI task). Show the card in its loading state immediately
// (so the tap feels instant), then hand the id to the net task to fetch GET /album/{id};
// ui_apply_album fills the tracklist when it returns. g_album_open gates the poll's show_card
// so the next snapshot won't clobber this screen.
static void open_album(const char *id) {
  if (!id || id[0] == '\0') return;
  g_album_open = true;
  album_show_loading();
  show_card(card_album);
  ui_request_album(id);
  ui_logf("[album] open id=%s (loading)\n", id);
}

// Leave album detail (UI task): clear the flag, reclaim the header art, and restore the card
// the live poll wants (g_active_card; falls back to idle before the first snapshot).
void close_album(void) {
  if (!g_album_open) return;
  g_album_open = false;
  if (album_cover_img) lv_image_set_src(album_cover_img, NULL);
  if (cur_album_cover_buf) { ui_free(cur_album_cover_buf); cur_album_cover_buf = nullptr; }
  show_card(g_active_card ? g_active_card : card_idle);
  ui_logf("[album] back -> prior card\n");
}

// "S:SS" / "M:SS" elapsed-time formatting (no hours — tracks are minutes long).
static void fmt_mmss(char *out, size_t n, float secs) {
  if (secs < 0) secs = 0;
  int s = (int)(secs + 0.5f);
  snprintf(out, n, "%d:%02d", s / 60, s % 60);
}

// Per-tick bar update (UI task). Interpolates the displayed position LOCALLY from the
// last poll's anchor — serverPos + (now - recvMillis) — clamps to [0, duration], and
// re-renders the bar + time labels. `force` bypasses the redraw throttle (used right
// after a poll so a track change / re-snap shows immediately). With unknown duration we
// can't form a fraction, so we hide the bar (never a misleading empty/full track) and
// just advance the elapsed text. Cheap and idempotent; safe to call every loop.
// Set a label's text only if it actually changed — avoids re-laying-out / repainting the
// label 4x/second when the displayed second (or the static total) hasn't moved.
static void label_set_if_changed(lv_obj_t *lbl, char *cache, size_t n, const char *txt) {
  if (strncmp(cache, txt, n) == 0) return;
  strncpy(cache, txt, n - 1);
  cache[n - 1] = '\0';
  lv_label_set_text(lbl, txt);
}

void progress_render(bool force) {
  if (!prog_playing || !prog_bar) return;

  static uint32_t last_draw_ms = 0, last_log_ms = 0;
  uint32_t now = ui_millis();
  // 1 Hz free-running cadence: the elapsed time is second-resolution and the bar only
  // advances ~1.4 px/s, so updating faster just multiplies whole-screen flicker on this
  // RGB panel (every framebuffer write glitches the scanout) for no visible benefit. Polls
  // still re-snap immediately via the `force` path, so track changes stay instant.
  if (!force && now - last_draw_ms < 1000) return;
  last_draw_ms = now;

  // Cache the last applied widget state so we only touch LVGL when something changes.
  static char last_elapsed[8] = {0}, last_total[8] = {0};
  static int  last_val = -1;
  static int  last_hidden = -1;   // -1 unknown, 0 shown, 1 hidden

  float elapsed = (int32_t)(now - prog_recv_ms) / 1000.0f;   // local term since last poll
  float pos = prog_server_pos + elapsed;
  if (pos < 0) pos = 0;

  char a[8];
  if (prog_has_dur && prog_duration > 0.0f) {
    if (pos > prog_duration) pos = prog_duration;            // clamp [0, duration]
    int val = (int)((pos / prog_duration) * PROG_BAR_STEPS + 0.5f);
    if (val != last_val) {
      lv_bar_set_value(prog_bar, val, LV_ANIM_OFF);          // ANIM_OFF: never tween (track change snaps)
      if (mini_prog_bar) lv_bar_set_value(mini_prog_bar, val, LV_ANIM_OFF);  // b2-12 mirror onto the strip
      last_val = val;
    }
    if (last_hidden != 0) {
      lv_obj_remove_flag(prog_bar, LV_OBJ_FLAG_HIDDEN);
      if (mini_prog_bar) lv_obj_remove_flag(mini_prog_bar, LV_OBJ_FLAG_HIDDEN);
      last_hidden = 0;
    }
    char b[8];
    fmt_mmss(a, sizeof(a), pos);
    fmt_mmss(b, sizeof(b), prog_duration);
    label_set_if_changed(lbl_elapsed, last_elapsed, sizeof(last_elapsed), a);
    label_set_if_changed(lbl_total,   last_total,   sizeof(last_total),   b);
  } else {                                                   // unknown duration -> indeterminate
    if (last_hidden != 1) {
      lv_obj_add_flag(prog_bar, LV_OBJ_FLAG_HIDDEN);
      if (mini_prog_bar) lv_obj_add_flag(mini_prog_bar, LV_OBJ_FLAG_HIDDEN);
      last_hidden = 1; last_val = -1;
    }
    fmt_mmss(a, sizeof(a), pos);
    label_set_if_changed(lbl_elapsed, last_elapsed, sizeof(last_elapsed), a);
    label_set_if_changed(lbl_total,   last_total,   sizeof(last_total),   "--:--");
  }

  if (force || now - last_log_ms > 2000) {                   // serial evidence of advance + re-snap
    last_log_ms = now;
    ui_logf("[bar] interp=%.1fs (server=%.1f +%.1f) dur=%.1f\n",
                  pos, prog_server_pos, elapsed, prog_has_dur ? prog_duration : -1.0f);
  }
}

// Re-anchor the interpolation from a fresh poll (UI task). Overwrites serverPos/recvMillis
// wholesale — the only free-running term is local elapsed-since-this-poll, reset every
// poll. A track_id change snaps cleanly (ANIM_OFF + the new anchor; no tween from old pos).
static void progress_on_snapshot(const NowPlaying &np) {
  if (!np_is_playing(np)) { prog_playing = false; return; }

  bool track_changed = strncmp(prog_track_id, np.track_id, sizeof(prog_track_id)) != 0;
  if (track_changed) {
    strncpy(prog_track_id, np.track_id, sizeof(prog_track_id) - 1);
    prog_track_id[sizeof(prog_track_id) - 1] = '\0';
  }
  prog_playing    = true;
  prog_has_dur    = np.has_duration;
  prog_duration   = np.duration_s;
  prog_server_pos = np.has_position ? np.position_s : 0.0f;
  prog_recv_ms    = np.received_ms;
  progress_render(true);   // immediate re-snap (and immediate jump on a track change)
}

// Render a snapshot onto the card. Defensive: any track field may be empty even
// while "playing" (metadata-worker lag) — show what's present, never crash.
void render_now_playing(const NowPlaying &np) {
  if (strcmp(np.state, "playing") == 0) {
    // Only re-set a label when its text changed. render runs every poll (~4 s) but the
    // track text is usually identical between polls; re-setting it would invalidate and
    // re-flush the whole text block each time — a large redraw that flickers this RGB
    // panel (every framebuffer write does). Guarding keeps the screen static between
    // genuine track changes. Caches are sized to the label buffers. Labels stay current even
    // when VIEW_RECENT hides card_playing, so a tab-back to NOW is instant and fresh.
    static char c_title[128] = {0}, c_artist[128] = {0}, c_album[128] = {0};
    label_set_if_changed(lbl_title,  c_title,  sizeof(c_title),  np.title);
    label_set_if_changed(lbl_artist, c_artist, sizeof(c_artist), np.artist);
    label_set_if_changed(lbl_album,  c_album,  sizeof(c_album),  np.album);
    // b2-12 mirror title/artist onto the mini strip (separate caches; it stays current even while
    // hidden on the NOW view, so a flip to RECENTLY mid-song is instant).
    static char c_mtitle[128] = {0}, c_martist[128] = {0};
    if (mini_title)  label_set_if_changed(mini_title,  c_mtitle,  sizeof(c_mtitle),  np.title);
    if (mini_artist) label_set_if_changed(mini_artist, c_martist, sizeof(c_martist), np.artist);
    cpystr(ui_track_id, np.track_id, sizeof(ui_track_id));  // the cover tap opens THIS album
  } else {
    ui_track_id[0] = '\0';   // setup / idle: no current track to open
  }
  // b2-09: the active card is state + the user's tab choice. apply_view does the mosaic
  // populate/free, the tab highlight, g_active_card, and the show (gated by g_album_open so the
  // album detail still survives the poll). The view choice persists across polls, so a user who
  // tabbed to RECENTLY while playing isn't yanked back to NOW every ~4 s.
  apply_view(np);
  progress_on_snapshot(np);   // re-anchor (or stop) the bar interpolation
}

// (moved) Bind a decoded cover to an image/placeholder pair, freeing the prior buffer.
static void bind_cover_impl(lv_obj_t *img, lv_obj_t *ph, lv_image_dsc_t *dsc,
                            uint16_t **cur, const CoverMsg &m, const char *tag) {
  lv_image_set_src(img, NULL);
  if (*cur) { ui_free(*cur); *cur = nullptr; }

  if (m.ok && m.buf) {
    memset(dsc, 0, sizeof(*dsc));
    dsc->header.magic  = LV_IMAGE_HEADER_MAGIC;
    dsc->header.cf     = LV_COLOR_FORMAT_RGB565;
    dsc->header.w      = m.w;
    dsc->header.h      = m.h;
    dsc->header.stride = (uint32_t)m.w * 2;
    dsc->data          = (const uint8_t *)m.buf;
    dsc->data_size     = (size_t)m.w * m.h * 2;
    lv_image_set_src(img, dsc);
    lv_obj_remove_flag(img, LV_OBJ_FLAG_HIDDEN);
    lv_obj_add_flag(ph, LV_OBJ_FLAG_HIDDEN);
    *cur = m.buf;
    ui_logf("[ui] %s bound %ux%u (free PSRAM %u)\n",
                  tag, m.w, m.h, (unsigned)ui_free_psram());
  } else {
    lv_obj_add_flag(img, LV_OBJ_FLAG_HIDDEN);
    lv_obj_remove_flag(ph, LV_OBJ_FLAG_HIDDEN);
    ui_logf("[ui] %s -> placeholder\n", tag);
  }
}

void bind_cover(const CoverMsg &m) {
  bind_cover_impl(cover_img, cover_ph, &cover_dsc, &cur_cover_buf, m, "cover");
  mini_cover_refresh();   // b2-12 mirror onto the mini strip
}

void bind_album_cover(const CoverMsg &m) {
  bind_cover_impl(album_cover_img, album_cover_ph, &album_cover_dsc, &cur_album_cover_buf, m, "album-cover");
}

void ui_apply_album(const Album &a) {
  if (!g_album_open) return;
  lv_obj_add_flag(lbl_album_loading, LV_OBJ_FLAG_HIDDEN);
  lv_label_set_text(lbl_album_title,  a.title);
  lv_label_set_text(lbl_album_artist, a.artist);
  lv_obj_clean(album_list);

  if (!a.ok || a.track_count == 0) {                       // miss path (§7 "tracklist fetch fails")
    lv_obj_add_flag(album_list, LV_OBJ_FLAG_HIDDEN);
    lv_obj_remove_flag(lbl_album_unavail, LV_OBJ_FLAG_HIDDEN);
    ui_logf("[ui] album id=%s -> Tracklist unavailable\n", a.id);
    return;
  }
  lv_obj_add_flag(lbl_album_unavail, LV_OBJ_FLAG_HIDDEN);

  lv_obj_t *first_heard = nullptr;
  for (int i = 0; i < a.track_count; i++) {
    const AlbumTrack &t = a.tracks[i];
    lv_obj_t *row = lv_label_create(album_list);
    lv_obj_set_width(row, LV_PCT(100));
    lv_label_set_long_mode(row, LV_LABEL_LONG_DOT);        // ellipsize -> fixed row height (no wrap)
    lv_obj_set_style_pad_ver(row, 7, 0);
    lv_obj_set_style_pad_hor(row, 8, 0);
    lv_obj_set_style_radius(row, 6, 0);
    char line[128];
    snprintf(line, sizeof(line), "%u.  %s", t.number, t.title);
    lv_label_set_text(row, line);
    if (t.heard) {
      lv_obj_set_style_bg_opa(row, LV_OPA_COVER, 0);
      lv_obj_set_style_bg_color(row, lv_color_hex(0x132A3A), 0);   // dark accent highlight
      lv_obj_set_style_text_color(row, lv_color_hex(0x9AD1FF), 0); // accent text
      if (!first_heard) first_heard = row;
    } else {
      lv_obj_set_style_text_color(row, lv_color_hex(0xC8CDD3), 0);
    }
  }
  lv_obj_remove_flag(album_list, LV_OBJ_FLAG_HIDDEN);
  if (first_heard) lv_obj_scroll_to_view(first_heard, LV_ANIM_OFF);  // bring the heard track on-screen
  ui_logf("[ui] album id=%s \"%s\" by \"%s\": %u tracks%s\n",
                a.id, a.title, a.artist, a.track_count, first_heard ? " (heard row shown)" : "");
}

void ui_apply_tile(const TileMsg &m) {
  if (m.slot >= MOSAIC_PER_PAGE) { if (m.buf) ui_free(m.buf); return; }
  lv_image_set_src(tile_img[m.slot], NULL);
  if (tile_buf[m.slot]) { ui_free(tile_buf[m.slot]); tile_buf[m.slot] = nullptr; }

  if (m.ok && m.buf) {
    lv_image_dsc_t &d = tile_dsc[m.slot];
    memset(&d, 0, sizeof(d));
    d.header.magic  = LV_IMAGE_HEADER_MAGIC;
    d.header.cf     = LV_COLOR_FORMAT_RGB565;
    d.header.w      = m.w;
    d.header.h      = m.h;
    d.header.stride = (uint32_t)m.w * 2;
    d.data          = (const uint8_t *)m.buf;
    d.data_size     = (size_t)m.w * m.h * 2;
    lv_image_set_src(tile_img[m.slot], &d);
    lv_obj_remove_flag(tile_img[m.slot], LV_OBJ_FLAG_HIDDEN);
    tile_buf[m.slot] = m.buf;
  } else {
    lv_obj_add_flag(tile_img[m.slot], LV_OBJ_FLAG_HIDDEN);   // show the placeholder square
  }
}

void cpystr(char *dst, const char *src, size_t n) {
  if (!src) src = "";
  strncpy(dst, src, n - 1);
  dst[n - 1] = '\0';
}
