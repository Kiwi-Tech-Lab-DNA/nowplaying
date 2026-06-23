// Board 1 Seesaw rotary-encoder (knob) smoke test.
// I2C-scans the bus on the §9.2 knob pins, attaches any Adafruit #5880 encoders
// at the expected addresses, and streams turn/press events over serial.
//
// §9.2 I2C: SDA=47, SCL=48. Knobs: mode 0x37 / bright 0x36 / gain 0x38 (chained).
// A single fresh #5880 defaults to 0x36 — perfect for the first one-encoder test.
// Wire (STEMMA QT): black=GND, red=3V3 (NOT 5V), blue=SDA(47), yellow=SCL(48).
//
// If the scan finds NOTHING:
//   - check power (red on 3V3, black on GND) and that SDA=47 / SCL=48 aren't swapped
//   - a dead daisy-chain link hides every encoder past the break
// If it finds a device but begin() fails: address jumper / not actually a seesaw.

#include <Arduino.h>
#include <Wire.h>
#include "Adafruit_seesaw.h"

#define I2C_SDA   47
#define I2C_SCL   48
#define SS_SWITCH 24   // seesaw pin of the encoder's push switch

static const uint8_t CANDIDATE_ADDRS[] = {0x36, 0x37, 0x38};
static const char    *KNOB_NAME[]      = {"bright", "mode", "gain"}; // by address order

static Adafruit_seesaw enc[3];
static uint8_t  enc_addr[3];
static const char *enc_name[3];
static int32_t  last_pos[3];
static bool     was_pressed[3];
static int      n_found = 0;

static void i2c_scan() {
  Serial.println("[knob_test] I2C scan (SDA=47 SCL=48):");
  int count = 0;
  for (uint8_t a = 0x08; a < 0x78; a++) {
    Wire.beginTransmission(a);
    if (Wire.endTransmission() == 0) {
      Serial.printf("  device @ 0x%02X\n", a);
      count++;
    }
  }
  if (count == 0) Serial.println("  (none — check power / SDA-SCL / chain)");
}

static void attach_all() {
  n_found = 0;
  for (uint8_t i = 0; i < sizeof(CANDIDATE_ADDRS); i++) {
    uint8_t addr = CANDIDATE_ADDRS[i];
    if (enc[n_found].begin(addr)) {
      uint32_t ver = enc[n_found].getVersion();
      Serial.printf("[knob_test] seesaw @ 0x%02X (%s) — product %u\n",
                    addr, KNOB_NAME[i], (unsigned)(ver >> 16));
      enc[n_found].pinMode(SS_SWITCH, INPUT_PULLUP);
      enc_addr[n_found]   = addr;
      enc_name[n_found]   = KNOB_NAME[i];
      last_pos[n_found]   = enc[n_found].getEncoderPosition();
      was_pressed[n_found] = false;
      n_found++;
    }
  }
}

void setup() {
  Serial.begin(115200);
  delay(500);
  Serial.println("\n[knob_test] boot");
  Wire.begin(I2C_SDA, I2C_SCL);
  Wire.setClock(100000);
  i2c_scan();
  attach_all();
  Serial.printf("[knob_test] %d encoder(s) ready — turn and press them.\n", n_found);
}

void loop() {
  if (n_found == 0) {        // keep retrying until something is plugged in
    delay(1000);
    i2c_scan();
    attach_all();
    return;
  }
  for (int i = 0; i < n_found; i++) {
    int32_t pos = enc[i].getEncoderPosition();
    bool pressed = !enc[i].digitalRead(SS_SWITCH);  // INPUT_PULLUP: pressed == LOW
    if (pos != last_pos[i]) {
      Serial.printf("0x%02X %-6s  turn -> pos=%ld (%+ld)\n",
                    enc_addr[i], enc_name[i], (long)pos, (long)(pos - last_pos[i]));
      last_pos[i] = pos;
    }
    if (pressed && !was_pressed[i]) {
      Serial.printf("0x%02X %-6s  PRESS\n", enc_addr[i], enc_name[i]);
    }
    was_pressed[i] = pressed;
  }
  delay(20);
}
