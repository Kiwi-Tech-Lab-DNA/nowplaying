import evdev, sys
from evdev import ecodes
import np_display
d = evdev.InputDevice("/dev/input/event0")
x = y = None
print("logging taps... (tap the RE-CHECK button)", flush=True)
for ev in d.read_loop():
    if ev.type == ecodes.EV_ABS:
        if ev.code in (ecodes.ABS_X, ecodes.ABS_MT_POSITION_X): x = ev.value
        elif ev.code in (ecodes.ABS_Y, ecodes.ABS_MT_POSITION_Y): y = ev.value
    elif ev.type == ecodes.EV_KEY and ev.code == ecodes.BTN_TOUCH and ev.value == 1:
        if x is not None and y is not None:
            cx, cy = np_display.panel_to_canvas(x, y)
            print(f"TAP panel=({x},{y}) canvas=({cx},{cy}) in_button={np_display.in_button(x,y)}", flush=True)
