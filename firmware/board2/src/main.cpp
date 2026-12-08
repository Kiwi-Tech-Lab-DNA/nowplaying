// Board 2 (touch display) — b2-01 "hello panel" + b2-02 "hello cloud".
//
// ⚠ CURRENT ARCHITECTURE (landscape double-fb rewrite, supersedes the portrait/Arduino_GFX
// descriptions in the slice notes below): the panel is driven by DIRECT esp_lcd_rgb_panel
// with TWO framebuffers (num_fbs=2) in NATIVE 800x480 LANDSCAPE — no Arduino_GFX, no software
// rotation. LVGL renders full frames into the back fb; draw_bitmap swaps tear-free at VSYNC
// (the flush blocks on a VSYNC semaphore). This replaced the single-fb portrait stack to kill
// the LCD-DMA-vs-PSRAM flicker/shear. Layouts are landscape: the now-playing card is cover-
// left | metadata-right, the mosaic is 4x2. See init_panel() + lv_flush_cb().
//
// Proves the ESP32-8048S050C foundation every later slice builds on:
//   - DIRECT esp_lcd_rgb_panel (double-fb) drives the on-board ST7262 800x480 RGB panel.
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
// b2-06 turns the idle card into the RECENTLY PLAYED MOSAIC: a 3x3 cover grid (reusing the
// b2-04 fetch/decode at a smaller tile size) + a pagination dot row. The net task loads only
// the visible page's tiles (service_mosaic), so at most one page of buffers is resident no
// matter how long recent[] is. Tapping a tile logs its album id (b2-07 stub) + highlights it;
// paging is by tapping the dots. This is the first slice with TAPPABLE widgets, so it also
// calibrates touch: LVGL auto-rotates the indev point for our rotated display, so we feed RAW
// GT911 coords (TOUCH_FLIP_X/Y match this panel) and debounce the GT911's mid-drag dropouts.
// See b2-06-idle-mosaic.md (incl. the swipe-gesture limitation on this touch controller).
//
// b2-07 adds the ALBUM DETAIL screen: a 4th card_album shown by NAVIGATION (a tap on the
// now-playing cover or a mosaic tile) rather than by the poll's server-derived state. The tap
// hands the track id to the net task over a new request queue; the net task does GET /album/{id}
// (off the UI task, between polls so it never stalls the /nowplaying loop), parses the tracklist,
// and hands {title, artist, tracks[], cover} back over album_queue + album_cover_queue. The UI
// renders the tracklist with the server-flagged `heard` row(s) highlighted (and auto-scrolled
// into view); a lookup MISS (tracks:[]) shows "Tracklist unavailable" like the Pi card. Because
// the ~4 s poll re-asserts a state card every snapshot, g_album_open gates render_now_playing's
// show_card while the detail is up — the poll still parses + records g_active_card, which the
// back affordance (‹ button or a horizontal swipe) restores. The tracklist is free-scrolling and
// TEARS on this single-framebuffer RGB panel (b2-11); accepted for this slice. See b2-07-album-detail.md.
//
// b2-09 adds the TWO-TAB HEADER (NOW PLAYING | RECENTLY) so you can reach the recently-played
// mosaic WHILE music is playing — porting the Pi's np_view tab bar. A tab tap sets g_user_view,
// which persists across the ~4 s poll (like the Pi's screen()): playing honours the tab choice,
// idle always forces the mosaic. apply_view() is the one place that picks the active card from
// state+view, populates/frees the mosaic, highlights the tab, and shows it (still gated by
// g_album_open). The net task now loads mosaic tiles whenever the mosaic is the SHOWN card
// (g_show_mosaic), not only when the server reports idle. No contract change — recent[] is in
// every snapshot already. The header is built on both card_playing and card_idle (separate
// panels); on card_playing the content moved into a grow container so it stays centered below.
// The NOW PLAYING tab is shown ONLY while something is playing (apply_view -> set_now_tab_visible):
// when nothing plays there's nothing to switch to, so it's hidden and the lone RECENTLY tab reads
// as a plain section title — which also means the tab is never a dead tap when the board is idle.
//
// b2-12 adds the MINI NOW-PLAYING STRIP on the recently screen — porting the Pi's np_display
// _now_strip. While a track plays AND the user is on RECENTLY (apply_view: want==card_idle &&
// playing — the Pi's shows_now_strip = playing && VIEW_RECENT), a compact banner pins to the
// bottom of card_idle: a small cover, a "NOW PLAYING" label, title/artist, and a thin progress
// bar. Tapping it flips back to NOW PLAYING (the Pi's in_strip). It's a FLOATING child so it sits
// out of the mosaic's flex flow (no grid layout shift) and clears the 3x3 above it on the 800-tall
// portrait. Zero extra fetch/decode: the strip's cover REUSES the full card's decoded buffer via
// cover_dsc (mini_cover_refresh re-points it whenever the card cover rebinds — set src NULL first
// so LVGL drops the decode cached against the freed old buffer). The strip's progress bar mirrors
// the card bar off the same interpolation state (progress_render drives both; they're never both
// shown). Verified on hardware: tab to RECENTLY mid-song -> strip with live cover/title/progress;
// tap the strip -> NOW PLAYING. See docs/issues/board2/b2-12-mini-now-playing-strip.md.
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
#include <lvgl.h>
// Direct esp_lcd RGB panel (double-framebuffer). Replaces Arduino_GFX's single-fb
// panel layer — the flicker fix. See setup() + lv_flush_cb.
#include "esp_lcd_panel_rgb.h"
#include "esp_lcd_panel_ops.h"
#include "esp_heap_caps.h"
#include "freertos/FreeRTOS.h"
#include "freertos/semphr.h"
#include <TAMC_GT911.h>
#include <WiFi.h>
#include <HTTPClient.h>
#include <WiFiClientSecure.h>
#include <ArduinoJson.h>
#include <JPEGDEC.h>
#include "now_playing.h"
#include "ui.h"
#include "ui_platform.h"
#include <stdarg.h>
#include "uart_link.h"  // b2-13 inter-board UART1 frame codec (shared with Board 1)
#include "secrets.h"   // WIFI_SSID/PASSWORD, BASE_URL, DEVICE_TOKEN (gitignored)

#define POLL_MS 4000   // GET /nowplaying cadence (contract: 3-5 s; under the 90 s window)

// b2-04 cover-art bounds. The Cloudinary CARD transform serves ~600x600; we decode at
// a JPEGDEC scale (1/2, 1/4, ...) that brings the longest side at/under COVER_DISP_MAX
// so the art fits the 480-wide portrait card (600 -> 300). COVER_SRC_MAX just rejects
// an absurd source before we trust its header.
#define COVER_DISP_MAX   400           // target longest displayed side (px)
#define COVER_SRC_MAX    4096          // reject a source larger than this (px) -> placeholder
#define JPEG_FETCH_MAX   (512 * 1024)  // cap on the compressed JPEG we'll buffer
// b2-07 album-detail header art: a thumbnail above the tracklist, not the focus, so decode it
// smaller than the card cover (the ~600 px CARD source lands at ~150 px -> light + fits 480-wide).
#define ALBUM_COVER_MAX  180


// b2-06 idle mosaic. The cloud's TILE Cloudinary transform serves w_300 (NOT w_160) ON PURPOSE:
// JPEGDEC only decodes correctly on a >=HALF-scale path (the full-scale path renders a corner-
// only frame — same trap as the card, see cloud config/nowplaying.php). 300 > TILE_DISP_MAX(160)
// so decode_cover picks shift=1 -> 150 px. Don't shrink the cloud tile to ~160: that drops it to
// the full-scale path and breaks tiles on hardware. So source is half-scaled here, not pre-sized.
// The mosaic shows ONE page at a time (4x2 landscape); paging re-fills the same widgets, so
// the resident decoded set is bounded to MOSAIC_PER_PAGE buffers no matter how long recent[]
// is — that's how PSRAM stays flat while you swipe a 90-tile history (b2-06 acceptance).
#define TILE_DISP_MAX    160


// ---------------------------------------------------------------------------
// ESP32-8048S050C verified pin map (panel is on-board; fixed Sunton pinout).
// ---------------------------------------------------------------------------
#define TFT_W 800
#define TFT_H 480
#define TFT_BL 2  // backlight, active high

// esp_lcd RGB panel handle + its single driver-owned framebuffer (PSRAM).
// FLICKER FIX (2026-06-29): the prior double-fb/bounce/DIRECT configs flickered because LVGL drew
// straight into the live scanout framebuffer over the whole render pass (a placeholder-only swipe
// still flickered -> proven render-path, not workload). Ported rzeldent/esp32-smartdisplay's render
// structure (verified flicker-free on this exact board via the _sdtest/ proof): LVGL renders into a
// SEPARATE PSRAM draw buffer (RENDER_MODE_PARTIAL) and lv_flush_cb copies it into the framebuffer in
// ~80-row CHUNKS with a yield between each (see lv_flush_cb) — the copy never hogs the PSRAM bus in
// one burst that collides with scanout. So the panel runs its simplest mode: ONE fb, no bounce, no
// vsync-swap pacing. Native 800x480 landscape, no software rotation.
// data_gpio_nums order mirrors Arduino_GFX's no-bigendian mapping: LSB-first B0..B4,
// G0..G5, R0..R4 — getting this wrong swaps colours, so it's pinned here.
static esp_lcd_panel_handle_t lcd_panel = nullptr;
static void *lcd_fb0 = nullptr;

static void init_panel() {
  esp_lcd_rgb_panel_config_t cfg = {};
  cfg.clk_src = LCD_CLK_SRC_DEFAULT;
  cfg.timings.pclk_hz = 16000000;
  cfg.timings.h_res = TFT_W;
  cfg.timings.v_res = TFT_H;
  cfg.timings.hsync_pulse_width = 4;
  cfg.timings.hsync_back_porch  = 8;
  cfg.timings.hsync_front_porch = 8;
  cfg.timings.vsync_pulse_width = 4;
  cfg.timings.vsync_back_porch  = 8;
  cfg.timings.vsync_front_porch = 8;
  cfg.timings.flags.hsync_idle_low = 1;   // GFX: hsync_polarity==0 -> idle low
  cfg.timings.flags.vsync_idle_low = 1;
  cfg.timings.flags.pclk_active_neg = 1;
  cfg.data_width = 16;
  cfg.bits_per_pixel = 16;
  cfg.num_fbs = 1;                          // single fb: LVGL draws a separate buffer, the chunked
                                            // flush copies into this one (see lv_flush_cb).
  // Bounce buffer: scanout streams through fast internal SRAM, refilled from the PSRAM fb — so the
  // RGB peripheral does NOT read PSRAM directly every frame. rzeldent omits this (its demo has no
  // WiFi, so direct PSRAM scanout never starves), but OUR app runs WiFi+decode that contend for the
  // PSRAM bus. 10 lines cleared the STATIC-screen flicker (idle WiFi); a JPEG decode is a heavier
  // PSRAM burst, so the cushion is raised to 30 lines (≈ 96 KB internal SRAM, two buffers) to ride
  // out the decode-induced stalls that still flicker the mosaic as thumbnails pop in.
  cfg.bounce_buffer_size_px = TFT_W * 30;
  cfg.psram_trans_align = 64;              // PSRAM DMA alignment for the fb (rzeldent value).
  cfg.sram_trans_align = 4;
  cfg.hsync_gpio_num = 39;
  cfg.vsync_gpio_num = 41;
  cfg.de_gpio_num    = 40;
  cfg.pclk_gpio_num  = 42;
  cfg.disp_gpio_num  = GPIO_NUM_NC;
  const int data_pins[16] = {
    8, 3, 46, 9, 1,           // B0 B1 B2 B3 B4
    5, 6, 7, 15, 16, 4,       // G0 G1 G2 G3 G4 G5
    45, 48, 47, 21, 14,       // R0 R1 R2 R3 R4
  };
  for (int i = 0; i < 16; i++) cfg.data_gpio_nums[i] = data_pins[i];
  cfg.flags.disp_active_low = 1;
  cfg.flags.fb_in_psram = 1;                // single fb in PSRAM; chunked flush keeps scanout clean.
  cfg.flags.bb_invalidate_cache = 1;        // bounce reads fresh fb bytes (the chunked draw_bitmap
                                            // writes through cache) -> no stale-read sparkle/snow.

  ESP_ERROR_CHECK(esp_lcd_new_rgb_panel(&cfg, &lcd_panel));
  ESP_ERROR_CHECK(esp_lcd_panel_reset(lcd_panel));
  ESP_ERROR_CHECK(esp_lcd_panel_init(lcd_panel));
  ESP_ERROR_CHECK(esp_lcd_rgb_panel_get_frame_buffer(lcd_panel, 1, &lcd_fb0));
  // Clear the framebuffer so the first frame isn't garbage from PSRAM.
  memset(lcd_fb0, 0, (size_t)TFT_W * TFT_H * 2);
}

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

// --- b2-13 IO18 reclaim probe (THROWAWAY diagnostic; set to 0 to disable) -----
// Option 1 for the inter-board UART (P4 JST: IO17=TX, IO18=RX) reuses IO18, which
// is the GT911 touch INT. The driver only needs IO18 for ~10 ms at boot to latch
// the I2C address (0x5D), then leaves it INPUT and never reads it (poll-only). The
// ONE unknown: does the GT911 chip keep *driving* IO18 (data-ready) after init? If
// it does, it fights Board 1's TX and IO18 can't be UART RX. This probe samples
// IO18 under pull-up then pull-down while the user touches — flat at the pull level
// (no transitions) => chip is high-Z => safe as UART1 RX.
#define IO18_INT_PROBE 0   // reclaim confirmed 2026-06-26 (flat under touch); kept for reference
#if IO18_INT_PROBE
static void probe_io18_after_touch_init() {
  Serial.println("\n[io18-probe] ===== IO18 / GT911-INT reclaim test (b2-13) =====");
  Serial.println("[io18-probe] Watch this log AND be at the panel. When a phase says");
  Serial.println("[io18-probe] 'TOUCH NOW', tap + release the screen repeatedly for 8 s.");
  for (int phase = 0; phase < 2; phase++) {
    const bool pullup = (phase == 0);
    pinMode(TOUCH_INT, pullup ? INPUT_PULLUP : INPUT_PULLDOWN);
    delay(50);
    int lo = digitalRead(TOUCH_INT), hi = lo, last = lo, transitions = 0;
    Serial.printf("[io18-probe] phase %d: IO18=INPUT_%s (idle should read %d) — TOUCH NOW 8 s...\n",
                  phase, pullup ? "PULLUP" : "PULLDOWN", pullup ? 1 : 0);
    uint32_t t0 = millis();
    while (millis() - t0 < 8000) {
      int v = digitalRead(TOUCH_INT);
      if (v < lo) lo = v;
      if (v > hi) hi = v;
      if (v != last) { transitions++; last = v; }
      delay(4);
    }
    Serial.printf("[io18-probe] phase %d result: min=%d max=%d transitions=%d  -> %s\n",
                  phase, lo, hi, transitions,
                  (transitions == 0 && lo == hi) ? "flat (good)" : "CHIP DRIVES IO18 (bad)");
  }
  pinMode(TOUCH_INT, INPUT);  // leave as the driver did; UART setup reconfigures later
  Serial.println("[io18-probe] VERDICT: BOTH phases flat (pullup 1/1, pulldown 0/0, 0 transitions)");
  Serial.println("[io18-probe]   => GT911 not driving IO18 => OK to use IO18 as UART1 RX (option 1).");
  Serial.println("[io18-probe]   Any transitions, or pulldown reading 1 on touch => fall back to");
  Serial.println("[io18-probe]   option 2 (RX on a free P2/SPI pin). Set IO18_INT_PROBE 0 after.");
  Serial.println("[io18-probe] ===================================================\n");
}
#endif

// --- b2-13 inter-board UART1 link --------------------------------------------
// P4 JST: IO17 = TX, IO18 = RX (reclaimed from the GT911 INT; touch is poll-only over
// I2C, so IO18 is free after ts.begin() latches the address). Crossed to Board 1's
// GPIO17/18. Frame codec in uart_link.h.
#define UART_TX_PIN 17
#define UART_RX_PIN 18
#define UART_BAUD   115200

// Loopback self-test (THROWAWAY milestone; set to 0 to disable). With one jumper
// IO17->IO18 on P4, Board 2 sends frames on TX and must receive them byte-identical on
// its own RX — proving the codec, the UART1 config, AND that IO18 truly receives real
// bytes despite its pull-up (the one thing the boot probe couldn't confirm). No Board 1.
#define UART_LOOPBACK_TEST 0   // PASS 3/3 with IO17->IO18 jumper, 2026-06-26; kept for reference
#if UART_LOOPBACK_TEST
static bool uart_loopback_roundtrip(const uint8_t *frame, size_t n, UartDecoder &dec,
                                    uint8_t want_type, uint8_t want_len) {
  dec = UartDecoder();                          // fresh decoder per frame
  while (Serial1.available()) Serial1.read();   // flush stale RX
  Serial1.write(frame, n);
  Serial1.flush();                              // block until TX drained
  uint32_t t0 = millis();
  while (millis() - t0 < 200) {
    while (Serial1.available())
      if (dec.feed((uint8_t)Serial1.read()))
        return dec.type == want_type && dec.len == want_len;
    delay(2);
  }
  return false;
}

static void uart_loopback_test() {
  Serial.println("\n[uart-loop] ===== UART1 loopback self-test (b2-13) =====");
  Serial.printf("[uart-loop] TX=IO%d RX=IO%d @ %d. JUMPER IO17->IO18 on P4 required.\n",
                UART_TX_PIN, UART_RX_PIN, UART_BAUD);
  UartDecoder dec;
  uint8_t buf[UART_MAX_FRAME];
  int pass = 0, total = 0;

  total++;
  if (uart_loopback_roundtrip(buf, uart_make_recheck(buf, sizeof buf), dec, UART_RECHECK, 0)) {
    pass++; Serial.println("[uart-loop] RECHECK   round-trip OK");
  } else Serial.println("[uart-loop] RECHECK   FAILED");

  total++;
  {
    size_t n = uart_make_heartbeat(0x12345678, buf, sizeof buf);
    uint32_t up = 0;
    bool ok = uart_loopback_roundtrip(buf, n, dec, UART_HEARTBEAT, 4) &&
              uart_parse_heartbeat(dec, &up) && up == 0x12345678;
    if (ok) { pass++; Serial.println("[uart-loop] HEARTBEAT round-trip OK (payload verified)"); }
    else Serial.printf("[uart-loop] HEARTBEAT FAILED (got uptime=0x%08X)\n", up);
  }

  total++;
  {
    size_t n = uart_make_knob(1 /*bright*/, -42, 0x01 /*press*/, buf, sizeof buf);
    uint8_t knob = 0, flags = 0; int16_t val = 0;
    bool ok = uart_loopback_roundtrip(buf, n, dec, UART_KNOB_EVENT, 4) &&
              uart_parse_knob(dec, &knob, &val, &flags) && knob == 1 && val == -42 && flags == 0x01;
    if (ok) { pass++; Serial.println("[uart-loop] KNOB_EVENT round-trip OK (knob/value/flags verified)"); }
    else Serial.printf("[uart-loop] KNOB_EVENT FAILED (knob=%d val=%d flags=0x%02X)\n", knob, val, flags);
  }

  Serial.printf("[uart-loop] VERDICT: %d/%d frames round-tripped -> %s\n", pass, total,
                pass == total ? "PASS: IO18 receives, codec good, link foundation solid"
                              : "FAIL: check IO17->IO18 jumper; if absent, IO18 reclaim is bad");
  Serial.println("[uart-loop] ================================================\n");
}
#endif


// The UART1 task: emit a ~1 Hz HEARTBEAT, send RECHECK on request, and decode inbound frames
// (HEARTBEAT -> liveness; KNOB_EVENT -> logged in v1, toast lands with Board 1). vTaskDelay each
// loop keeps core-0 IDLE fed (the watchdog trap that bit Board 1's ingest task).
static void uart_task(void *arg) {
  UartDecoder dec;
  uint8_t buf[UART_MAX_FRAME];
  uint32_t last_hb = 0;
  for (;;) {
    while (Serial1.available()) {
      if (dec.feed((uint8_t)Serial1.read())) {
        if (dec.type == UART_HEARTBEAT) {
          uint32_t up;
          if (uart_parse_heartbeat(dec, &up)) g_ear_last_ms = millis();
        } else if (dec.type == UART_KNOB_EVENT) {
          uint8_t k, fl; int16_t v;
          if (uart_parse_knob(dec, &k, &v, &fl)) {
            g_knob_id = k; g_knob_val = v; g_knob_flags = fl; g_knob_seq++;
            Serial.printf("[uart] knob in: id=%d value=%d flags=0x%02X\n", k, v, fl);
          }
        }
      }
    }
    if (g_recheck_request) {
      g_recheck_request = false;
      Serial1.write(buf, uart_make_recheck(buf, sizeof buf));
      Serial.println("[uart] RECHECK sent -> Board 1");
    }
    uint32_t now = millis();
    if (now - last_hb >= 1000) {
      last_hb = now;
      Serial1.write(buf, uart_make_heartbeat(now / 1000, buf, sizeof buf));
    }
    vTaskDelay(pdMS_TO_TICKS(10));
  }
}

// ---------------------------------------------------------------------------
// LVGL glue + the b2-03 now-playing card.
// ---------------------------------------------------------------------------
// Native 800x480 landscape — no LVGL rotation (the panel's own orientation, no rotation
// tax). The cards are flex + LV_PCT; the now-playing card lays its cover and metadata
// side-by-side to fit the short 480 height (see build_ui).
static lv_display_t *lv_disp = nullptr;

static QueueHandle_t  album_req_queue   = nullptr;            // char[24] id, UI task -> net task (overwrite-latest)
static QueueHandle_t  album_queue       = nullptr;            // Album, net task -> UI task (overwrite-latest)
static QueueHandle_t  album_cover_queue = nullptr;            // CoverMsg, net task -> UI task (header art)
static QueueHandle_t  cover_queue = nullptr;   // CoverMsg, net task -> UI task (b2-04)
static QueueHandle_t  tile_queue  = nullptr;   // TileMsg, net task -> UI task (b2-06)

static int16_t last_x = -1, last_y = -1;
static bool     touch_down = false;    // edge-detect a fresh press for one-shot touch logging
static uint32_t last_touch_ms = 0;     // millis() of the last positive GT911 read (release debounce)
#define TOUCH_RELEASE_HOLD_MS 120      // bridge brief GT911 read-gaps so a drag stays one press

// Self-detected swipe paging (b2-06 tuning). LVGL's gesture accumulator was unreliable on
// this GT911 — mid-drag "not touched" dropouts kept resetting it — so instead of trusting
// the per-read velocity gate, we record the FIRST and LAST real touch point of a press and,
// on release, decide the swipe from their net delta. That only needs two good samples, so
// it is immune to the mid-drag dropouts that defeated the accumulator. g_swipe_request is
// set here (UI/indev task) and consumed by ui_task after lv_timer_handler (same task).
static int16_t  swipe_start_x = 0, swipe_start_y = 0;  // first real point of the current press
#define SWIPE_MIN_PX 45                // net horizontal travel (raw px) to count as a page swipe

static uint32_t lv_tick_cb(void) { return millis(); }

// PARTIAL render mode, rotation 0: LVGL renders each dirty rectangle into a SEPARATE draw buffer
// (px_map, NOT the framebuffer) and calls lv_flush_cb once per rectangle. The actual copy into the
// single panel framebuffer is done on a DEDICATED WORKER TASK (flush_worker), in ROW-CHUNKS of
// ~FLUSH_CHUNK_BYTES with a yield between chunks. Two reasons, both ported from rzeldent's design:
//   - chunk+yield: the copy never monopolises the PSRAM bus in one big burst that collides with
//     scanout (a synchronous full-area copy was WORSE than the old double-fb, tried 2026-06-29);
//   - off the UI task: lv_flush_cb just queues and returns, so lv_timer_handler (which also services
//     touch) isn't blocked during the copy -> taps/swipes stay responsive.
// With one draw buffer LVGL waits for flush_ready before reusing it, so only one copy is ever in
// flight (queue depth 1 is enough; depth 2 for slack).
#define FLUSH_CHUNK_BYTES 131072   // rzeldent SMARTDISPLAY_DMA_BUFFER_SIZE; ~81 rows at 800px wide
struct FlushReq { lv_display_t *disp; lv_area_t area; uint8_t *px; };
static QueueHandle_t flush_queue = nullptr;

static void flush_worker(void *arg) {
  FlushReq r;
  for (;;) {
    if (xQueueReceive(flush_queue, &r, portMAX_DELAY) != pdTRUE) continue;
    const int x1 = r.area.x1, x2 = r.area.x2 + 1;
    const int row_bytes = (x2 - x1) * 2;               // RGB565
    int rows_per_chunk = (int)(FLUSH_CHUNK_BYTES / row_bytes);
    if (rows_per_chunk < 1) rows_per_chunk = 1;
    uint8_t *src = r.px;
    for (int y = r.area.y1; y <= r.area.y2; ) {
      int y_end = y + rows_per_chunk;
      if (y_end > r.area.y2 + 1) y_end = r.area.y2 + 1;
      esp_lcd_panel_draw_bitmap(lcd_panel, x1, y, x2, y_end, src);
      src += (size_t)row_bytes * (y_end - y);
      y = y_end;
      if (y <= r.area.y2) vTaskDelay(1);               // yield between chunks (not after the last)
    }
    lv_display_flush_ready(r.disp);                    // frees the draw buffer for the next render
  }
}

static void lv_flush_cb(lv_display_t *disp, const lv_area_t *area, uint8_t *px_map) {
  FlushReq r = { disp, *area, px_map };
  xQueueSend(flush_queue, &r, portMAX_DELAY);          // worker copies + calls flush_ready
}

// Touch mirror toggles. Landscape (rotation 0) feeds the GT911's physical coords straight
// through — logical == physical, LVGL does NOT rotate. The flips only correct a GT911
// origin-vs-panel-origin mismatch. CALIBRATION (recheck on the landscape/guitar-body mount):
// tap a known corner and watch the [touch] serial line; if a tap lands mirrored, flip the
// offending axis. Bench-calibrated on the landscape mount (2026-06-29): tapping the right
// side selected the LEFT tile -> X was mirrored, so X is now UNflipped; Y left as-is.
#define TOUCH_FLIP_X 0
#define TOUCH_FLIP_Y 1

static void lv_touch_read_cb(lv_indev_t *indev, lv_indev_data_t *data) {
  // GT911 reports RAW coords in the panel's native 800x480 landscape space (x:0..799 along
  // the long edge, y:0..479 along the short edge). With rotation 0 these ARE the logical
  // coords — feed them straight through (subject to the mirror flips above).
  if (!touch_present) { data->state = LV_INDEV_STATE_RELEASED; return; }
  ts.read();
  if (ts.isTouched) {
    int rawx = ts.points[0].x;   // physical x 0..799 (panel long edge == logical x)
    int rawy = ts.points[0].y;   // physical y 0..479 (panel short edge == logical y)
#if TOUCH_FLIP_X
    rawx = (TFT_W - 1) - rawx;
#endif
#if TOUCH_FLIP_Y
    rawy = (TFT_H - 1) - rawy;
#endif
    data->point.x = rawx;
    data->point.y = rawy;
    data->state = LV_INDEV_STATE_PRESSED;
    last_x = rawx; last_y = rawy;
    last_touch_ms = millis();
    if (!touch_down) {
      swipe_start_x = rawx; swipe_start_y = rawy;   // anchor for self-detected swipe
      Serial.printf("[touch] x=%d y=%d\n", rawx, rawy);
    }
    touch_down = true;
  } else if (touch_down && (millis() - last_touch_ms) < TOUCH_RELEASE_HOLD_MS) {
    // The GT911, polled faster than it samples, intermittently reports "not touched" mid-
    // drag. Reporting RELEASED there splits a swipe into several short presses. Bridge those
    // gaps: hold the last real point as still-PRESSED for a short window, so a drag stays one
    // continuous press AND last_x/last_y keep the genuine end-of-drag point (not a dropout)
    // for the release-time swipe decision below.
    data->point.x = last_x;
    data->point.y = last_y;
    data->state = LV_INDEV_STATE_PRESSED;
  } else {
    // Genuine release (we held a press and the debounce window expired). Decide the swipe
    // from the net first->last travel. In landscape the HORIZONTAL screen axis is raw-x, so
    // a left/right swipe is a change in raw-x; raw-y is the vertical axis. Require horizontal-
    // dominant travel past SWIPE_MIN_PX so taps and vertical drags don't page. With X now
    // UNflipped, a swipe LEFT (finger right->left) decreases raw-x (dh<0) => -1. If paging
    // ends up backwards on the bench, flip the sign below. (The dot row is the precise path.)
    if (touch_down) {
      int dh = last_x - swipe_start_x;   // horizontal-screen travel (raw-x units)
      int dv = last_y - swipe_start_y;   // vertical-screen travel (raw-y units)
      if (abs(dh) >= SWIPE_MIN_PX && abs(dh) > abs(dv))
        g_swipe_request = (dh > 0) ? +1 : -1;
    }
    data->state = LV_INDEV_STATE_RELEASED;
    touch_down = false;
  }
}


// ---------------------------------------------------------------------------
// b2-02 net task — WiFi + authed /nowplaying poll (the contract tracer bullet).
// Runs on core 0 (UI/LVGL owns core 1). Hands snapshots to the UI task through a
// 1-deep queue; it NEVER touches LVGL itself.
// ---------------------------------------------------------------------------
static QueueHandle_t np_queue = nullptr;  // 1 x NowPlaying, overwrite-latest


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
    if (np.recent_count >= NP_RECENT_MAX) break;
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
// longest side is <= max_side (COVER_DISP_MAX for the card, TILE_DISP_MAX for a mosaic
// tile). JPEGDEC is heap-allocated: its working buffers (~20 KB+) would blow the
// net-task stack. With a scale option, JPEGDEC reports draw blocks in the *reduced*
// output space, so the buffer is sized to the scaled dims.
static bool decode_cover(uint8_t *jpg, size_t len, uint16_t **out, uint16_t *ow, uint16_t *oh,
                         int max_side) {
  JPEGDEC *jpeg = new JPEGDEC();
  if (!jpeg) return false;
  if (!jpeg->openRAM(jpg, (int)len, cover_draw_cb)) { delete jpeg; return false; }
  jpeg->setPixelType(RGB565_LITTLE_ENDIAN);   // if hues look wrong, try RGB565_BIG_ENDIAN
  int w = jpeg->getWidth(), h = jpeg->getHeight();
  if (w <= 0 || h <= 0 || w > COVER_SRC_MAX || h > COVER_SRC_MAX) {
    Serial.printf("[cover] bad/oversize dims %dx%d -> placeholder\n", w, h);
    jpeg->close(); delete jpeg; return false;
  }
  // Pick the coarsest 1/2^shift scale (shift 0..3) that fits max_side.
  int shift = 0, longest = (w > h) ? w : h;
  static const int opts[] = { 0, JPEG_SCALE_HALF, JPEG_SCALE_QUARTER, JPEG_SCALE_EIGHTH };
  while (shift < 3 && (longest >> shift) > max_side) shift++;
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

// ---------------------------------------------------------------------------
// DE-RISK EXPERIMENT (docs board2-brain-sketch §TL;DR) — build with -DDERISK_NOFETCH=1
// (env board2-derisk) for a NO-WiFi / NO-JPEGDEC image. Every pipeline below runs its
// EXACT bind + repaint + swipe path, but each "fetched" image is a synthesized RGB565
// gradient written straight into PSRAM — no radio, no TLS, no decode burst. The whole
// point: it isolates the *gentle sequential PSRAM write* from the WiFi+decode load.
//   still flickers like this  -> the PSRAM write itself flickers this panel; a brain
//                                that only moves WiFi+decode off-chip WON'T help -> Pi.
//   clean                     -> WiFi+decode WAS the cause; the brain offload is viable.
// ponytail: synthesize, don't bake 680 KB of flash arrays — for a flicker probe a
// high-contrast gradient is a BETTER stimulus than a photo (shear cuts across the bands
// and shows instantly). Delete this whole block + the #if guards once the fork is decided.
#ifndef DERISK_NOFETCH
#define DERISK_NOFETCH 0
#endif
#if DERISK_NOFETCH
// Diagonal RGB565 gradient; `seed` shifts the blue ramp so the cover and each tile
// differ (and a re-bind on swipe actually changes pixels, exercising the full write).
static void derisk_fill(uint16_t *buf, int w, int h, uint32_t seed) {
  for (int y = 0; y < h; y++)
    for (int x = 0; x < w; x++) {
      uint8_t r = (uint8_t)((x * 31) / w);          // 5-bit red ramp L->R
      uint8_t g = (uint8_t)((y * 63) / h);          // 6-bit green ramp T->B
      uint8_t b = (uint8_t)((x + y + seed * 8) & 31);
      buf[(size_t)y * w + x] = (uint16_t)((r << 11) | (g << 5) | b);
    }
}
#endif

// Fetch + decode one Cloudinary art URL into a PSRAM RGB565 buffer (longest side <=
// max_side). Shared by the card cover (b2-04) and the mosaic tiles (b2-06): same
// f_auto->f_jpg rewrite (JPEGDEC can't read the WebP/AVIF f_auto may serve), the same
// Accept: image/jpeg, and the same SOI sniff guard. Returns true with *px owned by the
// caller (free with heap_caps_free); false => show a placeholder. Logs its own failures.
static bool fetch_decode_art(const char *cover_url, int max_side,
                             uint16_t **px, uint16_t *w, uint16_t *h) {
  *px = nullptr; *w = 0; *h = 0;
#if DERISK_NOFETCH
  // Square buffer sized like the real decode output (cover ~400, tile ~160, album ~180),
  // straight into PSRAM — identical footprint + bind path, zero fetch/decode.
  (void)cover_url;
  static uint32_t derisk_seed = 0;
  int side = max_side;
  uint16_t *buf = (uint16_t *)heap_caps_malloc((size_t)side * side * 2,
                                               MALLOC_CAP_SPIRAM | MALLOC_CAP_8BIT);
  if (!buf) return false;
  derisk_fill(buf, side, side, derisk_seed++);
  vTaskDelay(pdMS_TO_TICKS(60));  // ponytail: mimic ~decode latency so the bind cadence matches what we saw; lower to stress faster
  *px = buf; *w = (uint16_t)side; *h = (uint16_t)side;
  return true;
#else
  String url(cover_url);
  url.replace("f_auto", "f_jpg");

  uint8_t *jpg = nullptr; size_t jlen = 0;
  int code = http_get_jpeg(url, &jpg, &jlen);
  if (code != 200 || !jpg) {
    Serial.printf("[art] fetch failed (%d)\n", code);
    if (jpg) heap_caps_free(jpg);
    return false;
  }
  bool is_jpeg = jlen > 2 && jpg[0] == 0xFF && jpg[1] == 0xD8;   // SOI marker
  if (!is_jpeg)
    Serial.printf("[art] not JPEG (first bytes %02X %02X, %u B)\n",
                  jpg[0], jpg[1], (unsigned)jlen);
  bool ok = is_jpeg && decode_cover(jpg, jlen, px, w, h, max_side);
  heap_caps_free(jpg);
  return ok;
#endif
}

// Hand a cover (or a placeholder signal) to the UI task. On a full queue we drop the
// buffer rather than leak it — covers change at most ~once per track, so this is rare.
static void send_cover_msg(uint16_t *buf, uint16_t w, uint16_t h, bool ok) {
  CoverMsg m = { buf, w, h, ok };
  if (!cover_queue || xQueueSend(cover_queue, &m, pdMS_TO_TICKS(50)) != pdTRUE) {
    if (buf) heap_caps_free(buf);
  }
}

// cover_url of the cover we've SUCCESSFULLY bound — latched only on success so a
// transient fetch failure (e.g. the cloud briefly down at boot) retries on the next
// poll instead of leaving the card blank until the track changes. A permanently-broken
// URL still stops after COVER_MAX_TRIES so we don't re-hammer the net task (each attempt
// blocks on a TLS fetch) every poll forever. Empty (idle) leaves the last cover bound.
static const uint8_t COVER_MAX_TRIES = 5;   // ~20s of retries at the ~4s poll cadence
static char    cover_last[256] = {0};       // URL currently bound, or the URL we gave up on
static char    cover_try[256]  = {0};       // URL whose failure run we're counting
static uint8_t cover_fails     = 0;         // consecutive failed attempts for cover_try

static void handle_cover(const NowPlaying &np) {
  if (!np_is_playing(np) || np.cover_url[0] == '\0') return;     // idle: keep current cover
  if (strncmp(np.cover_url, cover_last, sizeof(cover_last)) == 0) return;  // already resolved

  if (strncmp(np.cover_url, cover_try, sizeof(cover_try)) != 0) {  // new URL -> reset the fail run
    cpystr(cover_try, np.cover_url, sizeof(cover_try));
    cover_fails = 0;
  }

  uint16_t *px = nullptr, w = 0, h = 0;
  if (fetch_decode_art(np.cover_url, COVER_DISP_MAX, &px, &w, &h)) {
    Serial.printf("[cover] decoded %ux%u (free PSRAM %u)\n", w, h, (unsigned)ESP.getFreePsram());
    cpystr(cover_last, np.cover_url, sizeof(cover_last));     // latch only on success
    send_cover_msg(px, w, h, true);
  } else if (++cover_fails >= COVER_MAX_TRIES) {
    cpystr(cover_last, np.cover_url, sizeof(cover_last));     // give up: stop re-hammering a dead URL
    Serial.printf("[cover] -> placeholder (gave up after %u tries)\n", cover_fails);
    send_cover_msg(nullptr, 0, 0, false);
  } else {
    Serial.printf("[cover] -> placeholder (try %u/%u, will retry)\n", cover_fails, COVER_MAX_TRIES);
    send_cover_msg(nullptr, 0, 0, false);
  }
}

// --- b2-06 mosaic tile pipeline (net task) -----------------------------------
// net_np retains the last snapshot so tile loads triggered by a between-poll page swipe
// still have recent[] to work from. net_slot_url[] records the cover_url last loaded (or
// attempted) per visible cell — the dedup that bounds the resident set to one page.
static NowPlaying net_np;
static char net_slot_url[MOSAIC_PER_PAGE][256] = {{0}};

// Hand a decoded tile (or a clear/placeholder signal) to the UI task; drop+free on a
// full queue rather than leak (rare — tiles change only on a page swipe).
static void send_tile_msg(uint16_t *buf, uint16_t w, uint16_t h, uint8_t slot, bool ok) {
  TileMsg m = { buf, w, h, slot, ok };
  if (!tile_queue || xQueueSend(tile_queue, &m, pdMS_TO_TICKS(50)) != pdTRUE) {
    if (buf) heap_caps_free(buf);
  }
}

// Reconcile ONE stale cell of the visible page against recent[], then return — so a
// mid-load page swipe (g_mosaic_page changes) preempts on the next call, and the resident
// decoded set never exceeds the visible page (PSRAM flat over a long recent[]). A
// failed/empty slot is recorded too, so we neither re-hammer a broken tile URL nor leave
// a stale cell. Off the UI task (HTTPS + JPEGDEC), like the card cover.
static void service_mosaic() {
  // b2-09: load tiles whenever the mosaic is the SHOWN card (g_show_mosaic, set by the UI task)
  // — that's state idle OR playing + the RECENTLY tab — not just when the server reports idle.
  bool active = g_show_mosaic && net_np.recent_count > 0;
  if (!active) {                              // mosaic not shown -> UI freed the buffers; forget urls
    for (int s = 0; s < MOSAIC_PER_PAGE; s++) net_slot_url[s][0] = '\0';
    return;
  }
  uint8_t page = g_mosaic_page;
  for (int slot = 0; slot < MOSAIC_PER_PAGE; slot++) {
    int idx = page * MOSAIC_PER_PAGE + slot;
    const char *want = (idx < net_np.recent_count) ? net_np.recent[idx].cover_url : "";
    if (strncmp(want, net_slot_url[slot], sizeof(net_slot_url[slot])) == 0) continue;  // current
    cpystr(net_slot_url[slot], want, sizeof(net_slot_url[slot]));   // attempt once (win or fail)
    if (want[0] == '\0') { send_tile_msg(nullptr, 0, 0, slot, false); return; }  // no tile here
    uint16_t *px = nullptr, w = 0, h = 0;
    bool ok = fetch_decode_art(want, TILE_DISP_MAX, &px, &w, &h);
    Serial.printf("[tile] slot %d page %d %s (free PSRAM %u)\n",
                  slot, page + 1, ok ? "decoded" : "-> placeholder", (unsigned)ESP.getFreePsram());
    send_tile_msg(ok ? px : nullptr, w, h, slot, ok);
    return;  // one cell per call -> cooperative; a swipe preempts the rest
  }
}

// --- b2-07 album fetch (net task) --------------------------------------------
// On-demand GET /album/{id} when the UI taps a cover/tile (album_req_queue). Parses into a
// static Album, hands it to the UI (album_queue), then fetches the header art (album_cover_queue
// — reuses the cover pipeline). net_album is static (~3 KB) so it stays off the net-task stack
// alongside HTTPClient + (heap) JPEGDEC, exactly like net_np.
static Album net_album;

// Hand the album header art (or a placeholder signal) to the UI task; drop+free on a full
// queue rather than leak (rare — album opens are user-driven).
static void send_album_cover_msg(uint16_t *buf, uint16_t w, uint16_t h, bool ok) {
  CoverMsg m = { buf, w, h, ok };
  if (!album_cover_queue || xQueueSend(album_cover_queue, &m, pdMS_TO_TICKS(50)) != pdTRUE) {
    if (buf) heap_caps_free(buf);
  }
}

static void fetch_album(const char *id) {
#if DERISK_NOFETCH
  // Synthetic tracklist so tapping a tile exercises the album screen's repaint + header
  // art bind (another PSRAM write) with no network. Header art reuses fetch_decode_art.
  memset(&net_album, 0, sizeof net_album);
  cpystr(net_album.id, id, sizeof net_album.id);
  cpystr(net_album.title,  "De-Risk Album",     sizeof net_album.title);
  cpystr(net_album.artist, "PSRAM Contention",  sizeof net_album.artist);
  cpystr(net_album.cover_url, "derisk://albumcover", sizeof net_album.cover_url);
  net_album.track_count = 8;
  for (int i = 0; i < 8; i++) {
    net_album.tracks[i].number = (uint16_t)(i + 1);
    snprintf(net_album.tracks[i].title, sizeof net_album.tracks[i].title, "Track %d", i + 1);
    net_album.tracks[i].heard = (i % 3 == 0);
  }
  net_album.ok = true;
  if (album_queue) xQueueOverwrite(album_queue, &net_album);
  uint16_t *px = nullptr, w = 0, h = 0;
  if (fetch_decode_art(net_album.cover_url, ALBUM_COVER_MAX, &px, &w, &h))
    send_album_cover_msg(px, w, h, true);
  else
    send_album_cover_msg(nullptr, 0, 0, false);
  return;
#else
  String body;
  int code = http_get(String(BASE_URL) + "/album/" + id, true, body);

  memset(&net_album, 0, sizeof(net_album));
  cpystr(net_album.id, id, sizeof(net_album.id));

  if (code != 200) {
    Serial.printf("[album] GET /album/%s -> %d (miss)\n", id, code);
    if (album_queue) xQueueOverwrite(album_queue, &net_album);   // ok=false -> "Tracklist unavailable"
    send_album_cover_msg(nullptr, 0, 0, false);
    return;
  }
  JsonDocument doc;
  DeserializationError err = deserializeJson(doc, body);
  if (err) {
    Serial.printf("[album] /album/%s JSON parse error: %s\n", id, err.c_str());
    if (album_queue) xQueueOverwrite(album_queue, &net_album);
    send_album_cover_msg(nullptr, 0, 0, false);
    return;
  }

  // Miss shape is a 200 with title/artist/cover_url=null and tracks:[] — the `| ""` defaults
  // map null cleanly, and track_count==0 below flags it as unavailable.
  cpystr(net_album.title,     doc["title"]     | "", sizeof(net_album.title));
  cpystr(net_album.artist,    doc["artist"]    | "", sizeof(net_album.artist));
  cpystr(net_album.cover_url, doc["cover_url"] | "", sizeof(net_album.cover_url));
  net_album.track_count = 0;
  for (JsonObjectConst t : doc["tracks"].as<JsonArrayConst>()) {
    if (net_album.track_count >= ALBUM_TRACKS_MAX) {
      Serial.printf("[album] tracklist > %d, truncated\n", ALBUM_TRACKS_MAX);
      break;
    }
    AlbumTrack &at = net_album.tracks[net_album.track_count++];
    at.number = (uint16_t)(t["number"] | 0);
    cpystr(at.title, t["title"] | "", sizeof(at.title));
    at.heard = t["heard"] | false;
  }
  net_album.ok = net_album.track_count > 0;
  Serial.printf("[album] /album/%s -> \"%s\" by \"%s\", %u tracks (free PSRAM %u)\n",
                id, net_album.title, net_album.artist, net_album.track_count,
                (unsigned)ESP.getFreePsram());
  if (album_queue) xQueueOverwrite(album_queue, &net_album);

  // Header art (small thumbnail; reuses the card-cover pipeline). Null cover_url / fetch
  // failure -> placeholder, never blocks the tracklist (already on its way to the UI).
  uint16_t *px = nullptr, w = 0, h = 0;
  if (net_album.cover_url[0] && fetch_decode_art(net_album.cover_url, ALBUM_COVER_MAX, &px, &w, &h))
    send_album_cover_msg(px, w, h, true);
  else
    send_album_cover_msg(nullptr, 0, 0, false);
#endif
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

  // Parse straight into net_np (the retained snapshot service_mosaic reads between polls).
  // It's a global, not a stack local — recent[NP_RECENT_MAX] is ~7 KB, too big to sit on
  // the net stack alongside HTTPClient + (heap) JPEGDEC.
  parse_nowplaying(doc, net_np);
  net_np.received_ms = millis();   // local receipt clock — b2-05 interpolates from this

  if (np_is_playing(net_np)) {
    Serial.printf("[net] state:\"%s\" title:\"%s\" artist:\"%s\" pos:%.1f/%.1fs lyrics:%d recent:%u\n",
                  net_np.state, net_np.title, net_np.artist,
                  net_np.has_position ? net_np.position_s : -1.0f,
                  net_np.has_duration ? net_np.duration_s : -1.0f,
                  net_np.lyrics_available, net_np.recent_count);
  } else {
    Serial.printf("[net] state:\"%s\" recent:%u\n", net_np.state, net_np.recent_count);
  }

  // Latest-wins handoff to the UI task: a 1-deep queue we overwrite, so the UI
  // always renders the freshest snapshot and the net task never blocks.
  if (np_queue) xQueueOverwrite(np_queue, &net_np);

  // Then fetch/decode the cover if cover_url changed (slow + blocking — fine here,
  // off the UI task). Text is already on its way to the UI; the cover follows.
  handle_cover(net_np);
}

#if DERISK_NOFETCH
// A synthetic "playing" snapshot with a full recent[] ring (24 tiles -> 3 swipe-able
// pages) so the cover + mosaic pipelines have work and paging is exercised — no WiFi.
static void derisk_build_np() {
  memset(&net_np, 0, sizeof net_np);
  cpystr(net_np.state,     "playing",            sizeof net_np.state);
  cpystr(net_np.title,     "De-Risk Test Track", sizeof net_np.title);
  cpystr(net_np.artist,    "PSRAM Contention",   sizeof net_np.artist);
  cpystr(net_np.album,     "Flicker Probe",      sizeof net_np.album);
  cpystr(net_np.cover_url, "derisk://cover",     sizeof net_np.cover_url);
  net_np.has_duration = true; net_np.duration_s = 210.0f;
  net_np.has_position = true; net_np.position_s = 0.0f;
  net_np.recent_count = NP_RECENT_MAX;
  for (int i = 0; i < NP_RECENT_MAX; i++) {
    snprintf(net_np.recent[i].id, sizeof net_np.recent[i].id, "derisk%02d", i);
    snprintf(net_np.recent[i].cover_url, sizeof net_np.recent[i].cover_url, "derisk://tile/%d", i);
  }
}
// Stand-in for poll_once(): advance position (progress bar moves like reality), re-assert
// the snapshot, run the cover pipeline. No network. service_mosaic() runs unchanged below.
static void derisk_poll() {
  net_np.position_s += POLL_MS / 1000.0f;
  if (net_np.position_s > net_np.duration_s) net_np.position_s = 0.0f;
  net_np.received_ms = millis();
  if (np_queue) xQueueOverwrite(np_queue, &net_np);
  handle_cover(net_np);
}
#endif

static void net_task(void *arg) {
#if DERISK_NOFETCH
  Serial.println("[derisk] NO-FETCH build: WiFi + JPEGDEC OFF, synthesizing RGB565 images");
  derisk_build_np();
#else
  while (!wifi_connect()) vTaskDelay(pdMS_TO_TICKS(3000));
  bool ok = cloud_health();
  Serial.printf("[net] cloud health %s\n", ok ? "OK" : "NOT ok (polling anyway)");
#endif
  for (;;) {
#if DERISK_NOFETCH
    derisk_poll();
#else
    if (!wifi_connect()) { vTaskDelay(pdMS_TO_TICKS(3000)); continue; }
    poll_once();
#endif
    // Between polls, keep the visible mosaic page loaded: service_mosaic reconciles one
    // stale cell per call, so a page swipe fills in within a few hundred ms rather than
    // waiting for the next 4 s poll. Cheap no-op when playing / nothing stale.
    uint32_t t0 = millis();
    while (millis() - t0 < POLL_MS) {
      // On-demand album fetch (b2-07) takes priority over mosaic servicing. Handled BETWEEN
      // polls (never mid-poll), so a tap can't stall the /nowplaying loop — the acceptance
      // criterion. Latest-wins: a rapid re-tap just supersedes the queued id.
      char req_id[24];
      if (album_req_queue && xQueueReceive(album_req_queue, req_id, 0) == pdTRUE) fetch_album(req_id);
      service_mosaic();
      vTaskDelay(pdMS_TO_TICKS(80));
    }
  }
}

// ---------------------------------------------------------------------------
// Pinned UI/LVGL task — owns all drawing (b2-01 task-model foundation).
// b2-02: also drains np_queue and reflects the latest cloud state on the label
// (safe here — this is the only task that calls LVGL).
// ---------------------------------------------------------------------------
// --- UI platform shims (device) — declared in ui_platform.h, used by ui.cpp ---
uint32_t ui_millis() { return millis(); }
void ui_logf(const char *fmt, ...) {
  char b[192]; va_list ap; va_start(ap, fmt); vsnprintf(b, sizeof b, fmt, ap); va_end(ap);
  Serial.print(b);
}
void ui_free(void *p) { heap_caps_free(p); }
size_t ui_free_psram() { return ESP.getFreePsram(); }
void ui_request_album(const char *id) {
  char buf[24]; cpystr(buf, id, sizeof buf);
  if (album_req_queue) xQueueOverwrite(album_req_queue, buf);
}

static void ui_consume_np() {
  static NowPlaying np;  // static: ~3 KB off the task stack
  if (np_queue && xQueueReceive(np_queue, &np, 0) == pdTRUE) {
    render_now_playing(np);
    Serial.printf("[ui] render state=%s title=\"%s\" artist=\"%s\" lyrics=%d (recv@%ums)\n",
                  np.state, np.title, np.artist, np.lyrics_available, (unsigned)np.received_ms);
  }
}


static void ui_consume_cover() {
  CoverMsg m;
  while (cover_queue && xQueueReceive(cover_queue, &m, 0) == pdTRUE) bind_cover(m);
}

// --- b2-07 album-detail consumers (UI task) ----------------------------------
// Bind the album header art. Dropped (and freed) if the screen was closed before the fetch
// landed, so we never bind a live buffer onto a hidden card (which would leak it).
static void ui_consume_album_cover() {
  CoverMsg m;
  while (album_cover_queue && xQueueReceive(album_cover_queue, &m, 0) == pdTRUE) {
    if (!g_album_open) { if (m.buf) heap_caps_free(m.buf); continue; }
    bind_album_cover(m);
  }
}


static void ui_consume_album() {
  static Album a;   // static: ~3 KB off the task stack
  if (album_queue && xQueueReceive(album_queue, &a, 0) == pdTRUE) ui_apply_album(a);
}


static void ui_consume_tiles() {
  TileMsg m;
  while (tile_queue && xQueueReceive(tile_queue, &m, 0) == pdTRUE) ui_apply_tile(m);
}

static void ui_task(void *arg) {
  for (;;) {
    ui_consume_np();
    ui_consume_cover();
    ui_consume_tiles();       // bind any decoded mosaic tiles (b2-06)
    ui_consume_album();       // render a fetched album tracklist (b2-07)
    ui_consume_album_cover(); // bind the album header art (b2-07)
    progress_render(false);   // advance the bar between polls (self-throttled to ~4 Hz)
    recheck_ui_tick();        // b2-13 reflect listening/ear state on the RE-CHECK pill (guarded)
    knob_toast_tick();        // b2-13 v2 show/dismiss the inbound-knob toast (guarded)
    lv_timer_handler();
    // Consume a self-detected swipe (set in lv_touch_read_cb on release) AFTER the indev
    // read, so paging runs outside LVGL's input processing. Only page when the mosaic is
    // the visible card (idle), matching the old gesture handler's guard.
    if (g_swipe_request) {
      int req = g_swipe_request; g_swipe_request = 0;
      if (g_album_open) {
        // On the album screen a horizontal swipe is "back" (the ‹ button is the precise path).
        Serial.printf("[album] swipe %s -> back\n", req > 0 ? "left" : "right");
        close_album();
      } else if (card_idle && !lv_obj_has_flag(card_idle, LV_OBJ_FLAG_HIDDEN)) {
        Serial.printf("[mosaic] swipe %s\n", req > 0 ? "left->next" : "right->prev");
        mosaic_set_page((int)g_mosaic_page + req);
      }
    }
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

  // Panel — direct esp_lcd RGB, double framebuffer (init clears both fbs to black).
  init_panel();

  // Touch — probe first so we know the variant; only drive GT911 if it answers.
  touch_present = probe_touch_i2c();
  if (touch_present) {
    ts.begin();
    ts.setRotation(ROTATION_NORMAL);
#if IO18_INT_PROBE
    probe_io18_after_touch_init();
#endif
  }

  // b2-13 inter-board UART1 (P4: IO17=TX, IO18=RX). ts.begin() above already latched the
  // GT911 address on IO18, so it's free to drive as UART RX now; touch keeps polling I2C.
  Serial1.begin(UART_BAUD, SERIAL_8N1, UART_RX_PIN, UART_TX_PIN);
#if UART_LOOPBACK_TEST
  uart_loopback_test();
#endif

  // LVGL.
  lv_init();
  lv_tick_set_cb(lv_tick_cb);

  // PARTIAL render mode with ONE separate draw buffer (NOT the framebuffer): LVGL renders dirty
  // rectangles here, then lv_flush_cb copies each into the panel fb in chunks. Keeping the draw
  // buffer distinct from the scanout fb is the flicker fix (see init_panel + lv_flush_cb). Full-
  // screen buffer in PSRAM (matches rzeldent) so any single dirty area fits in one pass.
  const size_t fb_bytes = (size_t)TFT_W * TFT_H * 2;
  void *draw_buf = heap_caps_malloc(fb_bytes, MALLOC_CAP_SPIRAM | MALLOC_CAP_8BIT);
  // Flush worker (core 1, above the UI task's prio 2) — must exist before the first flush.
  flush_queue = xQueueCreate(2, sizeof(FlushReq));
  xTaskCreatePinnedToCore(flush_worker, "flush", 4096, NULL, 3, NULL, 1);
  lv_disp = lv_display_create(TFT_W, TFT_H);   // native landscape, rotation 0 (default)
  lv_display_set_flush_cb(lv_disp, lv_flush_cb);
  lv_display_set_buffers(lv_disp, draw_buf, NULL, fb_bytes, LV_DISPLAY_RENDER_MODE_PARTIAL);

  lv_indev_t *indev = lv_indev_create();
  lv_indev_set_type(indev, LV_INDEV_TYPE_POINTER);
  lv_indev_set_read_cb(indev, lv_touch_read_cb);
  // Sample touch fast (~12 ms) so a swipe is tracked finely and the first/last real points
  // used by the self-detected swipe (see lv_touch_read_cb) are crisp; paired with the
  // release-debounce this keeps a drag one continuous press across GT911 dropouts.
  // (The default ~33 ms read period under-samples fast motion.)
  lv_timer_set_period(lv_indev_get_read_timer(indev), 12);

  build_ui();
  show_card(card_idle);   // idle placeholder until the first snapshot arrives

  // Latest-snapshot queue from the net task (core 0) to the UI task (core 1).
  np_queue = xQueueCreate(1, sizeof(NowPlaying));
  // Cover handoff queue (b2-04): small depth — covers change ~once per track. Holds
  // owning buffer pointers, so the UI task must drain it (which frees them).
  cover_queue = xQueueCreate(2, sizeof(CoverMsg));
  // Mosaic tile handoff queue (b2-06): one slot per page is in flight at a time, but a
  // page-fill bursts MOSAIC_PER_PAGE messages — size it to a full page so the net task
  // never has to drop (and thus free) a freshly-decoded tile. Owning pointers: UI drains.
  tile_queue = xQueueCreate(MOSAIC_PER_PAGE, sizeof(TileMsg));
  // b2-07 album detail. The request channel (UI tap -> net fetch) and the two result handoffs
  // (album JSON + header art). All latest-wins depth-1 except the cover (depth 2): only one
  // album is ever open, so a fresh open just supersedes any in-flight one.
  album_req_queue   = xQueueCreate(1, sizeof(char[24]));
  album_queue       = xQueueCreate(1, sizeof(Album));
  album_cover_queue = xQueueCreate(2, sizeof(CoverMsg));

  // Hand drawing to the pinned UI task (core 1); loop() stays idle.
  xTaskCreatePinnedToCore(ui_task, "lvgl", 12288, NULL, 2, NULL, 1);
  // Net task on core 0 — WiFi/HTTP/JSON poll (b2-02) + cover fetch/decode (b2-04) +
  // mosaic tile fetch/decode (b2-06). Stack bumped to 16 KB: the binary fetch + (heap-
  // allocated) JPEGDEC + HTTPClient need more headroom than the b2-02 text-only poll did.
  xTaskCreatePinnedToCore(net_task, "net", 16384, NULL, 1, NULL, 0);
  // b2-13 UART1 link task on core 0 — owns Serial1 (heartbeat out, RECHECK out, inbound decode).
  xTaskCreatePinnedToCore(uart_task, "uart", 4096, NULL, 1, NULL, 0);
  Serial.println("[b2-13] setup done — UI + net + uart tasks running");
}

void loop() {
  vTaskDelay(pdMS_TO_TICKS(1000));
}
