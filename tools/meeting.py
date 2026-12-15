"""The meeting controller. Every trigger (Zoom joining, the keys, the launcher) calls this.

  meeting.py start [name]   new meeting folder, close distracting apps, OBS ready, keys on,
                            Claude Code window opened in this project
  meeting.py record         Shift+Page Up - recording on/off. On: OBS records a new file into the meeting folder,
                                        live transcript starts, attendees see a small red dot blink then stay,
                                        what the host copies is noted in copies.jsonl (GNOME extension).
                                        Off: file ends, transcript and copy notes stop ("off the record"), dot gone.
  meeting.py record-on / record-off     the same, one direction only (used by the watcher and at the end)
  Page Up / Page Down       red pen / yellow highlighter on/off (drag to draw; ink stays until a scroll or pen off).
                            Drawn by the zoommeetings@local GNOME extension; the keys call it directly.
  meeting.py comeback       Shift+Home - reset the camera box size and corner
  meeting.py clock [when]   Shift+Page Down - the meeting clock on/off: #fff hour ticks and a minute
                            hand, nothing else, visible all meeting without drawing attention. The GNOME extension
                            draws it on the host's screen above the camera box (moves with it; dragged away it stays put;
                            scroll = size); OBS puts the same clock on the host's camera picture in "Just Camera". It starts
                            with the meeting and runs to its start rounded to the quarter hour + 60 min.
                            `clock 15:15` = ends at 3:15, `clock +5` / `clock -5` = 5 min more / less,
                            `clock 45` = ends 45 min from now. Place and size kept in .clock.json.
  meeting.py timer          the old digital timer (no key since the clock replaced it; kept in .timer.json).
  Camera box (Presentation): a 1px #ccc outline on the host's screen where attendees see the host. Drag it to move,
  scroll over it for bigger/smaller (stops at a smallest size), Shift+scroll for circle/tall/wide/square.
  The GNOME extension draws it; tools/box_sync.py (runs during the meeting) moves the camera in OBS to match.
  Where it was is remembered in .box.json for the next meeting.
  meeting.py preview        (no key)  - window showing exactly what attendees see, on/off
  meeting.py view           Home      - what attendees see: Just Camera <-> Presentation

What OBS records ("Meeting recording") is the whole screen, i.e. the meeting as the host sees it in
full-screen Zoom, with whoever is talking or sharing; while the host presents (Home) it records
"Presentation" instead, exactly what attendees see. What attendees see is the virtual camera,
which sends only the "To Zoom" scene (Just Camera or Presentation).
  meeting.py end            recording off, keys back to normal, Downloads copied in, minutes written,
                            Zoom chat read off the recording into chat.md (tools/chat_capture.py)
  meeting.py status

State lives in .state.json next to this project and is removed when the meeting ends.
"""
import ast, fcntl, json, os, random, shlex, shutil, signal, stat, subprocess, sys, tempfile, time
from datetime import datetime
from pathlib import Path

sys.path.insert(0, str(Path(__file__).parent))
import obs
from config import get, path as config_path

ROOT = Path(__file__).resolve().parent.parent
MEETINGS = ROOT / "meetings"
STATE = ROOT / ".state.json"
PREVIEW_PID = ROOT / ".preview.pid"
PREVIEW_TITLE = "What people see"
SCENE_FILE = Path.home() / ".config/obs-studio/basic/scenes/Meeting.json"
PY = str(ROOT / ".venv" / "bin" / "python")
DOWNLOADS = Path.home() / "Downloads"
HANDY_SETTINGS = Path.home() / ".local/share/com.pais.handy/settings_store.json"

# Close only the configured apps at meeting start, using their normal close signal.
CLOSE_APPS = get("close_apps")

KEYS = {"Home": "view", "<Shift>Home": "comeback", "Page_Up": "pen", "Page_Down": "highlighter",
        "<Shift>Page_Up": "record", "<Shift>Page_Down": "clock"}
SHELL_CALL = ["gdbus", "call", "--session", "--dest", "org.gnome.Shell", "--object-path", "/org/local/ZoomMeetings",
              "--method"]
KEY_COMMANDS = {   # these keys talk to the GNOME extension straight away (no Python start-up delay)
    "pen": " ".join(SHELL_CALL + ["org.local.ZoomMeetings.Pen", "red"]),
    "highlighter": " ".join(SHELL_CALL + ["org.local.ZoomMeetings.Pen", "yellow"]),
    "clock": " ".join(SHELL_CALL + ["org.local.ZoomMeetings.ClockKey"]),
}
BOX_FILE = ROOT / ".box.json"                  # where the host last left the host's camera box
BOX_ORDER = ["circle", "tall", "wide", "square"]   # Shift+scroll order
CANVAS_W, CANVAS_H, BOX_MARGIN = 1920, 1080, 24
BOX_MIN_H = 90                                 # smallest camera box height
BOX_DEFAULT = {"shape": "tall", "h": 288, "x": CANVAS_W - BOX_MARGIN - 216, "y": CANVAS_H - BOX_MARGIN - 288, "on": True}
TIMER_FILE = ROOT / ".timer.json"              # where the host last left the meeting timer, its size and minutes
TIMER_MIN_H, TIMER_MAX_H = 40, 360             # one notch smaller than TIMER_MIN_H = timer off
TIMER_DEFAULT = {"x": CANVAS_W - BOX_MARGIN - 234, "y": 56, "h": 90, "minutes": 10, "on": False}   # y clears the top bar
CLOCK_FILE = ROOT / ".clock.json"              # where the host last left the meeting clock, its size and the meeting length
CLOCK_MIN_H, CLOCK_MAX_H, CLOCK_GAP = 48, 360, 12
CLOCK_DEFAULT = {"h": 96, "docked": True, "dx": -96, "dy": -96 - CLOCK_GAP,   # docked: just above the box's right edge
                 "x": CANVAS_W - BOX_MARGIN - 96, "y": 56, "minutes": 60, "on": True}
CLOCK_CAM_SIZE, CLOCK_CAM_MARGIN = 170, 40     # the copy on the host's camera picture ("Just Camera"), bottom right
CLOCK_PNG = ROOT / ".clock-camera.png"
CLOCK_SOURCE = "Meeting clock"
VCAM = get("virtual_camera_device")           # OBS virtual camera = exactly what Zoom sends to attendees
CAMERA = "Camera"              # OBS's input for the real camera (tools/build_scenes.py)
NO_CAMERA = "No camera"         # shown in its place while it's unplugged: a looping video, no name,
NO_CAMERA_VIDEOS = ROOT / "assets" / "no-camera"  # pick a looping video for each meeting
NO_CAMERA_PNG = NO_CAMERA_VIDEOS / "no-camera.png"  # plain fallback from make_no_camera.py
KEY_SCHEMA = "org.gnome.settings-daemon.plugins.media-keys"
KEY_PATH = "/org/gnome/settings-daemon/plugins/media-keys/custom-keybindings/zoommeetings-{}/"


# ---------- small helpers ----------------------------------------------------------------
def load():
    try:
        return json.loads(STATE.read_text())
    except (FileNotFoundError, json.JSONDecodeError):
        return {}


def save(state):
    tmp = STATE.with_suffix(".tmp")               # whole file at once: the watcher reads it every half second
    tmp.write_text(json.dumps(state, indent=1))
    tmp.replace(STATE)


def notify(title, body="", urgent=False):
    subprocess.run(["notify-send", "-a", "Zoom meeting", "-u", "critical" if urgent else "normal",
                    "-h", "string:x-canonical-private-synchronous:zoommeetings", title, body], check=False)


def log(state, text):
    if state.get("folder"):
        with open(Path(state["folder"]) / "meeting-log.txt", "a") as f:
            f.write(f"{datetime.now():%H:%M:%S} {text}\n")


def gs(*args):
    return subprocess.run(["gsettings", *args], capture_output=True, text=True).stdout.strip()


def obs_client(wait=0):
    deadline = time.time() + wait
    while True:
        try:
            return obs.client()
        except Exception:
            if time.time() >= deadline:
                return None
            time.sleep(1)


def vcam_sends_to_zoom_scene():
    """The virtual camera must send the "To Zoom" scene, not what OBS records. Only settable in the
    scene file while OBS is closed (the websocket can't change it); OBS keeps it once loaded."""
    try:
        data = json.loads(SCENE_FILE.read_text())
    except (OSError, ValueError):
        return
    want = {"type2": 1, "scene": "To Zoom"}        # 1 = "Scene" virtual camera output type
    if data.get("virtual-camera") != want:
        data["virtual-camera"] = want
        SCENE_FILE.write_text(json.dumps(data, indent=4))


def ensure_obs():
    """Start OBS for the meeting (it no longer runs from login)."""
    c = obs_client()
    if c:
        return c
    vcam_sends_to_zoom_scene()
    # Ubuntu remembers "this app may capture the screen" per app, and tells apps apart by the systemd scope they were
    # started in. OBS used to inherit ours, so it was "Zoom" from the Zoom icon and someone else from a Zoom link or
    # a terminal, and each one had to be allowed again: the unseen permission box (black recording). In a scope
    # of its own it is always OBS (the name is the one Ubuntu reads the app from: app-<launcher>-<app id>-<n>.scope).
    scope = ["systemd-run", "--user", "--scope", "--quiet", "--collect",
             f"--unit=app-zoommeetings-com.obsproject.Studio-{os.getpid()}.scope"]
    if not shutil.which("systemd-run"):            # then the screen-share box may come back now and then; OBS still runs
        scope = []
    subprocess.Popen(scope + ["obs", "--profile", "Meeting", "--collection", "Meeting", "--scene", "Meeting recording",
                      "--minimize-to-tray", "--startvirtualcam", "--disable-shutdown-check"],
                     stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, start_new_session=True)
    return obs_client(wait=20)


KEEP_IN_RAM = {"app.slice": "3G", "session.slice": "1G"}      # Zoom and OBS claim theirs inside app.slice
KEEP_PROGRAMS_IN_RAM = {"zoom": "1536M", "obs": "1G"}
KEEP_IN_RAM_LIMIT = 10                                        # seconds, all units together
OBS_LOGS = Path.home() / ".config/obs-studio/logs"


def program_unit(program):
    """The systemd unit (scope or service) a running program sits in, or None."""
    try:
        pid = subprocess.run(["pgrep", "-o", "-x", program], capture_output=True, text=True, timeout=5).stdout.split()
        unit = Path(f"/proc/{pid[0]}/cgroup").read_text().strip().rsplit("/", 1)[-1] if pid else ""
    except (OSError, subprocess.TimeoutExpired):
        return None
    return unit if unit.endswith((".scope", ".service")) else None


def keep_in_ram(on):
    """Protect Zoom, OBS, the desktop and sound from memory pressure while a meeting runs.
    MemoryLow needs protection on the parent system slices too; configure that separately if needed.
    It reserves no RAM. Turning on has a shared time limit so a slow user manager cannot block a meeting.
    Turning off tries every unit for up to 3 s each so no claim stays after the meeting."""
    units = dict(KEEP_IN_RAM)
    for program, low in KEEP_PROGRAMS_IN_RAM.items():
        unit = program_unit(program)
        if unit:
            units[unit] = low
    done, until = {}, time.time() + KEEP_IN_RAM_LIMIT
    for unit, low in units.items():
        value = low if on else "0"
        if not on:
            until = time.time() + 3               # never leave it on after a meeting: 3 s for each unit
        try:
            if subprocess.run(["systemctl", "--user", "set-property", "--runtime", unit, f"MemoryLow={value}"],
                              capture_output=True, timeout=max(1, until - time.time())).returncode == 0:
                done[unit] = value
        except subprocess.TimeoutExpired:
            if on:
                break                             # protection is a nice-to-have: leave a slow manager alone
    return done


def keep_obs_logs(folder, since):
    """OBS keeps only its last 10 logs. Copy logs written since the meeting started after OBS closes.
    Run separately so the summary never waits for log collection."""
    for _ in range(60):
        try:
            if subprocess.run(["pgrep", "-x", "obs"], capture_output=True, timeout=5).returncode != 0:
                break
        except subprocess.TimeoutExpired:
            pass
        time.sleep(0.5)
    for f in sorted(OBS_LOGS.glob("*.txt")):
        try:
            if f.stat().st_mtime >= float(since):
                shutil.copy2(f, Path(folder) / f"obs-log {f.name}")
        except OSError as e:                      # one log gone or unreadable: keep the others
            print(f"OBS log {f.name} not kept: {e}", file=sys.stderr)


def process_args(pid):
    """Read a live process's arguments; reject missing or invalid stored pids."""
    if not isinstance(pid, int) or pid <= 0:
        return []
    try:
        return Path(f"/proc/{pid}/cmdline").read_bytes().split(b"\0")
    except OSError:
        return []


def stop_helper(pid, script, sig=signal.SIGTERM):
    """Signal a helper only while its pid still runs tools/<script>."""
    if str(ROOT / "tools" / script).encode() not in process_args(pid):
        return False
    try:
        os.kill(pid, sig)
        return True
    except OSError:
        return False


def handy_state():
    """Remember the user's setting and whether Handy is running."""
    running = subprocess.run(["pgrep", "-x", "handy"], capture_output=True).returncode == 0
    try:
        mute = json.loads(HANDY_SETTINGS.read_text())["settings"]["mute_while_recording"]
    except (OSError, ValueError, KeyError, TypeError):
        mute = None
    return {"running": running, "mute_while_recording": mute}


def handy_mutes_speakers(on, running):
    """Set Handy's speaker muting and restore its requested running state.
    During meetings the watcher halves the sound instead, so recording keeps the other speakers.
    Handy reads settings at startup; close it before editing and reopen it when requested."""
    current = handy_state()
    edit = (isinstance(on, bool) and isinstance(current["mute_while_recording"], bool)
            and current["mute_while_recording"] != on)
    if current["running"] and (edit or not running):
        subprocess.run(["pkill", "-TERM", "-x", "handy"], check=False)
        for _ in range(20):
            if subprocess.run(["pgrep", "-x", "handy"], capture_output=True).returncode != 0:
                break
            time.sleep(0.25)
        else:
            return
        current["running"] = False
    tmp = None
    try:
        if edit:
            settings = json.loads(HANDY_SETTINGS.read_text())
            settings["settings"]["mute_while_recording"] = on
            mode = stat.S_IMODE(HANDY_SETTINGS.stat().st_mode)
            with tempfile.NamedTemporaryFile(mode="w", dir=HANDY_SETTINGS.parent, delete=False) as f:
                tmp = Path(f.name)
                os.fchmod(f.fileno(), mode)
                f.write(json.dumps(settings, indent=2) + "\n")
                f.flush()
                os.fsync(f.fileno())
            os.replace(tmp, HANDY_SETTINGS)
    except (OSError, ValueError, KeyError, TypeError):
        pass
    finally:
        try:
            if tmp is not None:
                tmp.unlink(missing_ok=True)
        except OSError:
            pass
        if running and not current["running"]:
            subprocess.Popen(["handy"], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, start_new_session=True)


def badge(c, state):
    """state: 'off' (nothing shown) | 'dot' (small red dot = recording)"""
    items = {it["sourceName"]: it["sceneItemId"] for it in c.get_scene_item_list("Rec badge").scene_items}
    for name, show in [("Badge off", False), ("Badge on", False), ("Badge dot", state in ("on", "dot"))]:
        c.set_scene_item_enabled("Rec badge", items[name], show)


# ---------- keys -------------------------------------------------------------------------
EXTENSION_JS = ROOT / "gnome-extension" / "zoommeetings@local" / "extension.js"


def addon_current():
    """GNOME reads extensions at login. Return whether this desktop loaded the latest code.
    A stale pen extension can lock input, so check before enabling it."""
    pid = subprocess.run(["pgrep", "-u", str(os.getuid()), "-x", "gnome-shell"],
                         capture_output=True, text=True).stdout.split()
    age = subprocess.run(["ps", "-o", "etimes=", "-p", pid[0]], capture_output=True, text=True).stdout.strip() if pid else ""
    return bool(age) and time.time() - int(age) > EXTENSION_JS.stat().st_mtime


def keys_on():
    """Returns whether the pen keys were bound (only once the current add-on is loaded)."""
    current = ast.literal_eval(gs("get", KEY_SCHEMA, "custom-keybindings").replace("@as ", "") or "[]")
    pens = addon_current()
    for key, action in KEYS.items():
        if action in ("pen", "highlighter") and not pens:
            continue        # an older pen is still loaded: Page Up / Page Down stay ordinary keys until the host's next login
        path = KEY_PATH.format(action)
        schema = f"{KEY_SCHEMA}.custom-keybinding:{path}"
        gs("set", schema, "name", f"Zoom meeting: {action}")
        gs("set", schema, "command", KEY_COMMANDS.get(action, f"{shlex.quote(str(ROOT / 'meeting'))} {action}"))
        gs("set", schema, "binding", key)
        if path not in current:
            current.append(path)
    gs("set", KEY_SCHEMA, "custom-keybindings", str(current))
    return pens


def keys_off():
    current = ast.literal_eval(gs("get", KEY_SCHEMA, "custom-keybindings").replace("@as ", "") or "[]")
    ours = KEY_PATH.format("")          # every zoommeetings-* key, including ones from older layouts
    gs("set", KEY_SCHEMA, "custom-keybindings", str([p for p in current if not p.startswith(ours[:-1])]))


# ---------- actions ----------------------------------------------------------------------
def start(name=""):
    lock = open(ROOT / ".start.lock", "w")       # start-zoom.sh and the watcher may both start one at once:
    fcntl.flock(lock, fcntl.LOCK_EX)              # the second waits, then finds this one (released on exit)
    state = load()
    if state.get("folder"):
        notify("Meeting already running", Path(state["folder"]).name)
        return state
    stamp = datetime.now().strftime("%Y-%m-%d_%H%M")
    safe = "".join(ch if ch.isalnum() or ch in " -_" else "" for ch in name).strip().replace(" ", "-")[:60]
    folder = MEETINGS / (f"{stamp}_{safe}" if safe else stamp)
    folder.mkdir(parents=True, exist_ok=True)
    state = {"folder": str(folder), "started": datetime.now().isoformat(timespec="seconds"), "recording": False,
             "auto": bool(os.environ.get("MEETING_AUTO")), "handy": handy_state()}     # started by the watcher, so it may end it
    save(state)
    log(state, "meeting started")

    for app in CLOSE_APPS:
        if subprocess.run(["pkill", "-TERM", "-x", app[:15]], check=False).returncode == 0:
            log(state, f"closed {app}")

    c = ensure_obs()
    if c:
        if not c.get_virtual_cam_status().output_active:   # OBS may already be open without it
            c.start_virtual_cam()
        badge(c, "off")
        show_to_zoom(c, "Just Camera")
        apply_box(c, load_box())
        c.set_profile_parameter("AdvOut", "RecFilePath", str(folder))
    else:
        notify("OBS did not start", "Camera views and recording are unavailable", urgent=True)
    try:                                          # the new steps must never stop a meeting starting
        log(state, "kept in RAM first: " + (", ".join(f"{u} {v}" for u, v in keep_in_ram(True).items()) or "nothing (failed)"))
    except Exception as e:
        log(state, f"PROBLEM: keeping Zoom and OBS in RAM failed: {type(e).__name__}: {e}")

    subprocess.run(["systemctl", "--user", "start", "zoommeetings-handy-router.service"], check=False)
    handy_mutes_speakers(False, state["handy"]["running"])
    pens = keys_on()
    clk = load_clock()
    state["clock_end"] = clock_end(time.time(), clk["minutes"])
    box_sync = subprocess.Popen([PY, str(ROOT / "tools" / "box_sync.py")], stdout=subprocess.DEVNULL,
                                stderr=open(folder / "box-sync.log", "a"), start_new_session=True)
    state["box_sync_pid"] = box_sync.pid
    # memory, OBS's dropped frames, camera stalls, and a pop-up when the camera isn't on the host
    health = None
    try:
        health = subprocess.Popen([PY, str(ROOT / "tools" / "meeting_health.py"), str(folder)], stdout=subprocess.DEVNULL,
                                  stderr=open(folder / "health-errors.log", "a"), start_new_session=True)
        state["health_pid"] = health.pid
    except Exception as e:
        log(state, f"PROBLEM: meeting_health.py did not start: {type(e).__name__}: {e}")
    save(state)
    box_to_shell(load_box(), visible=False)
    timer_to_shell({**load_timer(), "on": False}, reset=True)
    clock_to_shell({**clk, "on": True}, state["clock_end"])
    if c:
        clock_camera(c, state["clock_end"], True)
    open_claude(folder)
    pen_keys = "Page Up = red pen   Page Down = highlighter" if pens else "Pens off until your next login"
    notify("Meeting ready", f"Home = camera / presentation   {pen_keys}\n"
           "Shift+Page Up = recording on/off   Shift+Page Down = clock on/off\n"
           "Presenting: drag / scroll / Shift+scroll your outline")
    if health and health.poll() is not None:
        log(state, f"PROBLEM: meeting_health.py stopped at once (exit {health.returncode}); see health-errors.log")
    return state


CLAUDE_TMUX = "zoommeeting"     # the in-meeting Claude Code session; other tools can type into it
CLAUDE_TITLE = "Meeting - Claude"
# The meeting Claude works in the project the meetings are about, so it has that project's context;
# it also gets access to this folder for the live transcript and the meeting rules.
CLAUDE_PROJECT = config_path("project_dir")


def in_claude_window():
    """True when this runs from inside the meeting Claude window (e.g. the host asked it to restart the assistant)."""
    pane = os.environ.get("TMUX_PANE")
    if not pane:
        return False
    name = subprocess.run(["tmux", "display-message", "-p", "-t", pane, "#S"], capture_output=True, text=True)
    return name.stdout.strip() == CLAUDE_TMUX


def open_claude(folder):
    """Claude Code runs inside tmux, so dictated requests can be sent to it without it having focus."""
    if in_claude_window():
        # closing the window would close the very conversation that asked for the restart
        print(f"Meeting Claude window kept open. Live transcript: {folder / 'transcript.md'}")
        return
    # a fresh Claude for every meeting; last meeting's conversation stays saved (claude --resume)
    subprocess.run(["tmux", "kill-session", "-t", CLAUDE_TMUX], capture_output=True)
    # Dictated requests execute immediately in the dedicated meeting window.
    claude = f"claude --dangerously-skip-permissions --add-dir {json.dumps(str(ROOT))}; exec bash"
    subprocess.Popen(["gnome-terminal", f"--title={CLAUDE_TITLE}", f"--working-directory={CLAUDE_PROJECT}", "--",
                      "tmux", "new-session", "-s", CLAUDE_TMUX, f"bash -ic {json.dumps(claude)}", ";",
                      "set-option", "-t", CLAUDE_TMUX, "set-titles", "on", ";",
                      "set-option", "-t", CLAUDE_TMUX, "set-titles-string", CLAUDE_TITLE],
                     stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, start_new_session=True)
    # Type the opening message once Claude is ready so CLI startup cannot drop it.
    subprocess.Popen([PY, str(Path(__file__).resolve()), "brief", str(folder)],
                     stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, start_new_session=True)


def brief(folder=None):
    """Type the opening message into the meeting Claude window as soon as its input line shows."""
    folder = Path(folder or load().get("folder", ""))
    prompt = (f"A Zoom meeting just started. Read {ROOT / 'CLAUDE.md'} for the meeting rules and where the data "
              f"is; the live transcript will be at {folder / 'transcript.md'}. Then wait: I will ask you for things "
              "during the meeting.")
    for _ in range(90):
        screen = subprocess.run(["tmux", "capture-pane", "-p", "-t", CLAUDE_TMUX], capture_output=True, text=True)
        if "❯" in screen.stdout:          # Claude's input line
            time.sleep(1)
            send_to_claude(prompt)
            return
        time.sleep(1)


def focus_claude():
    """Bring the meeting Claude window to the front (needs the zoommeetings@local GNOME extension)."""
    subprocess.run(["gdbus", "call", "--session", "--dest", "org.gnome.Shell", "--object-path",
                    "/org/local/ZoomMeetings", "--method", "org.local.ZoomMeetings.FocusByTitle", CLAUDE_TITLE],
                   capture_output=True, check=False)


def send_to_claude(text):
    """Type text into the meeting Claude session and press Enter."""
    subprocess.run(["tmux", "send-keys", "-t", CLAUDE_TMUX, "-l", text], check=False)
    time.sleep(0.2)
    subprocess.run(["tmux", "send-keys", "-t", CLAUDE_TMUX, "Enter"], check=False)


def record_on():
    state = load() or {}
    if not state.get("folder"):
        state = start()
    if state.get("recording"):
        return
    c = ensure_obs()
    if not c:
        notify("Cannot record: OBS is not running", urgent=True)
        return
    folder = Path(state["folder"])
    # turning recording off ends the file and turning it on starts a new one, so off-the-record gaps are obvious
    c.set_profile_parameter("AdvOut", "RecFilePath", str(folder))
    c.start_record()
    tr = subprocess.Popen([PY, str(ROOT / "tools" / "live_transcribe.py"), str(folder)],
                          stdout=open(folder / "transcriber.log", "a"), stderr=subprocess.STDOUT,
                          start_new_session=True)
    state.update(recording=True, transcriber_pid=tr.pid)
    save(state)
    copies_to_shell(folder / "copies.jsonl")
    try:                       # the outline is cosmetic: an OBS error here must not stop the notice or the red dot
        box_to_shell(load_box(), visible=presenting(c) and camera_plugged(c))
    except Exception as e:
        log(state, f"PROBLEM camera box outline not resent: {e!r}")
    log(state, "recording ON")
    notify("● Recording", "Shift+Page Up to stop")
    # attendees: a small red dot in the corner blinks 5 times, then stays on while recording
    items = {it["sourceName"]: it["sceneItemId"] for it in c.get_scene_item_list("Rec badge").scene_items}
    for i in range(10):
        if not load().get("recording"):          # turned off again meanwhile
            return
        c.set_scene_item_enabled("Rec badge", items["Badge dot"], i % 2 == 0)
        time.sleep(0.5)
    if load().get("recording"):
        c.set_scene_item_enabled("Rec badge", items["Badge dot"], True)


def record_off(quiet=False):
    state = load()
    if not state.get("recording"):
        return state
    c = obs_client(wait=3)
    still = True                                  # until OBS says otherwise, it is still recording
    if c:
        try:
            c.stop_record()
        except Exception:
            pass                                  # e.g. it had already stopped; the status below decides
        for _ in range(20):
            try:
                still = c.get_record_status().output_active
            except Exception:
                still = True
            if not still:
                break
            time.sleep(0.25)
    elif subprocess.run(["pgrep", "-x", "obs"], capture_output=True).returncode != 0:
        still = False                             # OBS is not running at all, so nothing is recording
    if still:                                     # never say "not recording" while OBS may still be
        log(state, "PROBLEM: recording could not be stopped (OBS did not confirm)")
        notify("⚠ STILL RECORDING", "OBS did not stop the recording. Stop it in the OBS window, or tell Claude.", urgent=True)
        return state
    badge(c, "off") if c else None
    pid = state.get("transcriber_pid")
    if stop_helper(pid, "live_transcribe.py"):
        try:
            for _ in range(60 if quiet else 0):   # at the end: up to 15 s for its last lines, before the summary
                if not Path(f"/proc/{pid}").exists() or "Z" in Path(f"/proc/{pid}/stat").read_text().rsplit(")", 1)[-1][:3]:
                    break
                time.sleep(0.25)
        except (ProcessLookupError, OSError):
            pass
    state.update(recording=False, transcriber_pid=None)
    save(state)
    copies_to_shell("")
    log(state, "recording OFF")
    if not quiet:
        notify("Not recording", "Shift+Page Up to record again")
    return state


def copies_to_shell(file):
    """Have the GNOME extension note into file whatever the host copies; "" = stop. Only while recording: off the
    record means nothing is captured."""
    subprocess.run(SHELL_CALL + ["org.local.ZoomMeetings.Copies", str(file)], capture_output=True, check=False)


def record():
    if (load() or {}).get("recording"):
        record_off()
    else:
        record_on()


def preview(show=None):
    """A window showing what attendees see (read from the virtual camera, so it's exactly Zoom's feed)."""
    try:
        pid = int(PREVIEW_PID.read_text())
    except (OSError, ValueError):
        pid = None
    args = process_args(pid)
    running = (bool(args and args[0]) and Path(os.fsdecode(args[0])).name == "mpv"
               and f"--title={PREVIEW_TITLE}".encode() in args)
    if show is None:
        show = not running
    if running and not show:
        try:
            os.kill(pid, signal.SIGTERM)
        except OSError:
            pass
    if show and not running:
        pid = subprocess.Popen(["mpv", "--no-audio", "--profile=low-latency", "--untimed", "--no-osc",
                                f"--title={PREVIEW_TITLE}", "--geometry=640x360-40+60", "--ontop",
                                f"av://v4l2:{VCAM}"], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                               start_new_session=True).pid
    PREVIEW_PID.write_text(str(pid) if show else "")


def load_box():
    try:
        box = {**BOX_DEFAULT, **json.loads(BOX_FILE.read_text())}
    except (OSError, ValueError):
        box = dict(BOX_DEFAULT)
    return box if box["shape"] in BOX_ORDER else dict(BOX_DEFAULT)


def save_box(box):
    BOX_FILE.write_text(json.dumps({k: box[k] for k in BOX_DEFAULT}))


def box_aspects():
    from make_camera_assets import SHAPES as CUTS
    return {s: cw / ch for s, (cw, ch, _) in CUTS.items()}


def box_cut_width(shape):
    """Width of the camera picture cut for this shape (its helper scene), before OBS scales it."""
    from make_camera_assets import SHAPES as CUTS
    return CUTS[shape][0]


def apply_box(c, box, aspects=None):
    """Put the camera where the box is, inside its 1px outline (the outline itself is drawn on
    the host's screen by the GNOME extension and reaches attendees through the screen capture)."""
    from make_camera_assets import SHAPES as CUTS
    items = {it["sourceName"]: it["sceneItemId"] for it in c.get_scene_item_list("Presentation").scene_items}
    w = box["h"] * (aspects or box_aspects())[box["shape"]]
    for s, (cw, _, _) in CUTS.items():
        show = s == box["shape"] and box["on"]
        if show:
            k = (w - 2) / cw
            c.set_scene_item_transform("Presentation", items[f"Camera ({s})"],
                                       {"positionX": box["x"] + 1, "positionY": box["y"] + 1, "scaleX": k, "scaleY": k})
        c.set_scene_item_enabled("Presentation", items[f"Camera ({s})"], show)
        c.set_scene_item_enabled("Presentation", items[f"Camera border ({s})"], False)


def box_to_shell(box, visible):
    """Tell the GNOME extension where the box is; visible = show the outline (only while presenting)."""
    from make_camera_assets import BOX_W, RADIUS
    cfg = {"box": box, "visible": visible, "shapes": box_aspects(), "order": BOX_ORDER, "radius": RADIUS / BOX_W,
           "canvas": [CANVAS_W, CANVAS_H], "margin": BOX_MARGIN, "min_h": BOX_MIN_H,
           "state_file": str(STATE), "folder": load().get("folder")}
    subprocess.run(SHELL_CALL + ["org.local.ZoomMeetings.Box", json.dumps(cfg)], capture_output=True, check=False)


def load_timer():
    try:
        return {**TIMER_DEFAULT, **json.loads(TIMER_FILE.read_text())}
    except (OSError, ValueError):
        return dict(TIMER_DEFAULT)


def save_timer(timer):
    TIMER_FILE.write_text(json.dumps({k: timer[k] for k in TIMER_DEFAULT}))


def timer_to_shell(timer, reset=False):
    """Tell the GNOME extension where the timer is and whether it shows; reset = back to the set minutes, stopped."""
    cfg = {"timer": timer, "reset": reset, "canvas": [CANVAS_W, CANVAS_H], "margin": BOX_MARGIN,
           "min_h": TIMER_MIN_H, "max_h": TIMER_MAX_H}
    subprocess.run(SHELL_CALL + ["org.local.ZoomMeetings.Timer", json.dumps(cfg)], capture_output=True, check=False)


def timer():
    """The old digital timer on/off (no key; the clock replaced it)."""
    subprocess.run(SHELL_CALL + ["org.local.ZoomMeetings.TimerKey"], capture_output=True, check=False)


def load_clock():
    try:
        return {**CLOCK_DEFAULT, **json.loads(CLOCK_FILE.read_text())}
    except (OSError, ValueError):
        return dict(CLOCK_DEFAULT)


def save_clock(changed):
    """Keep where the host left the clock (ClockChanged from the extension carries no meeting length)."""
    clk = load_clock()
    clk.update({k: changed[k] for k in CLOCK_DEFAULT if k in changed})
    CLOCK_FILE.write_text(json.dumps(clk))


def clock_end(started, minutes):
    """The meeting's planned end: its start rounded to the nearest quarter hour, plus its length (so for a
    60-minute meeting, joining at 1:58 or 2:04 both give 3:00)."""
    q = 15 * 60
    return round(started / q) * q + minutes * 60


def clock_to_shell(clock=None, end=None):
    """Tell the GNOME extension about the clock: place / size / on (any of them) and/or when the meeting ends."""
    cfg = {"canvas": [CANVAS_W, CANVAS_H], "margin": BOX_MARGIN, "min_h": CLOCK_MIN_H, "max_h": CLOCK_MAX_H}
    if clock is not None:
        cfg["clock"] = {k: v for k, v in clock.items() if k != "minutes"}
    if end:
        cfg["end"] = end
    subprocess.run(SHELL_CALL + ["org.local.ZoomMeetings.Clock", json.dumps(cfg)], capture_output=True, check=False)


def clock_camera(c, end, on):
    """The clock on the host's camera picture ("Just Camera"): tools/clock_face.py (the system's pycairo) draws a PNG that
    OBS reloads whenever it changes. box_sync.py calls this every few seconds during the meeting."""
    if on and end:
        tmp = CLOCK_PNG.with_suffix(".tmp.png")
        subprocess.run(["/usr/bin/python3", "-I", str(ROOT / "tools" / "clock_face.py"), str(tmp), str(CLOCK_CAM_SIZE),
                        str(time.time()), str(end)], capture_output=True, check=False)
        if tmp.exists():
            tmp.replace(CLOCK_PNG)      # whole file at once, so OBS never reads half a picture
    items = {it["sourceName"]: it["sceneItemId"] for it in c.get_scene_item_list("Just Camera").scene_items}
    if CLOCK_SOURCE not in items:
        items[CLOCK_SOURCE] = c.create_input("Just Camera", CLOCK_SOURCE, "image_source",
                                             {"file": str(CLOCK_PNG)}, True).scene_item_id
        xy = CANVAS_W - CLOCK_CAM_MARGIN - CLOCK_CAM_SIZE, CANVAS_H - CLOCK_CAM_MARGIN - CLOCK_CAM_SIZE
        c.set_scene_item_transform("Just Camera", items[CLOCK_SOURCE], {"positionX": xy[0], "positionY": xy[1]})
        top = len(c.get_scene_item_list("Just Camera").scene_items) - 1
        c.set_scene_item_index("Just Camera", items[CLOCK_SOURCE], top - 1)   # under the recording dot
    c.set_scene_item_enabled("Just Camera", items[CLOCK_SOURCE], bool(on and end))


def clock(when=""):
    """No argument: clock on/off (Shift+Page Down calls the extension directly). With one, when the meeting ends:
    "15:15" (or "3:15", read as the afternoon), "+5" / "-5" minutes more / less, or "45" = 45 minutes from now."""
    w = when.strip()
    if not w:
        subprocess.run(SHELL_CALL + ["org.local.ZoomMeetings.ClockKey"], capture_output=True, check=False)
        return
    state, now = load(), time.time()
    end = state.get("clock_end") or clock_end(now, load_clock()["minutes"])
    if ":" in w:
        h, m = (int(x) for x in w.split(":"))
        end = datetime.now().replace(hour=h + 12 if h < 7 else h, minute=m, second=0, microsecond=0).timestamp()
    elif w[0] in "+-":
        end += int(w) * 60
    else:
        end = now + int(w) * 60
    if state.get("folder"):
        state["clock_end"] = end
        save(state)
    clock_to_shell(end=end)
    print("The clock now ends at", datetime.fromtimestamp(end).strftime("%-I:%M"))


def presenting(c):
    return {it["sourceName"]: it for it in c.get_scene_item_list("To Zoom").scene_items}[
        "Presentation"]["sceneItemEnabled"]


def camera_plugged(c):
    """Whether the camera is plugged in. Without it attendees see the
    no-camera picture in Just Camera, and no camera box while presenting, so its outline isn't shown either."""
    try:
        return os.path.exists(c.get_input_settings(CAMERA).input_settings["device_id"])
    except Exception:
        return True


def no_camera_picture(c, show, pick=False):
    """Show a random looping video from assets/no-camera, or its plain fallback picture.
    Keep videos playing while OBS is open so they are already running when the camera disconnects.
    pick chooses a fresh video at the start of each meeting."""
    items = {it["sourceName"]: it for it in c.get_scene_item_list("Just Camera").scene_items}
    videos = sorted(NO_CAMERA_VIDEOS.glob("*.mp4"))
    # always playing: OBS's own "only while active" plays it only in what OBS records, and the virtual camera merely
    # shows it, so attendees got black (OBS 32.1's obs-ffmpeg-source.c and obs_view_set_source)
    video = lambda: {"local_file": str(random.choice(videos)), "looping": True,
                     "restart_on_activate": False, "close_when_inactive": False}
    # made as the picture (no videos then), it stays the picture until "No camera" is removed in OBS: removing it here
    # left the name taken for seconds afterwards
    if NO_CAMERA in items and pick and videos and c.get_input_settings(NO_CAMERA).input_kind == "ffmpeg_source":
        c.set_input_settings(NO_CAMERA, video(), True)
    if NO_CAMERA not in items:
        if videos:
            kind, settings = "ffmpeg_source", video()
        else:
            kind, settings = "image_source", {"file": str(NO_CAMERA_PNG)}
        made = c.create_input("Just Camera", NO_CAMERA, kind, settings, show)
        c.set_scene_item_index("Just Camera", made.scene_item_id, items[CAMERA]["sceneItemIndex"] + 1)
        return
    c.set_scene_item_enabled("Just Camera", items[NO_CAMERA]["sceneItemId"], show)


def comeback():
    """Shift+Home: reset the camera box to its normal size in the nearest corner."""
    if not load().get("folder"):
        return
    box = load_box()
    aspect = box_aspects()[box["shape"]]
    h = (216 * 288 / aspect) ** 0.5
    right, bottom = box["x"] > CANVAS_W / 2 - 50, box["y"] > CANVAS_H / 2 - 50
    w = h * aspect
    box.update(on=True, h=h, x=CANVAS_W - BOX_MARGIN - w if right else BOX_MARGIN,
               y=CANVAS_H - BOX_MARGIN - h if bottom else BOX_MARGIN)
    save_box(box)
    c = obs_client()
    if c:
        apply_box(c, box)
        box_to_shell(box, visible=presenting(c) and camera_plugged(c))


def view():
    c = obs_client()
    if not c:
        return
    items = {it["sourceName"]: it for it in c.get_scene_item_list("To Zoom").scene_items}
    view = "Just Camera" if items["Presentation"]["sceneItemEnabled"] else "Presentation"
    show_to_zoom(c, view)
    box_to_shell(load_box(), visible=view == "Presentation" and camera_plugged(c))


def show_to_zoom(c, view):
    """view: "Just Camera" | "Presentation" - what attendees see. While presenting, the recording shows
    the same view with the camera box included; otherwise it shows
    the meeting as the host sees it."""
    for it in c.get_scene_item_list("To Zoom").scene_items:
        c.set_scene_item_enabled("To Zoom", it["sceneItemId"], it["sourceName"] == view)
    c.set_current_program_scene("Presentation" if view == "Presentation" else "Meeting recording")


def copy_downloads(state):
    started = datetime.fromisoformat(state["started"]).timestamp()
    dest = Path(state["folder"]) / "downloads"
    copied = 0
    if not DOWNLOADS.is_dir():
        return 0
    for f in DOWNLOADS.iterdir():
        if f.is_file() and f.stat().st_mtime >= started and not f.name.endswith((".part", ".crdownload")):
            dest.mkdir(exist_ok=True)
            if not (dest / f.name).exists():
                shutil.copy2(f, dest / f.name)
                copied += 1
    return copied


def end():
    preview(show=False)
    box_to_shell(load_box(), visible=False)
    timer_to_shell({**load_timer(), "on": False}, reset=True)
    clock_to_shell({"on": False})
    stopped = [(pid, script) for helper, script in (("box_sync_pid", "box_sync.py"), ("health_pid", "meeting_health.py"))
               if stop_helper(pid := load().get(helper), script)]
    state = record_off(quiet=True)
    if not state.get("folder"):
        keys_off()
        return
    keys_off()
    n = copy_downloads(state)
    log(state, f"meeting ended; {n} file(s) copied from Downloads")
    try:                                          # the new steps must never stop a meeting ending
        for _ in range(20):                       # the health check gone first, or it could turn it back on
            if not any(Path(f"/proc/{pid}").exists() for pid, _ in stopped):
                break
            time.sleep(0.25)
        else:
            for pid, script in stopped:
                stop_helper(pid, script, signal.SIGKILL)
            log(state, "PROBLEM: a meeting helper ignored the stop for 5 s and was killed")
        keep_in_ram(False)
    except Exception as e:
        log(state, f"PROBLEM: putting memory back to normal failed: {type(e).__name__}: {e}")
    quit_obs()
    try:
        subprocess.Popen([PY, str(Path(__file__).resolve()), "keep-obs-logs", state["folder"],
                          str(datetime.fromisoformat(state["started"]).timestamp())], start_new_session=True,
                         stdout=subprocess.DEVNULL, stderr=open(Path(state["folder"]) / "health-errors.log", "a"))
    except Exception as e:
        log(state, f"PROBLEM: OBS logs not kept: {type(e).__name__}: {e}")
    subprocess.run(["systemctl", "--user", "stop", "zoommeetings-handy-router.service"], check=False)
    handy = state.get("handy", {})
    handy_mutes_speakers(handy.get("mute_while_recording"), handy.get("running", True))
    summarize = ROOT / "tools" / "summarize.py"
    if summarize.exists() and (Path(state["folder"]) / "transcript.jsonl").exists():
        subprocess.Popen([PY, str(summarize), state["folder"]], start_new_session=True,
                         stdout=open(Path(state["folder"]) / "summarize.log", "a"), stderr=subprocess.STDOUT)
        notify("Meeting ended", "Writing the summary and email draft…")
    else:
        notify("Meeting ended", "Nothing was recorded, so there is no summary.")
    if any(Path(state["folder"]).glob("*.mkv")):     # links and passwords from the Zoom chat, read off the recording
        subprocess.Popen([PY, str(ROOT / "tools" / "chat_capture.py"), state["folder"]], start_new_session=True,
                         stdout=open(Path(state["folder"]) / "chat.log", "a"), stderr=subprocess.STDOUT)
    STATE.unlink(missing_ok=True)


def quit_obs():
    """Close OBS after the meeting, once any recording has finished saving."""
    c = obs_client()
    if c:
        for _ in range(60):
            try:
                if not c.get_record_status().output_active:
                    break
            except Exception:
                break
            time.sleep(1)
    subprocess.run(["pkill", "-TERM", "-x", "obs"], check=False)


def obs_ready():
    """Open OBS with its virtual camera on, before Zoom starts (Zoom only looks for cameras at launch)."""
    c = ensure_obs()
    if c and not c.get_virtual_cam_status().output_active:
        c.start_virtual_cam()
    for _ in range(20):                          # wait until the camera device is really there
        if c and c.get_virtual_cam_status().output_active:
            break
        time.sleep(0.25)


def status():
    state = load()
    print(json.dumps(state, indent=1) if state.get("folder") else "no meeting running")


if __name__ == "__main__":
    action = sys.argv[1] if len(sys.argv) > 1 else "status"
    commands = {"start": lambda: start(" ".join(sys.argv[2:])), "record": record, "record-on": record_on,
     "record-off": record_off, "preview": preview, "comeback": comeback,
     "view": view, "end": end, "status": status, "obs": obs_ready, "timer": timer,
     "clock": lambda: clock(" ".join(sys.argv[2:])),
     "keep-obs-logs": lambda: keep_obs_logs(*sys.argv[2:4]) if len(sys.argv) == 4 else
                              sys.exit("usage: meeting.py keep-obs-logs <meeting folder> <start, Unix time>"),
     "brief": lambda: brief(sys.argv[2] if len(sys.argv) > 2 else None)}
    if action not in commands:
        sys.exit("usage: meeting start|brief|record|record-on|record-off|view|preview|comeback|clock|timer|obs|end|status")
    commands[action]()
