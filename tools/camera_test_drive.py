"""Driven by tools/camera_test.sh, inside the hidden GNOME. OBS (with a copy of its settings) is given a pretend camera
that isn't plugged in yet; a test pattern written into the virtual camera device then plays the camera being plugged
in, unplugged and plugged back in. tools/box_sync.py's camera watcher must show it, hide it, and show it again."""
import base64, os, subprocess, sys, threading, time
from pathlib import Path
import cv2, numpy, obsws_python
sys.path.insert(0, str(Path(__file__).resolve().parent))
import obs as obs_helper
obs_helper.client = lambda timeout=3: obsws_python.ReqClient(   # the test's OBS on 4466 (camera_test.sh), never the host's
    host="127.0.0.1", port=4466, password=obs_helper._env().get("OBS_WS_PASSWORD", ""), timeout=timeout)
import box_sync, meeting

out = sys.argv[1]
fake = f"{out}/pretend-camera"
env = {**os.environ, "WAYLAND_DISPLAY": "zmtest-0", "QT_QPA_PLATFORM": "wayland"}
obs = subprocess.Popen(["obs", "--multi", "--profile", "Meeting", "--collection", "Meeting", "--scene", "Meeting recording",
                        "--disable-shutdown-check"], env=env, stdout=open(f"{out}/obs.log", "w"), stderr=subprocess.STDOUT)
feeder, results = None, []


def plug_in(pattern):
    global feeder
    feeder = subprocess.Popen(["ffmpeg", "-loglevel", "error", "-re", "-f", "lavfi", "-i",
                               f"{pattern}=size=1920x1080:rate=30", "-pix_fmt", "uyvy422", "-f", "v4l2", meeting.VCAM])
    time.sleep(1)
    os.symlink(meeting.VCAM, fake)       # like the camera's /dev/v4l/by-id link appearing


def unplug():
    feeder.terminate()
    feeder.wait()
    os.unlink(fake)


def check(c, step, want_picture):
    """Just Camera as attendees get it: the test pattern edge to edge when plugged in; when not, the no-camera
    picture (bright text in the middle of black), never plain black."""
    img = c.get_source_screenshot("Just Camera", "png", 480, 270, -1).image_data.split(",", 1)[1]
    png = base64.b64decode(img)
    open(f"{out}/{step}.png", "wb").write(png)
    gray = cv2.imdecode(numpy.frombuffer(png, numpy.uint8), cv2.IMREAD_GRAYSCALE)
    middle, side = gray[85:185, 190:290].mean(), gray[15:200, 380:475].mean()   # side: clear of the clock and dot
    standin = {it["sourceName"]: it["sceneItemEnabled"]
               for it in c.get_scene_item_list("Just Camera").scene_items}.get(meeting.NO_CAMERA)
    ok = (side > 40 if want_picture else middle > 3 and side < 3) and standin == (not want_picture) \
        and meeting.camera_plugged(c) == want_picture
    results.append(ok)
    print(f"{step}: middle {middle:.0f}, side {side:.0f}, no-camera picture shown {standin}, "
          f"camera_plugged {meeting.camera_plugged(c)}", "ok" if ok else "WRONG", flush=True)


try:
    c = meeting.obs_client(wait=30)
    c.set_input_settings(meeting.CAMERA, {"device_id": fake}, True)
    meeting.show_to_zoom(c, "Just Camera")      # OBS records "Meeting recording", as in a meeting: the no-camera video
                                                 # must play even when absent from the recording scene
    threading.Thread(target=box_sync.camera_loop, daemon=True).start()
    time.sleep(4)
    check(c, "1-no-camera", False)
    plug_in("testsrc2")
    time.sleep(10)
    check(c, "2-plugged-in", True)
    unplug()
    time.sleep(4)
    check(c, "3-unplugged", False)
    plug_in("smptebars")
    time.sleep(10)
    check(c, "4-plugged-back-in", True)
finally:
    if feeder:
        feeder.terminate()
    obs.terminate()
    try:
        obs.wait(10)
    except subprocess.TimeoutExpired:
        obs.kill()
print("RESULT:", "PASS" if len(results) == 4 and all(results) else "FAIL", f"(pictures in {out})")
