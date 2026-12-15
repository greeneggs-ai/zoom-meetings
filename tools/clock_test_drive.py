"""Driven by tools/addon_test.sh: the meeting clock in a hidden GNOME with a virtual mouse.
Shows it docked above the camera circle, drags the circle (the clock follows), drags the clock away (it stays put
when the circle moves), back next to the circle (docks again), scrolls it bigger, and Shift+Page Down off/on."""
import json, sys, time
import gi
gi.require_version("Gio", "2.0")
from gi.repository import Gio, GLib

box_cfg = json.load(open(sys.argv[1]))
bus = Gio.bus_get_sync(Gio.BusType.SESSION)
def call(dest, path, iface, method, args=None, sig=None):
    r = bus.call_sync(dest, path, iface, method, args, GLib.VariantType(sig) if sig else None, Gio.DBusCallFlags.NONE, 5000, None)
    return r.unpack() if r else None
zm = lambda m, a=None, sig=None: call("org.gnome.Shell", "/org/local/ZoomMeetings", "org.local.ZoomMeetings", m, a, sig)
state = lambda: json.loads(zm("Clock", GLib.Variant("(s)", ("",)), "(s)")[0])
s = call("org.gnome.Mutter.RemoteDesktop", "/org/gnome/Mutter/RemoteDesktop", "org.gnome.Mutter.RemoteDesktop", "CreateSession", None, "(o)")[0]
rd = lambda m, a=None: call("org.gnome.Mutter.RemoteDesktop", s, "org.gnome.Mutter.RemoteDesktop.Session", m, a)
rd("Start")
rel = lambda dx, dy: rd("NotifyPointerMotionRelative", GLib.Variant("(dd)", (dx, dy)))
btn = lambda b, down: rd("NotifyPointerButton", GLib.Variant("(ib)", (b, down)))
axis = lambda a, n: rd("NotifyPointerAxisDiscrete", GLib.Variant("(ui)", (a, n)))
nap = lambda t=0.3: time.sleep(t)
LEFT = 272
pos = [0, 0]
def goto(x, y):                          # absolute, by way of the top-left corner
    for _ in range(4): rel(-3000, -3000)
    nap(0.1); rel(x, y); nap(0.2); pos[:] = [x, y]
def drag(x0, y0, x1, y1):
    goto(x0, y0); btn(LEFT, True); nap(0.1)
    for i in range(1, 11): rel((x1 - x0) / 10, (y1 - y0) / 10); nap(0.03)
    btn(LEFT, False); nap(0.4)
fmt = lambda st: f"x={st['x']:.0f} y={st['y']:.0f} h={st['h']:.0f} docked={st['docked']} shown={st['shown']}"
ok = True
def check(label, cond, st):
    global ok
    ok &= bool(cond)
    print(f"{'PASS' if cond else 'FAIL'}  {label:44s} {fmt(st)}")

zm("Box", GLib.Variant("(s)", (json.dumps(box_cfg),)))
end = time.time() + 30 * 60
cfg = {"canvas": [1920, 1080], "margin": 24, "min_h": 48, "max_h": 360,
       "clock": {"h": 96, "docked": True, "dx": -96, "dy": -108, "on": True}, "end": end}
zm("Clock", GLib.Variant("(s)", (json.dumps(cfg),)), "(s)")
b = box_cfg["box"]; bw = b["h"]                  # circle: as wide as high
st = state(); check("1 shown, docked above the circle", st["shown"] and st["docked"] and
                    abs(st["x"] - (b["x"] + bw - 96)) < 1 and abs(st["y"] - (b["y"] - 108)) < 1, st)
cx, cy = b["x"] + bw / 2, b["y"] + b["h"] / 2
drag(cx, cy, cx - 400, cy - 300)                 # move the camera circle
st2 = state(); check("2 circle dragged: clock followed", abs((st2["x"] - st["x"]) + 400) < 3 and abs((st2["y"] - st["y"]) + 300) < 3, st2)
drag(st2["x"] + 48, st2["y"] + 48, 300, 300)     # drag the clock far away
st3 = state(); check("3 clock dragged away: undocked", not st3["docked"] and abs(st3["x"] - (st2["x"] + 300 - st2["x"] - 48)) < 400, st3)
bx, by = cx - 400, cy - 300
drag(bx, by, bx + 200, by + 100)                 # move the circle again
st4 = state(); check("4 circle moved: clock stayed put", abs(st4["x"] - st3["x"]) < 1 and abs(st4["y"] - st3["y"]) < 1, st4)
bx, by = bx + 200, by + 100                      # circle centre now; its top-right edge:
tx, ty = bx + bw / 2 - 48, by - bw / 2 - 60       # a spot just above the circle
drag(st4["x"] + 48, st4["y"] + 48, tx, ty)
st5 = state(); check("5 dragged back next to it: docked again", st5["docked"], st5)
drag(bx, by, bx + 150, by + 80)
st6 = state(); check("6 circle moved: clock follows again", abs((st6["x"] - st5["x"]) - 150) < 3 and abs((st6["y"] - st5["y"]) - 80) < 3, st6)
goto(st6["x"] + 48, st6["y"] + 48); axis(0, -1); nap(); axis(0, -1); nap()
st7 = state(); check("7 scrolled over it: bigger", st7["h"] > st6["h"] + 10, st7)
print("8 Shift+Page Down:", zm("ClockKey", None, "(b)"), "->", zm("ClockKey", None, "(b)"))
st8 = state(); check("8 off then on again: shown", st8["shown"] and st8["on"], st8)
last_box = {}
bus.signal_subscribe(None, "org.local.ZoomMeetings", "BoxChanged", "/org/local/ZoomMeetings", None,
                     Gio.DBusSignalFlags.NONE, lambda *a: last_box.update(json.loads(a[5].unpack()[0])))
goto(bx + 150, by + 80)                          # over the circle: 25 notches smaller
for _ in range(25):
    axis(0, 1); nap(0.05)
nap(0.5)
for _ in range(20):
    GLib.MainContext.default().iteration(False)
print(f"{'PASS' if last_box.get('on') and abs(last_box.get('h', 0) - box_cfg['min_h']) < 1 else 'FAIL'}  "
      f"9 circle scrolled 25 notches down: still on    h={last_box.get('h', 0):.0f} on={last_box.get('on')}")
ok &= bool(last_box.get("on")) and abs(last_box.get("h", 0) - box_cfg["min_h"]) < 1
st9 = state()
goto(st9["x"] + st9["h"] - 12, st9["y"] + st9["h"] - 12)   # near the corner that stays put while it shrinks
for _ in range(25):
    axis(0, 1); nap(0.05)
nap(0.5)
st10 = state(); check("10 clock scrolled 25 notches down: still shown", st10["shown"] and abs(st10["h"] - 48) < 1, st10)
goto(1000, 500); btn(LEFT, True); btn(LEFT, False); nap()
print("ALL PASS" if ok else "SOMETHING FAILED")
rd("Stop")
