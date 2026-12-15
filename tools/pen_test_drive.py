"""Driven by tools/addon_test.sh. Virtual mouse/keyboard against the hidden GNOME: pen on, draw, Esc, wheel press, right-click."""
import time
import gi
gi.require_version("Gio", "2.0")
from gi.repository import Gio, GLib

bus = Gio.bus_get_sync(Gio.BusType.SESSION)

def call(dest, path, iface, method, args=None, sig=None):
    r = bus.call_sync(dest, path, iface, method, args, GLib.VariantType(sig) if sig else None,
                      Gio.DBusCallFlags.NONE, 5000, None)
    return r.unpack() if r else None

def pen(kind):
    return call("org.gnome.Shell", "/org/local/ZoomMeetings", "org.local.ZoomMeetings", "Pen",
                GLib.Variant("(s)", (kind,)), "(s)")[0]

s = call("org.gnome.Mutter.RemoteDesktop", "/org/gnome/Mutter/RemoteDesktop",
         "org.gnome.Mutter.RemoteDesktop", "CreateSession", None, "(o)")[0]
RD = "org.gnome.Mutter.RemoteDesktop.Session"
rd = lambda m, args=None: call("org.gnome.Mutter.RemoteDesktop", s, RD, m, args)
rd("Start")
rel = lambda dx, dy: rd("NotifyPointerMotionRelative", GLib.Variant("(dd)", (dx, dy)))
btn = lambda b, down: rd("NotifyPointerButton", GLib.Variant("(ib)", (b, down)))
key = lambda k, down: rd("NotifyKeyboardKeysym", GLib.Variant("(ub)", (k, down)))
LEFT, RIGHT, MIDDLE, ESC = 272, 273, 274, 0xFF1B
nap = lambda t=0.5: (time.sleep(t), GLib.MainContext.default().iteration(False))

print("1 pen on:                 ", pen("red"))
rel(300, 300); nap(0.2)
btn(LEFT, True)
for _ in range(10):
    rel(30, 8); nap(0.05)
btn(LEFT, False); nap()
print("2 after drawing a stroke:  on =", repr(pen("state")), "(should still be red)")
axis = lambda a, steps: rd("NotifyPointerAxisDiscrete", GLib.Variant("(ui)", (a, steps)))
axis(1, 1); nap()                          # wheel tilt: leaves the ink and the pen alone
axis(0, 1); nap()                          # scroll down: wipes the ink, pen stays on
print("2b after tilt + scroll:    on =", repr(pen("state")), "(should still be red)")
print("2c switch to highlighter: ", pen("yellow"))
btn(LEFT, True)
for _ in range(6):
    rel(-20, 15); nap(0.05)
btn(LEFT, False); nap()
print("2d back to red:           ", pen("red"))
nap(0.6)                                  # past the 0.4 s 'key still held' guard
key(ESC, True); key(ESC, False); nap()
print("3 after Esc:               on =", repr(pen("state")), "(empty = off)")
print("4 highlighter on:         ", pen("yellow")); nap(0.6)
btn(MIDDLE, True); btn(MIDDLE, False); nap()
print("5 after pressing wheel:    on =", repr(pen("state")))
print("6 pen on:                 ", pen("red")); nap(0.6)
btn(RIGHT, True); btn(RIGHT, False); nap()
print("7 after right-click:       on =", repr(pen("state")))
print("8 pen on, Page Down key:  ", pen("red")); nap(0.6)
key(0xFF56, True); key(0xFF56, False); nap()
print("  now:                     on =", repr(pen("state")), "(should be yellow)")
key(ESC, True); key(ESC, False); nap()
print("9 off:                     on =", repr(pen("state")))
rd("Stop")
