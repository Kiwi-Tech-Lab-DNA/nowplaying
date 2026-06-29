# Build-time patch: enable bb_invalidate_cache in Arduino_GFX's RGB panel driver.
#
# WHY: this Sunton ESP32-8048S050C RGB panel runs the ESP-IDF RGB *bounce buffer*
# (scanout streams through internal SRAM) to kill the whole-screen flicker that every
# PSRAM-framebuffer write otherwise causes. The driver fills that bounce buffer by
# reading the PSRAM framebuffer through the CPU cache. Arduino_GFX hardcodes
# `.bb_invalidate_cache = false`, so the bounce fill reads STALE cache lines whenever
# the CPU has just written new pixels -> intermittent glyph shear / torn partial
# repaints. Flipping it to `true` makes the driver invalidate cache before each bounce
# fill, so scanout always sees fresh pixels. Confirmed on hardware: false = shear,
# true = clean (with flicker still gone).
#
# This edits a file under .pio/libdeps (gitignored, wiped by `pio` clean / pkg update),
# so we re-apply the one-line change on every build. Idempotent; loud if the anchor
# drifts on a GFX version bump. Mirrors Board 1's audio_reactive.h vendoring approach.
import glob
import os

Import("env")  # noqa: F821  (injected by PlatformIO)

PATTERN = os.path.join(
    env.subst("$PROJECT_LIBDEPS_DIR"), "*",  # */ = the env subdir (board2)
    "GFX Library for Arduino", "src", "databus", "Arduino_ESP32RGBPanel.cpp",
)
OLD = ".bb_invalidate_cache = false,"
NEW = ".bb_invalidate_cache = true,"

matched = False
for path in glob.glob(PATTERN):
    matched = True
    with open(path, encoding="utf-8") as fh:
        text = fh.read()
    if OLD in text:
        with open(path, "w", encoding="utf-8") as fh:
            fh.write(text.replace(OLD, NEW))
        print("[patch_gfx_bounce] enabled bb_invalidate_cache:", os.path.relpath(path))
    elif NEW in text:
        print("[patch_gfx_bounce] bb_invalidate_cache already enabled")
    else:
        print("[patch_gfx_bounce] WARNING: anchor not found (GFX version drift?):", path)

if not matched:
    print("[patch_gfx_bounce] WARNING: Arduino_ESP32RGBPanel.cpp not found under libdeps yet")
