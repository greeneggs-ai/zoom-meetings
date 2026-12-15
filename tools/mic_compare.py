"""Record every connected microphone at the same time, then compare them.

Usage: mic_compare.py [seconds]   -> logs/mic-compare-<time>/<mic>.wav + a short report
For each mic: speech level (loudest moments), background noise (quietest moments),
the gap between them (bigger = clearer voice), whether it clipped, and what the
transcriber heard, so the mics can be compared on the same words from the same spot.
"""
import json, subprocess, sys, time
from datetime import datetime
from pathlib import Path

import numpy as np
import soundfile as sf

ROOT = Path(__file__).resolve().parent.parent
SECS = int(sys.argv[1]) if len(sys.argv) > 1 else 25
RATE = 48000

mics = [s["name"] for s in json.loads(subprocess.run(["pactl", "-f", "json", "list", "sources"], capture_output=True, text=True).stdout)
        if s["name"].startswith("alsa_input.usb")]
out = ROOT / "logs" / f"mic-compare-{datetime.now():%Y%m%d-%H%M%S}"
out.mkdir(parents=True)
procs = {m: subprocess.Popen(["parec", f"--device={m}", "--format=s16le", f"--rate={RATE}", "--channels=1", "--raw"],
                             stdout=subprocess.PIPE) for m in mics}
time.sleep(SECS)
for p in procs.values():
    p.terminate()

sys.path.insert(0, str(ROOT / "tools"))
import sherpa_onnx
M = ROOT / "models" / "sherpa-onnx-nemo-parakeet-tdt-0.6b-v2-int8"
rec = sherpa_onnx.OfflineRecognizer.from_transducer(encoder=str(M / "encoder.int8.onnx"), decoder=str(M / "decoder.int8.onnx"),
                                                    joiner=str(M / "joiner.int8.onnx"), tokens=str(M / "tokens.txt"),
                                                    model_type="nemo_transducer", num_threads=4)
report = []
for m, p in procs.items():
    a = np.frombuffer(p.stdout.read(), dtype=np.int16).astype(np.float32) / 32768
    short = m.replace("alsa_input.usb-", "").split("-00")[0]
    sf.write(out / f"{short}.wav", a, RATE)
    win = a[: len(a) // 4800 * 4800].reshape(-1, 4800)               # 0.1 s windows
    rms = 20 * np.log10(np.sqrt((win ** 2).mean(axis=1)) + 1e-9)
    speech, noise = np.percentile(rms, 95), np.percentile(rms, 10)
    peak = 20 * np.log10(np.abs(a).max() + 1e-9)
    clipped = int((np.abs(a) > 0.99).sum())
    s = rec.create_stream(); s.accept_waveform(RATE, a); rec.decode_stream(s)
    report.append(f"{short}\n  speech {speech:.0f} dB, background {noise:.0f} dB, gap {speech - noise:.0f} dB, "
                  f"peak {peak:.0f} dB, clipped samples {clipped}\n  heard: {s.result.text}\n")
(out / "report.txt").write_text("\n".join(report))
print(out)
print("\n".join(report))
