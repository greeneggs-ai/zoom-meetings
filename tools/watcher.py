"""Meeting helper (systemd user service "zoommeetings-watcher"), started by start-zoom.sh when a Zoom link is
clicked or Zoom is opened from its icon. It does NOT run at login. It stays on for as long as Zoom is open, so
every meeting Zoom joins is recorded however it was joined (link, icon, or from inside Zoom), and exits once
Zoom has quit and no meeting is running.

Zoom only opens the microphone while it is in a meeting, so:
  Zoom's mic stream appears and no meeting is running       -> meeting.py start, then record-on as below
  Zoom's mic stream first appears                           -> meeting.py record-on (recording is the default;
                                                               Shift+Page Up turns it off and on)
  Zoom's mic stream has been gone for END_AFTER seconds     -> meeting.py end
  Zoom never joined within NEVER_JOINED seconds of the click -> meeting.py end (link cancelled)
The gap stops a brief audio reconnect from ending a meeting. A Zoom link clicked during the gap carries the
meeting on and waits for Zoom to join again, as at the start, so an old countdown cannot end the new meeting. start-zoom.sh marks every click by touching CLICKED. Only meetings started from a link or
by this helper ("auto") are ended here; a meeting begun by hand is ended by hand, and one ended by hand while
Zoom is still in it is not started again until Zoom next joins a meeting.

While the host dictates to Handy during the meeting (Handy opens the mic only while listening), the
speakers drop to half their volume and attendees see a small bar meter (bottom centre) bouncing
with the host's voice (drawn by OBS's Waveform add-on; see build_scenes.py); both are
undone when Handy lets go of the mic.

Every 2 s it also runs sound_check.zoom_fix(): a Zoom sound or mic stream left connected to nothing
(e.g. after a sound restart) is linked to default speaker / microphone.

And record_check: the recording and the transcript listen to whichever speaker Zoom is really
playing into (headphones included), and a pop-up says so if the recording has no picture or hears nobody.
"""
import json, os, re, subprocess, sys, time
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
MEETING = str(ROOT / "meeting")
CLICKED = ROOT / ".link-clicked"
POLL, END_AFTER, NEVER_JOINED = 0.5, 45, 15 * 60
ZOOM_GRACE = 60                                      # seconds after a click for Zoom to open before giving up on it
ZOOM_FIX_EVERY = 4                                   # polls between sound_check.zoom_fix() runs (2 s)
sys.path.insert(0, str(ROOT / "tools"))
import sound_check, record_check


def mic_users():
    """Lower-case names of the apps that have a microphone open right now."""
    out = subprocess.run(["pactl", "-f", "json", "list", "source-outputs"], capture_output=True, text=True).stdout
    try:
        streams = json.loads(out or "[]")
    except json.JSONDecodeError:
        return set()
    return {(p.get("application.process.binary", "") + " " + p.get("application.name", "")).lower()
            for p in (s.get("properties", {}) for s in streams)}


def zoom_mic_open(users=None):
    return any("zoom" in u for u in (mic_users() if users is None else users))


def handy_listening(users):
    return any("handy" in u for u in users)


def speaker_volume():
    out = subprocess.run(["pactl", "get-sink-volume", "@DEFAULT_SINK@"], capture_output=True, text=True).stdout
    m = re.search(r"(\d+)%", out)
    return int(m.group(1)) if m else None


def set_speaker_volume(pct):
    subprocess.run(["pactl", "set-sink-volume", "@DEFAULT_SINK@", f"{pct}%"], check=False)


def show_meter(show):
    """Show/hide the bar meter. OBS's "Waveform" add-on draws the bars from the mic itself."""
    try:
        sys.path.insert(0, str(ROOT / "tools"))
        import obs
        c = obs.client()
        c.set_scene_item_enabled("Rec badge", c.get_scene_item_id("Rec badge", "Voice meter").scene_item_id, show)
    except Exception:
        pass                                         # OBS closed: ducking still works


def zoom_running():
    return subprocess.run(["pgrep", "-x", "zoom"], capture_output=True).returncode == 0


def last_click():
    try:
        return CLICKED.stat().st_mtime
    except OSError:
        return 0


def meeting_state():
    """The running meeting ({} if none), or None if the file can't be read just now (skip that poll)."""
    try:
        return json.loads((ROOT / ".state.json").read_text())
    except FileNotFoundError:
        return {}
    except (OSError, json.JSONDecodeError):
        return None


def main():
    began, seen, gone = time.time(), False, None
    opened = time.time()                             # when this helper started; Zoom may still be opening
    armed = True                                     # a meeting may start when Zoom joins one (see the top)
    ducked_from = None                               # speaker volume before Handy started listening
    polls = 0
    recording = record_check.Check()
    try:
        while True:
            now, state = time.time(), meeting_state()
            if state is None:
                time.sleep(POLL)
                continue
            users = mic_users()
            if not state.get("folder"):              # no meeting: wait for Zoom to join one
                if ducked_from is not None:
                    if ducked_from:
                        set_speaker_volume(ducked_from)
                    show_meter(False)
                    ducked_from = None
                if not zoom_mic_open(users):
                    armed = True
                    if not zoom_running() and now - max(opened, last_click()) >= ZOOM_GRACE:
                        subprocess.run(["pkill", "-TERM", "-x", "obs"], check=False)   # opened for Zoom (start-zoom.sh)
                        return                       # Zoom has quit: done
                elif armed:
                    subprocess.run([MEETING, "start"], env={**os.environ, "MEETING_AUTO": "1"})
                    began, seen, gone = time.time(), False, None
                    time.sleep(POLL)
                    continue                         # the next poll turns recording on
                sys.stdout.flush()
                time.sleep(1)
                continue
            armed = False                            # ended by hand while Zoom is still in it: not again until it rejoins
            polls += 1
            if polls % ZOOM_FIX_EVERY == 0:
                try:
                    sound_check.zoom_fix()           # Zoom's sound/mic left connected to nothing -> reconnect
                except Exception as e:
                    print(f"zoom_fix failed: {e}")
                try:
                    recording.tick(state)            # black picture / others not heard -> pop-up; follow Zoom's speaker
                except Exception as e:
                    print(f"record_check failed: {e}")
            listening = handy_listening(users)
            if listening and ducked_from is None:
                ducked_from = speaker_volume()
                if ducked_from:
                    set_speaker_volume(max(ducked_from // 2, 1))
                show_meter(True)
            elif not listening and ducked_from is not None:
                if ducked_from:
                    set_speaker_volume(ducked_from)
                show_meter(False)
                ducked_from = None
            if last_click() > began:                 # a Zoom link was clicked: (re)joining, so wait as at the start
                began, seen, gone = last_click(), False, None
            if zoom_mic_open(users):
                if not seen and not state.get("recording"):
                    subprocess.Popen([MEETING, "record-on"])   # record by default once Zoom has joined
                seen, gone = True, None
            else:
                gone = gone or now
                if state.get("auto") and ((seen and now - gone >= END_AFTER) or (not seen and now - began >= NEVER_JOINED)):
                    if last_click() > began:         # a link clicked this very moment wins
                        continue
                    subprocess.run([MEETING, "end"])
                    armed = True                     # Zoom had left; its next meeting gets a new recording
                    continue
            sys.stdout.flush()
            time.sleep(POLL)
    finally:
        if ducked_from:                              # never leave the speakers turned down
            set_speaker_volume(ducked_from)
        show_meter(False)


if __name__ == "__main__":
    main()
