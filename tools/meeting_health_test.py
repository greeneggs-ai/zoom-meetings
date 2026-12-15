"""Tests tools/meeting_health.py without OBS, a camera or pop-ups: a stand-in OBS hands it optional camera fixtures from tools/test-pictures (centered face, face at the edge, no face), each with fresh noise like a live camera, or the same picture over and over like a stalled one.
Checks: the face finder on the 3 pictures; the pop-up rules (8 s at the edge, 15 s no face, 10 s frozen, one warning that
stays from "edge" to "no face", "back in the picture" when fixed, none while presenting and a warning closed when the host
starts); stalls logged, a covered lens not taken for a stall; the 30 s summary line; time limits when notify-send,
gdbus or systemctl hang (stand-ins, never the real ones); meeting end stopping only its own helpers; the whole loop,
sped up, with a failing 30 s check and a memory squeeze; the checks stopping by themselves with no OBS and no Zoom.
Writes only into the scratch folder; deletes nothing.
Usage: .venv/bin/python tools/meeting_health_test.py <empty scratch folder>"""
import os, subprocess, sys, threading, time
from pathlib import Path
from types import SimpleNamespace

import cv2
import numpy as np

sys.path.insert(0, str(Path(__file__).resolve().parent))
import meeting_health as mh

PICTURES = Path(__file__).resolve().parent / "test-pictures"
HAVE_PHOTOS = all((PICTURES / f"camera-{name}.png").is_file() for name in ("ok", "edge", "no-face"))


class SyntheticFaces:
    """Return known positions from synthetic frames; only the real photo checks need photos."""
    def place(self, image):
        level = image.mean()
        return ("ok" if 30 < level < 85 else "edge" if 85 <= level < 160 else "no face"), None


def picture(name, noise=True, seed=[0]):
    img = (cv2.imread(str(PICTURES / f"camera-{name}.png")) if HAVE_PHOTOS else
           np.full((180, 320, 3), {"ok": 50, "edge": 120, "no-face": 200}[name], dtype=np.uint8))
    if noise:                                            # a live camera never sends the same picture twice
        seed[0] += 1
        img = np.clip(img.astype(int) + np.random.default_rng(seed[0]).integers(-3, 4, img.shape), 0, 255).astype(np.uint8)
    return img


class FakeOBS:
    """Just enough of OBS for meeting_health: the camera, the view attendees get, and frame counts."""

    def __init__(self):
        self.shot, self.presenting, self.lagged = picture("ok"), False, 0

    def get_input_settings(self, name):
        return SimpleNamespace(input_settings={"device_id": "/dev/null"})        # a path that exists: plugged in

    def get_source_screenshot(self, name, fmt, w, h, q):
        import base64
        ok, png = cv2.imencode(".png", cv2.resize(self.shot, (w, h)))
        return SimpleNamespace(image_data="data:image/png;base64," + base64.b64encode(png.tobytes()).decode())

    def get_scene_item_list(self, scene):
        return SimpleNamespace(scene_items=[{"sourceName": "Presentation", "sceneItemEnabled": self.presenting}])

    def get_stats(self):
        return SimpleNamespace(render_skipped_frames=self.lagged, output_skipped_frames=0, active_fps=15.0, cpu_usage=2.0)


class FakePopups:
    def __init__(self):
        self.calls = []

    def warn(self, kind):
        self.calls.append(("warn", kind))

    def close(self, back=False):
        self.calls.append(("close", back))


def main():
    if len(sys.argv) != 2:
        sys.exit(__doc__.split("Usage: ")[1])
    out = Path(sys.argv[1])
    if out.exists() and (not out.is_dir() or any(out.iterdir())):
        sys.exit(f"{out} is not an empty folder; this test deletes nothing.")
    out.mkdir(parents=True, exist_ok=True)
    results = []

    def check(label, cond):
        results.append(bool(cond))
        print(f"{'PASS' if cond else 'FAIL'}  {label}")

    if HAVE_PHOTOS:
        faces = mh.Faces()
        for name in ("ok", "edge", "no-face"):
            got, box = faces.place(picture(name))
            check(f"face finder, camera-{name}.png: {got}", got == name.replace("-", " "))
    else:
        print("SKIP: face finder photo checks need optional tools/test-pictures/camera-{ok,edge,no-face}.png; running all other checks with synthetic frames.")
        faces = SyntheticFaces()
        mh.Faces = SyntheticFaces

    # the pop-up rules, on a clock of its own
    w = mh.Watch()
    steps = [w.step(t, "edge", True) for t in range(0, 8, 2)]
    check("edge for 6 s: no pop-up yet", steps == [None] * 4)
    check("edge at 8 s: warned", w.step(8, "edge", True) == ("warn", "edge"))
    check("edge, then no face: the one warning stays", w.step(10, "no face", True) is None and w.warned == "edge")
    check("back in the picture: closed, with 'back'", w.step(12, None, True) == ("clear", "edge"))
    w = mh.Watch()
    check("no face 14 s: not yet (reading notes); 15 s: warned",
          [w.step(t, "no face", True) for t in range(0, 15)] == [None] * 15 and w.step(15, "no face", True) == ("warn", "no face"))
    check("warned, then presenting: closed, no 'back' (attendees would see it)", w.step(16, "no face", False) == ("clear", None))
    check("while presenting: never a pop-up", all(w.step(t, "edge", False) is None for t in range(12, 60, 2)))
    w = mh.Watch()
    check("frozen 8 s: not yet; 10 s: warned",
          [w.step(t, "frozen", True) for t in range(0, 10, 2)] == [None] * 5 and w.step(10, "frozen", True) == ("warn", "frozen"))
    w = mh.Watch()
    check("off for 6 s, fine, off again for 6 s: the clock restarts, no pop-up",
          all(w.step(t, k, True) is None for t, k in [(0, "edge"), (6, "edge"), (8, None), (10, "edge"), (16, "edge")]))

    # stalls, on the camera checks alone
    said = []
    mh.PLUG_GRACE = 0
    cam = mh.Camera(faces, said.append)
    still = picture("ok")
    kinds = [cam.check(t, still, True) for t in (0, 2, 4)] + [cam.check(6, picture("ok"), True)]
    check("the same picture twice: a stall, logged with memory; a fresh one ends it",
          kinds == [None, "frozen", "frozen", None] and any(s.startswith("CAMERA STALL began; memory ") for s in said)
          and any(s == "camera stall ended after 6 s" for s in said))     # from the first of the same pictures (0 s) to 6 s
    cam = mh.Camera(faces, said.append)
    black = np.zeros((180, 320, 3), np.uint8)
    check("a covered lens (all black): no face, not a stall", [cam.check(t, black, True) for t in (0, 2, 4)] == ["no face"] * 3)
    cam = mh.Camera(None, said.append)                   # the face finder didn't start (model missing, say)
    check("no face finder: stalls still found, no face checks",
          [cam.check(t, still, True) for t in (0, 2)] + [cam.check(4, picture("ok"), True)] == [None, "frozen", None])
    line = mh.memory_line()
    check("memory line: free memory, swap and waiting", line.startswith("memory ") and "GB free" in line and "GB in swap" in line)
    print("      " + line)

    # a desktop or user manager too slow to answer: stand-ins for notify-send, gdbus and systemctl that never answer
    # (only these 3; the real ones are never run by this part, so no pop-up and no memory setting changes)
    hang = out / "hanging-bin"
    hang.mkdir()
    calls = hang / "systemctl-calls.txt"                 # what the systemctl stand-in was asked to do
    for name in ("notify-send", "gdbus", "systemctl"):
        (hang / name).write_text("#!/bin/sh\n" + (f"echo \"$*\" >> '{calls}'\n" if name == "systemctl" else "")
                                 + "exec sleep 60\n")
        (hang / name).chmod(0o755)
        assert os.access(hang / name, os.X_OK), "a stand-in that can't run would let the real program run"
    path, os.environ["PATH"] = os.environ["PATH"], f"{hang}:{os.environ['PATH']}"
    mh.HELPER_LIMIT, mh.meeting.KEEP_IN_RAM_LIMIT = 0.3, 0.5
    t, p = time.time(), mh.Popups()
    p.warn("edge")
    p.shown = "1"
    p.close(back=True)
    check("pop-up programs hanging: given up after their time limit, the loop goes on", time.time() - t < 2 and p.shown is None)
    t = time.time()
    check("systemctl hanging at the start: memory protection given up within its time limit, nothing applied",
          mh.meeting.keep_in_ram(True) == {} and time.time() - t < 2.5 and len(calls.read_text().splitlines()) == 1)
    units = len(mh.meeting.KEEP_IN_RAM) + sum(1 for p in mh.meeting.KEEP_PROGRAMS_IN_RAM if mh.meeting.program_unit(p))
    calls.write_text("")
    check(f"systemctl hanging at the end: all {units} units still tried (up to 3 s each), so none stays on",
          mh.meeting.keep_in_ram(False) == {} and len(calls.read_text().splitlines()) == units
          and all(line.endswith("MemoryLow=0") for line in calls.read_text().splitlines()))
    os.environ["PATH"] = path

    # meeting end stops only its own helpers (a pid may by then belong to another program)
    helper = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(60)",
                               str(mh.meeting.ROOT / "tools" / "meeting_health.py")])    # as start() runs it
    time.sleep(0.3)
    check("end(): a helper is stopped only while its pid still runs that helper",
          not mh.meeting.stop_helper(helper.pid, "box_sync.py") and helper.poll() is None
          and mh.meeting.stop_helper(helper.pid, "meeting_health.py") and helper.wait(5) == -15
          and not mh.meeting.stop_helper(None, "meeting_health.py"))
    stray = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(60)", "notes-meeting_health.py"])
    time.sleep(0.3)
    check("end(): a program whose arguments only mention the helper's name is left alone",
          not mh.meeting.stop_helper(stray.pid, "meeting_health.py") and stray.poll() is None)
    stray.kill()

    # the whole loop, sped up 40 times, with the stand-in OBS. Each stage lasts until the loop has done what the stage is
    # there for (15 s at most), not a set time: on a busy machine one check can take over 0.5 s (fixed stages, even 3
    # times longer, can fail on a busy machine)
    mh.EVERY, mh.SUMMARY_EVERY, mh.WARN_AFTER, mh.FROZEN_AFTER, mh.NO_FACE_AFTER, mh.PLUG_GRACE = 0.05, 0.75, 0.2, 0.25, 0.35, 0.15
    fake, popups, stop = FakeOBS(), FakePopups(), threading.Event()
    mh.meeting.obs_client = lambda wait=0: fake
    kept = []                                            # never changes the real memory settings in a test
    mh.meeting.keep_in_ram = lambda on: kept.append(on) or {"app.slice": "3G"}
    unit_calls = []

    def unit(program):                                   # the first 30 s check fails, as if pgrep went missing
        unit_calls.append(program)
        if len(unit_calls) == 1:
            raise OSError("pgrep went missing")
        return f"{program}-test.scope"

    mh.meeting.program_unit = unit
    pressure, real_read = {"avg10": 0.0}, mh.read       # the machine waiting on memory, as Linux reports it
    mh.read = lambda path, default=None: (f"some avg10={pressure['avg10']:.2f} avg60=0.00 avg300=0.00 total=0\n"
                                          if path == Path("/proc/pressure/memory") else real_read(path, default))
    mh.meeting.load = lambda: {"folder": str(out)}           # as if a meeting were running
    feed = {"name": "ok"}

    def camera():
        while not stop.is_set():
            fake.shot = picture(feed["name"]) if feed["name"] != "stalled" else fake.shot
            time.sleep(0.02)

    threading.Thread(target=camera, daemon=True).start()
    loop = threading.Thread(target=mh.run, args=(out, popups, lambda: not stop.is_set()), daemon=True)
    loop.start()
    def health_log():
        return (out / "health.log").read_text() if (out / "health.log").exists() else ""

    def stage(name, waiting, done, at_least=0.0):
        feed["name"], pressure["avg10"] = name, waiting
        began = time.time()
        while time.time() - began < 15 and not (done() and time.time() - began >= at_least):
            time.sleep(0.02)

    stage("ok", 0, lambda: "kept in RAM first" in health_log())       # after the first 30 s check failed
    stage("edge", 0, lambda: ("warn", "edge") in popups.calls)
    stage("no-face", 25, lambda: "face: no face" in health_log() and "MEMORY SHORT" in health_log())
    stage("ok", 7, lambda: ("close", True) in popups.calls, at_least=0.3)
    stage("stalled", 2, lambda: ("warn", "frozen") in popups.calls and "memory short over" in health_log())
    stage("ok", 0, lambda: "camera stall ended" in health_log() and popups.calls[-1] == ("close", False))
    fake.presenting = True
    stage("edge", 0, lambda: ", while presenting" in health_log(), at_least=1.8)   # time enough to warn, wrongly
    fake.presenting, fake.lagged = False, 500                                       # presenting over, back in the picture
    stage("ok", 0, lambda: "OBS LAG" in health_log() and "face: ok" in health_log().rsplit(", while presenting", 1)[-1],
          at_least=0.9)
    stop.set()
    loop.join(5)
    log = (out / "health.log").read_text()
    print("      pop-ups:", popups.calls)
    check("loop: edge warned once and kept through 'no face', then 'back in the picture'",
          popups.calls[:2] == [("warn", "edge"), ("close", True)])
    check("loop: the stalled camera warned 'frozen', closed without 'back'", ("warn", "frozen") in popups.calls
          and popups.calls[popups.calls.index(("warn", "frozen")) + 1] == ("close", False))
    check("loop: no pop-up while presenting, none after; any still up closed when it stops",
          [x for x in popups.calls if x[0] == "warn"] == [("warn", "edge"), ("warn", "frozen")] and popups.calls[-1][0] == "close")
    check("loop: log has the face changes, the stall, the pop-ups, OBS lag and summary lines",
          all(s in log for s in ("face: ok", "face: edge", "face: no face", "CAMERA STALL began", "camera stall ended",
                                  "POP-UP: Camera: you're at the edge", "POP-UP: Camera: your picture is frozen",
                                  ", while presenting", "OBS LAG: 500 frames", "| OBS 15 fps", "stopped")))
    check("loop: a failing 30 s check is logged and the checks go on; memory protection then applied once, logged",
          "PROBLEM in the 30 s check: OSError: pgrep went missing" in log and kept == [True]
          and "kept in RAM first: app.slice 3G" in log and log.index("PROBLEM in the 30 s") < log.index("kept in RAM"))
    check("loop: memory squeeze logged when it starts (25%) and once when it is over (under 5%), not at 7%",
          log.count("MEMORY SHORT: memory") == 1 and log.count("memory short over (waiting 2.0%)") == 1)

    # a meeting that ended without `meeting end`: no OBS and no Zoom, so the checks stop by themselves
    mh.meeting.obs_client, mh.meeting.program_unit, mh.GIVE_UP_AFTER = (lambda wait=0: None), (lambda program: None), 0.3

    def no_model():
        raise FileNotFoundError("face_detection_yunet_2023mar.onnx")

    mh.Faces = no_model                                  # and its face finder can't start: logged, the rest goes on
    (out / "gone").mkdir()
    gone = threading.Thread(target=mh.run, args=(out / "gone", FakePopups()), daemon=True)
    gone.start()
    gone.join(5)
    log = (out / "gone" / "health.log").read_text()
    check("no face finder: logged in health.log, the checks go on", "PROBLEM: the face finder did not start: "
          "FileNotFoundError" in log and "the meeting is over" in log)
    check("no OBS and no Zoom: the checks stop by themselves, and say so in meeting-log.txt", not gone.is_alive()
          and log.rstrip().endswith("stopped") and "PROBLEM: meeting_health.py stopped by itself (no OBS and no Zoom"
          in (out / "meeting-log.txt").read_text())
    print("RESULT:", "PASS" if all(results) else f"FAIL ({results.count(False)} of {len(results)} checks)", f"(files in {out})")
    sys.exit(0 if all(results) else 1)


if __name__ == "__main__":
    main()
