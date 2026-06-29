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

// b2-05 progress-bar value resolution ≈ the bar's on-screen pixel width, so the indicator
// only redraws when it visibly advances (keeps RGB-panel flicker minimal — see build_ui).
#define PROG_BAR_STEPS   432

// b2-06 idle mosaic. The cloud's TILE Cloudinary transform serves ~160 px wide (w_160),
// so decoding tiles at TILE_DISP_MAX=160 is a no-op downscale — they arrive pre-sized.
// The mosaic shows ONE page at a time (4x2 landscape); paging re-fills the same widgets, so
// the resident decoded set is bounded to MOSAIC_PER_PAGE buffers no matter how long recent[]
// is — that's how PSRAM stays flat while you swipe a 90-tile history (b2-06 acceptance).
#define TILE_DISP_MAX    160
#define MOSAIC_COLS      4
#define MOSAIC_ROWS      2
#define MOSAIC_PER_PAGE  (MOSAIC_COLS * MOSAIC_ROWS)
#define MOSAIC_MAX_PAGES ((NP_RECENT_MAX + MOSAIC_PER_PAGE - 1) / MOSAIC_PER_PAGE)
#define TILE_PX          150           // on-screen tile side (landscape: 4 across the 800-wide card)

// Net task -> UI task cover handoff. `buf` is a PSRAM RGB565 image the RECEIVER owns
// (frees the prior one on swap); ok=false means "show the placeholder" (fetch/decode
// failed or cover_url was empty).
struct CoverMsg {
  uint16_t *buf;     // w*h RGB565, native byte order; nullptr when !ok
  uint16_t  w, h;
  bool      ok;
};

// b2-06 net-task -> UI-task mosaic tile handoff. Like CoverMsg but carries the grid
// `slot` (0..MOSAIC_PER_PAGE-1) the decoded art belongs to. ok=false (buf=nullptr)
// means "clear this slot to its placeholder" (fetch/decode failed, or the slot has no
// tile on this page). The UI owns buf and frees the prior one bound to that slot.
struct TileMsg {
  uint16_t *buf;     // w*h RGB565; nullptr when !ok
  uint16_t  w, h;
  uint8_t   slot;
  bool      ok;
};

// ---------------------------------------------------------------------------
// ESP32-8048S050C verified pin map (panel is on-board; fixed Sunton pinout).
// ---------------------------------------------------------------------------
#define TFT_W 800
#define TFT_H 480
#define TFT_BL 2  // backlight, active high

// Direct esp_lcd RGB panel handle + its two driver-owned framebuffers (PSRAM).
// num_fbs=2 is the flicker fix: LVGL renders a full frame into the back fb, the RGB
// peripheral scans the front, and draw_bitmap swaps them tear-free at VSYNC
// (CONFIG_LCD_RGB_RESTART_IN_VSYNC=1). No bounce buffer, no software rotation — the
// panel runs in its native 800x480 landscape. Built in setup() (init_panel()).
// data_gpio_nums order mirrors Arduino_GFX's no-bigendian mapping: LSB-first B0..B4,
// G0..G5, R0..R4 — getting this wrong swaps colours, so it's pinned here.
static esp_lcd_panel_handle_t lcd_panel = nullptr;
static void *lcd_fb0 = nullptr, *lcd_fb1 = nullptr;
// Given by the RGB VSYNC ISR; the flush blocks on it so LVGL never renders into the
// framebuffer the panel is still scanning out (the draw_bitmap swap only takes effect at
// the next VSYNC — calling flush_ready before that would race the scanout and tear).
static SemaphoreHandle_t lcd_vsync_sem = nullptr;

static bool IRAM_ATTR lcd_on_vsync(esp_lcd_panel_handle_t panel,
                                   const esp_lcd_rgb_panel_event_data_t *edata, void *ctx) {
  BaseType_t hp_woken = pdFALSE;
  xSemaphoreGiveFromISR(lcd_vsync_sem, &hp_woken);
  return hp_woken == pdTRUE;
}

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
  cfg.num_fbs = 2;                          // <-- double framebuffer: fixes tearing/shear
  // Bounce buffer: streams scanout through fast internal SRAM instead of the RGB peripheral
  // fetching directly from (bandwidth-marginal) octal PSRAM. This is what actually kills the
  // FLICKER — double-fb alone (bounce off) still flickered on the bench (PSRAM-scanout
  // underrun, orthogonal to the contention double-fb fixes). 10 lines divides the 384000-px
  // frame evenly (x48); two buffers ≈ 32 KB SRAM. ponytail: raise if flicker persists, lower
  // if internal RAM gets tight. The shear that bounce-alone caused is suppressed here because
  // double-fb means the scanned (front) buffer is stable + cache-synced by the draw_bitmap swap.
  cfg.bounce_buffer_size_px = TFT_W * 10;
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
  cfg.flags.fb_in_psram = 1;
  // bb_invalidate_cache: invalidates the fb cache lines the bounce fill just read. Start
  // false — with double-fb the front buffer isn't being CPU-written, so the stale-read shear
  // that plagued the single-fb config shouldn't recur. Flip to 1 if shear reappears.
  cfg.flags.bb_invalidate_cache = 0;

  ESP_ERROR_CHECK(esp_lcd_new_rgb_panel(&cfg, &lcd_panel));
  lcd_vsync_sem = xSemaphoreCreateBinary();
  esp_lcd_rgb_panel_event_callbacks_t cbs = {};
  cbs.on_vsync = lcd_on_vsync;
  ESP_ERROR_CHECK(esp_lcd_rgb_panel_register_event_callbacks(lcd_panel, &cbs, nullptr));
  ESP_ERROR_CHECK(esp_lcd_panel_reset(lcd_panel));
  ESP_ERROR_CHECK(esp_lcd_panel_init(lcd_panel));
  ESP_ERROR_CHECK(esp_lcd_rgb_panel_get_frame_buffer(lcd_panel, 2, &lcd_fb0, &lcd_fb1));
  // Clear both buffers so the first frame isn't garbage from PSRAM.
  memset(lcd_fb0, 0, (size_t)TFT_W * TFT_H * 2);
  memset(lcd_fb1, 0, (size_t)TFT_W * TFT_H * 2);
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

// --- b2-13 inter-board link runtime state ------------------------------------
// Set/consumed across the UART task (owns Serial1) and the UI task. The UART task NEVER
// touches LVGL; the UI task NEVER touches Serial1 — they meet only through these volatiles.
static volatile bool     g_recheck_request  = false;  // UI button -> UART task sends a RECHECK frame
static volatile uint32_t g_recheck_optim_ms = 0;      // millis() of the tap; drives the optimistic "LISTENING…"
static volatile uint32_t g_ear_last_ms      = 0;      // millis() of the last inbound HEARTBEAT (0 = never heard)
#define EAR_TIMEOUT_MS    3000    // ~3 missed 1 Hz heartbeats -> the ear (Board 1) is considered down
#define RECHECK_OPTIM_MS  12000   // hold "LISTENING…" this long after a tap (a capture+recognize budget)

// b2-13 v2 knob toast: the UART task records the latest inbound KNOB_EVENT here; the UI task
// renders it (LVGL is single-threaded). g_knob_seq bumps per event so the UI task spots a new
// one even if id/value/flags repeat (same knob turned twice the same way).
static volatile uint32_t g_knob_seq   = 0;
static volatile uint8_t  g_knob_id    = 0;   // 0=mode, 1=bright, 2=gain
static volatile int16_t  g_knob_val   = 0;   // new accumulated level/position from Board 1
static volatile uint8_t  g_knob_flags = 0;   // bit0 = press
#define KNOB_TOAST_MS     1800    // hold the knob toast this long after the last event
#define MODE_LOOK_COUNT   7       // # of looks Board 1's mode knob cycles (6 Keybeat GIFs + Mountain)
                                  // ponytail: mirrors Board 1's preset cycle; a drift only mis-labels, never crashes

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

// Card "screens" — exactly one is visible, chosen by the server-derived state.
// 'playing' carries the track text; 'idle'/'setup' are placeholders (the idle
// mosaic is b2-06, real onboarding is b2-10).
static lv_obj_t *card_playing = nullptr;
static lv_obj_t *card_idle    = nullptr;
static lv_obj_t *card_setup   = nullptr;
static lv_obj_t *lbl_title = nullptr, *lbl_artist = nullptr, *lbl_album = nullptr;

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
static QueueHandle_t  tile_queue = nullptr;              // TileMsg, net task -> UI task

// Mosaic paging. ui_recent_count/ui_page_count are UI-derived from the latest snapshot;
// g_mosaic_page is the visible page, written ONLY by the UI task (swipe / dot tap) and
// read by the net task to know which slots to load. Single-byte volatile = atomic enough
// across cores on this MCU.
static uint8_t          ui_recent_count = 0;
static uint8_t          ui_page_count   = 1;
static NowPlaying       ui_np;                 // UI mirror of the last snapshot (for re-paging between polls)
static volatile uint8_t g_mosaic_page  = 0;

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
static volatile bool  g_album_open   = false;                 // album detail visible? gates the poll's show_card

// b2-09 two-tab header (NOW PLAYING | RECENTLY). The user-chosen view persists while playing —
// like the Pi's np_view — so the ~4 s poll won't yank you off the mosaic. While the mosaic is
// the active card (state idle, OR playing + VIEW_RECENT) g_show_mosaic tells the net task to keep
// the visible page's tiles loaded (service_mosaic), exactly as the idle state did before.
enum { VIEW_NOW = 0, VIEW_RECENT = 1 };
static volatile uint8_t g_user_view   = VIEW_NOW;   // tab selection; honoured only while playing
static volatile bool    g_show_mosaic = false;      // net task: load tiles whenever the mosaic shows
// One header per card it sits on (the cards are separate full-screen panels): [0]=card_playing,
// [1]=card_idle. style_tabs recolors both copies so the highlight stays in sync.
static lv_obj_t *tab_now_cell[2] = {nullptr, nullptr};
static lv_obj_t *tab_rec_cell[2] = {nullptr, nullptr};
static lv_obj_t *tab_now_lbl[2]  = {nullptr, nullptr};
static lv_obj_t *tab_rec_lbl[2]  = {nullptr, nullptr};
static QueueHandle_t  album_req_queue   = nullptr;            // char[24] id, UI task -> net task (overwrite-latest)
static QueueHandle_t  album_queue       = nullptr;            // Album, net task -> UI task (overwrite-latest)
static QueueHandle_t  album_cover_queue = nullptr;            // CoverMsg, net task -> UI task (header art)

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
static volatile int8_t g_swipe_request = 0;            // -1 prev page, +1 next page, 0 none
#define SWIPE_MIN_PX 45                // net horizontal travel (raw px) to count as a page swipe

static uint32_t lv_tick_cb(void) { return millis(); }

// DIRECT render mode, rotation 0: LVGL renders only the dirty areas into one of the two
// driver framebuffers (px_map IS lcd_fb0/lcd_fb1) and keeps both fbs in sync across the
// swap. It may call this once PER dirty rectangle, so only the LAST call per refresh swaps
// — we hand the whole buffer to draw_bitmap (no memcpy: it cache-syncs + re-points the DMA
// descriptors, swapping tear-free at the next VSYNC, CONFIG_LCD_RGB_RESTART_IN_VSYNC).
// DIRECT writes far fewer PSRAM bytes per refresh than FULL (only dirty areas), which is the
// flicker lever being tested here.
static void lv_flush_cb(lv_display_t *disp, const lv_area_t *area, uint8_t *px_map) {
  if (lv_display_flush_is_last(disp)) {
    esp_lcd_panel_draw_bitmap(lcd_panel, 0, 0, TFT_W, TFT_H, px_map);
    // Wait for the VSYNC that performs the swap before telling LVGL the buffer is free: the
    // first take drains any stale give, the second blocks until the next VSYNC. Until then
    // the old front buffer is still on screen — releasing early lets LVGL draw into it mid-
    // scanout (tearing). This pacing is the swap's guard.
    xSemaphoreTake(lcd_vsync_sem, 0);
    xSemaphoreTake(lcd_vsync_sem, portMAX_DELAY);
  }
  lv_display_flush_ready(disp);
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
static void cpystr(char *dst, const char *src, size_t n);   // defined in the net section
static void open_album(const char *id);                     // b2-07 nav -> album detail
static void close_album(void);                              // b2-07 back -> prior card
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
    if (tile_buf[slot]) { heap_caps_free(tile_buf[slot]); tile_buf[slot] = nullptr; }
  }
}

// Jump to page p (clamped). Clears the old page's art so the net task re-fills the cells
// for the new page; refreshes ids + dots immediately so a tap right after the swipe is
// correct even before the art arrives.
static void mosaic_set_page(int p) {
  if (ui_page_count < 1) ui_page_count = 1;
  if (p < 0) p = 0;
  if (p > ui_page_count - 1) p = ui_page_count - 1;
  if ((uint8_t)p == g_mosaic_page) return;
  g_mosaic_page = (uint8_t)p;
  mosaic_clear_images();
  mosaic_apply_page();
  Serial.printf("[mosaic] page -> %d/%d\n", (int)g_mosaic_page + 1, ui_page_count);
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
  Serial.printf("[mosaic] tap slot %d (page %d) -> album id %s\n",
                slot, (int)g_mosaic_page + 1, ui_slot_id[slot]);
  open_album(ui_slot_id[slot]);
}

// Tap the now-playing card cover -> open the current track's album (b2-07). Bound to both
// the decoded cover image and its placeholder square (exactly one is visible at a time).
static void cover_tap_cb(lv_event_t *e) {
  if (g_swipe_request) return;               // a swipe over the cover isn't a tap
  if (ui_track_id[0] == '\0') return;        // nothing playing -> nothing to open
  Serial.printf("[card] cover tap -> album id %s\n", ui_track_id);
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
  if (cur_album_cover_buf) { heap_caps_free(cur_album_cover_buf); cur_album_cover_buf = nullptr; }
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
  Serial.println("[mini] strip tap -> NOW PLAYING");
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
  g_recheck_optim_ms = millis();
  Serial.println("[recheck] button tap -> RECHECK requested");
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
static void recheck_ui_tick() {
  if (!recheck_btn) return;
  uint32_t now = millis();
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
static void knob_toast_tick() {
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
    shown_at = millis();
  }
  if (shown_at && (millis() - shown_at >= KNOB_TOAST_MS)) {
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

static void build_ui() {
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
static void show_card(lv_obj_t *which) {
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
  Serial.println("[tab] NOW PLAYING");
}
static void tab_recent_cb(lv_event_t *e) {
  if (g_swipe_request) return;
  g_user_view = VIEW_RECENT;
  apply_view(ui_np);
  Serial.println("[tab] RECENTLY");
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
  char buf[24];
  cpystr(buf, id, sizeof(buf));
  if (album_req_queue) xQueueOverwrite(album_req_queue, buf);   // latest-wins request to net task
  Serial.printf("[album] open id=%s (loading)\n", id);
}

// Leave album detail (UI task): clear the flag, reclaim the header art, and restore the card
// the live poll wants (g_active_card; falls back to idle before the first snapshot).
static void close_album(void) {
  if (!g_album_open) return;
  g_album_open = false;
  if (album_cover_img) lv_image_set_src(album_cover_img, NULL);
  if (cur_album_cover_buf) { heap_caps_free(cur_album_cover_buf); cur_album_cover_buf = nullptr; }
  show_card(g_active_card ? g_active_card : card_idle);
  Serial.println("[album] back -> prior card");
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

// Fetch + decode one Cloudinary art URL into a PSRAM RGB565 buffer (longest side <=
// max_side). Shared by the card cover (b2-04) and the mosaic tiles (b2-06): same
// f_auto->f_jpg rewrite (JPEGDEC can't read the WebP/AVIF f_auto may serve), the same
// Accept: image/jpeg, and the same SOI sniff guard. Returns true with *px owned by the
// caller (free with heap_caps_free); false => show a placeholder. Logs its own failures.
static bool fetch_decode_art(const char *cover_url, int max_side,
                             uint16_t **px, uint16_t *w, uint16_t *h) {
  *px = nullptr; *w = 0; *h = 0;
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

static void net_task(void *arg) {
  while (!wifi_connect()) vTaskDelay(pdMS_TO_TICKS(3000));
  bool ok = cloud_health();
  Serial.printf("[net] cloud health %s\n", ok ? "OK" : "NOT ok (polling anyway)");
  for (;;) {
    if (!wifi_connect()) { vTaskDelay(pdMS_TO_TICKS(3000)); continue; }
    poll_once();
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
static void ui_consume_np() {
  static NowPlaying np;  // static: ~3 KB off the task stack
  if (np_queue && xQueueReceive(np_queue, &np, 0) == pdTRUE) {
    render_now_playing(np);
    Serial.printf("[ui] render state=%s title=\"%s\" artist=\"%s\" lyrics=%d (recv@%ums)\n",
                  np.state, np.title, np.artist, np.lyrics_available, (unsigned)np.received_ms);
  }
}

// Bind a decoded cover (or fall back to its placeholder), freeing the buffer previously bound
// to *cur so only one image is ever alive per slot. Shared by the now-playing card cover
// (b2-04) and the album-detail header art (b2-07). LVGL-only, so it lives on the UI task. We
// unbind the image BEFORE freeing the old buffer it pointed at.
static void bind_cover(lv_obj_t *img, lv_obj_t *ph, lv_image_dsc_t *dsc,
                       uint16_t **cur, const CoverMsg &m, const char *tag) {
  lv_image_set_src(img, NULL);
  if (*cur) { heap_caps_free(*cur); *cur = nullptr; }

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
    Serial.printf("[ui] %s bound %ux%u (free PSRAM %u)\n",
                  tag, m.w, m.h, (unsigned)ESP.getFreePsram());
  } else {
    lv_obj_add_flag(img, LV_OBJ_FLAG_HIDDEN);
    lv_obj_remove_flag(ph, LV_OBJ_FLAG_HIDDEN);
    Serial.printf("[ui] %s -> placeholder\n", tag);
  }
}

static void ui_consume_cover() {
  CoverMsg m;
  bool got = false;
  while (cover_queue && xQueueReceive(cover_queue, &m, 0) == pdTRUE) {
    bind_cover(cover_img, cover_ph, &cover_dsc, &cur_cover_buf, m, "cover");
    got = true;
  }
  if (got) mini_cover_refresh();   // b2-12 mirror the new binding onto the mini strip's cover
}

// --- b2-07 album-detail consumers (UI task) ----------------------------------
// Bind the album header art. Dropped (and freed) if the screen was closed before the fetch
// landed, so we never bind a live buffer onto a hidden card (which would leak it).
static void ui_consume_album_cover() {
  CoverMsg m;
  while (album_cover_queue && xQueueReceive(album_cover_queue, &m, 0) == pdTRUE) {
    if (!g_album_open) { if (m.buf) heap_caps_free(m.buf); continue; }
    bind_cover(album_cover_img, album_cover_ph, &album_cover_dsc, &cur_album_cover_buf, m, "album-cover");
  }
}

// Render a fetched album: header title/artist, then the tracklist with heard rows highlighted
// (accent background + accent text), auto-scrolled to the first heard track. A miss (ok=false
// / no tracks) shows "Tracklist unavailable". Rows are rebuilt per album (opens are rare), so
// lv_obj_clean frees the previous list. Ignored if the screen was closed before this landed.
static void ui_apply_album(const Album &a) {
  if (!g_album_open) return;
  lv_obj_add_flag(lbl_album_loading, LV_OBJ_FLAG_HIDDEN);
  lv_label_set_text(lbl_album_title,  a.title);
  lv_label_set_text(lbl_album_artist, a.artist);
  lv_obj_clean(album_list);

  if (!a.ok || a.track_count == 0) {                       // miss path (§7 "tracklist fetch fails")
    lv_obj_add_flag(album_list, LV_OBJ_FLAG_HIDDEN);
    lv_obj_remove_flag(lbl_album_unavail, LV_OBJ_FLAG_HIDDEN);
    Serial.printf("[ui] album id=%s -> Tracklist unavailable\n", a.id);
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
  Serial.printf("[ui] album id=%s \"%s\" by \"%s\": %u tracks%s\n",
                a.id, a.title, a.artist, a.track_count, first_heard ? " (heard row shown)" : "");
}

static void ui_consume_album() {
  static Album a;   // static: ~3 KB off the task stack
  if (album_queue && xQueueReceive(album_queue, &a, 0) == pdTRUE) ui_apply_album(a);
}

// Bind one decoded mosaic tile to its grid cell (or clear the cell to its placeholder),
// freeing the buffer previously bound to that slot — so at most MOSAIC_PER_PAGE tiles
// are ever alive. Mirrors ui_apply_cover; LVGL-only, so it runs on the UI task. We unbind
// before freeing the old buffer the image pointed at. A late tile for a slot that's since
// gone blank (page changed, slot no longer in range) still binds harmlessly to the hidden
// cell — the next mosaic_apply_page hides it; its buffer is freed on the next swap/clear.
static void ui_apply_tile(const TileMsg &m) {
  if (m.slot >= MOSAIC_PER_PAGE) { if (m.buf) heap_caps_free(m.buf); return; }
  lv_image_set_src(tile_img[m.slot], NULL);
  if (tile_buf[m.slot]) { heap_caps_free(tile_buf[m.slot]); tile_buf[m.slot] = nullptr; }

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

  // DIRECT render mode with the two driver framebuffers as LVGL's draw buffers: LVGL renders
  // only the dirty areas into the back fb (keeping both fbs in sync across the swap), and the
  // last flush per refresh swaps to it (zero-copy, tear-free at VSYNC — see lv_flush_cb).
  // DIRECT writes far fewer PSRAM bytes/refresh than FULL — testing whether the leftover
  // flicker is PSRAM-scanout contention from FULL's whole-screen redraw.
  const size_t fb_bytes = (size_t)TFT_W * TFT_H * 2;
  lv_disp = lv_display_create(TFT_W, TFT_H);   // native landscape, rotation 0 (default)
  lv_display_set_flush_cb(lv_disp, lv_flush_cb);
  lv_display_set_buffers(lv_disp, lcd_fb0, lcd_fb1, fb_bytes, LV_DISPLAY_RENDER_MODE_DIRECT);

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
