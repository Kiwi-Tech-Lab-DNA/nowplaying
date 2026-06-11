import evdev, sys
from evdev import ecodes
import np_display
import nowplaying
# Locate the panel by capability, NOT a hardcoded /dev/input/eventN: on this rig
# the C-Media mic's HID grabs event0 and pushes the touch panel to event1, so a
# fixed path silently logs the wrong device (the exact trap _find_touch_device
# exists to avoid).
d = nowplaying._find_touch_device()
x = y = None
print("logging taps... (tap the button, header strip, or now-playing strip)", flush=True)
for ev in d.read_loop():
    if ev.type == ecodes.EV_ABS:
        if ev.code in (ecodes.ABS_X, ecodes.ABS_MT_POSITION_X): x = ev.value
        elif ev.code in (ecodes.ABS_Y, ecodes.ABS_MT_POSITION_Y): y = ev.value
    elif ev.type == ecodes.EV_KEY and ev.code == ecodes.BTN_TOUCH and ev.value == 1:
        if x is not None and y is not None:
            cx, cy = np_display.panel_to_canvas(x, y)
            print(f"TAP panel=({x},{y}) canvas=({cx},{cy}) "
                  f"button={np_display.in_button(x,y)} "
                  f"tab={np_display.header_tab(x,y)} "
                  f"strip={np_display.in_strip(x,y)}", flush=True)
