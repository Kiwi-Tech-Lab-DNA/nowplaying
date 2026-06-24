// Board 2 (touch display) — b2-01 "hello panel" bring-up.
//
// Proves the ESP32-8048S050C foundation every later slice builds on:
//   - Arduino_GFX drives the on-board ST7262 800x480 16-bit RGB panel.
//   - LVGL 9 renders the UI on a pinned UI/LVGL task (owns all drawing).
//   - GT911 capacitive touch feeds an LVGL pointer indev.
//   - the framebuffer + draw buffer live in PSRAM (8 MB octal variant).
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
  lv_label_set_text(title, "Board 2 — hello panel");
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
  lv_label_set_text(status_label, "waiting for touch...");
  lv_obj_align(status_label, LV_ALIGN_CENTER, 0, 80);

  // Channel/orientation test: TL=RED TR=GREEN BL=BLUE BR=WHITE.
  corner_swatch(scr, LV_ALIGN_TOP_LEFT, 0xFF0000);
  corner_swatch(scr, LV_ALIGN_TOP_RIGHT, 0x00FF00);
  corner_swatch(scr, LV_ALIGN_BOTTOM_LEFT, 0x0000FF);
  corner_swatch(scr, LV_ALIGN_BOTTOM_RIGHT, 0xFFFFFF);
}

// ---------------------------------------------------------------------------
// Pinned UI/LVGL task — owns all drawing (b2-01 task-model foundation).
// ---------------------------------------------------------------------------
static void ui_task(void *arg) {
  for (;;) {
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

  // Hand drawing to the pinned UI task (core 1); loop() stays idle.
  xTaskCreatePinnedToCore(ui_task, "lvgl", 12288, NULL, 2, NULL, 1);
  Serial.println("[b2-01] setup done — UI task running");
}

void loop() {
  vTaskDelay(pdMS_TO_TICKS(1000));
}
