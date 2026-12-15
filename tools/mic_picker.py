"""Optional microphone picker. Run `.venv/bin/python tools/mic_picker.py` with the echo filter.

Both mics stay plugged in and live. While the host talks, this compares how clearly each mic hears
the host's voice; the mic the host is closer to feeds the noise/echo filter
("echo-cancel-capture", whose output Mic-echo-cancelled is what Zoom, Handy and OBS use).
The filter has node.autoconnect = false (61-echo-cancel.conf), so this script makes the only links.

  - "clearly" = voice frequencies only, with each mic's steady background (background noise) learned per
    frequency and subtracted first, so noise near one mic does not make it look worse
  - switches only when the other mic has been clearly clearer (SWITCH_DB) for SWITCH_SECS of speech
  - a mic that is unplugged or muted is never chosen: some mics send digital silence,
    while others only reduce the level; anything under QUIET_DB counts as muted
  - a small pop-up says which mic is now in use

It also keeps Zoom's sound on the speakers through the echo filter ("Speakers-echo-cancelled"), which has to hear
what the speakers play to take it back out of the mic. Zoom sometimes opens its speaker on "Zoom Mix"
(a silent bus for feeding apps INTO Zoom), e.g. when it reconnects straight after a sound restart while
Zoom Mix is the only speaker that exists yet.
Zoom pins that choice, so a normal move is refused; this relinks Zoom's ports by hand, every 2 s.
Log: logs/mic-picker.log
"""
import json, os, subprocess, threading, time
from collections import deque
from datetime import datetime
from pathlib import Path

import numpy as np
from config import get

ROOT = Path(__file__).resolve().parent.parent
LOG = ROOT / "logs" / "mic-picker.log"
FILTER = "echo-cancel-capture"
SPEAKERS_FILTER, SPEAKERS_FILTER_OUT, ZOOM_MIX = "echo_cancel_sink", "echo-cancel-playback", "ZoomMix"
# preferred first; any other USB mic found is added after these
KNOWN = get("microphones")
IGNORE = tuple(get("ignore_microphones"))
RATE, WIN = 16000, 1600                 # 0.1 s windows
VOICE_HZ = (250, 3500)
SPEECH_DB = 3                           # voice this far above the steady background = someone talking
SWITCH_DB, SWITCH_SECS = 6, 2.0
DEBUG = os.environ.get("MIC_PICKER_DEBUG") == "1"   # log levels/scores while talking
QUIET_DB = -40                          # room noise alone reads about -20 dB on both mics; quieter = muted
HANN = np.hanning(WIN).astype(np.float32)
_f = np.fft.rfftfreq(WIN, 1 / RATE)
BAND = (_f >= VOICE_HZ[0]) & (_f <= VOICE_HZ[1])


def log(msg):
    LOG.parent.mkdir(exist_ok=True)
    with open(LOG, "a") as f:
        f.write(f"{datetime.now():%F %T} {msg}\n")


def notify(msg):
    subprocess.run(["notify-send", "-a", "Microphone", "-h", "string:x-canonical-private-synchronous:micpicker",
                    "Microphone", msg], check=False)


class Mic:
    def __init__(self, node):
        self.node, self.name = node, KNOWN.get(node, node.split(".")[1][:20])
        self.levels = deque(maxlen=300)          # last 30 s of window levels (dB)
        self.latest = -120.0
        self.voice = -30.0                       # voice above the steady background, dB (latest window)
        self.noise = None                        # learned steady background, per frequency
        self.smooth = None
        self.score = None                        # running self.voice while talking
        self.proc = subprocess.Popen(["parec", f"--device={node}", "--format=s16le", f"--rate={RATE}",
                                      "--channels=1", "--raw", "--client-name=Mic picker (level meter)"],
                                     stdout=subprocess.PIPE)
        threading.Thread(target=self._read, daemon=True).start()

    def _read(self):
        while True:
            raw = self.proc.stdout.read(WIN * 2)
            if len(raw) < WIN * 2:
                return
            a = np.frombuffer(raw, dtype=np.int16).astype(np.float32) / 32768
            self.latest = float(20 * np.log10(np.sqrt((a * a).mean()) + 1e-9))
            self.levels.append(self.latest)
            if self.latest < QUIET_DB:                # muted: relearn the background once it's back on
                self.noise = self.smooth = None
                self.voice = -30.0
                continue
            p = np.abs(np.fft.rfft(a * HANN))[BAND] ** 2
            self.smooth = p if self.smooth is None else 0.7 * self.smooth + 0.3 * p
            if self.noise is None:
                self.noise = self.smooth.copy()
            # background settles where ~30% of quiet moments are below it, steps down faster than up,
            # so talking only nudges it up slowly
            self.noise = np.where(self.smooth < self.noise, self.noise * 0.97, self.noise * 1.013)
            excess = np.maximum(self.smooth - 3 * self.noise, 0).sum()
            self.voice = float(10 * np.log10(excess / self.noise.sum() + 1e-3))

    @property
    def alive(self):
        return self.proc.poll() is None and len(self.levels) > 10 and max(list(self.levels)[-10:]) > QUIET_DB

    def ports(self):
        out = subprocess.run(["pw-link", "-o"], capture_output=True, text=True).stdout.split()
        return [p for p in out if p.startswith(self.node + ":capture_")]

    def stop(self):
        self.proc.terminate()


def usb_mics():
    data = json.loads(subprocess.run(["pactl", "-f", "json", "list", "sources"], capture_output=True, text=True).stdout or "[]")
    names = [s["name"] for s in data if s["name"].startswith("alsa_input.usb") and not any(i in s["name"] for i in IGNORE)]
    return sorted(names, key=lambda n: list(KNOWN).index(n) if n in KNOWN else 99)


def current_links():
    """{filter input port: source port} for what's linked into the filter now."""
    links, port = {}, None
    for line in subprocess.run(["pw-link", "-l"], capture_output=True, text=True).stdout.splitlines():
        if not line.startswith(" ") and line.startswith(FILTER + ":"):
            port = line.strip()
        elif port and "|<-" in line:
            links.setdefault(port, []).append(line.split("|<-")[1].strip())
        elif not line.startswith(" "):
            port = None
    return links


def route(mic):
    """Feed only `mic` into the filter (a mono mic goes to both of the filter's channels)."""
    inputs = [f"{FILTER}:input_FL", f"{FILTER}:input_FR"]
    ports = mic.ports() if mic else []
    if len(ports) == 1:
        ports = ports * 2
    want = dict(zip(inputs, ports))
    have = current_links()
    for port, srcs in have.items():
        for src in srcs:
            if want.get(port) != src:
                subprocess.run(["pw-link", "-d", src, port], capture_output=True)
    for port, src in want.items():
        if src not in have.get(port, []):
            subprocess.run(["pw-link", src, port], capture_output=True)


def fix_zoom_speaker():
    """Move Zoom's sound off Zoom Mix, or off the bare speakers (no echo filtering), onto Speakers-echo-cancelled.
    Uses port ids, since Zoom's mic and speaker nodes share one name. Returns the nodes it moved off."""
    speakers_in = {}
    for line in subprocess.run(["pw-link", "-iI"], capture_output=True, text=True).stdout.splitlines():
        pid, name = line.strip().split(" ", 1)
        if name.startswith(SPEAKERS_FILTER + ":"):
            speakers_in[name.split(":", 1)[1]] = pid
    if not speakers_in:
        return set()                                  # echo filter not loaded: leave Zoom alone
    links, port = [], None                            # (link id, output port id, output port, input port)
    for line in subprocess.run(["pw-link", "-lI"], capture_output=True, text=True).stdout.splitlines():
        if "|->" in line:
            lid, dest = line.split("|->")
            links.append((lid.strip(), port[0], port[1], dest.strip().split(" ", 1)[1]))
        elif "|<-" not in line:
            port = line.strip().split(" ", 1)
    speakers = {d.rsplit(":", 1)[0] for _, _, p, d in links if p.startswith(SPEAKERS_FILTER_OUT + ":")}
    moved = set()
    for lid, pid, p, dest in links:
        node, pname = p.rsplit(":", 1)
        off = dest.rsplit(":", 1)[0]
        if not node.lower().startswith("zoom") or not pname.startswith("output_") or off not in speakers | {ZOOM_MIX}:
            continue
        ch = pname[len("output_"):]
        for target in ([speakers_in.get("playback_FL"), speakers_in.get("playback_FR")] if ch == "MONO" else [speakers_in.get("playback_" + ch)]):
            if target:
                subprocess.run(["pw-link", pid, target], capture_output=True)
        subprocess.run(["pw-link", "-d", lid], capture_output=True)
        moved.add(off)
    return moved


def main():
    mics, chosen, better_since, last_scan, last_dbg = {}, None, None, 0, 0
    zoom_err = None
    log("started")
    while True:
        now = time.time()
        if now - last_scan > 2:                       # mics plugged / unplugged; links still right?
            last_scan = now
            present = usb_mics()
            for n in list(mics):
                if n not in present or mics[n].proc.poll() is not None:
                    mics.pop(n).stop()
            for n in present:
                if n not in mics:
                    mics[n] = Mic(n)
                    log(f"found {mics[n].name}")
            if chosen and chosen.node not in mics:
                chosen = None
            if chosen:
                route(chosen)
            try:
                moved = fix_zoom_speaker()
                if moved:
                    log(f"Zoom's sound was going to {', '.join(sorted(moved))}; moved it to Speakers-echo-cancelled")
                    if ZOOM_MIX in moved:
                        notify("Zoom sound was going to Zoom Mix. Moved it back to the speakers.")
                zoom_err = None
            except Exception as e:                    # never let the speaker check break the mic
                if str(e) != zoom_err:
                    zoom_err = str(e)
                    log(f"Zoom speaker check failed: {e}")
        live = [m for m in mics.values() if m.alive]
        if live and (chosen is None or chosen not in live):
            new = live[0]                             # first available, preferred order
            if new is not chosen:
                chosen, better_since = new, None
                route(chosen)
                log(f"using {chosen.name} (previous one unavailable)")
                notify(f"Now using: {chosen.name}")
        # while someone is talking, keep a running "how clearly do I hear the host" score per mic
        talking = any(m.voice > SPEECH_DB for m in live)
        if talking:
            for m in live:
                m.score = m.voice if m.score is None else 0.9 * m.score + 0.1 * m.voice
            if chosen in live:
                rival = max((m for m in live if m is not chosen), key=lambda m: m.score or -99, default=None)
                if rival and rival.score is not None and chosen.score is not None and rival.score > chosen.score + SWITCH_DB:
                    better_since = better_since or now
                    if now - better_since >= SWITCH_SECS:
                        log(f"switch {chosen.name} -> {rival.name} (clarity {chosen.score:.0f} vs {rival.score:.0f} dB)")
                        chosen, better_since = rival, None
                        route(chosen)
                        notify(f"Now using: {chosen.name}")
                else:
                    better_since = None
        if DEBUG and talking and now - last_dbg > 0.5:
            last_dbg = now
            log("debug " + "  ".join(f"{m.name} level {m.latest:.0f} voice {m.voice:.0f} score {m.score or 0:.0f}" for m in live)
                + f"  using {chosen.name if chosen else '-'}")
        time.sleep(0.1)


if __name__ == "__main__":
    main()
