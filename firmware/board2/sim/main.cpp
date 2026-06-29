// Board 2 UI desktop simulator. Opens an 800x480 SDL window (mouse = touch) and runs OUR
// UI (../src/ui.cpp) fed a canned snapshot — or lv_demo_music as a reference:
//   ./build/sim          our now-playing screen
//   ./build/sim demo     lv_demo_music (the polished reference)
//
//   cmake -S . -B build && cmake --build build -j && ./build/sim
//
// The desktop renderer paints via SDL/GPU — it CANNOT reproduce the panel's hardware
// flicker. This is for look/layout iteration only; flicker stays a hardware test.
#include "lvgl.h"
#include "demos/lv_demos.h"
#include "ui.h"
#include "ui_platform.h"
#include "backend.h"
#include <SDL2/SDL.h>
#include <cstring>
#include <cstdio>
#include <cstdarg>
#include <cstdlib>

// --- UI platform shims (desktop) — declared in ui_platform.h, used by ui.cpp ---
uint32_t ui_millis(void) { return SDL_GetTicks(); }
void ui_logf(const char *fmt, ...) { va_list ap; va_start(ap, fmt); vprintf(fmt, ap); va_end(ap); }
void ui_free(void *p) { free(p); }
size_t ui_free_psram(void) { return 0; }
void ui_request_album(const char *id) { backend_request_album(id); }   // tap -> real GET /album/{id}

static uint32_t tick_cb(void) { return SDL_GetTicks(); }

int main(int argc, char **argv) {
  lv_init();
  lv_tick_set_cb(tick_cb);
  lv_sdl_window_create(800, 480);
  lv_sdl_mouse_create();

  bool demo = (argc > 1 && strcmp(argv[1], "demo") == 0);
  if (demo) {
    lv_demo_music();
  } else {
    build_ui();
    backend_init();   // real cloud data -> the shared UI (see backend.cpp)
  }

  for (;;) {
    uint32_t t = lv_timer_handler();
    if (!demo) {                // drive the per-tick UI updates the device's ui_task would
      backend_tick();           // poll /nowplaying (throttled) + reconcile mosaic tiles
      progress_render(false);
      recheck_ui_tick();
      knob_toast_tick();
    }
    SDL_Delay(t > 5 ? 5 : t);
  }
  return 0;
}
