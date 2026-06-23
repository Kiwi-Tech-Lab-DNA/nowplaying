// Board 1 HUB75 64x32 panel smoke test.
// Proves the locked §9.2 wiring: color channels, row addressing, orientation.
// Cycles through patterns that make wiring faults obvious:
//   1. full-screen R, G, B, white  -> any dead channel/row shows here
//   2. corner dots + 1px border    -> confirms extent + orientation
//   3. raster-sweep single pixel   -> any dead pixel / address fault shows here
//   4. hue gradient                -> confirms smooth color + bit depth
//
// If colors are wrong or columns look torn -> flip mxconfig.clkphase.
// If the panel stays BLACK with begin() ok -> the panel may need an explicit
//   driver chip: uncomment the FM6126A line (common on "no-name" 64x32 panels).
// If you see sparkle/ghosting at 3.3V -> the 74HCT245 buffer is needed (design §9.2).

#include <ESP32-HUB75-MatrixPanel-I2S-DMA.h>

#define PANEL_W 64
#define PANEL_H 32
#define PANEL_CHAIN 1

MatrixPanel_I2S_DMA *display = nullptr;

void setup() {
  Serial.begin(115200);
  delay(400);
  Serial.println();
  Serial.println("[panel_test] boot — ESP32-S3-N16R8, HUB75 64x32, §9.2 pins");

  // §9.2 LOCKED pin map. Order: r1,g1,b1,r2,g2,b2,a,b,c,d,e,lat,oe,clk
  HUB75_I2S_CFG::i2s_pins pins = {
      4,   // R1
      5,   // G1
      6,   // B1
      7,   // R2
      15,  // G2
      16,  // B2
      8,   // A
      9,   // B
      10,  // C
      11,  // D
      -1,  // E  (64x32 = 1/16 scan, unconnected)
      13,  // LAT / STB
      14,  // OE
      21   // CLK
  };

  HUB75_I2S_CFG mxconfig(PANEL_W, PANEL_H, PANEL_CHAIN, pins);
  mxconfig.clkphase = false;  // try false first; flip to true if columns are shifted/torn
  // mxconfig.driver = HUB75_I2S_CFG::FM6126A;  // <- uncomment if the panel stays black

  display = new MatrixPanel_I2S_DMA(mxconfig);
  if (!display->begin()) {
    Serial.println("[panel_test] display->begin() FAILED (DMA alloc?)");
  } else {
    Serial.println("[panel_test] display->begin() ok");
  }
  display->setBrightness8(120);  // 0..255; keep modest at 3.3V direct-drive
  display->clearScreen();
}

static uint16_t hue565(uint8_t h) {
  // crude HSV->565 (S=V=max) for the gradient pattern
  uint8_t r, g, b, region = h / 43, rem = (h - region * 43) * 6;
  uint8_t q = 255 - rem, t = rem;
  switch (region) {
    case 0: r = 255; g = t;   b = 0;   break;
    case 1: r = q;   g = 255; b = 0;   break;
    case 2: r = 0;   g = 255; b = t;   break;
    case 3: r = 0;   g = q;   b = 255; break;
    case 4: r = t;   g = 0;   b = 255; break;
    default:r = 255; g = 0;   b = q;   break;
  }
  return display->color565(r, g, b);
}

void loop() {
  static uint32_t phase = 0;
  uint8_t step = (phase / 1) % 7;  // advance one sub-pattern per loop tick

  switch (step) {
    case 0: display->fillScreen(display->color565(255, 0, 0)); Serial.println("RED");   break;
    case 1: display->fillScreen(display->color565(0, 255, 0)); Serial.println("GREEN"); break;
    case 2: display->fillScreen(display->color565(0, 0, 255)); Serial.println("BLUE");  break;
    case 3: display->fillScreen(display->color565(255,255,255)); Serial.println("WHITE"); break;
    case 4: {  // corners + border, to confirm extent + orientation
      display->clearScreen();
      display->drawRect(0, 0, PANEL_W, PANEL_H, display->color565(40, 40, 40));
      display->fillRect(0, 0, 3, 3, display->color565(255, 0, 0));            // TL red
      display->fillRect(PANEL_W - 3, 0, 3, 3, display->color565(0, 255, 0));  // TR green
      display->fillRect(0, PANEL_H - 3, 3, 3, display->color565(0, 0, 255));  // BL blue
      display->fillRect(PANEL_W - 3, PANEL_H - 3, 3, 3, display->color565(255,255,0)); // BR yellow
      display->setTextColor(display->color565(255,255,255));
      display->setCursor(8, 12);
      display->print("64x32");
      Serial.println("CORNERS (TL=R TR=G BL=B BR=Y)");
      break;
    }
    case 5: {  // raster sweep — one moving pixel covers every LED over the dwell
      display->clearScreen();
      for (int y = 0; y < PANEL_H; y++) {
        for (int x = 0; x < PANEL_W; x++) {
          display->drawPixel(x, y, display->color565(255, 255, 255));
          if ((x % 8) == 0) delay(1);
        }
      }
      Serial.println("RASTER sweep (look for any dead pixel/row)");
      break;
    }
    default: {  // hue gradient across width
      for (int x = 0; x < PANEL_W; x++) {
        uint16_t c = hue565((x * 255) / PANEL_W);
        display->drawFastVLine(x, 0, PANEL_H, c);
      }
      Serial.println("HUE gradient");
      break;
    }
  }

  phase++;
  delay(900);
}
