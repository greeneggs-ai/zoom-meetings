#!/usr/bin/env python3
"""Read-only live voice matching alongside a meeting recorder.

``run`` accepts a sample_source iterator (finite synthetic input), or a factory
called with the PulseAudio source name on every capture restart. Sources yield
16 kHz mono float32 chunks; None means a bounded idle poll. A cutter has
feed(chunk) and flush() methods yielding (start_sample, samples) pairs; pass a
cutter factory to get a fresh detector on each source change. store_loader takes
(people_home, model) and returns a voices.VoiceStore-shaped object. All audio
libraries are lazy, including the import of voices (which imports numpy).
"""

import sys

# Imports must not leave Python cache files outside the meeting folder.
sys.dont_write_bytecode = True

import argparse
from contextlib import ExitStack
from datetime import datetime
import fcntl
import json
import math
import os
from pathlib import Path
import re
import select
import signal
import stat
import subprocess
import threading
import time

RATE = 16000
CHUNK_BYTES = 3200
FOLLOW_SECONDS = 5
MAX_FAILURES = 30
OUTPUT_NAMES = {"speakers.live.jsonl", "voices_live.log", ".voices_live.pid"}


def helpers():
    try:
        from . import voices
    except ImportError:  # Direct script invocation.
        import voices
    return voices


def iso(timestamp):
    return datetime.fromtimestamp(timestamp).isoformat(timespec="milliseconds")


def replay_start(path, start_iso=None):
    if start_iso:
        return datetime.fromisoformat(start_iso).timestamp()
    match = re.match(r"(\d{4}-\d\d-\d\d)[_ ](\d\d)-(\d\d)-(\d\d)", Path(path).name)
    if not match:
        raise ValueError("replay needs --replay-start-iso or a dated recording name")
    return datetime.fromisoformat(f"{match[1]}T{match[2]}:{match[3]}:{match[4]}").timestamp()


def lookup_source(fallback, runner=None):
    """One bounded, injectable lookup; never move or alter a PulseAudio stream."""
    runner = runner or subprocess.run
    try:
        outputs = json.loads(runner(
            ["pactl", "-f", "json", "list", "source-outputs"],
            capture_output=True, text=True, check=True, timeout=0.5).stdout)
        for output in outputs:
            name = output.get("properties", {}).get("application.name", "")
            if "meeting transcript (others)" in name.lower():
                sources = json.loads(runner(
                    ["pactl", "-f", "json", "list", "sources"],
                    capture_output=True, text=True, check=True, timeout=0.5).stdout)
                for source in sources:
                    if str(source["index"]) == str(output["source"]):
                        return source["name"]
                break
    except (OSError, ValueError, KeyError, TypeError, subprocess.SubprocessError):
        pass
    return fallback


class PCMSource:
    """Nonblocking pipe reader; even a silent or wedged child yields every 0.1s."""

    def __init__(self, command, *, clock=time.time, popen=None):
        self.proc = (popen or subprocess.Popen)(
            command, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
            stdin=subprocess.DEVNULL)
        self.started = clock()
        self.pending = b""
        self.eof = False
        try:
            os.set_blocking(self.proc.stdout.fileno(), False)
        except BaseException:
            self.close()
            raise

    def __iter__(self):
        return self

    def __next__(self):
        import numpy as np

        if self.eof:
            raise StopIteration
        if not select.select([self.proc.stdout], [], [], 0.1)[0]:
            return None
        try:
            raw = os.read(self.proc.stdout.fileno(), CHUNK_BYTES)
        except BlockingIOError:
            return None
        if not raw:
            self.eof = True
            code = self.proc.wait(timeout=1)
            if code or self.pending:
                raise RuntimeError(f"audio process exited ({code}); trailing bytes={len(self.pending)}")
            raise StopIteration
        raw = self.pending + raw
        usable = len(raw) // 2 * 2
        self.pending = raw[usable:]
        return np.frombuffer(raw[:usable], dtype="<i2").astype(np.float32) / 32768.0

    def close(self):
        try:
            if self.proc.poll() is None:
                self.proc.terminate()
                try:
                    self.proc.wait(timeout=0.5)
                except subprocess.TimeoutExpired:
                    self.proc.kill()
                    self.proc.wait(timeout=0.5)
        finally:
            self.proc.stdout.close()


def capture(source, *, clock=time.time):
    return PCMSource([
        "parec", f"--device={source}", "--format=s16le", "--rate=16000",
        "--channels=1", "--latency-msec=100", "--raw", "--client-name=Voice namer",
    ], clock=clock)


def decode(path, *, clock=time.time):
    command = ["ffmpeg", "-v", "error", "-nostdin", "-i", str(path)]
    if Path(path).suffix.lower() == ".mkv":
        # Reuse the reviewed title/ordinal selection, with a bounded ffprobe.
        def probe(*args, **kwargs):
            return subprocess.run(*args, **kwargs, timeout=2)
        command += ["-map", f"0:a:{helpers().others_track(path, runner=probe)}"]
    command += ["-ac", "1", "-ar", str(RATE), "-f", "s16le", "-"]
    return PCMSource(command, clock=clock)


class SileroCutter:
    def __init__(self, model, threads=2, *, detector=None):
        import numpy as np

        if detector is None:
            if not Path(model).is_file():
                raise FileNotFoundError(f"missing VAD model: {model}")
            import sherpa_onnx

            cfg = sherpa_onnx.VadModelConfig()
            cfg.silero_vad.model = str(model)
            cfg.silero_vad.min_silence_duration = 0.6
            cfg.silero_vad.min_speech_duration = 0.3
            cfg.silero_vad.max_speech_duration = 15
            cfg.sample_rate = RATE
            cfg.num_threads = min(2, max(1, threads))
            detector = sherpa_onnx.VoiceActivityDetector(cfg, buffer_size_in_seconds=60)
        self.detector = detector
        self.window = detector.config.silero_vad.window_size
        self.pending = np.empty(0, dtype=np.float32)
        self.fed = 0

    def ready(self):
        import numpy as np

        while not self.detector.empty():
            segment = self.detector.front
            # Do not count padding at the end of a partial window as speech.
            count = max(0, min(len(segment.samples), self.fed - segment.start))
            samples = np.array(segment.samples[:count], dtype=np.float32)
            start = segment.start
            self.detector.pop()
            if len(samples):
                yield start, samples

    def feed(self, chunk):
        import numpy as np

        self.fed += len(chunk)
        self.pending = np.concatenate([self.pending, chunk])
        while len(self.pending) >= self.window:
            self.detector.accept_waveform(self.pending[:self.window])
            self.pending = self.pending[self.window:]
            yield from self.ready()

    def flush(self):
        import numpy as np

        if len(self.pending):
            self.detector.accept_waveform(np.pad(self.pending, (0, self.window - len(self.pending))))
            self.pending = np.empty(0, dtype=np.float32)
        self.detector.flush()
        yield from self.ready()


def make_voice_print(model, threads):
    if not Path(model).is_file():
        raise FileNotFoundError(f"missing voice-print model: {model}")
    import sherpa_onnx

    cfg = sherpa_onnx.SpeakerEmbeddingExtractorConfig(
        model=str(model), num_threads=min(2, max(1, threads)))
    extractor = sherpa_onnx.SpeakerEmbeddingExtractor(cfg)

    def embed(samples):
        stream = extractor.create_stream()
        stream.accept_waveform(RATE, samples)
        stream.input_finished()
        return extractor.compute(stream)
    return embed


class VoicePrinter:
    """Bound inference time and keep at most one outstanding voice print.

    A native inference failure must not hold capture, shutdown, or JSON output
    forever. A timed-out daemon is allowed to finish, but receives no more work
    while busy. It only sees samples and the read-only model, never output files.
    """

    def __init__(self, factory):
        self.factory = factory
        self.embed = None
        self.active = None

    def __call__(self, samples, *, cancelled=lambda: False, timeout=3):
        if cancelled():
            raise InterruptedError("stopping before voice print")
        if timeout <= 0 or (self.active is not None and not self.active.is_set()):
            raise TimeoutError("voice print deadline exceeded or previous print still busy")
        done = threading.Event()
        result = {}

        def compute():
            try:
                if self.embed is None:
                    self.embed = self.factory()
                result["value"] = helpers().unit(self.embed(samples))
            except BaseException as error:
                result["error"] = error
            finally:
                done.set()

        self.active = done
        threading.Thread(target=compute, name="voice-print", daemon=True).start()
        deadline = time.monotonic() + timeout
        while not done.wait(min(0.1, max(0, deadline - time.monotonic()))):
            if cancelled():
                raise InterruptedError("stopping during voice print")
            if time.monotonic() >= deadline:
                raise TimeoutError("voice print deadline exceeded")
        if "error" in result:
            raise RuntimeError(f"{type(result['error']).__name__}: {result['error']}") from result["error"]
        return result["value"]


def load_store(home, model):
    # VoiceStore.__init__ only reads; never enter people_lock or call save.
    return helpers().VoiceStore(home, model)


def named(label, entry):
    return bool(label.strip()) and not re.fullmatch(r"Voice\s+\d+", label, re.I) and not entry.get("background")


def candidate_prints(store, index, vector, min_part_seconds):
    """Freeze a voice's blended print and eligible meeting prints once per run."""
    import numpy as np

    blended = helpers().unit(vector).copy()
    candidates = [blended]
    parts = getattr(store, "parts", ())
    if not min_part_seconds or index >= len(parts):
        return tuple(candidates)
    mine = parts[index]
    # A legacy seed is just the original blended print, not another meeting.
    if not mine or set(mine) == {"seed"}:
        return tuple(candidates)
    for part in mine.values():
        try:
            seconds = float(part["seconds"])
            if not math.isfinite(seconds) or seconds < min_part_seconds:
                continue
            candidate = np.asarray(part["vec"], dtype=np.float64)
            if candidate.shape != blended.shape or not np.all(np.isfinite(candidate)):
                continue
            scale = np.max(np.abs(candidate))
            if not scale:
                continue
            # Scaling first also handles very large or very small finite prints.
            candidates.append(helpers().unit(candidate / scale))
        except (KeyError, TypeError, ValueError, OverflowError):
            continue
    return tuple(candidates)


class StopSignals:
    """Share one stop flag from CLI parsing through startup and capture."""

    def __init__(self):
        self.requested = False
        self.previous = {}

    def on_signal(self, number, frame):
        self.requested = True

    def __enter__(self):
        for number in (signal.SIGTERM, signal.SIGINT):
            try:
                self.previous[number] = signal.signal(number, self.on_signal)
            except ValueError:  # run() may also be embedded in a worker thread.
                pass
        return self

    def __exit__(self, *exc):
        for number, handler in self.previous.items():
            signal.signal(number, handler)


class Files:
    """Keep open handles through folder renames, reject symlinks and hard links."""

    def __init__(self, folder, stack):
        self.folder = Path(folder)
        self.root = os.open(folder, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW | os.O_CLOEXEC)
        stack.callback(os.close, self.root)
        self.identity = os.fstat(self.root)
        self.stack = stack
        self.created = {}

    def open(self, name, flags):
        if name not in OUTPUT_NAMES:
            raise ValueError("unexpected output name")
        flags |= os.O_CREAT | os.O_NOFOLLOW | os.O_NONBLOCK | os.O_CLOEXEC
        try:
            fd = os.open(name, flags | os.O_EXCL, 0o600, dir_fd=self.root)
        except FileExistsError:
            fd = os.open(name, flags, 0o600, dir_fd=self.root)
        else:
            self.created[name] = os.fstat(fd)
        self.stack.callback(os.close, fd)
        info = os.fstat(fd)
        if not stat.S_ISREG(info.st_mode) or info.st_nlink != 1:
            raise ValueError(f"unsafe output file: {name}")
        return fd

    def discard_created(self, name):
        """Undo a provisional pid file when stopped before opening the output."""
        original = self.created.get(name)
        if original is None:
            return
        try:
            current = os.stat(name, dir_fd=self.root, follow_symlinks=False)
            if (current.st_dev, current.st_ino) == (original.st_dev, original.st_ino):
                os.unlink(name, dir_fd=self.root)
        except OSError:
            pass

    def stream(self, name):
        fd = self.open(name, os.O_WRONLY | os.O_APPEND)
        os.fchmod(fd, 0o600)
        # Own a duplicate so ExitStack can close streams and descriptors safely.
        return self.stack.enter_context(os.fdopen(os.dup(fd), "a", encoding="utf-8", buffering=1))

    def gone(self):
        try:
            info = os.stat(self.folder, follow_symlinks=False)
            return (info.st_dev, info.st_ino) != (self.identity.st_dev, self.identity.st_ino)
        except OSError:
            return True

    def stop_file(self):
        try:
            os.stat(".voices_live.stop", dir_fd=self.root, follow_symlinks=False)
            return True
        except FileNotFoundError:
            return False


def run(folder, people_home=None, model=None, vad_model=None, source=None,
        match=0.55, min_print_seconds=1.5, threads=2, heartbeat=60, max_hours=6,
        replay=None, replay_speed=1.0, replay_start_iso=None, min_part_seconds=30, *, sample_source=None,
        cutter=None, voice_print=None, clock=None, sleep=time.sleep,
        source_lookup=None, store_loader=None, decoder=None, _stop=None):
    """Run one namer, returning zero on every exit. See module docstring for seams."""
    try:
        with ExitStack() as stack:
            stop = _stop if _stop is not None else stack.enter_context(StopSignals())
            if stop.requested or os.environ.get("NO_VOICES_LIVE") == "1":
                return 0
            return _run(folder, people_home, model, vad_model, source, match,
                        min_print_seconds, threads, heartbeat, max_hours, replay,
                        replay_speed, replay_start_iso, min_part_seconds,
                        sample_source=sample_source, cutter=cutter, voice_print=voice_print,
                        clock=clock, sleep=sleep, source_lookup=source_lookup,
                        store_loader=store_loader, decoder=decoder, stop=stop)
    except BaseException:
        return 0


def _run(folder, people_home, model, vad_model, source, match, min_print_seconds,
         threads, heartbeat, max_hours, replay, replay_speed, replay_start_iso,
         min_part_seconds, *, sample_source, cutter, voice_print, clock, sleep,
         source_lookup, store_loader, decoder, stop):
    if os.environ.get("NO_VOICES_LIVE") == "1":
        return 0
    try:
        os.nice(19)
    except OSError:
        pass
    # Production deadlines survive wall-clock adjustments. A supplied clock also
    # drives deadlines, so synthetic runs need only one fake clock.
    timer = time.monotonic if clock is None else clock
    clock = time.time if clock is None else clock
    log = None
    output = None
    stop_reason = "disabled"
    stream = None
    detector = None
    stream_start = None
    fed = 0

    def report(message):
        if log is not None:
            try:
                log.write(f"{iso(clock())} {message}\n")
            except (OSError, ValueError):
                pass

    def emit(value):
        output.write(json.dumps(value, ensure_ascii=False, allow_nan=False) + "\n")
        output.flush()

    def close_stream():
        nonlocal stream
        if stream is not None:
            try:
                close = getattr(stream, "close", None)
                if close:
                    close()
            except Exception as error:
                report(f"capture cleanup: {type(error).__name__}: {error}")
            stream = None

    def event_time():
        return stream_start + fed / RATE if replay and stream_start is not None else clock()

    try:
        with ExitStack() as stack:
            if stop.requested:
                return 0
            files = Files(folder, stack)
            if stop.requested:
                return 0
            pid = files.open(".voices_live.pid", os.O_RDWR)
            try:
                fcntl.flock(pid, fcntl.LOCK_EX | fcntl.LOCK_NB)
            except BlockingIOError:
                print("already running", file=sys.stderr)
                return 0
            stack.callback(lambda: files.discard_created(".voices_live.pid")
                           if stop.requested and output is None else None)
            if stop.requested:
                return 0
            output = files.stream("speakers.live.jsonl")
            try:
                if stop.requested:
                    return 0
                os.fchmod(pid, 0o600)
                os.ftruncate(pid, 0)
                os.write(pid, f"{os.getpid()}\n".encode("ascii"))
                log = files.stream("voices_live.log")
                began = timer()
                if not all(math.isfinite(value) for value in
                           (match, min_print_seconds, min_part_seconds, heartbeat, max_hours, replay_speed)):
                    raise ValueError("options must be finite")
                if (not 0 <= match <= 1 or min_print_seconds < 0 or min_part_seconds < 0
                        or heartbeat <= 0 or max_hours <= 0 or replay_speed < 0):
                    raise ValueError("invalid matching, timing or replay option")
                threads = min(2, max(1, int(threads)))
                home = helpers().people_path(people_home)
                model = Path(model).expanduser() if model else helpers().ROOT / "models" / "nemo_en_titanet_small.onnx"
                vad_model = Path(vad_model).expanduser() if vad_model else helpers().DEFAULT_VAD
                rows = []
                try:
                    store = (store_loader or load_store)(home, model)
                    if not len(store.names) == len(store.prints) == len(store.entries):
                        raise ValueError("incomplete voice store")
                    rows = [(str(label), candidate_prints(store, index, vector, min_part_seconds), dict(entry))
                            for index, (label, vector, entry) in
                            enumerate(zip(store.names, store.prints, store.entries))]
                except Exception as error:
                    report(f"voice store unavailable: {type(error).__name__}: {error}")
                if stop.requested:
                    return 0
                fallback = source or os.environ.get("OTHERS_SOURCE") or helpers().get("others_source")
                lookup = source_lookup or lookup_source

                def find_source():
                    try:
                        return lookup(fallback) or fallback
                    except Exception as error:
                        report(f"source lookup: {type(error).__name__}: {error}")
                        return current_source

                current_source = fallback
                if replay:
                    stream_start = replay_start(replay, replay_start_iso)
                else:
                    current_source = find_source()
                if stop.requested:
                    return 0
                emit({"started": iso(event_time()), "version": 1, "source": current_source,
                      "match": match, "min_print_seconds": min_print_seconds,
                      "people": [label for label, _, entry in rows if named(label, entry)],
                      "mode": "replay" if replay else "live"})
                next_heartbeat = (event_time() if replay else timer()) + heartbeat
                next_lookup = timer() + FOLLOW_SECONDS
                failures = 0
                sequence = 0
                printer = VoicePrinter(lambda: voice_print if voice_print is not None else make_voice_print(model, threads))
                one_shot = sample_source is not None and not callable(sample_source)

                def check():
                    if stop.requested:
                        return "signal"
                    if files.gone():
                        return "folder_gone"
                    if files.stop_file():
                        return "stop_file"
                    if timer() - began >= max_hours * 3600:
                        return "max_hours"
                    return None

                def tick():
                    nonlocal next_heartbeat, next_lookup, current_source, detector
                    at = event_time() if replay else timer()
                    if at >= next_heartbeat:
                        emit({"heartbeat": iso(event_time())})
                        next_heartbeat += (math.floor((at - next_heartbeat) / heartbeat) + 1) * heartbeat
                    if not replay and timer() >= next_lookup:
                        next_lookup = timer() + FOLLOW_SECONDS
                        desired = find_source()
                        if desired != current_source:
                            close_stream()
                            flush()
                            detector = None
                            report(f"source restart: {current_source} -> {desired}")
                            current_source = desired
                            emit({"source": desired, "at": iso(clock())})

                def pause(seconds):
                    deadline = timer() + seconds
                    while timer() < deadline:
                        reason = check()
                        if reason:
                            return reason
                        tick()
                        sleep(min(0.1, max(0, deadline - timer())))
                    return check()

                def stretches(items):
                    nonlocal sequence
                    for offset, samples in items:
                        sequence += 1
                        duration = len(samples) / RATE
                        at = stream_start + offset / RATE
                        row = {"id": sequence, "start_iso": iso(at), "end_iso": iso(at + duration),
                               "speech_s": round(duration, 6), "who": None, "score": None,
                               "best": None, "runner_up": None, "runner_up_score": None, "reason": None}
                        if duration < min_print_seconds:
                            row["reason"] = "too_short"
                        elif not rows:
                            row["reason"] = "no_people"
                        else:
                            try:
                                # Leave time for VAD's trailing silence and the JSON write.
                                age = 0 if replay else max(0, clock() - (at + duration))
                                vector = printer(samples, cancelled=check, timeout=min(3, 4.5 - age))
                                scores = sorted(((max(float(print_ @ vector) for print_ in prints), label, entry)
                                                 for label, prints, entry in rows), key=lambda item: -item[0])
                                score, label, entry = scores[0]
                                row.update(best=label, score=max(-1.0, min(1.0, score)))
                                if len(scores) > 1:
                                    row.update(runner_up=scores[1][1],
                                               runner_up_score=max(-1.0, min(1.0, scores[1][0])))
                                if score < match:
                                    row["reason"] = "below_match"
                                elif entry.get("background"):
                                    row["reason"] = "background"
                                elif not named(label, entry):
                                    row["reason"] = "unnamed_voice"
                                else:
                                    row["who"] = label
                            except Exception as error:
                                row["reason"] = "error"
                                report(f"voice print {sequence}: {type(error).__name__}: {error}")
                        emit(row)

                def flush():
                    if detector is not None:
                        stretches(detector.flush())

                while True:
                    stop_reason = check()
                    if stop_reason:
                        break
                    tick()
                    if stream is None:
                        # Cutter failures disable this helper; they are not capture failures.
                        detector = cutter() if callable(cutter) else cutter
                        if detector is None:
                            detector = SileroCutter(vad_model, threads)
                        try:
                            if sample_source is not None:
                                stream = iter(sample_source(current_source) if callable(sample_source) else sample_source)
                            elif replay:
                                stream = iter((decoder or decode)(replay, clock=clock))
                            else:
                                stream = iter(capture(current_source, clock=clock))
                            if not replay:
                                stream_start = getattr(stream, "started", None)
                                if stream_start is None:
                                    stream_start = clock()
                            fed = 0
                            pace_start = timer()
                        except Exception as error:
                            report(f"capture attempt {failures + 1}: {type(error).__name__}: {error}")
                            failures += 1
                            if replay or failures >= MAX_FAILURES:
                                stop_reason = "capture_failed"
                                break
                            stop_reason = pause(2)
                            if stop_reason:
                                break
                            continue
                    try:
                        chunk = next(stream)
                    except StopIteration:
                        flush()
                        close_stream()
                        detector = None
                        if replay or one_shot:
                            stop_reason = "end_of_file"
                            break
                        error = RuntimeError("parec exited")
                    except Exception as failure:
                        error = failure
                    else:
                        if chunk is not None and len(chunk):
                            failures = 0
                            fed += len(chunk)
                            stretches(detector.feed(chunk))
                            if replay and replay_speed:
                                stop_reason = pause(max(0, pace_start + fed / RATE / replay_speed - timer()))
                                if stop_reason:
                                    break
                        continue
                    report(f"capture attempt {failures + 1}: {type(error).__name__}: {error}")
                    close_stream()
                    flush()
                    detector = None
                    failures += 1
                    if replay or failures >= MAX_FAILURES:
                        stop_reason = "capture_failed"
                        break
                    stop_reason = pause(2)
                    if stop_reason:
                        break
                flush()
            except BaseException as error:
                stop_reason = "signal" if isinstance(error, KeyboardInterrupt) or stop.requested else "disabled"
                report(f"{type(error).__name__}: {error}")
            finally:
                close_stream()
                if output is not None:
                    try:
                        emit({"stopped": iso(event_time()),
                              "reason": "signal" if stop.requested else stop_reason or "disabled"})
                    except (OSError, ValueError):
                        pass
    except BaseException:
        # Missing folders, unsafe output paths, permission errors: stay quiet.
        pass
    finally:
        close_stream()
    return 0


class QuietParser(argparse.ArgumentParser):
    def error(self, message):
        raise ValueError(message)


def parser():
    ap = QuietParser(description=__doc__)
    ap.add_argument("folder", type=Path)
    ap.add_argument("--people-home", type=Path)
    ap.add_argument("--model", type=Path)
    ap.add_argument("--vad-model", type=Path)
    ap.add_argument("--source")
    ap.add_argument("--match", type=float, default=0.55)
    ap.add_argument("--min-print-seconds", type=float, default=1.5)
    ap.add_argument("--min-part-seconds", type=float, default=30)
    ap.add_argument("--threads", type=int, default=2)
    ap.add_argument("--heartbeat", type=float, default=60)
    ap.add_argument("--max-hours", type=float, default=6)
    ap.add_argument("--replay", type=Path)
    ap.add_argument("--replay-speed", type=float, default=1.0)
    ap.add_argument("--replay-start-iso")
    return ap


def main(argv=None, **dependencies):
    try:
        with StopSignals() as stop:
            if os.environ.get("NO_VOICES_LIVE") == "1":
                return 0
            options = vars(parser().parse_args(argv))
            if stop.requested:
                return 0
            return run(**options, **dependencies, _stop=stop)
    except BaseException:
        return 0


if __name__ == "__main__":
    sys.exit(main())
