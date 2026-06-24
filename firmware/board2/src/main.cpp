// Board 2 (touch display) — b2-01 "hello panel" + b2-02 "hello cloud".
//
// Proves the ESP32-8048S050C foundation every later slice builds on:
//   - Arduino_GFX drives the on-board ST7262 800x480 16-bit RGB panel.
//   - LVGL 9 renders the UI on a pinned UI/LVGL task (owns all drawing).
//   - GT911 capacitive touch feeds an LVGL pointer indev.
//   - the framebuffer + draw buffer live in PSRAM (8 MB octal variant).
//
// b2-02 adds the CONTRACT TRACER BULLET: a separate FreeRTOS net task (core 0)
// joins WiFi, probes GET /health, then polls the authed GET /nowplaying every
// POLL_MS with the SHARED appliance bearer token, parses it (ArduinoJson) into a
// NowPlaying snapshot, stamps the local millis() at receipt, and hands the snapshot
// to the UI task (core 1) via a 1-deep queue. The UI task — the only one allowed to
// touch LVGL — drains the queue. See docs/issues/board2/b2-02-net-task-authed-poll.md.
//
// b2-03 replaces the hello screen with the PORTRAIT now-playing card: title/artist/
// album text driven by the poll queue, with playing/idle/setup panels toggled by the
// server-derived `state` (cover art = b2-04, progress bar = b2-05, mosaic = b2-06).
// Draw buffers are double-buffered in PSRAM. See b2-03-nowplaying-card-text.md.
//
// b2-04 adds COVER ART. When `cover_url` changes, the net task (core 0) fetches the
// Cloudinary JPEG (forcing f_jpg + Accept: image/jpeg so f_auto can't hand us WebP),
// decodes it into a PSRAM RGB565 buffer (JPEGDEC), and hands {buf,w,h} to the UI task
// (core 1) over a second queue. The UI task binds it to an LVGL image on the playing
// card and frees the previously-displayed cover — exactly one decoded cover alive at a
// time. Fetch/decode/null-cover_url all fall back to a placeholder; the b2-03 text card
// keeps working regardless. The decoded buffer lives in LVGL's logical 480x800 space —
// lv_flush_cb still does the physical portrait rotation, so we never rotate the cover
// ourselves. See b2-04-cover-art-jpeg.md. JPEGDEC is heap-allocated (its working buffers
// are too big for the net-task stack).
//
// What you should see: a dark screen with a title, a "TAP ME" button, a status
// line, and four corner color swatches  TL=RED  TR=GREEN  BL=BLUE  BR=WHITE.
// Tapping the button updates the status line and logs touch coords to serial.
// Serial also prints the detected PSRAM size at boot.
//
// COLOR-TEST REMEDIES (read the corner swatches):
//   - If RED and BLUE are swapped (TL looks blue, BL looks red): the panel wires
//     R/B opposite to this constructor. Swap the R0..R4 group with the B0..B4
//     group below. (The board JSON labels 8,3,46,9,1 "Red" and 45,48,47,21,14
//     "Blue"; Arduino_GFX convention for this board is the reverse, used here.)
//   - If all colors look garbled/wrong-hue (byte order): switch the flush call
//     from draw16bitRGBBitmap to draw16bitBeRGBBitmap.
//   - If the panel stays BLACK after begin() ok: check backlight (GPIO 2) and
//     that PSRAM is enabled (memory_type = qio_opi) for the framebuffer alloc.

#include <Arduino.h>
#include <Wire.h>
#include <Arduino_GFX_Library.h>
#include <lvgl.h>
#include <TAMC_GT911.h>
#include <WiFi.h>
#include <HTTPClient.h>
#include <WiFiClientSecure.h>
#include <ArduinoJson.h>
#include <JPEGDEC.h>
#include "now_playing.h"
#include "secrets.h"   // WIFI_SSID/PASSWORD, BASE_URL, DEVICE_TOKEN (gitignored)

#define POLL_MS 4000   // GET /nowplaying cadence (contract: 3-5 s; under the 90 s window)

// b2-04 cover-art bounds. The Cloudinary CARD transform serves ~600x600; we decode at
// a JPEGDEC scale (1/2, 1/4, ...) that brings the longest side at/under COVER_DISP_MAX
// so the art fits the 480-wide portrait card (600 -> 300). COVER_SRC_MAX just rejects
// an absurd source before we trust its header.
#define COVER_DISP_MAX   400           // target longest displayed side (px)
#define COVER_SRC_MAX    4096          // reject a source larger than this (px) -> placeholder
#define JPEG_FETCH_MAX   (512 * 1024)  // cap on the compressed JPEG we'll buffer

// b2-05 progress-bar value resolution ≈ the bar's on-screen pixel width, so the indicator
// only redraws when it visibly advances (keeps RGB-panel flicker minimal — see build_ui).
#define PROG_BAR_STEPS   432

// Net task -> UI task cover handoff. `buf` is a PSRAM RGB565 image the RECEIVER owns
// (frees the prior one on swap); ok=false means "show the placeholder" (fetch/decode
// failed or cover_url was empty).
struct CoverMsg {
  uint16_t *buf;     // w*h RGB565, native byte order; nullptr when !ok
  uint16_t  w, h;
  bool      ok;
};

// ---------------------------------------------------------------------------
// ESP32-8048S050C verified pin map (panel is on-board; fixed Sunton pinout).
// ---------------------------------------------------------------------------
#define TFT_W 800
#define TFT_H 480
#define TFT_BL 2  // backlight, active high

// RGB control: DE, VSYNC, HSYNC, PCLK
// Data: R0..R4 (5), G0..G5 (6), B0..B4 (5)  — 16-bit RGB565 bus.
// NOTE the R/B grouping per the color-test remedy above.
static Arduino_ESP32RGBPanel *rgbpanel = new Arduino_ESP32RGBPanel(
    40 /* DE */, 41 /* VSYNC */, 39 /* HSYNC */, 42 /* PCLK */,
    45 /* R0 */, 48 /* R1 */, 47 /* R2 */, 21 /* R3 */, 14 /* R4 */,
    5 /* G0 */, 6 /* G1 */, 7 /* G2 */, 15 /* G3 */, 16 /* G4 */, 4 /* G5 */,
    8 /* B0 */, 3 /* B1 */, 46 /* B2 */, 9 /* B3 */, 1 /* B4 */,
    0 /* hsync_polarity */, 8 /* hsync_front_porch */, 4 /* hsync_pulse_width */, 8 /* hsync_back_porch */,
    0 /* vsync_polarity */, 8 /* vsync_front_porch */, 4 /* vsync_pulse_width */, 8 /* vsync_back_porch */,
    1 /* pclk_active_neg */, 16000000 /* prefer_speed */);

static Arduino_RGB_Display *gfx = new Arduino_RGB_Display(TFT_W, TFT_H, rgbpanel, 0 /* rotation */, true /* auto_flush */);

// GT911 touch: I2C0 SDA=19 SCL=20, INT=18, RST=38, addr 0x5D. Native orientation.
#define TOUCH_SDA 19
#define TOUCH_SCL 20
#define TOUCH_INT 18
#define TOUCH_RST 38
static TAMC_GT911 ts(TOUCH_SDA, TOUCH_SCL, TOUCH_INT, TOUCH_RST, TFT_W, TFT_H);
static bool touch_present = false;  // set by the I2C scan — distinguishes the C variant

// Scan the touch I2C bus and report what (if anything) answers. A GT911 (the "C"
// capacitive variant) lives at 0x5D or 0x14; nothing here ⇒ likely the N (no touch)
// or R (resistive/SPI) variant — the panel still works, touch just won't.
static bool probe_touch_i2c() {
  Wire.begin(TOUCH_SDA, TOUCH_SCL, 400000);
  bool found = false;
  Serial.print("[b2-01] touch I2C scan (SDA=19 SCL=20):");
  for (uint8_t addr = 1; addr < 127; addr++) {
    Wire.beginTransmission(addr);
    if (Wire.endTransmission() == 0) {
      Serial.printf(" 0x%02X", addr);
      if (addr == 0x5D || addr == 0x14) found = true;
    }
  }
  Serial.println(found ? "  -> GT911 found (this is the 'C' capacitive variant)"
                       : "  -> no GT911 (likely 'N' no-touch or 'R' resistive — panel still OK)");
  return found;
}

// ---------------------------------------------------------------------------
// LVGL glue + the b2-03 now-playing card.
// ---------------------------------------------------------------------------
// Portrait: the card is a phone-style now-playing screen. The panel is physically
// 800x480 landscape, so LVGL rotation 90 gives a 480x800 logical canvas; the card
// uses flex + LV_PCT so it also lays out fine if this is flipped back to landscape.
#define UI_ROTATION LV_DISPLAY_ROTATION_90

static lv_display_t *lv_disp = nullptr;

// Card "screens" — exactly one is visible, chosen by the server-derived state.
// 'playing' carries the track text; 'idle'/'setup' are placeholders (the idle
// mosaic is b2-06, real onboarding is b2-10).
static lv_obj_t *card_playing = nullptr;
static lv_obj_t *card_idle    = nullptr;
static lv_obj_t *card_setup   = nullptr;
static lv_obj_t *lbl_title = nullptr, *lbl_artist = nullptr, *lbl_album = nullptr, *lbl_lyrics = nullptr;

// b2-04 cover slot on the playing card: the decoded album art (cover_img) OR a
// placeholder square (cover_ph) — exactly one visible. cover_dsc is static because
// LVGL keeps the pointer we hand it (lv_image_set_src does not copy the descriptor);
// cur_cover_buf is the PSRAM buffer currently bound, freed on the next swap.
static lv_obj_t      *cover_img = nullptr, *cover_ph = nullptr;
static lv_image_dsc_t cover_dsc;
static uint16_t      *cur_cover_buf = nullptr;
static QueueHandle_t  cover_queue = nullptr;   // CoverMsg, net task -> UI task

// b2-05 progress bar: an lv_bar with elapsed (left) / total (right) time labels on the
// playing card. The bar advances every UI tick by interpolating LOCALLY between polls,
// then re-snaps to the server on each poll — we never integrate our own play-clock.
static lv_obj_t *prog_bar = nullptr, *lbl_elapsed = nullptr, *lbl_total = nullptr;

// UI-side mirror of the latest poll, used to interpolate the bar between snapshots.
// position_s is server-relative and recomputed every poll (no anchor), so we store it
// with the local millis() at receipt and add only the elapsed-since-receipt term; a
// fresh poll overwrites both wholesale (re-snap), never accumulating across polls.
static bool     prog_playing    = false;   // current card is a playing track?
static bool     prog_has_dur    = false;   // duration known? false -> indeterminate (no fraction)
static float    prog_server_pos = 0.0f;    // position_s from the last poll
static float    prog_duration   = 0.0f;    // duration_s from the last poll (valid iff prog_has_dur)
static uint32_t prog_recv_ms    = 0;       // millis() at that poll's receipt (the local anchor)
static char     prog_track_id[24] = {0};   // detect a track change -> snap, don't tween from old pos

static int16_t last_x = -1, last_y = -1;

// Rotation scratch (portrait). With a CUSTOM flush_cb, lv_display_set_rotation only
// swaps the *reported* resolution — LVGL does NOT rotate the pixels for us (that
// only happens for its built-in display drivers). So we render in the logical
// (portrait) orientation and transpose each flushed tile into rot_buf before
// blitting it at physical-panel coords — the same approach LVGL's own fbdev/LTDC
// SW drivers use (lv_draw_sw_rotate + lv_display_rotate_area).
static uint8_t *rot_buf = nullptr;

static uint32_t lv_tick_cb(void) { return millis(); }

static void lv_flush_cb(lv_display_t *disp, const lv_area_t *area, uint8_t *px_map) {
  const lv_display_rotation_t rot = lv_display_get_rotation(disp);
  if (rot == LV_DISPLAY_ROTATION_0 || !rot_buf) {
    uint32_t w = lv_area_get_width(area), h = lv_area_get_height(area);
    gfx->draw16bitRGBBitmap(area->x1, area->y1, (uint16_t *)px_map, w, h);
    lv_display_flush_ready(disp);
    return;
  }
  const lv_color_format_t cf = LV_COLOR_FORMAT_RGB565;
  int32_t sw = lv_area_get_width(area), sh = lv_area_get_height(area);
  uint32_t src_stride = lv_draw_buf_width_to_stride(sw, cf);
  lv_area_t ra = *area;
  lv_display_rotate_area(disp, &ra);                 // logical tile -> physical coords
  uint32_t dw = lv_area_get_width(&ra), dh = lv_area_get_height(&ra);
  uint32_t dst_stride = lv_draw_buf_width_to_stride(dw, cf);
  lv_draw_sw_rotate(px_map, rot_buf, sw, sh, src_stride, dst_stride, rot, cf);
  gfx->draw16bitRGBBitmap(ra.x1, ra.y1, (uint16_t *)rot_buf, dw, dh);
  lv_display_flush_ready(disp);
}

static void lv_touch_read_cb(lv_indev_t *indev, lv_indev_data_t *data) {
  // NOTE: raw GT911 coords are in the native 800x480 panel space; the portrait
  // rotation makes the LVGL space 480x800, so these are unmapped. b2-03 has no
  // tappable widgets, so that's harmless here — the touch<->portrait transform is
  // calibrated where taps actually matter (mosaic b2-06 / album tap b2-07).
  if (!touch_present) { data->state = LV_INDEV_STATE_RELEASED; return; }
  ts.read();
  if (ts.isTouched) {
    last_x = ts.points[0].x;
    last_y = ts.points[0].y;
    data->point.x = last_x;
    data->point.y = last_y;
    data->state = LV_INDEV_STATE_PRESSED;
  } else {
    data->state = LV_INDEV_STATE_RELEASED;
  }
}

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

static void build_ui() {
  lv_obj_set_style_bg_color(lv_screen_active(), lv_color_hex(0x0B0E11), 0);

  // --- playing: cover art on top, then title / artist / album / lyrics, centered ---
  card_playing = make_card(0x0B0E11);
  lv_obj_set_flex_flow(card_playing, LV_FLEX_FLOW_COLUMN);
  lv_obj_set_flex_align(card_playing, LV_FLEX_ALIGN_CENTER, LV_FLEX_ALIGN_CENTER, LV_FLEX_ALIGN_CENTER);

  // Cover slot (b2-04). Created first so it sits at the top of the column. The image
  // starts hidden (no art yet); the placeholder square shows until a cover decodes —
  // so the card is never blank, even mid-fetch or on a failed cover.
  cover_img = lv_image_create(card_playing);
  lv_obj_add_flag(cover_img, LV_OBJ_FLAG_HIDDEN);

  cover_ph = lv_obj_create(card_playing);
  lv_obj_set_size(cover_ph, 300, 300);
  lv_obj_set_style_bg_color(cover_ph, lv_color_hex(0x1A2026), 0);
  lv_obj_set_style_border_width(cover_ph, 0, 0);
  lv_obj_set_style_radius(cover_ph, 12, 0);
  lv_obj_clear_flag(cover_ph, LV_OBJ_FLAG_SCROLLABLE);
  lv_obj_t *ph_icon = lv_label_create(cover_ph);
  lv_obj_set_style_text_font(ph_icon, &lv_font_montserrat_40, 0);
  lv_obj_set_style_text_color(ph_icon, lv_color_hex(0x3A434D), 0);
  lv_label_set_text(ph_icon, LV_SYMBOL_AUDIO);
  lv_obj_center(ph_icon);

  lbl_title  = card_label(card_playing, &lv_font_montserrat_40, 0xF2F2F2, 0);
  lbl_artist = card_label(card_playing, &lv_font_montserrat_28, 0x9AD1FF, 14);
  lbl_album  = card_label(card_playing, LV_FONT_DEFAULT,        0x6B7480, 6);
  lbl_lyrics = card_label(card_playing, LV_FONT_DEFAULT,        0x3DA35D, 20);

  // --- progress bar + elapsed/total time (b2-05) -----------------------------
  // A transparent column: a thin lv_bar on top, then a full-width row with the
  // elapsed time pinned left and the total pinned right (target visual design).
  lv_obj_t *prog_box = lv_obj_create(card_playing);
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

  // --- idle placeholder (mosaic of recent[] arrives in b2-06) ---
  card_idle = make_card(0x0B0E11);
  lv_obj_t *idle_lbl = lv_label_create(card_idle);
  lv_obj_set_style_text_font(idle_lbl, &lv_font_montserrat_28, 0);
  lv_obj_set_style_text_color(idle_lbl, lv_color_hex(0x6B7480), 0);
  lv_label_set_text(idle_lbl, LV_SYMBOL_AUDIO "  Nothing playing");
  lv_obj_center(idle_lbl);

  // --- setup placeholder (real onboarding is b2-10) ---
  card_setup = make_card(0x16140B);
  lv_obj_t *setup_lbl = lv_label_create(card_setup);
  lv_obj_set_style_text_font(setup_lbl, &lv_font_montserrat_28, 0);
  lv_obj_set_style_text_color(setup_lbl, lv_color_hex(0xE6C200), 0);
  lv_label_set_text(setup_lbl, LV_SYMBOL_SETTINGS "  Setup");
  lv_obj_center(setup_lbl);
}

// Show exactly one card state; hide the others.
static void show_card(lv_obj_t *which) {
  lv_obj_t *cards[] = { card_playing, card_idle, card_setup };
  for (lv_obj_t *c : cards) {
    if (c == which) lv_obj_remove_flag(c, LV_OBJ_FLAG_HIDDEN);
    else            lv_obj_add_flag(c, LV_OBJ_FLAG_HIDDEN);
  }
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

static void progress_render(bool force) {
  if (!prog_playing || !prog_bar) return;

  static uint32_t last_draw_ms = 0, last_log_ms = 0;
  uint32_t now = millis();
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
      last_val = val;
    }
    if (last_hidden != 0) { lv_obj_remove_flag(prog_bar, LV_OBJ_FLAG_HIDDEN); last_hidden = 0; }
    char b[8];
    fmt_mmss(a, sizeof(a), pos);
    fmt_mmss(b, sizeof(b), prog_duration);
    label_set_if_changed(lbl_elapsed, last_elapsed, sizeof(last_elapsed), a);
    label_set_if_changed(lbl_total,   last_total,   sizeof(last_total),   b);
  } else {                                                   // unknown duration -> indeterminate
    if (last_hidden != 1) { lv_obj_add_flag(prog_bar, LV_OBJ_FLAG_HIDDEN); last_hidden = 1; last_val = -1; }
    fmt_mmss(a, sizeof(a), pos);
    label_set_if_changed(lbl_elapsed, last_elapsed, sizeof(last_elapsed), a);
    label_set_if_changed(lbl_total,   last_total,   sizeof(last_total),   "--:--");
  }

  if (force || now - last_log_ms > 2000) {                   // serial evidence of advance + re-snap
    last_log_ms = now;
    Serial.printf("[bar] interp=%.1fs (server=%.1f +%.1f) dur=%.1f\n",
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
static void render_now_playing(const NowPlaying &np) {
  if (strcmp(np.state, "playing") == 0) {
    // Only re-set a label when its text changed. render runs every poll (~4 s) but the
    // track text is usually identical between polls; re-setting it would invalidate and
    // re-flush the whole text block each time — a large redraw that flickers this RGB
    // panel (every framebuffer write does). Guarding keeps the screen static between
    // genuine track changes. Caches are sized to the label buffers.
    static char c_title[128] = {0}, c_artist[128] = {0}, c_album[128] = {0}, c_lyrics[40] = {0};
    label_set_if_changed(lbl_title,  c_title,  sizeof(c_title),  np.title);
    label_set_if_changed(lbl_artist, c_artist, sizeof(c_artist), np.artist);
    label_set_if_changed(lbl_album,  c_album,  sizeof(c_album),  np.album);
    label_set_if_changed(lbl_lyrics, c_lyrics, sizeof(c_lyrics),
                         np.lyrics_available ? LV_SYMBOL_AUDIO "  lyrics on Board 1" : "");
    show_card(card_playing);
  } else if (strcmp(np.state, "setup") == 0) {
    show_card(card_setup);
  } else {  // "idle" or anything unrecognized -> safe idle placeholder
    show_card(card_idle);
  }
  progress_on_snapshot(np);   // re-anchor (or stop) the bar interpolation
}

// ---------------------------------------------------------------------------
// b2-02 net task — WiFi + authed /nowplaying poll (the contract tracer bullet).
// Runs on core 0 (UI/LVGL owns core 1). Hands snapshots to the UI task through a
// 1-deep queue; it NEVER touches LVGL itself.
// ---------------------------------------------------------------------------
static QueueHandle_t np_queue = nullptr;  // 1 x NowPlaying, overwrite-latest

static void cpystr(char *dst, const char *src, size_t n) {
  if (!src) src = "";
  strncpy(dst, src, n - 1);
  dst[n - 1] = '\0';
}

// Read a JSON id that the API may encode as either a number or a string.
static void read_id(JsonVariantConst v, char *dst, size_t n) {
  if (v.is<const char *>())   cpystr(dst, v.as<const char *>(), n);
  else if (v.is<long long>()) snprintf(dst, n, "%lld", v.as<long long>());
  else                        dst[0] = '\0';
}

static void parse_nowplaying(JsonDocument &doc, NowPlaying &np) {
  memset(&np, 0, sizeof(np));
  cpystr(np.state, doc["state"] | "idle", sizeof(np.state));

  read_id(doc["track_id"], np.track_id, sizeof(np.track_id));
  cpystr(np.title,     doc["title"]     | "", sizeof(np.title));
  cpystr(np.artist,    doc["artist"]    | "", sizeof(np.artist));
  cpystr(np.album,     doc["album"]     | "", sizeof(np.album));
  cpystr(np.cover_url, doc["cover_url"] | "", sizeof(np.cover_url));

  np.has_duration = !doc["duration_s"].isNull();
  np.duration_s   = doc["duration_s"] | 0.0f;
  np.has_position = !doc["position_s"].isNull();
  np.position_s   = doc["position_s"] | 0.0f;

  np.lyrics_available = doc["lyrics_available"] | false;

  np.recent_count = 0;
  for (JsonObjectConst t : doc["recent"].as<JsonArrayConst>()) {
    if (np.recent_count >= 8) break;
    NpRecentTile &rt = np.recent[np.recent_count++];
    read_id(t["id"], rt.id, sizeof(rt.id));
    cpystr(rt.cover_url, t["cover_url"] | "", sizeof(rt.cover_url));
  }
}

// One HTTP GET -> body. Plain HTTP on the LAN dev cloud today; for the Traefik
// HTTPS deploy, swap the implicit WiFiClient for a WiFiClientSecure here
// (http.begin(secureClient, url) + CA) — the only line that needs to change.
static int http_get(const String &url, bool auth, String &out) {
  HTTPClient http;
  if (!http.begin(url)) { out = "begin() failed"; return -1000; }
  if (auth) http.addHeader("Authorization", String("Bearer ") + DEVICE_TOKEN);
  http.setTimeout(8000);
  int code = http.GET();
  out = (code > 0) ? http.getString() : http.errorToString(code);
  http.end();
  return code;
}

// --- b2-04 cover pipeline (runs entirely on the net task) ---------------------

// JPEGDEC delivers the decoded image in MCU blocks; we copy each block into the
// full-frame PSRAM buffer carried in pDraw->pUser. RGB565 little-endian == LVGL's
// native byte order on this (LE) MCU, so no per-pixel swap.
struct CoverDecode { uint16_t *buf; int w, h; };

static int cover_draw_cb(JPEGDRAW *pDraw) {
  CoverDecode *cd = (CoverDecode *)pDraw->pUser;
  for (int row = 0; row < pDraw->iHeight; row++) {
    int dy = pDraw->y + row;
    if (dy < 0 || dy >= cd->h) continue;
    int n = pDraw->iWidth;
    if (pDraw->x + n > cd->w) n = cd->w - pDraw->x;   // clamp ragged right edge
    if (n <= 0) continue;
    memcpy(cd->buf + (size_t)dy * cd->w + pDraw->x,
           pDraw->pPixels + row * pDraw->iWidth, (size_t)n * 2);
  }
  return 1;  // keep decoding
}

// Decode a JPEG (in RAM) to a freshly-allocated PSRAM RGB565 buffer, downscaled so the
// longest side is <= COVER_DISP_MAX. JPEGDEC is heap-allocated: its working buffers
// (~20 KB+) would blow the net-task stack. With a scale option, JPEGDEC reports draw
// blocks in the *reduced* output space, so the buffer is sized to the scaled dims.
static bool decode_cover(uint8_t *jpg, size_t len, uint16_t **out, uint16_t *ow, uint16_t *oh) {
  JPEGDEC *jpeg = new JPEGDEC();
  if (!jpeg) return false;
  if (!jpeg->openRAM(jpg, (int)len, cover_draw_cb)) { delete jpeg; return false; }
  jpeg->setPixelType(RGB565_LITTLE_ENDIAN);   // if hues look wrong, try RGB565_BIG_ENDIAN
  int w = jpeg->getWidth(), h = jpeg->getHeight();
  if (w <= 0 || h <= 0 || w > COVER_SRC_MAX || h > COVER_SRC_MAX) {
    Serial.printf("[cover] bad/oversize dims %dx%d -> placeholder\n", w, h);
    jpeg->close(); delete jpeg; return false;
  }
  // Pick the coarsest 1/2^shift scale (shift 0..3) that fits COVER_DISP_MAX.
  int shift = 0, longest = (w > h) ? w : h;
  static const int opts[] = { 0, JPEG_SCALE_HALF, JPEG_SCALE_QUARTER, JPEG_SCALE_EIGHTH };
  while (shift < 3 && (longest >> shift) > COVER_DISP_MAX) shift++;
  int sw = w >> shift, sh = h >> shift;
  if (sw < 1) sw = 1;
  if (sh < 1) sh = 1;

  uint16_t *buf = (uint16_t *)heap_caps_calloc((size_t)sw * sh, 2, MALLOC_CAP_SPIRAM | MALLOC_CAP_8BIT);
  if (!buf) { jpeg->close(); delete jpeg; return false; }
  CoverDecode cd = { buf, sw, sh };
  jpeg->setUserPointer(&cd);
  int rc = jpeg->decode(0, 0, opts[shift]);
  jpeg->close();
  delete jpeg;
  if (rc != 1) { heap_caps_free(buf); return false; }
  *out = buf; *ow = (uint16_t)sw; *oh = (uint16_t)sh;
  return true;
}

// Fetch a binary body into a PSRAM buffer (the *out the caller frees). The cover URL
// is a third-party CDN (Cloudinary / Apple), almost always HTTPS — so use TLS for
// https (setInsecure: cover art is non-sensitive and we don't pin CDN CAs). NOTE: we
// do NOT send our device bearer token here — it's a public CDN, not our cloud.
static int http_get_jpeg(const String &url, uint8_t **out, size_t *out_len) {
  *out = nullptr; *out_len = 0;
  HTTPClient http;
  WiFiClientSecure *sclient = nullptr;
  bool ok;
  if (url.startsWith("https:")) {
    sclient = new WiFiClientSecure();
    if (!sclient) return -1001;
    sclient->setInsecure();
    ok = http.begin(*sclient, url);
  } else {
    ok = http.begin(url);
  }
  if (!ok) { delete sclient; return -1000; }
  http.setFollowRedirects(HTTPC_STRICT_FOLLOW_REDIRECTS);  // CDNs love a 301/302
  http.addHeader("Accept", "image/jpeg");
  http.setTimeout(10000);
  int code = http.GET();
  if (code != 200) { http.end(); delete sclient; return code; }
  int len = http.getSize();                 // Content-Length, or -1 if chunked
  if (len > JPEG_FETCH_MAX) { http.end(); delete sclient; return -2000; }
  size_t cap = (len > 0) ? (size_t)len : 65536;
  uint8_t *buf = (uint8_t *)heap_caps_malloc(cap, MALLOC_CAP_SPIRAM | MALLOC_CAP_8BIT);
  if (!buf) { http.end(); delete sclient; return -3000; }
  WiFiClient *stream = http.getStreamPtr();
  size_t got = 0;
  uint32_t t0 = millis();
  while (http.connected() && (len < 0 || got < (size_t)len)) {
    size_t avail = stream->available();
    if (avail) {
      if (got + avail > cap) {              // grow for the chunked (len<0) case
        if (cap >= JPEG_FETCH_MAX) break;
        size_t ncap = cap * 2; if (ncap > JPEG_FETCH_MAX) ncap = JPEG_FETCH_MAX;
        uint8_t *nb = (uint8_t *)heap_caps_realloc(buf, ncap, MALLOC_CAP_SPIRAM | MALLOC_CAP_8BIT);
        if (!nb) break;
        buf = nb; cap = ncap;
        if (got + avail > cap) avail = cap - got;
      }
      got += stream->readBytes(buf + got, avail);
      t0 = millis();
    } else {
      if (millis() - t0 > 10000) break;     // stall guard
      vTaskDelay(pdMS_TO_TICKS(5));
    }
  }
  http.end();
  delete sclient;
  if (len > 0 && got < (size_t)len) { heap_caps_free(buf); return -4000; }
  *out = buf; *out_len = got;
  return 200;
}

// Hand a cover (or a placeholder signal) to the UI task. On a full queue we drop the
// buffer rather than leak it — covers change at most ~once per track, so this is rare.
static void send_cover_msg(uint16_t *buf, uint16_t w, uint16_t h, bool ok) {
  CoverMsg m = { buf, w, h, ok };
  if (!cover_queue || xQueueSend(cover_queue, &m, pdMS_TO_TICKS(50)) != pdTRUE) {
    if (buf) heap_caps_free(buf);
  }
}

// cover_url we last *attempted* (success or fail) — so we neither refetch an unchanged
// URL nor re-hammer a broken one every poll. Empty (idle) leaves the last cover bound.
static char cover_last[256] = {0};

static void handle_cover(const NowPlaying &np) {
  if (!np_is_playing(np) || np.cover_url[0] == '\0') return;     // idle: keep current cover
  if (strncmp(np.cover_url, cover_last, sizeof(cover_last)) == 0) return;  // unchanged
  cpystr(cover_last, np.cover_url, sizeof(cover_last));

  // Force JPEG: f_auto can return WebP/AVIF (which JPEGDEC can't read); the Accept
  // header reinforces it. f_auto -> f_jpg is the same Cloudinary transform, JPEG-pinned.
  String url(np.cover_url);
  url.replace("f_auto", "f_jpg");

  uint8_t *jpg = nullptr; size_t jlen = 0;
  int code = http_get_jpeg(url, &jpg, &jlen);
  if (code != 200 || !jpg) {
    Serial.printf("[cover] fetch failed (%d) -> placeholder\n", code);
    if (jpg) heap_caps_free(jpg);
    send_cover_msg(nullptr, 0, 0, false);
    return;
  }
  bool is_jpeg = jlen > 2 && jpg[0] == 0xFF && jpg[1] == 0xD8;  // SOI marker
  uint16_t *px = nullptr, w = 0, h = 0;
  bool ok = is_jpeg && decode_cover(jpg, jlen, &px, &w, &h);
  if (!is_jpeg)
    Serial.printf("[cover] not JPEG (first bytes %02X %02X, %u B) -> placeholder\n",
                  jpg[0], jpg[1], (unsigned)jlen);
  heap_caps_free(jpg);

  if (ok) {
    Serial.printf("[cover] decoded %ux%u from %u B (free PSRAM %u)\n",
                  w, h, (unsigned)jlen, (unsigned)ESP.getFreePsram());
    send_cover_msg(px, w, h, true);
  } else {
    send_cover_msg(nullptr, 0, 0, false);
  }
}

static bool cloud_health() {
  String body;
  int code = http_get(String(BASE_URL) + "/health", false, body);
  Serial.printf("[net] GET /health -> %d  %s\n", code, body.c_str());
  if (code != 200) return false;
  JsonDocument doc;
  if (deserializeJson(doc, body)) return false;
  return strcmp(doc["status"] | "", "ok") == 0;
}

static bool wifi_connect() {
  if (WiFi.status() == WL_CONNECTED) return true;
  WiFi.mode(WIFI_STA);
  WiFi.begin(WIFI_SSID, WIFI_PASSWORD);
  Serial.printf("[net] WiFi -> %s", WIFI_SSID);
  uint32_t t0 = millis();
  while (WiFi.status() != WL_CONNECTED && millis() - t0 < 20000) {
    vTaskDelay(pdMS_TO_TICKS(400));
    Serial.print(".");
  }
  Serial.println();
  if (WiFi.status() != WL_CONNECTED) { Serial.println("[net] WiFi FAILED"); return false; }
  // Disable modem-sleep AFTER association (calling it before WiFi.begin() doesn't stick —
  // the driver resets power-save on connect). On by default, modem-sleep lets the radio
  // nap between our 4 s polls; the board then misses inbound ARP/ICMP, the host's ARP
  // entry for us goes stale, and its TCP SYN-ACK never arrives — surfacing as intermittent
  // "connection refused" on GET /nowplaying. A wall-powered polling display has no reason
  // to sleep, so pin the radio awake for a stable return path.
  WiFi.setSleep(false);
  Serial.printf("[net] WiFi up, ip %s (modem-sleep off)\n", WiFi.localIP().toString().c_str());
  return true;
}

static void poll_once() {
  String body;
  int code = http_get(String(BASE_URL) + "/nowplaying", true, body);
  if (code != 200) {
    // Backoff is stubbed in b2-02 (full treatment in b2-08): log + retry next tick.
    Serial.printf("[net] GET /nowplaying -> %d (retry next tick)  %s\n", code, body.c_str());
    return;
  }
  JsonDocument doc;
  DeserializationError err = deserializeJson(doc, body);
  if (err) { Serial.printf("[net] /nowplaying JSON parse error: %s\n", err.c_str()); return; }

  NowPlaying np;
  parse_nowplaying(doc, np);
  np.received_ms = millis();   // local receipt clock — b2-05 interpolates from this

  if (np_is_playing(np)) {
    Serial.printf("[net] state:\"%s\" title:\"%s\" artist:\"%s\" pos:%.1f/%.1fs lyrics:%d recent:%u\n",
                  np.state, np.title, np.artist,
                  np.has_position ? np.position_s : -1.0f,
                  np.has_duration ? np.duration_s : -1.0f,
                  np.lyrics_available, np.recent_count);
  } else {
    Serial.printf("[net] state:\"%s\" recent:%u\n", np.state, np.recent_count);
  }

  // Latest-wins handoff to the UI task: a 1-deep queue we overwrite, so the UI
  // always renders the freshest snapshot and the net task never blocks.
  if (np_queue) xQueueOverwrite(np_queue, &np);

  // Then fetch/decode the cover if cover_url changed (slow + blocking — fine here,
  // off the UI task). Text is already on its way to the UI; the cover follows.
  handle_cover(np);
}

static void net_task(void *arg) {
  while (!wifi_connect()) vTaskDelay(pdMS_TO_TICKS(3000));
  bool ok = cloud_health();
  Serial.printf("[net] cloud health %s\n", ok ? "OK" : "NOT ok (polling anyway)");
  for (;;) {
    if (!wifi_connect()) { vTaskDelay(pdMS_TO_TICKS(3000)); continue; }
    poll_once();
    vTaskDelay(pdMS_TO_TICKS(POLL_MS));
  }
}

// ---------------------------------------------------------------------------
// Pinned UI/LVGL task — owns all drawing (b2-01 task-model foundation).
// b2-02: also drains np_queue and reflects the latest cloud state on the label
// (safe here — this is the only task that calls LVGL).
// ---------------------------------------------------------------------------
static void ui_consume_np() {
  static NowPlaying np;  // static: ~3 KB off the task stack
  if (np_queue && xQueueReceive(np_queue, &np, 0) == pdTRUE) {
    render_now_playing(np);
    Serial.printf("[ui] render state=%s title=\"%s\" artist=\"%s\" lyrics=%d (recv@%ums)\n",
                  np.state, np.title, np.artist, np.lyrics_available, (unsigned)np.received_ms);
  }
}

// Bind a decoded cover (or fall back to the placeholder), freeing the previously
// displayed buffer so only one cover is ever alive. LVGL-only, so it lives on the UI
// task. We unbind the image BEFORE freeing the old buffer it pointed at.
static void ui_apply_cover(const CoverMsg &m) {
  lv_image_set_src(cover_img, NULL);
  if (cur_cover_buf) { heap_caps_free(cur_cover_buf); cur_cover_buf = nullptr; }

  if (m.ok && m.buf) {
    memset(&cover_dsc, 0, sizeof(cover_dsc));
    cover_dsc.header.magic  = LV_IMAGE_HEADER_MAGIC;
    cover_dsc.header.cf     = LV_COLOR_FORMAT_RGB565;
    cover_dsc.header.w      = m.w;
    cover_dsc.header.h      = m.h;
    cover_dsc.header.stride = (uint32_t)m.w * 2;
    cover_dsc.data          = (const uint8_t *)m.buf;
    cover_dsc.data_size     = (size_t)m.w * m.h * 2;
    lv_image_set_src(cover_img, &cover_dsc);
    lv_obj_remove_flag(cover_img, LV_OBJ_FLAG_HIDDEN);
    lv_obj_add_flag(cover_ph, LV_OBJ_FLAG_HIDDEN);
    cur_cover_buf = m.buf;
    Serial.printf("[ui] cover bound %ux%u (free PSRAM %u)\n",
                  m.w, m.h, (unsigned)ESP.getFreePsram());
  } else {
    lv_obj_add_flag(cover_img, LV_OBJ_FLAG_HIDDEN);
    lv_obj_remove_flag(cover_ph, LV_OBJ_FLAG_HIDDEN);
    Serial.println("[ui] cover -> placeholder");
  }
}

static void ui_consume_cover() {
  CoverMsg m;
  while (cover_queue && xQueueReceive(cover_queue, &m, 0) == pdTRUE) ui_apply_cover(m);
}

static void ui_task(void *arg) {
  for (;;) {
    ui_consume_np();
    ui_consume_cover();
    progress_render(false);   // advance the bar between polls (self-throttled to ~4 Hz)
    lv_timer_handler();
    vTaskDelay(pdMS_TO_TICKS(5));
  }
}

void setup() {
  Serial.begin(115200);
  delay(400);
  Serial.println();
  Serial.println("[b2-01] boot — ESP32-8048S050C, ST7262 RGB + LVGL9 + GT911");
  Serial.printf("[b2-01] PSRAM size: %u bytes (%.1f MB), free heap: %u\n",
                (unsigned)ESP.getPsramSize(), ESP.getPsramSize() / 1048576.0,
                (unsigned)ESP.getFreeHeap());
  if (ESP.getPsramSize() == 0) {
    Serial.println("[b2-01] WARNING: no PSRAM detected — framebuffer alloc will fail. "
                   "Confirm the 8 MB variant + memory_type=qio_opi.");
  }

  // Backlight on.
  pinMode(TFT_BL, OUTPUT);
  digitalWrite(TFT_BL, HIGH);

  // Panel.
  if (!gfx->begin()) {
    Serial.println("[b2-01] gfx->begin() FAILED");
  }
  gfx->fillScreen(BLACK);

  // Touch — probe first so we know the variant; only drive GT911 if it answers.
  touch_present = probe_touch_i2c();
  if (touch_present) {
    ts.begin();
    ts.setRotation(ROTATION_NORMAL);
  }

  // LVGL.
  lv_init();
  lv_tick_set_cb(lv_tick_cb);

  // Double-buffered draw buffers in PSRAM — two ~1/8-screen tiles (800 x 100 px x
  // 2 B ≈ 160 KB each). Double-buffering lets LVGL render the next tile while the
  // last flushes, cutting the redraw tearing seen with b2-01's single buffer.
  const uint32_t buf_lines = 100;
  const size_t buf_bytes = (size_t)TFT_W * buf_lines * 2;
  uint8_t *buf1 = (uint8_t *)heap_caps_malloc(buf_bytes, MALLOC_CAP_SPIRAM | MALLOC_CAP_8BIT);
  uint8_t *buf2 = (uint8_t *)heap_caps_malloc(buf_bytes, MALLOC_CAP_SPIRAM | MALLOC_CAP_8BIT);
  if (!buf1 || !buf2) {
    Serial.println("[b2-03] PSRAM draw-buffer alloc failed, falling back to internal RAM (single)");
    if (!buf1) buf1 = (uint8_t *)heap_caps_malloc(buf_bytes, MALLOC_CAP_8BIT);
    buf2 = nullptr;
  }

  // Rotation scratch buffer (portrait): a transposed tile is the same pixel count
  // as the source tile, so the draw-buffer size suffices (+slack for stride align).
  if (UI_ROTATION != LV_DISPLAY_ROTATION_0) {
    rot_buf = (uint8_t *)heap_caps_malloc(buf_bytes + 4096, MALLOC_CAP_SPIRAM | MALLOC_CAP_8BIT);
    if (!rot_buf) Serial.println("[b2-03] rotation buffer alloc failed — falling back to landscape");
  }

  lv_disp = lv_display_create(TFT_W, TFT_H);
  lv_display_set_flush_cb(lv_disp, lv_flush_cb);
  lv_display_set_buffers(lv_disp, buf1, buf2, buf_bytes, LV_DISPLAY_RENDER_MODE_PARTIAL);
  // Portrait (480x800). With a custom flush, LVGL only swaps the reported resolution;
  // lv_flush_cb does the actual pixel rotation (see its comment). If rot_buf failed,
  // skip the rotation so we degrade to a working landscape screen, not a blank one.
  lv_display_set_rotation(lv_disp, rot_buf ? UI_ROTATION : LV_DISPLAY_ROTATION_0);

  lv_indev_t *indev = lv_indev_create();
  lv_indev_set_type(indev, LV_INDEV_TYPE_POINTER);
  lv_indev_set_read_cb(indev, lv_touch_read_cb);

  build_ui();
  show_card(card_idle);   // idle placeholder until the first snapshot arrives

  // Latest-snapshot queue from the net task (core 0) to the UI task (core 1).
  np_queue = xQueueCreate(1, sizeof(NowPlaying));
  // Cover handoff queue (b2-04): small depth — covers change ~once per track. Holds
  // owning buffer pointers, so the UI task must drain it (which frees them).
  cover_queue = xQueueCreate(2, sizeof(CoverMsg));

  // Hand drawing to the pinned UI task (core 1); loop() stays idle.
  xTaskCreatePinnedToCore(ui_task, "lvgl", 12288, NULL, 2, NULL, 1);
  // Net task on core 0 — WiFi/HTTP/JSON poll (b2-02) + cover fetch/decode (b2-04).
  // Stack bumped to 16 KB: the binary fetch + (heap-allocated) JPEGDEC + HTTPClient
  // need more headroom than the b2-02 text-only poll did.
  xTaskCreatePinnedToCore(net_task, "net", 16384, NULL, 1, NULL, 0);
  Serial.println("[b2-04] setup done — UI task (card+cover) + net task running");
}

void loop() {
  vTaskDelay(pdMS_TO_TICKS(1000));
}
