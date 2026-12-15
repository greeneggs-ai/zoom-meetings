"""Watches for what makes a meeting look bad, during the meeting (meeting.py starts and stops it with box_sync.py).
Check camera direction and stalls so the host can fix them during a meeting.

Every 2 s it reads; it changes nothing in OBS. It re-applies meeting.keep_in_ram() when Zoom or OBS turns up in a
new place (Zoom opened after the meeting began, OBS restarted). Into <meeting folder>/health.log:
- every 30 s, 1 line: free memory and swap; how much of the last 10 s Zoom, OBS and the desktop spent waiting on
  memory, and how much of each is out in swap; OBS's own lagged (rendering) and skipped (encoding) frames;
- at once, a line when the camera picture stops changing (it has sensor noise, so 2 s of identical pictures means it
  stalled), when OBS lags by more than 1 s of frames, when the
  machine starts and stops waiting on memory (10% of the last 10 s), and when the face check changes.
It stops by itself after 10 minutes with neither OBS nor Zoom running (a meeting that ended without `meeting end`).
Face check, on the camera's own picture: YuNet, OpenCV's face finder (assets/face_detection_yunet_2023mar.onnx, MIT).
The face's middle in the outer fifth of the picture for 8 s, or no face for 15 s (the host may be reading, looking down),
while attendees see the camera ("Just Camera"): a pop-up only the host sees, closed again with "back in the picture" once the host is. A picture frozen for 10 s:
a pop-up too (unplugging and replugging the camera makes box_sync.py reopen it). While presenting, attendees see the host's
screen and so would see a pop-up: it only logs, and closes any pop-up still up.
Usage: .venv/bin/python tools/meeting_health.py <meeting folder>"""
import base64, logging, signal, subprocess, sys, time
from datetime import datetime
from pathlib import Path

import cv2
import numpy as np

sys.path.insert(0, str(Path(__file__).resolve().parent))
import meeting

EVERY, SUMMARY_EVERY = 2, 30          # seconds
WARN_AFTER, FROZEN_AFTER = 8, 10      # seconds at the edge, or frozen, before a pop-up
NO_FACE_AFTER = 15                    # no face at all: longer, the host may be reading notes looking down
PLUG_GRACE = 6                        # seconds after plug-in while box_sync.py reopens the camera
SHORT_AT, SHORT_OVER = 10, 5          # % of the last 10 s the machine waited on memory: a line when it starts and ends
HELPER_LIMIT = 5                      # seconds a small helper program (notify-send, gdbus, pgrep) may take
GIVE_UP_AFTER = 600                   # no OBS and no Zoom for 10 min: the meeting ended without end(), so stop
SHOT = (320, 180)                     # the camera picture is checked at this size
MODEL = meeting.ROOT / "assets" / "face_detection_yunet_2023mar.onnx"
CGROUPS = Path("/sys/fs/cgroup")
WATCHED = {"Zoom": "zoom", "OBS": "obs", "desktop": "gnome-shell"}    # name in the log: program


class Faces:
    def __init__(self, model=MODEL):
        self.finder = cv2.FaceDetectorYN.create(str(model), "", SHOT, 0.6, 0.3, 20)

    def place(self, img):
        """'ok', 'edge' (the face's middle in the outer fifth) or 'no face', and the face's box as fractions."""
        h, w = img.shape[:2]
        self.finder.setInputSize((w, h))
        _, found = self.finder.detect(img)
        if found is None or not len(found):
            return "no face", None
        x, y, fw, fh = max(found, key=lambda f: f[2] * f[3])[:4]
        box = (x / w, y / h, fw / w, fh / h)
        middle = (box[0] + box[2] / 2, box[1] + box[3] / 2)
        return ("ok" if 0.2 <= middle[0] <= 0.8 and 0.15 <= middle[1] <= 0.85 else "edge"), box


WARNINGS = {"no face": ("Camera: people can't see your face", "Point the camera back at you."),
            "edge": ("Camera: you're at the edge of the picture", "Turn the camera back toward you."),
            "frozen": ("Camera: your picture is frozen", "People see a still picture. Unplug the camera and plug it back in.")}


class Watch:
    """Turns the 2-second checks into pop-ups. step() returns what to do: ("warn", kind), ("clear", kind) or None."""

    def __init__(self):
        self.since, self.warned = None, None

    def step(self, now, kind, shown):
        """kind: None (all fine, or no camera), 'no face', 'edge' or 'frozen'; shown: attendees see the camera.
        The time counts while something is wrong and attendees see it; one pop-up stays up until all is fine again
        (from 'edge' to 'no face' is still wrong, so it stays) or the host starts presenting."""
        if kind is None or not shown:
            self.since = None
        elif self.since is None:
            self.since = now
        if self.warned and self.since is None:
            gone, self.warned = self.warned, None
            return ("clear", gone if shown else None)            # "back in the picture" only while it's shown
        if self.since is not None and not self.warned and \
                now - self.since >= {"frozen": FROZEN_AFTER, "no face": NO_FACE_AFTER}.get(kind, WARN_AFTER):
            self.warned = kind
            return ("warn", kind)
        return None


def output(*cmd):
    """What a small helper program prints, or "" if it fails or takes over 5 s (a desktop short of memory can be that
    slow; the 2-second loop must never hang on it)."""
    try:
        return subprocess.run(cmd, capture_output=True, text=True, timeout=HELPER_LIMIT).stdout
    except (OSError, subprocess.TimeoutExpired):
        return ""


class Popups:
    """Pop-ups on the host's screen only (notify-send), each closed again by its id."""

    def __init__(self):
        self.shown = None

    def warn(self, kind):
        self.close()
        title, body = WARNINGS[kind]
        out = output("notify-send", "-p", "-a", "Zoom meeting", "-u", "critical", title, body).strip()
        self.shown = out if out.isdigit() else None

    def close(self, back=False):
        if self.shown:
            output("gdbus", "call", "--session", "--dest", "org.freedesktop.Notifications", "--object-path",
                   "/org/freedesktop/Notifications", "--method", "org.freedesktop.Notifications.CloseNotification",
                   self.shown)
            self.shown = None
        if back:
            output("notify-send", "-e", "-a", "Zoom meeting", "-u", "normal", "Camera: you're back in the picture")


def unit_dir(program):
    """The cgroup folder a running program sits in, or None."""
    pid = output("pgrep", "-o", "-x", program).split()
    try:
        return CGROUPS / Path(f"/proc/{pid[0]}/cgroup").read_text().strip().split("::", 1)[1].lstrip("/") if pid else None
    except (OSError, IndexError):
        return None


def read(path, default=None):
    try:
        return path.read_text()
    except OSError:
        return default


def waited(text):
    """Percent of the last 10 s that some of its tasks waited on memory ("some avg10" in a pressure file)."""
    for line in (text or "").splitlines():
        if line.startswith("some "):
            return float(line.split()[1].split("=")[1])
    return None


def memory_line():
    m = {l.split(":")[0]: int(l.split()[1]) for l in open("/proc/meminfo")}
    parts = [f"memory {m['MemAvailable'] / 1048576:.1f} GB free, {(m['SwapTotal'] - m['SwapFree']) / 1048576:.1f} GB in swap,"
             f" waiting {waited(read(Path('/proc/pressure/memory'))) or 0:.1f}%"]
    for name, program in WATCHED.items():
        d = unit_dir(program)
        if d:
            ram, swap = (int(read(d / f, "0") or 0) / 1048576 for f in ("memory.current", "memory.swap.current"))
            parts.append(f"{name} {ram:.0f} MB, {swap:.0f} MB in swap, waiting {waited(read(d / 'memory.pressure')) or 0:.1f}%")
    return "; ".join(parts)


def camera_picture(c):
    """The camera's own picture (no clock on it) as a BGR array, or None while it's unplugged."""
    if not meeting.camera_plugged(c):
        return None
    shot = c.get_source_screenshot(meeting.CAMERA, "png", SHOT[0], SHOT[1], -1).image_data.split(",", 1)[1]
    return cv2.imdecode(np.frombuffer(base64.b64decode(shot), np.uint8), cv2.IMREAD_COLOR)


class Camera:
    """The camera checks of one 2-second step: stalls (logged), the face's place (logged when it changes), and what
    is wrong, if anything, for Watch."""

    def __init__(self, faces, say):
        self.faces, self.say = faces, say
        self.last, self.frozen_from, self.place, self.plugged_at = None, None, None, None

    def check(self, now, img, shown):
        self.plugged_at = (self.plugged_at or now) if img is not None else None
        if img is None or now - self.plugged_at < PLUG_GRACE:
            self.last, self.frozen_from, self.place = None, None, None
            return None
        gray = cv2.cvtColor(img, cv2.COLOR_BGR2GRAY)
        # sensor noise means a live picture is never the same twice; a covered lens is all black, not a stall
        same = self.last is not None and gray.mean() >= 10 and np.array_equal(gray, self.last)
        if same and self.frozen_from is None:
            self.frozen_from = now - EVERY
            self.say(f"CAMERA STALL began; {memory_line()}")
        elif not same and self.frozen_from is not None:
            self.say(f"camera stall ended after {now - self.frozen_from:.0f} s")
            self.frozen_from = None
        self.last = gray
        if self.faces is None:                                # the face finder didn't start: stalls only
            return "frozen" if self.frozen_from is not None else None
        place, box = self.faces.place(img)
        if place != self.place:
            where = f" (middle at {box[0] + box[2] / 2:.2f}, {box[1] + box[3] / 2:.2f})" if box else ""
            self.say(f"face: {place}{where}{'' if shown else ', while presenting'}")
            self.place = place
        return "frozen" if self.frozen_from is not None else (None if place == "ok" else place)

    def describe(self, shown):
        if self.plugged_at is None:
            return "no camera"
        return f"camera {'shown' if shown else 'in the corner'}, face {self.place or 'not checked yet'}"


def main():
    if len(sys.argv) != 2:
        sys.exit(__doc__.split("Usage: ")[1])
    # with OBS closed, its library prints a whole traceback on every try (every 2 s); health.log says it once
    logging.getLogger("obsws_python").setLevel(logging.CRITICAL)
    run(Path(sys.argv[1]))


def run(folder, popups=None, keep_going=lambda: True):
    """The 2-second loop. Tests pass their own popups (warn/close, nothing on screen) and keep_going."""
    out = open(folder / "health.log", "a", buffering=1)
    say = lambda text: out.write(f"{datetime.now():%H:%M:%S} {text}\n")
    try:
        faces = Faces()
    except Exception as e:                                    # model missing, OpenCV unhappy: the rest goes on
        faces = None
        say(f"PROBLEM: the face finder did not start: {type(e).__name__}: {e}")
    watch, popups = Watch(), popups or Popups()

    def stop(*_):
        popups.close()
        say("stopped")
        sys.exit(0)

    if __name__ == "__main__":                       # meeting.py ends it with SIGTERM; tests use keep_going
        signal.signal(signal.SIGTERM, stop)
    say(f"started (checks every {EVERY} s)")
    camera = Camera(faces, say)
    c, frames, since_summary, summary_at, problem, protected = None, None, None, time.time(), None, None
    short, gone_since = False, None
    while keep_going():
        began, obs_part, shown = time.time(), "OBS not answering", False
        try:
            c = c or meeting.obs_client()
            if c:
                img = camera_picture(c)
                shown = img is not None and not meeting.presenting(c)
                todo = watch.step(began, camera.check(began, img, shown), shown)
                if todo and todo[0] == "warn":
                    popups.warn(todo[1])
                    say(f"POP-UP: {WARNINGS[todo[1]][0]}")
                elif todo:
                    back = todo[1] in ("edge", "no face")
                    popups.close(back=back)
                    say("pop-up closed" + (": back in the picture" if back else ""))
                s = c.get_stats()
                now = (s.render_skipped_frames, s.output_skipped_frames)
                if frames and now[0] - frames[0] > max(1, s.active_fps * EVERY / 2):  # over 1 s of frames in 2 s
                    say(f"OBS LAG: {now[0] - frames[0]} frames lagged in {EVERY} s; {memory_line()}")
                frames, since_summary = now, since_summary or now
                obs_part = (f"OBS {s.active_fps:.0f} fps, {now[0] - since_summary[0]} lagged, "
                            f"{now[1] - since_summary[1]} skipped, CPU {s.cpu_usage:.0f}%")
            problem = None
        except Exception as e:                                # OBS closed or restarting: reconnect next time
            if str(e) != problem:
                say(f"OBS not answering: {type(e).__name__}: {e}")
                problem = str(e)
            c, frames, since_summary = None, None, None
        try:                                                  # a memory squeeze between the 30 s lines gets its own
            waiting = waited(read(Path("/proc/pressure/memory"))) or 0
            if waiting >= SHORT_AT and not short:
                say(f"MEMORY SHORT: {memory_line()}")
            elif short and waiting < SHORT_OVER:
                say(f"memory short over (waiting {waiting:.1f}%)")
            short = waiting >= SHORT_AT or (short and waiting >= SHORT_OVER)
        except Exception as e:
            say(f"PROBLEM reading memory: {type(e).__name__}: {e}")
        if began - summary_at >= SUMMARY_EVERY:
            try:
                units = {p: meeting.program_unit(p) for p in meeting.KEEP_PROGRAMS_IN_RAM}
                # Zoom opened after the meeting began, or OBS restarted; never outside a meeting (end() turns it off)
                if units != protected and meeting.load().get("folder"):
                    applied = meeting.keep_in_ram(True)
                    say("kept in RAM first: " + (", ".join(f"{u} {v}" for u, v in applied.items()) or "nothing (failed)"))
                    protected = units
                say(f"{memory_line()} | {obs_part} | {camera.describe(shown)}")
                gone_since = (gone_since or began) if c is None and not any(units.values()) else None
                if gone_since and began - gone_since >= GIVE_UP_AFTER:
                    say(f"no OBS and no Zoom for {GIVE_UP_AFTER // 60} minutes: the meeting is over")
                    meeting.log(meeting.load(), f"PROBLEM: meeting_health.py stopped by itself (no OBS and no Zoom for "
                                                f"{GIVE_UP_AFTER // 60} minutes)")
                    break
            except Exception as e:                            # one bad 30 s line must not end the checks
                say(f"PROBLEM in the 30 s check: {type(e).__name__}: {e}")
            summary_at, since_summary = began, frames
        time.sleep(max(0.1, EVERY - (time.time() - began)))
    popups.close()
    say("stopped")


if __name__ == "__main__":
    main()
