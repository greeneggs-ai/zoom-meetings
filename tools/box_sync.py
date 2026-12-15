"""Keeps OBS's camera box where the host drags it. Runs during a meeting (meeting.py starts and stops it).

The zoommeetings@local GNOME extension draws the box outline on the host's screen and sends a
BoxChanged signal every time the host drags, scrolls or Shift+scrolls it. This listens for those (through
`gdbus monitor`), moves the camera in OBS's Presentation scene to match, and remembers the box in
.box.json once a change is finished. While the host drags, only the newest position is sent to OBS, so it
never falls behind. It also saves the meeting timer's place, size and minutes (TimerChanged) to
.timer.json when the host finishes moving or adjusting it; the timer has nothing in OBS to move.
The meeting clock (ClockChanged) is saved to .clock.json the same way, and a second thread keeps its copy on the
camera picture ("Just Camera") current: redrawn every CLOCK_EVERY seconds, hidden while the host has it off
(Shift+Page Down), and following a new end time (meeting.py clock 15:15) within those few seconds.
A third thread watches for the camera being plugged in (or back in) during the meeting and has OBS open it, and hides
its frozen last picture when it's unplugged.
"""
import json, os, signal, subprocess, sys, threading, time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).parent))
import meeting

SIGNAL = "org.local.ZoomMeetings.BoxChanged ('"
TIMER_SIGNAL = "org.local.ZoomMeetings.TimerChanged ('"
CLOCK_SIGNAL = "org.local.ZoomMeetings.ClockChanged ('"
CLOCK_EVERY = 10
CAMERA_EVERY = 2
latest, wake = None, threading.Event()
clock_on, clock_wake = True, threading.Event()       # the meeting starts with the clock showing


def listen(mon):
    global latest, clock_on
    for line in mon.stdout:
        i = line.find(CLOCK_SIGNAL)
        if i >= 0:
            try:
                clk = json.loads(line[i + len(CLOCK_SIGNAL):].rstrip().removesuffix("',)"))
                if clk.get("done"):
                    meeting.save_clock(clk)
                    clock_on = clk.get("on", True)
                    clock_wake.set()
            except (ValueError, KeyError, OSError):
                pass
            continue
        i = line.find(TIMER_SIGNAL)
        if i >= 0:
            try:
                timer = json.loads(line[i + len(TIMER_SIGNAL):].rstrip().removesuffix("',)"))
                if timer.get("done"):
                    meeting.save_timer(timer)
            except (ValueError, KeyError, OSError):
                pass
            continue
        i = line.find(SIGNAL)
        if i < 0:
            continue
        try:
            latest = json.loads(line[i + len(SIGNAL):].rstrip().removesuffix("',)"))
        except ValueError:
            continue
        wake.set()
    latest = "stop"
    wake.set()


def clock_loop():
    """The clock on the camera picture: its own OBS connection, so it never waits on the box updates."""
    c = None
    while True:
        try:
            c = c or meeting.obs_client()
            if c:
                meeting.clock_camera(c, meeting.load().get("clock_end"), clock_on)
        except Exception as e:                                 # OBS restarted or closed: reconnect next time
            print("OBS clock:", e, file=sys.stderr, flush=True)
            c = None
        clock_wake.wait(CLOCK_EVERY)
        clock_wake.clear()


def camera_link(path):
    """The camera's /dev/v4l/by-id link is made afresh each time it's plugged in; None while unplugged."""
    try:
        return os.lstat(path).st_ino
    except OSError:
        return None


def camera_shown(c, on):
    """Show or hide the camera in every scene it's in (OBS keeps showing its last picture after it's unplugged)."""
    for scene in c.get_scene_list().scenes:
        for it in c.get_scene_item_list(scene["sceneName"]).scene_items:
            if it["sourceName"] == meeting.CAMERA and it["sceneItemEnabled"] != on:
                c.set_scene_item_enabled(scene["sceneName"], it["sceneItemId"], on)


def camera_loop():
    """OBS only reconnects a camera by its /dev/videoN name, never by the fixed by-id name it's set to, so a camera
    plugged in after OBS started stayed black for the whole meeting (see OBS 32.1's source). Each time
    the camera turns up, OBS is told to open it again. Unplugged, its frozen last picture is hidden, and the box
    outline shows while presenting only with a camera."""
    c, seen = None, "start"
    while True:
        try:
            c = c or meeting.obs_client()
            if c:
                device = c.get_input_settings(meeting.CAMERA).input_settings["device_id"]
                now = camera_link(device)
                if now != seen:
                    if now and seen != "start":
                        time.sleep(2)                                   # let it finish waking up
                        # another name for the same camera (/dev/videoN) makes OBS close and reopen it, and still
                        # works if the meeting ends before the fixed name is put back
                        c.set_input_settings(meeting.CAMERA, {"device_id": os.path.realpath(device)}, True)
                        time.sleep(1)                           # OBS applies only the last of changes made at once
                        c.set_input_settings(meeting.CAMERA, {"device_id": device}, True)
                        time.sleep(3)                                   # its first pictures, not the old frozen one
                    camera_shown(c, bool(now))
                    meeting.no_camera_picture(c, not now, pick=seen == "start")    # a fresh pick each meeting
                    if seen != "start":
                        meeting.box_to_shell(meeting.load_box(), visible=bool(now) and meeting.presenting(c))
                seen = now
        except Exception as e:                                 # OBS restarted or closed: reconnect next time
            print("OBS camera:", e, file=sys.stderr, flush=True)
            c = None
        time.sleep(CAMERA_EVERY)


def main():
    mon = subprocess.Popen(["gdbus", "monitor", "--session", "--dest", "org.gnome.Shell",
                            "--object-path", "/org/local/ZoomMeetings"], stdout=subprocess.PIPE, text=True)
    signal.signal(signal.SIGTERM, lambda *_: (mon.terminate(), sys.exit(0)))
    threading.Thread(target=listen, args=(mon,), daemon=True).start()
    threading.Thread(target=clock_loop, daemon=True).start()
    threading.Thread(target=camera_loop, daemon=True).start()
    aspects = meeting.box_aspects()
    c, items, shown = None, None, None
    while True:
        wake.wait()
        wake.clear()
        box = latest
        if box == "stop":
            return
        try:
            if c is None:
                c = meeting.obs_client()
                items = {it["sourceName"]: it["sceneItemId"]
                         for it in c.get_scene_item_list("Presentation").scene_items} if c else None
                shown = None
            if c:
                if (box["shape"], box["on"]) != shown:         # shape or on/off changed: the full update
                    meeting.apply_box(c, box, aspects)
                    shown = (box["shape"], box["on"])
                elif box["on"]:                                # just moved or resized: one quick call
                    k = (box["h"] * aspects[box["shape"]] - 2) / meeting.box_cut_width(box["shape"])
                    c.set_scene_item_transform("Presentation", items[f"Camera ({box['shape']})"],
                                               {"positionX": box["x"] + 1, "positionY": box["y"] + 1,
                                                "scaleX": k, "scaleY": k})
        except Exception as e:                                 # OBS restarted or closed: reconnect next time
            print("OBS:", e, file=sys.stderr, flush=True)
            c = None
        if box.get("done"):
            meeting.save_box(box)


if __name__ == "__main__":
    main()
