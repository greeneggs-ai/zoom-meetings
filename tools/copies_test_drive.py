"""Driven by tools/addon_test.sh. A little GTK window in the hidden GNOME copies something at each key press (virtual keyboard);
checks the add-on notes each copy in the file, skips a password manager's copy and the same text twice, and stops."""
import json, os, subprocess, sys, tempfile, time
import gi
gi.require_version("Gio", "2.0")
from gi.repository import Gio, GLib

COPIES = [("https://example.com/shared-in-chat", False),
          ("Vault-Secret-123", True),                     # marked secret, as a password manager does
          ("https://example.com/shared-in-chat", False),  # the same text again: noted once
          ("line one\nline two", False)]
AFTER_STOP = "copied after recording stopped"


def window():
    """The test window: each key press puts the next thing on the clipboard, like a real Ctrl+C."""
    gi.require_version("Gtk", "4.0")
    gi.require_version("Gdk", "4.0")
    from gi.repository import Gdk, Gtk
    todo = COPIES + [(AFTER_STOP, False)]

    def pressed(*_):
        if not todo:
            return False
        text, secret = todo.pop(0)
        parts = [Gdk.ContentProvider.new_for_bytes("text/plain;charset=utf-8", GLib.Bytes.new(text.encode()))]
        if secret:
            parts.append(Gdk.ContentProvider.new_for_bytes("x-kde-passwordManagerHint", GLib.Bytes.new(b"secret")))
        win.get_clipboard().set_content(Gdk.ContentProvider.new_union(parts))
        print("  window copied:", repr(text), "(secret)" if secret else "", flush=True)
        return True

    app = Gtk.Application(application_id="org.local.CopiesTest")

    def activate(app):
        global win
        win = Gtk.ApplicationWindow(application=app, title="copies-test")
        keys = Gtk.EventControllerKey()
        keys.connect("key-pressed", pressed)
        win.add_controller(keys)
        win.fullscreen()
        win.present()

    app.connect("activate", activate)
    app.run([])


def drive():
    bus = Gio.bus_get_sync(Gio.BusType.SESSION)

    def call(dest, path, iface, method, args=None, sig=None):
        r = bus.call_sync(dest, path, iface, method, args, GLib.VariantType(sig) if sig else None,
                          Gio.DBusCallFlags.NONE, 5000, None)
        return r.unpack() if r else None

    def copies(file):              # exactly as tools/meeting.py calls it
        r = subprocess.run(["gdbus", "call", "--session", "--dest", "org.gnome.Shell", "--object-path",
                            "/org/local/ZoomMeetings", "--method", "org.local.ZoomMeetings.Copies", file],
                           capture_output=True, text=True)
        print(f"  Copies({file!r}) ->", r.stdout.strip() or r.stderr.strip())

    s = call("org.gnome.Mutter.RemoteDesktop", "/org/gnome/Mutter/RemoteDesktop",
             "org.gnome.Mutter.RemoteDesktop", "CreateSession", None, "(o)")[0]
    rd = lambda m, args=None: call("org.gnome.Mutter.RemoteDesktop", s, "org.gnome.Mutter.RemoteDesktop.Session", m, args)
    rd("Start")
    key = lambda k: (rd("NotifyKeyboardKeysym", GLib.Variant("(ub)", (k, True))),
                     rd("NotifyKeyboardKeysym", GLib.Variant("(ub)", (k, False))))
    nap = lambda t=0.6: time.sleep(t)

    out = os.path.join(tempfile.mkdtemp(prefix="copies-test-"), "copies.jsonl")
    env = {**os.environ, "WAYLAND_DISPLAY": "zmtest-0", "GDK_BACKEND": "wayland"}
    win = subprocess.Popen(["/usr/bin/python3", "-I", __file__, "window"], env=env)
    nap(3)
    key(0xFF1B); nap()                                          # Esc: leave the overview GNOME starts in
    print("1 window in front:", call("org.gnome.Shell", "/org/local/ZoomMeetings", "org.local.ZoomMeetings",
                                      "FocusByTitle", GLib.Variant("(s)", ("copies-test",)), "(b)")[0])
    nap()
    print("2 recording on")
    copies(out)
    for _ in COPIES:
        key(0x63); nap(1)                                       # "c"
    print("3 recording off")
    copies("")
    key(0x63); nap(1)
    win.terminate()
    rd("Stop")

    lines = [json.loads(l) for l in open(out)] if os.path.exists(out) else []
    print("4 noted in copies.jsonl:")
    for l in lines:
        print("   ", l)
    want = ["https://example.com/shared-in-chat", "line one\nline two"]
    got = [l["text"] for l in lines]
    print("RESULT:", "PASS" if got == want and all(l["time"] and "app" in l for l in lines) else f"FAIL (wanted {want})")


if __name__ == "__main__":
    window() if sys.argv[1:2] == ["window"] else drive()
