// Board 1 I2S MEMS mic smoke test (INMP441 / SPH0645 assumed).
// Reads the I2S mic on the §9.2 pins, computes RMS + peak-to-peak per window,
// and prints a live VU bar over serial. Tap or speak near the mic -> the bar moves.
//
// §9.2 mic pins:  SCK=38 (bit clock)  WS=39 (word select)  SD=40 (data in)
// Wiring: VDD->3V3, GND->GND, L/R->GND (left channel). NEVER 5V — it's a 3.3V part.
//
// MEMS I2S mics output 24-bit samples left-justified in a 32-bit slot, so we
// take the top 24 bits (>>8). L/R tied low => data on the LEFT channel only.
//
// If RMS reads a flat tiny value that never moves:
//   - check SD on 40, SCK on 38, WS on 39 (easy to swap SCK/WS)
//   - confirm L/R is tied to GND (left). If tied to 3V3, switch ONLY_LEFT->ONLY_RIGHT.
//   - SPH0645 sometimes needs the Philips-standard format too (already used here).

#include <Arduino.h>
#include "driver/i2s.h"
#include <math.h>

#define I2S_SCK 38
#define I2S_WS  39
#define I2S_SD  40
#define I2S_PORT      I2S_NUM_0
#define SAMPLE_RATE   16000
#define FRAME_SAMPLES 512

static int32_t samples[FRAME_SAMPLES];

void setup() {
  Serial.begin(115200);
  delay(400);
  Serial.println();
  Serial.println("[mic_test] init I2S — SCK=38 WS=39 SD=40, 16kHz mono-left, 32b slots");

  i2s_config_t cfg = {
      .mode = (i2s_mode_t)(I2S_MODE_MASTER | I2S_MODE_RX),
      .sample_rate = SAMPLE_RATE,
      .bits_per_sample = I2S_BITS_PER_SAMPLE_32BIT,
      .channel_format = I2S_CHANNEL_FMT_ONLY_LEFT,
      .communication_format = I2S_COMM_FORMAT_STAND_I2S,
      .intr_alloc_flags = ESP_INTR_FLAG_LEVEL1,
      .dma_buf_count = 4,
      .dma_buf_len = FRAME_SAMPLES,
      .use_apll = false,
      .tx_desc_auto_clear = false,
      .fixed_mclk = 0,
  };
  i2s_pin_config_t pin_cfg = {
      .bck_io_num = I2S_SCK,
      .ws_io_num = I2S_WS,
      .data_out_num = I2S_PIN_NO_CHANGE,
      .data_in_num = I2S_SD,
  };

  esp_err_t e1 = i2s_driver_install(I2S_PORT, &cfg, 0, NULL);
  esp_err_t e2 = i2s_set_pin(I2S_PORT, &pin_cfg);
  i2s_zero_dma_buffer(I2S_PORT);
  Serial.printf("[mic_test] driver_install=%d set_pin=%d (0 == OK)\n", e1, e2);
}

void loop() {
  size_t bytes_read = 0;
  if (i2s_read(I2S_PORT, samples, sizeof(samples), &bytes_read, portMAX_DELAY) != ESP_OK) {
    Serial.println("[mic_test] i2s_read error");
    delay(200);
    return;
  }
  int n = bytes_read / sizeof(int32_t);
  if (n == 0) return;

  double sum_sq = 0;
  int32_t lo = INT32_MAX, hi = INT32_MIN;
  for (int i = 0; i < n; i++) {
    int32_t s = samples[i] >> 8;  // 24-bit signed from the 32-bit slot
    if (s < lo) lo = s;
    if (s > hi) hi = s;
    sum_sq += (double)s * (double)s;
  }
  double rms = sqrt(sum_sq / n);
  long pp = (long)hi - (long)lo;

  int bars = (int)(rms / 2000.0);
  if (bars > 40) bars = 40;
  char bar[41];
  for (int i = 0; i < bars; i++) bar[i] = '#';
  bar[bars] = '\0';

  Serial.printf("RMS %9.0f  p-p %10ld  |%s\n", rms, pp, bar);
  delay(60);
}
