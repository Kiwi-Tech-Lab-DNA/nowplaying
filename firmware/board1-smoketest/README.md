# Board 1 bench bring-up — HUB75 panel + I2S mic smoke tests

Throwaway PlatformIO sketches to prove the **Board 1 (ESP32-S3-N16R8)** wiring
before flashing the real WLED-MM firmware. Pins are the locked
[`docs/esp32-appliance-design.md` §9.2](../../docs/esp32-appliance-design.md) map
(clear of the octal-PSRAM pins 33–37).

## Board / port facts (confirmed this bring-up)
- **Board:** ESP32-S3-N16R8 (16 MB flash + 8 MB **octal** PSRAM → GPIO 33–37 dead).
- **Port:** the board's **"USB"** jack = the S3 built-in **USB-Serial/JTAG**
  (`lsusb` → `303a:4001`), enumerates as `/dev/ttyACM0`. One cable does flash + logs.
  - `Serial` therefore rides HWCDC: `-DARDUINO_USB_MODE=1 -DARDUINO_USB_CDC_ON_BOOT=1`.
  - The board's **"COM"** jack is the UART-bridge chip (→ UART0, would be
    `/dev/ttyUSB0`). Fallback only; needs different Serial flags.
- **PSRAM:** intentionally **off** in these smoke tests (fewer boot variables). The
  real WLED-MM build enables `qio_opi`.

## Pins (§9.2)
HUB75 (locked): `R1=4 G1=5 B1=6 R2=7 G2=15 B2=16 A=8 B=9 C=10 D=11 E=n/c LAT=13 OE=14 CLK=21`
I2S mic: `SCK=38 WS=39 SD=40` (VDD→3V3, GND→GND, L/R→GND = left).

## Build & flash
```bash
pio run -e panel -t upload   # HUB75 test pattern  → watch the panel
pio run -e mic   -t upload   # I2S mic RMS         → tap/speak, watch serial
pio device monitor -b 115200 # serial @ /dev/ttyACM0
```

### Serial-port permission
`/dev/ttyACM0` is `root:uucp` and `doug` isn't in `uucp`. Two one-time fixes:
```bash
sudo usermod -aG uucp doug        # durable — applies after next login
sudo chmod a+rw /dev/ttyACM0      # this session — resets on replug
```

## What each test shows
- **panel_test** cycles: full R/G/B/white → corner dots (TL=R TR=G BL=B BR=Y) +
  `64x32` text → a raster pixel sweep → a hue gradient. Reveals dead channels,
  rows, pixels, and orientation.
- **mic_test** prints `RMS / peak-to-peak / VU bar` per 512-sample window. Tap or
  speak near the mic → the bar moves.

## Troubleshooting (from the handoff)
- **Panel black** but `begin() ok` → uncomment `mxconfig.driver = FM6126A` in
  `panel_test.cpp` (common on no-name 64×32 panels).
- **Columns torn / shifted** → flip `mxconfig.clkphase`.
- **Sparkle / ghosting** at 3.3 V → add the 74HCT245 buffer (design §9.2 / BOM).
- **Mic flat / no movement** → check SD=40/SCK=38/WS=39 (easy to swap SCK↔WS);
  confirm L/R→GND (left); if L/R→3V3, switch `ONLY_LEFT`→`ONLY_RIGHT`.
- **Port "doesn't exist" / vanished** → the S3 USB-Serial/JTAG re-enumerates on
  reset; replug and re-check `ls /dev/ttyACM*`. Persistent trouble → use the "COM"
  jack and flip the Serial flags.
