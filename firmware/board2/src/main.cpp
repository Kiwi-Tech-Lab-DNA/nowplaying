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
#include <ArduinoJson.h>
#include "now_playing.h"
#include "secrets.h"   // WIFI_SSID/PASSWORD, BASE_URL, DEVICE_TOKEN (gitignored)

#define POLL_MS 4000   // GET /nowplaying cadence (contract: 3-5 s; under the 90 s window)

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

  // --- playing: title / artist / album / lyrics, vertically centered ---
  card_playing = make_card(0x0B0E11);
  lv_obj_set_flex_flow(card_playing, LV_FLEX_FLOW_COLUMN);
  lv_obj_set_flex_align(card_playing, LV_FLEX_ALIGN_CENTER, LV_FLEX_ALIGN_CENTER, LV_FLEX_ALIGN_CENTER);
  lbl_title  = card_label(card_playing, &lv_font_montserrat_40, 0xF2F2F2, 0);
  lbl_artist = card_label(card_playing, &lv_font_montserrat_28, 0x9AD1FF, 14);
  lbl_album  = card_label(card_playing, LV_FONT_DEFAULT,        0x6B7480, 6);
  lbl_lyrics = card_label(card_playing, LV_FONT_DEFAULT,        0x3DA35D, 20);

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

// Render a snapshot onto the card. Defensive: any track field may be empty even
// while "playing" (metadata-worker lag) — show what's present, never crash.
static void render_now_playing(const NowPlaying &np) {
  if (strcmp(np.state, "playing") == 0) {
    lv_label_set_text(lbl_title,  np.title);
    lv_label_set_text(lbl_artist, np.artist);
    lv_label_set_text(lbl_album,  np.album);
    lv_label_set_text(lbl_lyrics, np.lyrics_available ? LV_SYMBOL_AUDIO "  lyrics on Board 1" : "");
    show_card(card_playing);
  } else if (strcmp(np.state, "setup") == 0) {
    show_card(card_setup);
  } else {  // "idle" or anything unrecognized -> safe idle placeholder
    show_card(card_idle);
  }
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
  Serial.printf("[net] WiFi up, ip %s\n", WiFi.localIP().toString().c_str());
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

static void ui_task(void *arg) {
  for (;;) {
    ui_consume_np();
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

  // Hand drawing to the pinned UI task (core 1); loop() stays idle.
  xTaskCreatePinnedToCore(ui_task, "lvgl", 12288, NULL, 2, NULL, 1);
  // Net task on core 0 — WiFi/HTTP/JSON poll (b2-02).
  xTaskCreatePinnedToCore(net_task, "net", 8192, NULL, 1, NULL, 0);
  Serial.println("[b2-03] setup done — UI task (card) + net task running");
}

void loop() {
  vTaskDelay(pdMS_TO_TICKS(1000));
}
