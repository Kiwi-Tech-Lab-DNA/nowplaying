// Board 1 cloud-ingest smoke test — the audio-capture -> cloud path, end to end.
//
// Captures a window of room audio off the I2S mic (§9.2 pins), frames it as a
// canonical 16 kHz / mono / S16-LE WAV, multipart-POSTs it to the cloud
// `POST /api/ingest` with the device bearer token, prints the match JSON, then
// reads `GET /api/nowplaying` to show the downstream state. Loops on a cadence
// comfortably under the cloud's 90 s freshness window.
//
// This is the firmware half of the frozen contract proven server-side in the
// handoff. The WAV header below is the EXACT byte layout already verified to
// pass the gate's `mimes:wav` sniff AND return matched:true (host-side, against
// tests/fixtures/today.wav rewrapped with this bare 44-byte header). If you get
// a 422, the WAV bytes drifted from this layout — that is the #1 failure mode.
//
// Build/flash (COM/CH343 jack -> /dev/ttyACM0, auto-reset):
//   cp src/secrets.h.example src/secrets.h    # fill WiFi + token + base URL
//   pio run -e ingest -t upload && pio device monitor
//
// §9.2 mic pins: SCK=38 WS=39 SD=40 (L/R->GND = left). 3V3 only, never 5V.

#include <Arduino.h>
#include <WiFi.h>
#include <HTTPClient.h>
#include "driver/i2s.h"
#include <math.h>
#include "secrets.h"

// ---- mic / capture config ---------------------------------------------------
#define I2S_SCK 38
#define I2S_WS  39
#define I2S_SD  40
#define I2S_PORT        I2S_NUM_0
#define SAMPLE_RATE     16000
#define CAPTURE_SECONDS 10            // 8-18 s per the contract; 10 = recognizer default
#define CADENCE_MS      20000         // re-ingest every ~20 s (well under the 90 s window)

// MEMS mics output 24-bit left-justified in a 32-bit slot. The raw slot is
// full-scale at +/-2^31; mapping straight to int16 (>>16) is unity gain and far
// too quiet for a room. GAIN_SHIFT < 16 applies digital gain (each step -1 = x2).
// Tune on the bench: watch the printed RMS and bump until a normal-volume room
// reads a few thousand without clipping (the "clipped" count staying near 0).
#define GAIN_SHIFT      13            // >>13 == ~8x over unity; tune via printed RMS/clipped

// Skip uploading a silent room (the edge silence gate from the design). If the
// window RMS is below this, we don't spend an ingest. Tune alongside GAIN_SHIFT.
#define RMS_GATE        300.0

static const int    CAPTURE_SAMPLES = SAMPLE_RATE * CAPTURE_SECONDS;
static const size_t PCM_BYTES       = (size_t)CAPTURE_SAMPLES * 2;  // S16 = 2 B/sample

// Multipart framing constants. Boundary is fixed so the preamble length is known.
static const char *BOUNDARY = "----board1ingestBoundary7e3a";

// ---- one PSRAM buffer holding the whole multipart body ----------------------
// layout: [preamble][44-byte WAV header][PCM ...][epilogue]
// We capture PCM straight into its final offset, then fill the header and the
// multipart wrapper around it — one allocation, one POST, no extra copy.
static uint8_t *body = nullptr;
static size_t   preambleLen = 0, epilogueLen = 0, headerOff = 0, pcmOff = 0;

// canonical 44-byte WAV header (RIFF/WAVE/fmt /data, no extra chunks)
static void writeWavHeader(uint8_t *p, uint32_t pcmLen) {
  const uint32_t sr = SAMPLE_RATE, ch = 1, bits = 16;
  const uint32_t byteRate = sr * ch * bits / 8;
  const uint16_t blockAlign = ch * bits / 8;
  auto u32 = [&](size_t o, uint32_t v) { p[o]=v; p[o+1]=v>>8; p[o+2]=v>>16; p[o+3]=v>>24; };
  auto u16 = [&](size_t o, uint16_t v) { p[o]=v; p[o+1]=v>>8; };
  memcpy(p,    "RIFF", 4); u32(4, 36 + pcmLen);
  memcpy(p+8,  "WAVE", 4);
  memcpy(p+12, "fmt ", 4); u32(16, 16); u16(20, 1); u16(22, ch);
  u32(24, sr); u32(28, byteRate); u16(32, blockAlign); u16(34, bits);
  memcpy(p+36, "data", 4); u32(40, pcmLen);
}

static bool allocBody() {
  char preamble[256];
  preambleLen = snprintf(preamble, sizeof(preamble),
      "--%s\r\n"
      "Content-Disposition: form-data; name=\"file\"; filename=\"board1.wav\"\r\n"
      "Content-Type: audio/x-wav\r\n\r\n",
      BOUNDARY);
  char epilogue[64];
  epilogueLen = snprintf(epilogue, sizeof(epilogue), "\r\n--%s--\r\n", BOUNDARY);

  headerOff = preambleLen;
  pcmOff    = preambleLen + 44;
  size_t total = pcmOff + PCM_BYTES + epilogueLen;

  body = (uint8_t *)ps_malloc(total);
  if (!body) body = (uint8_t *)malloc(total);     // fall back to DRAM if no PSRAM
  if (!body) { Serial.printf("[ingest] OOM: need %u bytes\n", (unsigned)total); return false; }

  memcpy(body, preamble, preambleLen);
  memcpy(body + pcmOff + PCM_BYTES, epilogue, epilogueLen);
  Serial.printf("[ingest] body buffer %u B (%s)\n", (unsigned)total,
                heap_caps_get_allocated_size(body) ? "psram/heap" : "heap");
  return true;
}

static void initI2S() {
  i2s_config_t cfg = {
      .mode = (i2s_mode_t)(I2S_MODE_MASTER | I2S_MODE_RX),
      .sample_rate = SAMPLE_RATE,
      .bits_per_sample = I2S_BITS_PER_SAMPLE_32BIT,
      .channel_format = I2S_CHANNEL_FMT_ONLY_LEFT,
      .communication_format = I2S_COMM_FORMAT_STAND_I2S,
      .intr_alloc_flags = ESP_INTR_FLAG_LEVEL1,
      .dma_buf_count = 8,
      .dma_buf_len = 512,
      .use_apll = false,
      .tx_desc_auto_clear = false,
      .fixed_mclk = 0,
  };
  i2s_pin_config_t pins = {
      .bck_io_num = I2S_SCK, .ws_io_num = I2S_WS,
      .data_out_num = I2S_PIN_NO_CHANGE, .data_in_num = I2S_SD,
  };
  i2s_driver_install(I2S_PORT, &cfg, 0, NULL);
  i2s_set_pin(I2S_PORT, &pins);
  i2s_zero_dma_buffer(I2S_PORT);
}

// Capture CAPTURE_SAMPLES into body[pcmOff..], converting 32-bit slots to gained
// S16 LE. Returns the window RMS (of the int16 samples) for the silence gate.
static double captureWindow() {
  static int32_t chunk[512];
  int16_t *out = (int16_t *)(body + pcmOff);
  int got = 0;
  double sumSq = 0; long clipped = 0;
  i2s_zero_dma_buffer(I2S_PORT);   // drop stale DMA so the window is "now"
  while (got < CAPTURE_SAMPLES) {
    size_t nbytes = 0;
    if (i2s_read(I2S_PORT, chunk, sizeof(chunk), &nbytes, portMAX_DELAY) != ESP_OK) continue;
    int n = nbytes / sizeof(int32_t);
    for (int i = 0; i < n && got < CAPTURE_SAMPLES; i++) {
      int32_t s = chunk[i] >> GAIN_SHIFT;
      if (s >  32767) { s =  32767; clipped++; }
      if (s < -32768) { s = -32768; clipped++; }
      out[got++] = (int16_t)s;
      sumSq += (double)s * (double)s;
    }
  }
  double rms = sqrt(sumSq / CAPTURE_SAMPLES);
  Serial.printf("[ingest] captured %d samples  RMS %.0f  clipped %ld\n",
                got, rms, clipped);
  return rms;
}

static void postIngest() {
  writeWavHeader(body + headerOff, PCM_BYTES);
  size_t total = pcmOff + PCM_BYTES + epilogueLen;

  HTTPClient http;
  http.begin(String(BASE_URL) + "/ingest");
  http.addHeader("Authorization", String("Bearer ") + DEVICE_TOKEN);
  http.addHeader("Content-Type", String("multipart/form-data; boundary=") + BOUNDARY);
  http.setTimeout(15000);
  int code = http.POST(body, total);
  Serial.printf("[ingest] POST /ingest -> %d\n", code);
  if (code > 0) Serial.printf("[ingest]   %s\n", http.getString().c_str());
  else Serial.printf("[ingest]   error: %s\n", http.errorToString(code).c_str());
  http.end();
}

static void getNowPlaying() {
  HTTPClient http;
  http.begin(String(BASE_URL) + "/nowplaying");
  http.addHeader("Authorization", String("Bearer ") + DEVICE_TOKEN);
  http.setTimeout(8000);
  int code = http.GET();
  Serial.printf("[ingest] GET /nowplaying -> %d\n", code);
  if (code > 0) Serial.printf("[ingest]   %s\n", http.getString().c_str());
  http.end();
}

void setup() {
  Serial.begin(115200);
  delay(400);
  Serial.println("\n[ingest] Board 1 cloud-ingest smoke test");
  Serial.printf("[ingest] gate %s  window %ds  cadence %dms\n",
                BASE_URL, CAPTURE_SECONDS, CADENCE_MS);

  if (!allocBody()) { Serial.println("[ingest] halted (no buffer)"); while (true) delay(1000); }
  initI2S();

  WiFi.mode(WIFI_STA);
  WiFi.begin(WIFI_SSID, WIFI_PASSWORD);
  Serial.printf("[ingest] WiFi -> %s", WIFI_SSID);
  uint32_t t0 = millis();
  while (WiFi.status() != WL_CONNECTED && millis() - t0 < 30000) { delay(400); Serial.print("."); }
  Serial.println();
  if (WiFi.status() != WL_CONNECTED) { Serial.println("[ingest] WiFi FAILED"); return; }
  Serial.printf("[ingest] WiFi up, ip %s\n", WiFi.localIP().toString().c_str());

  // health probe (no auth) — proves the gate is reachable before we ingest
  HTTPClient http;
  http.begin(String(BASE_URL) + "/health");
  int code = http.GET();
  Serial.printf("[ingest] GET /health -> %d  %s\n", code,
                code > 0 ? http.getString().c_str() : http.errorToString(code).c_str());
  http.end();
}

void loop() {
  if (WiFi.status() != WL_CONNECTED) { Serial.println("[ingest] WiFi down, waiting"); delay(2000); return; }

  // reachability probe each cycle: our IP + the no-auth /health (isolates a
  // connectivity failure from an ingest/POST-specific one). NOTE: if this prints
  // "connection refused"/timeout while a local `curl` to the gate works, check
  // the CLOUD HOST's firewall — `ufw` default-denies inbound (open it with
  // `sudo ufw allow from <lan>/24 to any port 8000 proto tcp`). That was the
  // one real blocker during bring-up; the WAV/POST path itself was fine.
  {
    HTTPClient http;
    http.begin(String(BASE_URL) + "/health");
    http.setTimeout(8000);
    int code = http.GET();
    Serial.printf("[ingest] ip %s  GET /health -> %d  %s\n",
                  WiFi.localIP().toString().c_str(), code,
                  code > 0 ? http.getString().c_str() : http.errorToString(code).c_str());
    http.end();
  }

  double rms = captureWindow();
  if (rms < RMS_GATE) {
    Serial.printf("[ingest] room below gate (RMS %.0f < %.0f) — skipping ingest\n", rms, RMS_GATE);
  } else {
    postIngest();
    delay(2000);          // let the metadata worker land before reading state
    getNowPlaying();
  }
  delay(CADENCE_MS);
}
