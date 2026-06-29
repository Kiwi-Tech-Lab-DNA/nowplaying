# Board 2 UI simulator (desktop SDL)

Run the Board 2 LVGL UI in an **800×480 desktop window** so the look/layout can be
iterated **without flashing the board**. LVGL is pinned to **v9.5.0** to match the
firmware (`../platformio.ini`); keep `lv_conf.h` here in sync with the firmware's LVGL
build flags so the sim renders like the device.

## Build & run

```sh
cmake -S . -B build        # one-time; fetches lvgl v9.5.0
cmake --build build -j
./build/sim                 # mouse = touch; close the window to quit
```

Fast iterate: edit → `cmake --build build -j` (seconds) → rerun. For auto rebuild+run
on save: `ls *.c *.h | entr -r sh -c 'cmake --build build -j && ./build/sim'`.

## What it does NOT do

The desktop renderer paints via SDL/GPU, so it **cannot reproduce the panel's hardware
flicker** (an RGB-DMA/PSRAM scanout artifact on the real ESP32 panel). Use the sim for
the *look*; the flicker stays a hardware test on the board.

## What it runs

```sh
./build/sim          # OUR UI — build_ui() + a canned "playing" snapshot
./build/sim demo     # lv_demo_music() — the LVGL reference, for comparison
```

The UI lives in the shared `../src/ui.{h,cpp}` (LVGL-only, hardware behind the 5-call
`../src/ui_platform.h` shim) which BOTH this sim and the device firmware compile. Edit
`ui.cpp`, rerun `./run.sh`, see it — no flashing. The device wiring (WiFi/HTTP/JPEG/touch/
UART/FreeRTOS) stays in `../src/main.cpp`.

## Real cloud data (backend.cpp)

`backend.cpp` is a desktop data backend that mirrors the device's `net_task`: it polls the
real cloud (libcurl), decodes cover/tile JPEGs (stb_image → RGB565), and feeds the SAME
shared UI (`render_now_playing`/`bind_cover`/`ui_apply_tile`/`ui_apply_album`). So the sim
renders live now-playing, real mosaic art, and real tracklists — no canned data.

- Endpoint + auth come from `../src/secrets.h` (`BASE_URL`, `DEVICE_TOKEN`). Override without
  touching secrets: `NP_BASE_URL=http://localhost:8000/api NP_TOKEN=... ./build/sim`.
- Needs the local cloud running (`php artisan serve` + queue worker in `../../../nowplaying-cloud`).
- `stb_image.h` + `json.hpp` are auto-downloaded to `third_party/` on first `cmake` (gitignored).
- Same token as the boards ⇒ same Device tenant ⇒ the sim sees the same now-playing/mosaic.

## Requirements

`cmake`, a C/C++ toolchain, and SDL2 dev (`sdl2`). Network on first configure (FetchContent).
