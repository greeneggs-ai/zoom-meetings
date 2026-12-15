"""Driven by `tools/camera_test.sh <empty scratch folder> health_test_drive.py`, inside the hidden GNOME. OBS (a copy of
its settings, its own port) gets a pretend camera showing optional camera fixtures (tools/test-pictures) with live-like noise, and tools/meeting_health.py runs at its real timings, as in a meeting.
It must: find the face; warn once when it sits at the edge for 8 s and keep that warning through "no face"; close it
with "back in the picture"; warn when the picture freezes for 10 s; never warn while presenting; and log OBS's own
frame counts. Pop-ups are recorded, never shown; memory settings are never changed."""
import os, subprocess, sys, threading, time
from pathlib import Path

import cv2
import obsws_python

sys.path.insert(0, str(Path(__file__).resolve().parent))
import obs as obs_helper
obs_helper.client = lambda timeout=3: obsws_python.ReqClient(   # the test's OBS on 4466 (camera_test.sh), never the host's
    host="127.0.0.1", port=4466, password=obs_helper._env().get("OBS_WS_PASSWORD", ""), timeout=timeout)
import box_sync, meeting
import meeting_health as mh

if not all((Path(__file__).resolve().parent / "test-pictures" / f"camera-{n}.png").is_file() for n in ("ok", "edge", "no-face")):
    print("SKIP: health drive needs optional tools/test-pictures photos; no photos are shipped.")
    sys.exit(0)

out = Path(sys.argv[1])
fake = f"{out}/pretend-camera"
env = {**os.environ, "WAYLAND_DISPLAY": "zmtest-0", "QT_QPA_PLATFORM": "wayland"}
obs = subprocess.Popen(["obs", "--multi", "--profile", "Meeting", "--collection", "Meeting", "--scene", "Meeting recording",
                        "--disable-shutdown-check"], env=env, stdout=open(f"{out}/obs.log", "w"), stderr=subprocess.STDOUT)
pictures = {n: cv2.resize(cv2.imread(str(Path(__file__).resolve().parent / "test-pictures" / f"camera-{n}.png")), (640, 360)) for n in ("ok", "edge", "no-face")}
showing, stop = {"name": "ok"}, threading.Event()
# the pretend camera: 15 pictures a second into ffmpeg, which adds fresh noise to each of its 30 frames a second like a
# real sensor; "stalled" sends none, so OBS keeps the last frame
feeder = subprocess.Popen(["ffmpeg", "-loglevel", "error", "-f", "rawvideo", "-pix_fmt", "bgr24", "-s", "640x360",
                           "-framerate", "15", "-i", "-", "-vf", "fps=30,scale=1920:1080,noise=alls=6:allf=t",
                           "-pix_fmt", "uyvy422", "-f", "v4l2", meeting.VCAM], stdin=subprocess.PIPE)


def camera():
    while not stop.is_set():
        if showing["name"] != "stalled":
            try:
                feeder.stdin.write(pictures[showing["name"]].tobytes())
                feeder.stdin.flush()
            except BrokenPipeError:
                return
        time.sleep(1 / 15)


class Popups:
    def __init__(self):
        self.calls = []

    def warn(self, kind):
        self.calls.append(("warn", kind))
        print(f"  {time.strftime('%H:%M:%S')} pop-up: {mh.WARNINGS[kind][0]}", flush=True)

    def close(self, back=False):
        self.calls.append(("close", back))
        print(f"  {time.strftime('%H:%M:%S')} pop-up closed{' (back in the picture)' if back else ''}", flush=True)


results, popups = [], Popups()


def check(label, cond):
    results.append(bool(cond))
    print(f"{'PASS' if cond else 'FAIL'}  {label}", flush=True)


try:
    mh.meeting.keep_in_ram = lambda on: {"test": "not changed"}        # no real memory settings from a test
    mh.meeting.program_unit = lambda program: None
    c = meeting.obs_client(wait=30)
    c.set_input_settings(meeting.CAMERA, {"device_id": fake}, True)
    meeting.show_to_zoom(c, "Just Camera")
    threading.Thread(target=camera, daemon=True).start()
    threading.Thread(target=box_sync.camera_loop, daemon=True).start()   # first, so it sees the camera arrive
    time.sleep(4)
    os.symlink(meeting.VCAM, fake)                       # like the camera's /dev/v4l/by-id link appearing
    loop = threading.Thread(target=mh.run, args=(out, popups, lambda: not stop.is_set()), daemon=True)
    loop.start()
    for name, secs, view in (("ok", 20, "Just Camera"), ("edge", 14, None), ("no-face", 6, None), ("ok", 8, None),
                             ("stalled", 16, None), ("ok", 6, None), ("edge", 14, "Presentation"), ("ok", 6, "Just Camera")):
        if view:
            meeting.show_to_zoom(c, view)
        showing["name"] = name
        print(f"{time.strftime('%H:%M:%S')} camera: {name}, attendees see {view or 'the same'}", flush=True)
        time.sleep(secs)
        seen = c.get_source_screenshot(meeting.CAMERA, "png", 640, 360, -1).image_data.split(",", 1)[1]
        (out / f"seen-{time.strftime('%H%M%S')}-{name}.png").write_bytes(__import__("base64").b64decode(seen))
    check("OBS's own frame counts come back", c.get_stats().active_fps > 0)
finally:
    stop.set()
    time.sleep(3)
    feeder.stdin.close()
    feeder.terminate()
    obs.terminate()
    try:
        obs.wait(10)
    except subprocess.TimeoutExpired:
        obs.kill()

log = (out / "health.log").read_text()
warns = [x for x in popups.calls if x[0] == "warn"]
check("face found on the host, then at the edge, then gone, then back",
      all(s in log for s in ("face: ok", "face: edge", "face: no face")))
check("at the edge 8 s: 1 warning, kept through 'no face', closed with 'back in the picture'",
      popups.calls[:2] == [("warn", "edge"), ("close", True)])
check("frozen 10 s: a stall logged with memory, a warning, closed without 'back'",
      "CAMERA STALL began; memory" in log and ("warn", "frozen") in popups.calls
      and popups.calls[popups.calls.index(("warn", "frozen")) + 1] == ("close", False))
check("presenting with the face at the edge: logged, no warning", ", while presenting" in log and warns == [("warn", "edge"), ("warn", "frozen")])
check("30 s lines with memory and OBS's frame rate", "| OBS 15 fps" in log and "GB free" in log)
print(log)
print("RESULT:", "PASS" if all(results) else f"FAIL ({results.count(False)} of {len(results)} checks)", f"(files in {out})")
