"""Recording check: run from watcher.py every 2 s while a meeting is on. Warn promptly if OBS records black frames or misses meeting audio.

  picture   OBS's "Whole screen" is a screen capture Ubuntu has to allow. Normally it remembers; when it doesn't, a
            "share your screen" box waits for a click (it can sit behind full-screen Zoom) and OBS records black until
            then. While recording, a small picture of "Whole screen" is fetched every few seconds: nothing, or all
            black, twice running -> an urgent pop-up, repeated every 30 s until the picture is there. A box that
            was closed or cancelled never comes back by itself, so when OBS's log says that happened, OBS is told to ask again
            ("Reload" on the source). Only then:
            Reload also throws away the remembered permission, so it must never be pressed on a working capture.
  sound     follow_zoom() keeps OBS ("Meeting sound") and the live transcript ("Others") listening
            to the speaker Zoom is playing into, following any changes during the meeting.
  silence   nothing at all heard from the others in the first SILENT_S of a recording -> one pop-up (it is fine if
            nobody has spoken yet; it is not fine if the host can hear them).
Log: the meeting's meeting-log.txt
"""
import array, base64, io, json, subprocess, sys, time
from datetime import datetime
from pathlib import Path

sys.path.insert(0, str(Path(__file__).parent))

SCREEN = "Whole screen"                 # OBS's screen capture (tools/build_scenes.py)
TRANSCRIPT_OTHERS = "meeting transcript (others)"   # live_transcribe.py's listener for the others (its client name)
PICTURE_EVERY, PICTURE_GRACE, NAG_EVERY = 6, 8, 30  # seconds: between looks, after recording starts, between pop-ups
SILENT_S, LISTEN_EVERY = 90, 10                     # seconds: how long the others may be silent, between listens


def run(cmd, timeout=5):
    try:
        return subprocess.run(cmd, capture_output=True, text=True, timeout=timeout).stdout
    except subprocess.TimeoutExpired:
        return ""


def pactl(what):
    try:
        return json.loads(run(["pactl", "-f", "json", "list", what]) or "[]")
    except json.JSONDecodeError:
        return []


def notify(title, body, urgent=True, tag="recordcheck"):
    subprocess.run(["notify-send", "-a", "Zoom meeting", "-u", "critical" if urgent else "normal",
                    "-h", f"string:x-canonical-private-synchronous:{tag}", title, body], check=False)


def log(folder, text):
    if folder:
        with open(Path(folder) / "meeting-log.txt", "a") as f:
            f.write(f"{datetime.now():%H:%M:%S} {text}\n")


# ---------- picture ----------------------------------------------------------------------
def picture_live(c):
    """True if OBS's screen capture is delivering a picture, False if it has none or it is all black."""
    from PIL import Image
    try:
        data = c.get_source_screenshot(SCREEN, "png", 160, 90, -1).image_data
    except Exception as e:
        if "screenshot" in str(e).lower() or "render" in str(e).lower():
            return False                              # OBS answered: the source has no picture to give
        raise                                         # OBS itself is not answering: the caller skips this look
    im = Image.open(io.BytesIO(base64.b64decode(data.split(",", 1)[1]))).convert("L")
    return im.getextrema()[1] > 24                    # brightest point; a real desktop is never this dark all over


def capture_state():
    """Where OBS's screen capture stands, from its newest log: "waiting" (the share box is open, unanswered),
    "cancelled" (the box was closed without Share), "running", or "" (can't tell)."""
    logs = sorted((Path.home() / ".config/obs-studio/logs").glob("*.txt"))
    if not logs:
        return ""
    state = ""
    for line in logs[-1].read_text(errors="replace").splitlines():
        if "[pipewire] Asking for" in line:
            state = "waiting"
        elif "[pipewire] source selected" in line:
            state = "running"
        elif "[pipewire] Failed to start screencast, denied or cancelled by user" in line:
            state = "cancelled"
        elif "[pipewire] Failed to start screencast" in line:
            state = ""                                # some other failure: warn, but leave the permission alone
    return state


# ---------- sound ------------------------------------------------------------------------
def zoom_speaker():
    """The monitor (listening side) of the speaker Zoom is playing into right now, or None if Zoom isn't playing."""
    zoom = [s for s in pactl("sink-inputs") if "zoom" in s.get("properties", {}).get("application.name", "").lower()]
    if not zoom:
        return None
    zoom.sort(key=lambda s: "voiceengine" not in s["properties"]["application.name"].lower())   # the meeting's voices first
    monitors = {s["index"]: s.get("monitor_source") for s in pactl("sinks")}
    return monitors.get(zoom[0].get("sink"))


def follow_zoom():
    """Move OBS's "Meeting sound" and the transcript's "Others" listener onto the speaker Zoom plays into.
    Returns (that speaker's monitor or None, the listeners moved)."""
    want = zoom_speaker()
    if not want:
        return None, []
    sources = {s["index"]: s["name"] for s in pactl("sources")}
    moved = []
    for so in pactl("source-outputs"):
        p = so.get("properties", {})
        who = (p.get("application.process.binary", "") + " " + p.get("application.name", "")).lower()
        now = sources.get(so.get("source"), "")
        ours = TRANSCRIPT_OTHERS in who or ("obs" in who.split() and now.endswith(".monitor"))   # not OBS's mic
        if ours and now != want:
            if subprocess.run(["pactl", "move-source-output", str(so["index"]), want], capture_output=True).returncode:
                continue                              # refused: tried again on the next call
            moved.append("the transcript" if TRANSCRIPT_OTHERS in who else "the recording")
    return want, moved


def level(monitor):
    """Loudest moment in 0.4 s of what a speaker is playing (0.0 = digital silence); None if nothing arrived."""
    try:
        raw = subprocess.run(["timeout", "0.4", "parec", f"--device={monitor}", "--client-name=Recording check",
                              "--latency-msec=50", "--format=float32le", "--rate=16000", "--channels=1", "--raw"],
                             capture_output=True, timeout=3).stdout
    except subprocess.TimeoutExpired:
        return None
    if len(raw) < 400:
        return None
    return max(abs(x) for x in array.array("f", raw[:len(raw) // 4 * 4]))


# ---------- the check, once per call from the watcher ---------------------------------------
class Check:
    def __init__(self):
        self.obs = None
        self.reset()

    def reset(self):
        self.since = None                             # when this recording was first seen
        self.black, self.nagged, self.told_black = 0, 0, False
        self.looked = self.listened = 0
        self.heard, self.told_silent = False, False

    def client(self):
        if self.obs is None:
            import obs
            self.obs = obs.client(timeout=2)
        return self.obs

    def tick(self, state):
        folder, now = state.get("folder"), time.time()
        want, moved = follow_zoom()
        if moved:
            log(folder, f"Zoom is playing into {want[:-len('.monitor')]}; moved {' and '.join(moved)} to listen there")
        if not state.get("recording"):
            self.reset()
            return
        self.since = self.since or now
        if now - self.since >= PICTURE_GRACE and now - self.looked >= PICTURE_EVERY:
            self.looked = now
            try:
                live = picture_live(self.client())
            except Exception:
                self.obs, live = None, None           # OBS not answering just now: look again next time
            if live is False:
                self.black += 1
                if self.black >= 2 and now - self.nagged >= NAG_EVERY:
                    if not self.told_black:
                        log(folder, "PROBLEM: the recording has no picture (screen capture not allowed yet)")
                    self.nagged, self.told_black = now, True
                    capture = capture_state()
                    if capture == "cancelled":
                        try:
                            self.client().press_input_properties_button(SCREEN, "Reload")   # OBS asks Ubuntu again
                        except Exception:
                            self.obs = None
                    if capture == "running":          # allowed and delivering, yet black (screen off or locked?)
                        notify("⚠ Recording is BLACK", "The screen is being captured but the picture is black. "
                               "Tell Claude.", tag="recordcheck-picture")
                    else:
                        notify("⚠ Recording is BLACK", "A \"share your screen\" box is open, maybe behind Zoom. Pick "
                               "the screen, switch on \"Remember this selection\" and click Share.",
                               tag="recordcheck-picture")
            elif live:
                if self.told_black:
                    log(folder, "the recording has its picture back")
                    notify("Recording picture is back", "All good.", urgent=False, tag="recordcheck-picture")
                self.black, self.told_black = 0, False
        if want and not self.heard and not self.told_silent and now - self.listened >= LISTEN_EVERY:
            self.listened = now
            if (level(want) or 0) > 1e-4:
                self.heard = True
            elif now - self.since >= SILENT_S:
                self.told_silent = True
                log(folder, "nothing heard from the others in the recording yet")
                notify("Nothing recorded from the others yet", "Fine if nobody has spoken. If you can hear them, "
                       "the recording can't: tell Claude.", tag="recordcheck-sound")
