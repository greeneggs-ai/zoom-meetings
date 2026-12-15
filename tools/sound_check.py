"""Sound check, run before and during meetings.
Before a meeting: test the default speaker and microphone for 2 seconds. Restart a stalled
sound system and test again. Warn if the microphone sends pure digital silence (often muted).
During a meeting: reconnect Zoom streams left dangling after a sound restart to the default
speaker and microphone. Zoom pins its opened device, so PipeWire may not reconnect it itself.
Log: logs/sound-check.log. Optional audio-routing examples live in system/pipewire/disabled/."""
import re, subprocess, sys, threading, time
from datetime import datetime
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
LOG = ROOT / "logs" / "sound-check.log"
RESTART = ["systemctl", "--user", "restart", "pipewire.socket", "pipewire.service",
           "pipewire-pulse.socket", "pipewire-pulse.service", "wireplumber.service"]
DANGLING_S = 3                          # Zoom links its own streams within a moment of opening them


def log(msg):
    LOG.parent.mkdir(exist_ok=True)
    with open(LOG, "a") as f:
        f.write(f"{datetime.now():%F %T} {msg}\n")


def notify(msg):
    subprocess.run(["notify-send", "-a", "Sound check", "-h", "string:x-canonical-private-synchronous:soundcheck",
                    "Sound check", msg], check=False)


def run(cmd, timeout=5):
    try:
        return subprocess.run(cmd, capture_output=True, text=True, timeout=timeout).stdout
    except subprocess.TimeoutExpired:
        return ""


def speaker_reached():
    """Play 2 s of silence to the default speaker; True if PipeWire connected it."""
    p = subprocess.Popen(["pacat", "--playback", "--client-name=Sound check", "--format=s16le", "--rate=48000",
                          "--channels=2", "--raw"], stdin=subprocess.PIPE, stderr=subprocess.DEVNULL)
    def feed():
        try:
            p.stdin.write(b"\0" * 48000 * 4 * 2)
            p.stdin.close()
        except OSError:                               # killed below once the link is seen
            pass
    threading.Thread(target=feed, daemon=True).start()
    try:
        for _ in range(6):
            time.sleep(0.3)
            if re.search(r"^Sound check:output_\w+\n\s+\|->", run(["pw-link", "-l"]), re.M):
                return True
        return False
    finally:
        p.kill()


def mic_level():
    """1.5 s from the default mic: None = no sound arrived at all, 0.0 = pure digital silence, else peak."""
    try:
        # --latency-msec: by default parec hands over 64 KB chunks (~2 s), so a short test would get nothing
        raw = subprocess.run(["timeout", "1.5", "parec", "--device=@DEFAULT_SOURCE@", "--client-name=Sound check",
                              "--latency-msec=50", "--format=float32le", "--rate=16000", "--channels=1", "--raw"],
                             capture_output=True, timeout=5).stdout
    except subprocess.TimeoutExpired:
        return None
    if len(raw) < 4000:
        return None
    import array
    return max(abs(x) for x in array.array("f", raw[:len(raw) // 4 * 4]))


def test():
    """(problems, muted) for the current sound system."""
    problems = []
    if not run(["timeout", "3", "pw-cli", "info", "0"]):
        return ["sound system not answering"], False
    if not speaker_reached():
        problems.append("speaker not connected")
    level = mic_level()
    if level is None:
        problems.append("no sound from the mic")
    return problems, level == 0.0


def check():
    problems, muted = test()
    if problems:
        log("problem: " + ", ".join(problems) + "; restarting the sound system")
        subprocess.run(RESTART, timeout=60)
        for _ in range(30):                           # wait for the speaker and mic to come back
            time.sleep(0.5)
            if run(["pactl", "get-default-sink"]).strip() and "alsa_input" in run(["pactl", "get-default-source"]):
                break
        time.sleep(1)
        problems, muted = test()
        if problems:
            log("still broken after restart: " + ", ".join(problems))
            notify("Sound still not working after a restart (" + ", ".join(problems) + "). Tell Claude.")
        else:
            log("fixed by restart")
            notify("Sound was stuck, so I restarted it. All good now.")
    else:
        log("ok")
    if muted:
        log("mic sends pure silence: microphone may be muted")
        notify("Your microphone is silent. Check its mute switch and input level.")
    return not problems


_dangling = {}                                        # port id -> first time seen unconnected


def zoom_fix():
    """Link Zoom streams that have sat connected to nothing to the default speaker / mic. Returns what it linked."""
    linked = {l.strip().split(" ", 1)[0] for l in run(["pw-link", "-lI"]).splitlines() if l.strip() and "|" not in l}
    outs = [l.strip().split(" ", 1) for l in run(["pw-link", "-oI"]).splitlines() if l.strip()]
    ins = [l.strip().split(" ", 1) for l in run(["pw-link", "-iI"]).splitlines() if l.strip()]
    now, done = time.time(), []
    zoom = [(i, n) for i, n in outs + ins if n.lower().startswith("zoom") and re.search(r":(input|output)_\w+$", n)]
    for i in list(_dangling):
        if i in linked or i not in {z[0] for z in zoom}:
            _dangling.pop(i)
    sink, source = run(["pactl", "get-default-sink"]).strip(), run(["pactl", "get-default-source"]).strip()
    for pid, name in zoom:
        if pid in linked:
            continue
        if now - _dangling.setdefault(pid, now) < DANGLING_S:
            continue
        kind, ch = re.search(r":(input|output)_(\w+)$", name).groups()
        if kind == "output":                          # Zoom's sound -> speaker playback port, same channel
            want = [f"{sink}:playback_{ch}"]
            targets = [i for i, n in ins if n in want]
            pairs = [(pid, t) for t in targets]
        else:                                         # Zoom's mic input <- microphone capture (mono feeds both)
            want = [f"{source}:capture_{ch}", f"{source}:capture_MONO"]
            targets = [i for i, n in outs if n in want][:1]
            pairs = [(t, pid) for t in targets]
        for a, b in pairs:
            subprocess.run(["pw-link", a, b], capture_output=True)
        if pairs:
            _dangling.pop(pid, None)
            done.append(name)
    if done:
        log("Zoom stream connected to nothing; linked " + ", ".join(done))
        notify("Zoom's sound or mic wasn't connected. Reconnected it.")
    return done


if __name__ == "__main__":
    sys.exit(0 if check() else 1)
