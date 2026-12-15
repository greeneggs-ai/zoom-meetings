"""Live meeting transcript, written as the meeting happens.

Listens to two things separately, so every line knows who spoke:
  the host  - Ubuntu's chosen microphone            (parec --device=@DEFAULT_SOURCE@)
  Others - everything the computer plays (Zoom)   (parec --device=@DEFAULT_SINK@.monitor)
           (to begin with; within 2 s record_check.py moves it onto the speaker Zoom is really playing into)
Speech is cut into phrases by the Silero voice detector and turned into text by the local
Parakeet model (nothing leaves this computer). Lines are appended to <meeting>/transcript.md
and <meeting>/transcript.jsonl as soon as each phrase ends.

Usage: live_transcribe.py <meeting folder>      (stop with SIGTERM / Ctrl+C)
"""
import difflib, json, os, signal, subprocess, sys, threading, time
from collections import deque
from datetime import datetime
from pathlib import Path
try:
    from .config import HOST_NAME, get, ROOT
except ImportError:
    from config import HOST_NAME, get, ROOT

import numpy as np
import sherpa_onnx

MODEL = ROOT / "models" / "sherpa-onnx-nemo-parakeet-tdt-0.6b-v2-int8"
RATE = 16000
THREADS = int(os.environ.get("TRANSCRIBE_THREADS", "4"))   # capped so Zoom/OBS keep the CPU they need
SOURCES = {HOST_NAME: os.environ.get("HOST_SOURCE", get("microphone_source")),
           "Others": os.environ.get("OTHERS_SOURCE", get("others_source"))}

recognizer = sherpa_onnx.OfflineRecognizer.from_transducer(
    encoder=str(MODEL / "encoder.int8.onnx"), decoder=str(MODEL / "decoder.int8.onnx"),
    joiner=str(MODEL / "joiner.int8.onnx"), tokens=str(MODEL / "tokens.txt"),
    model_type="nemo_transducer", num_threads=THREADS)
decode_lock = threading.Lock()
write_lock = threading.Lock()
stop = threading.Event()

# Echo filter: without headphones the mic also hears the other people through the speakers, so
# their words would show up twice (once as "Others", once as the host). The host's lines wait
# ECHO_HOLD seconds; if an "Others" line with nearly the same words happened at the same time,
# the host copy is dropped.
ECHO_HOLD = 3.0
ECHO_SIMILAR = 0.6
recent_others = deque(maxlen=50)          # (epoch, text)
pending_host = deque()                   # (due, epoch, started, text)


def vad():
    cfg = sherpa_onnx.VadModelConfig()
    cfg.silero_vad.model = str(ROOT / "models" / "silero_vad.onnx")
    cfg.silero_vad.min_silence_duration = 0.6
    cfg.silero_vad.min_speech_duration = 0.3
    cfg.silero_vad.max_speech_duration = 15
    cfg.sample_rate = RATE
    return sherpa_onnx.VoiceActivityDetector(cfg, buffer_size_in_seconds=60)


def is_echo(epoch, text):
    words = text.lower()
    return any(abs(epoch - t) < 6 and difflib.SequenceMatcher(None, words, o.lower()).ratio() >= ECHO_SIMILAR
               for t, o in list(recent_others))


def flush_host(folder, force=False):
    now = time.time()
    while pending_host and (force or pending_host[0][0] <= now):
        _, epoch, started, text = pending_host.popleft()
        if not is_echo(epoch, text):
            write(folder, HOST_NAME, started, text)


def heard(folder, speaker, started, text):
    epoch = started.timestamp()
    if speaker == "Others":
        recent_others.append((epoch, text))
        write(folder, speaker, started, text)
    else:
        pending_host.append((time.time() + ECHO_HOLD, epoch, started, text))


def write(folder, speaker, started, text):
    line = {"time": started.strftime("%H:%M:%S"), "iso": started.isoformat(timespec="seconds"),
            "speaker": speaker, "text": text}
    with write_lock:
        with open(folder / "transcript.jsonl", "a") as f:
            f.write(json.dumps(line) + "\n")
        with open(folder / "transcript.md", "a") as f:
            f.write(f"**{line['time']} {speaker}:** {text}\n\n")


def listen(folder, speaker, device):
    proc = subprocess.Popen(["parec", f"--device={device}", "--format=s16le", f"--rate={RATE}",
                             "--channels=1", "--latency-msec=100", "--raw",
                             f"--client-name=Meeting transcript ({speaker})"],
                            stdout=subprocess.PIPE)
    detector = vad()
    window = detector.config.silero_vad.window_size
    stream_start = time.time()
    buf = np.zeros(0, dtype=np.float32)
    def drain():
        while not detector.empty():
            seg = detector.front
            started = datetime.fromtimestamp(stream_start + seg.start / RATE)
            with decode_lock:
                s = recognizer.create_stream()
                s.accept_waveform(RATE, seg.samples)
                recognizer.decode_stream(s)
                text = s.result.text.strip()
            detector.pop()
            if text:
                heard(folder, speaker, started, text)

    try:
        while not stop.is_set():
            raw = proc.stdout.read(3200)                     # 0.1 s
            if not raw:
                break
            buf = np.concatenate([buf, np.frombuffer(raw, dtype=np.int16).astype(np.float32) / 32768])
            while len(buf) >= window:
                detector.accept_waveform(buf[:window])
                buf = buf[window:]
            drain()
    finally:
        proc.terminate()
        detector.flush()                                     # whatever was still being said
        drain()


def main():
    folder = Path(sys.argv[1]).resolve()
    folder.mkdir(parents=True, exist_ok=True)
    md = folder / "transcript.md"
    if not md.exists():
        md.write_text(f"# Live transcript - {folder.name}\n\n")
    with open(md, "a") as f:
        f.write(f"_Recording on at {datetime.now():%H:%M:%S}_\n\n")
    for sig in (signal.SIGTERM, signal.SIGINT):
        signal.signal(sig, lambda *_: stop.set())
    threads = [threading.Thread(target=listen, args=(folder, who, dev), daemon=True) for who, dev in SOURCES.items()]
    for t in threads:
        t.start()
    while not stop.is_set() and any(t.is_alive() for t in threads):
        stop.wait(0.5)
        flush_host(folder)
    stop.set()
    for t in threads:
        t.join(timeout=20)
    flush_host(folder, force=True)
    with open(md, "a") as f:
        f.write(f"_Recording off at {datetime.now():%H:%M:%S}_\n\n")


if __name__ == "__main__":
    main()
