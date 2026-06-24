// Board 2 (touch display) — b2-01 "hello panel" + b2-02 "hello cloud".
//
// Proves the ESP32-8048S050C foundation every later slice builds on:
//   - Arduino_GFX drives the on-board ST7262 800x480 16-bit RGB panel.
//   - LVGL 9 renders the UI on a pinned UI/LVGL task (owns all drawing).
//   - GT911 capacitive touch feeds an LVGL pointer indev.
//   - the framebuffer + draw buffer live in PSRAM (8 MB octal variant).
//
// b2-02 adds the CONTRACT TRACER BULLET (no new UI): a separate FreeRTOS net task
// (core 0) joins WiFi, probes GET /health, then polls the authed GET /nowplaying
// every POLL_MS with the SHARED appliance bearer token, parses it (ArduinoJson)
// into a NowPlaying snapshot, stamps the local millis() at receipt, and hands the
// snapshot to the UI task (core 1) via a 1-deep queue. The UI task — the only one
// allowed to touch LVGL — drains the queue and reflects state on the status label.
// Acceptance is serial-driven; see docs/issues/board2/b2-02-net-task-authed-poll.md.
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
// LVGL glue
// ---------------------------------------------------------------------------
static lv_display_t *lv_disp = nullptr;
static lv_obj_t *status_label = nullptr;
static int16_t last_x = -1, last_y = -1;

static uint32_t lv_tick_cb(void) { return millis(); }

static void lv_flush_cb(lv_display_t *disp, const lv_area_t *area, uint8_t *px_map) {
  uint32_t w = area->x2 - area->x1 + 1;
  uint32_t h = area->y2 - area->y1 + 1;
  gfx->draw16bitRGBBitmap(area->x1, area->y1, (uint16_t *)px_map, w, h);
  lv_display_flush_ready(disp);
}

static void lv_touch_read_cb(lv_indev_t *indev, lv_indev_data_t *data) {
  if (!touch_present) {
    data->state = LV_INDEV_STATE_RELEASED;
    return;
  }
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

static void btn_event_cb(lv_event_t *e) {
  static uint32_t taps = 0;
  taps++;
  lv_label_set_text_fmt(status_label, "tapped %u  @ (%d, %d)", taps, last_x, last_y);
  Serial.printf("[touch] tap #%u at (%d, %d)\n", taps, last_x, last_y);
}

// A small color swatch in a screen corner — proves R/G/B channels + orientation.
static void corner_swatch(lv_obj_t *parent, lv_align_t align, uint32_t rgb) {
  lv_obj_t *sq = lv_obj_create(parent);
  lv_obj_set_size(sq, 70, 70);
  lv_obj_align(sq, align, 0, 0);
  lv_obj_set_style_radius(sq, 0, 0);
  lv_obj_set_style_border_width(sq, 0, 0);
  lv_obj_set_style_bg_color(sq, lv_color_hex(rgb), 0);
  lv_obj_clear_flag(sq, LV_OBJ_FLAG_SCROLLABLE);
}

static void build_ui() {
  lv_obj_t *scr = lv_screen_active();
  lv_obj_set_style_bg_color(scr, lv_color_hex(0x101418), 0);

  lv_obj_t *title = lv_label_create(scr);
  lv_obj_set_style_text_font(title, &lv_font_montserrat_28, 0);
  lv_obj_set_style_text_color(title, lv_color_hex(0xE6E6E6), 0);
  lv_label_set_text(title, "Board 2 — hello cloud");
  lv_obj_align(title, LV_ALIGN_TOP_MID, 0, 40);

  lv_obj_t *btn = lv_button_create(scr);
  lv_obj_set_size(btn, 220, 90);
  lv_obj_align(btn, LV_ALIGN_CENTER, 0, -10);
  lv_obj_add_event_cb(btn, btn_event_cb, LV_EVENT_CLICKED, NULL);
  lv_obj_t *btn_label = lv_label_create(btn);
  lv_label_set_text(btn_label, "TAP ME");
  lv_obj_center(btn_label);

  status_label = lv_label_create(scr);
  lv_obj_set_style_text_color(status_label, lv_color_hex(0x9AD1FF), 0);
  lv_label_set_text(status_label, "connecting to cloud...");
  lv_obj_align(status_label, LV_ALIGN_CENTER, 0, 80);

  // Channel/orientation test: TL=RED TR=GREEN BL=BLUE BR=WHITE.
  corner_swatch(scr, LV_ALIGN_TOP_LEFT, 0xFF0000);
  corner_swatch(scr, LV_ALIGN_TOP_RIGHT, 0x00FF00);
  corner_swatch(scr, LV_ALIGN_BOTTOM_LEFT, 0x0000FF);
  corner_swatch(scr, LV_ALIGN_BOTTOM_RIGHT, 0xFFFFFF);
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
  static NowPlaying np;  // static: ~2 KB off the task stack
  if (np_queue && xQueueReceive(np_queue, &np, 0) == pdTRUE) {
    if (np_is_playing(np))
      lv_label_set_text_fmt(status_label, "%s\n%s", np.title, np.artist);
    else
      lv_label_set_text_fmt(status_label, "[%s]", np.state);
    Serial.printf("[ui] applied snapshot: state=%s title=\"%s\" (recv@%ums)\n",
                  np.state, np.title, (unsigned)np.received_ms);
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

  // Draw buffer in PSRAM — ~1/8 screen (800 x 60 px x 2 bytes ≈ 94 KB).
  const uint32_t buf_lines = 60;
  const size_t buf_bytes = (size_t)TFT_W * buf_lines * 2;
  uint8_t *buf1 = (uint8_t *)heap_caps_malloc(buf_bytes, MALLOC_CAP_SPIRAM | MALLOC_CAP_8BIT);
  if (!buf1) {
    Serial.println("[b2-01] PSRAM draw-buffer alloc failed, falling back to internal RAM");
    buf1 = (uint8_t *)heap_caps_malloc(buf_bytes, MALLOC_CAP_8BIT);
  }

  lv_disp = lv_display_create(TFT_W, TFT_H);
  lv_display_set_flush_cb(lv_disp, lv_flush_cb);
  lv_display_set_buffers(lv_disp, buf1, NULL, buf_bytes, LV_DISPLAY_RENDER_MODE_PARTIAL);

  lv_indev_t *indev = lv_indev_create();
  lv_indev_set_type(indev, LV_INDEV_TYPE_POINTER);
  lv_indev_set_read_cb(indev, lv_touch_read_cb);

  build_ui();

  // Latest-snapshot queue from the net task (core 0) to the UI task (core 1).
  np_queue = xQueueCreate(1, sizeof(NowPlaying));

  // Hand drawing to the pinned UI task (core 1); loop() stays idle.
  xTaskCreatePinnedToCore(ui_task, "lvgl", 12288, NULL, 2, NULL, 1);
  // Net task on core 0 — WiFi/HTTP/JSON poll (b2-02).
  xTaskCreatePinnedToCore(net_task, "net", 8192, NULL, 1, NULL, 0);
  Serial.println("[b2-02] setup done — UI task + net task running");
}

void loop() {
  vTaskDelay(pdMS_TO_TICKS(1000));
}
