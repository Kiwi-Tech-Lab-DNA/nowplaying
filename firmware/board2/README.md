# Board 2 (touch display) — firmware

The 5" touch display of the Now-Playing appliance: a thin HTTPS display/touch
client (`ESP32-8048S050C`). Renders the now-playing card, idle mosaic, album
detail, and setup card; no mic, no recognition. Spec:
[`../../docs/esp32-appliance-design.md` §4.1](../../docs/esp32-appliance-design.md).
Build plan (the issue set): `nowplaying-project/docs/issues/board2/`.

## Current slice: b2-01 — panel/LVGL/touch bring-up ("hello panel")

`src/main.cpp` brings up the on-board ST7262 800×480 RGB panel (Arduino_GFX) +
LVGL 9 + GT911 touch on a pinned UI/LVGL task. The foundation b2-02+ builds on.

### Board / port facts
- **Board:** Sunton `ESP32-8048S050C` = ESP32-S3, **16 MB flash + 8 MB OCTAL PSRAM**,
  5" 800×480 IPS via **ST7262 16-bit RGB parallel**, **GT911** cap touch (all on-board).
- **PSRAM required** (unlike the board1 smoke tests): the 800×480×2 = **768 KB**
  framebuffer + the LVGL draw buffer live in PSRAM → `memory_type = qio_opi`.
- **Port:** the present USB device is a CH343 UART bridge (`1a86:55d3`) → `/dev/ttyACM0`,
  auto-reset works, so `-t upload` needs no buttons. `Serial` rides UART0 →
  `CDC_ON_BOOT=0`. (The board's other USB-C is the S3 native USB-Serial/JTAG; flash via
  that jack instead → set `CDC_ON_BOOT=1`.)

### Pin map (verified ESP32-8048S050C internal pinout)
The panel is on-board, so these are the board's **fixed** pins (not a design-doc map).
Source: `rzeldent/platformio-espressif32-sunton` board JSON.

| Function | Pins |
|---|---|
| RGB control | DE=40, VSYNC=41, HSYNC=39, PCLK=42 |
| RGB data | R0–4 `45,48,47,21,14` · G0–5 `5,6,7,15,16,4` · B0–4 `8,3,46,9,1` |
| Backlight | GPIO 2 (active high) |
| GT911 touch | I2C0 SDA=19, SCL=20, INT=18, RST=38, addr `0x5D` |

> ⚠️ **R/B labelling:** the board JSON calls `8,3,46,9,1` *Red* and `45,48,47,21,14`
> *Blue*; the Arduino_GFX convention (used here) is the reverse. The boot color test
> reveals which is right — see remedies below.

### Build & flash
```bash
pio run -e board2                 # compile only (no hardware needed)
pio run -e board2 -t upload       # build + flash (CH343 jack, auto-reset)
./flash.sh                        # same, picks /dev/ttyACM* automatically
pio device monitor -b 115200      # PSRAM size at boot + touch coords on tap
```
Serial-port permission (same as board1): `/dev/ttyACM0` is `root:uucp`; if `doug`
isn't in `uucp`, `sudo chmod a+rw /dev/ttyACM0` (this session) or
`sudo usermod -aG uucp doug` (durable).

### What you should see (acceptance)
A dark screen with a title, a **TAP ME** button, a status line, and four corner
swatches: **TL=RED · TR=GREEN · BL=BLUE · BR=WHITE**. Tapping the button updates the
status line and logs `[touch] tap #N at (x, y)` to serial. Boot log prints a PSRAM
size consistent with the 8 MB variant.

### Color-test remedies (read the corner swatches)
- **Red ↔ Blue swapped** (TL looks blue): swap the `R0..R4` and `B0..B4` pin groups in
  the `Arduino_ESP32RGBPanel(...)` constructor (`src/main.cpp`).
- **All colors garbled / wrong hue** (byte order): change `draw16bitRGBBitmap` →
  `draw16bitBeRGBBitmap` in `lv_flush_cb`.
- **Screen stays black** (begin ok): check backlight GPIO 2 and that PSRAM is enabled
  (`memory_type = qio_opi`) so the framebuffer can allocate.

### Open hardware items to close on this slice (spec §11)
- Confirm the **8 MB PSRAM** variant (boot log prints the size).
- Confirm **touch coords align** with the LVGL coordinate space (tap lands where you
  touch). Portrait rotation is deferred to the UI slices — bring-up runs **native
  landscape** to minimise variables.
- Confirm **IO17/IO18 are free** for the later `UART1` link to Board 1 (b2-09) — they
  must not be consumed by the RGB driver or double-booked. (Not used by this sketch.)
