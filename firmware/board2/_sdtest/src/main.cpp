// THROWAWAY flicker proof (2026-06-29). Runs rzeldent/esp32-smartdisplay's stock driver
// (separate PSRAM draw buffer + async-DMA framebuffer copy) on the real ESP32-8048S050C with a
// redraw-HEAVY animated screen, to confirm the library's config renders FLICKER-FREE on our
// actual unit before we integrate it into Board 2. The animation forces continuous large-area
// repaints (moving panels + spinning arc + per-frame label) — the same kind of full-screen redraw
// that flickers in our firmware on swipe/mosaic. If THIS is clean, the board can do it and we port
// the library in; if it flickers here too, the panel is the ceiling.
//
// (Not lv_demo_music: LVGL's PlatformIO package doesn't compile its demos/ dir, so lv_demo_music
//  won't link. A hand-built busy screen is an equivalent — arguably stronger — flicker stressor.)
#include <Arduino.h>
#include <esp32_smartdisplay.h>

static lv_obj_t *counter_label;

static void move_x_cb(void *obj, int32_t v) { lv_obj_set_x((lv_obj_t *)obj, v); }
static void move_y_cb(void *obj, int32_t v) { lv_obj_set_y((lv_obj_t *)obj, v); }
static void arc_cb(void *obj, int32_t v)    { lv_arc_set_value((lv_obj_t *)obj, v); }

static lv_obj_t *make_panel(lv_color_t color, int w, int h) {
  lv_obj_t *p = lv_obj_create(lv_screen_active());
  lv_obj_set_size(p, w, h);
  lv_obj_set_style_bg_color(p, color, 0);
  lv_obj_set_style_radius(p, 16, 0);
  lv_obj_set_style_border_width(p, 0, 0);
  return p;
}

static void anim_xy(lv_obj_t *obj, int x0, int x1, int y0, int y1, uint32_t tx, uint32_t ty) {
  lv_anim_t a;
  lv_anim_init(&a);
  lv_anim_set_var(&a, obj);
  lv_anim_set_exec_cb(&a, move_x_cb);
  lv_anim_set_values(&a, x0, x1);
  lv_anim_set_duration(&a, tx);
  lv_anim_set_playback_duration(&a, tx);
  lv_anim_set_repeat_count(&a, LV_ANIM_REPEAT_INFINITE);
  lv_anim_start(&a);
  lv_anim_set_exec_cb(&a, move_y_cb);
  lv_anim_set_values(&a, y0, y1);
  lv_anim_set_duration(&a, ty);
  lv_anim_set_playback_duration(&a, ty);
  lv_anim_start(&a);
}

void setup() {
  Serial.begin(115200);
  delay(300);
  Serial.println("[sdtest] boot - esp32-smartdisplay + animated stress screen");
  Serial.printf("[sdtest] PSRAM %u bytes, free heap %u\n",
                (unsigned)ESP.getPsramSize(), (unsigned)ESP.getFreeHeap());
  smartdisplay_init();          // inits LVGL + RGB panel + GT911 touch; backlight to 50%

  lv_obj_t *scr = lv_screen_active();
  lv_obj_set_style_bg_color(scr, lv_color_hex(0x101820), 0);

  // Three big moving panels — lots of overlapping large-area redraw every frame.
  anim_xy(make_panel(lv_palette_main(LV_PALETTE_RED),    240, 240), 0, 560,  20, 220, 1700, 1300);
  anim_xy(make_panel(lv_palette_main(LV_PALETTE_GREEN),  200, 200), 600, 40, 240,  40, 1500, 1100);
  anim_xy(make_panel(lv_palette_main(LV_PALETTE_BLUE),   180, 180), 300, 80,  10, 280, 1900, 1700);

  // A spinning arc.
  lv_obj_t *arc = lv_arc_create(scr);
  lv_obj_set_size(arc, 220, 220);
  lv_obj_align(arc, LV_ALIGN_CENTER, 0, 0);
  lv_arc_set_rotation(arc, 0);
  lv_arc_set_bg_angles(arc, 0, 360);
  {
    lv_anim_t a;
    lv_anim_init(&a);
    lv_anim_set_var(&a, arc);
    lv_anim_set_exec_cb(&a, arc_cb);
    lv_anim_set_values(&a, 0, 100);
    lv_anim_set_duration(&a, 1000);
    lv_anim_set_repeat_count(&a, LV_ANIM_REPEAT_INFINITE);
    lv_anim_start(&a);
  }

  // Per-frame updating label (top-left).
  counter_label = lv_label_create(scr);
  lv_obj_set_style_text_color(counter_label, lv_color_white(), 0);
  lv_obj_set_style_text_font(counter_label, &lv_font_montserrat_28, 0);
  lv_obj_align(counter_label, LV_ALIGN_TOP_LEFT, 12, 12);
  lv_label_set_text(counter_label, "0");

  Serial.println("[sdtest] animations running");
}

static uint32_t lv_last_tick = 0;
void loop() {
  uint32_t now = millis();
  lv_tick_inc(now - lv_last_tick);
  lv_last_tick = now;
  static uint32_t last_lbl = 0;
  if (now - last_lbl >= 100) {     // update the label ~10x/s -> steady extra redraw
    last_lbl = now;
    char b[16];
    snprintf(b, sizeof b, "%lu", (unsigned long)now);
    if (counter_label) lv_label_set_text(counter_label, b);
  }
  lv_timer_handler();
  delay(3);
}
