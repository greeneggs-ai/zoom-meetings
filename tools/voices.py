#!/usr/bin/env python3
"""Name meeting voices using persistent, seconds-weighted speaker prints.

Audio dependencies are lazy. ``name_meeting(segmenter=..., embedder=...)`` can
run entirely on synthetic samples; each lower-level audio adapter is injectable
as well. Segmenters take (recording_path, track_title) and yield (start, samples).
Embedders take a 16 kHz mono float array and return a speaker vector.
"""

import argparse
from contextlib import contextmanager
import fcntl
import json
import os
import re
import subprocess
import sys
import tempfile
import time
from datetime import datetime, timedelta
from pathlib import Path
try:
    from .config import HOST_NAME, get, path as config_path, ROOT
except ImportError:
    from config import HOST_NAME, get, path as config_path, ROOT

import numpy as np

RATE = 16000
MIN_PRINT = 1.5
MIN_SEED = 3.0
LOCK_TIMEOUT = 300
DEFAULT_VAD = ROOT / "models" / "silero_vad.onnx"
RECORDING = re.compile(r"^(\d{4}-\d\d-\d\d)[_ ](\d\d)-(\d\d)-(\d\d)\.mkv$")


def people_path(value=None):
    return Path(value or os.environ.get("PEOPLE_HOME") or
                config_path("people_dir")).expanduser()


def meeting_info(folder):
    name = Path(folder).name
    return name[:15], re.sub(r"[-_]+", " ", name[15:]).strip()


def private_directory(path):
    """Create missing parents privately; do not change unrelated existing parents."""
    path = Path(path)
    if not path.exists():
        if not path.parent.exists():
            private_directory(path.parent)
        path.mkdir(mode=0o700, exist_ok=True)
    path.chmod(0o700)


@contextmanager
def people_lock(home=None, timeout=LOCK_TIMEOUT):
    """Serialize people-home updates; yield False when the bounded wait expires."""
    if not np.isfinite(timeout) or timeout < 0:
        raise ValueError("lock timeout must be finite and nonnegative")
    home = people_path(home)
    private_directory(home)
    fd = os.open(home / ".lock", os.O_RDWR | os.O_CREAT, 0o600)
    try:
        os.fchmod(fd, 0o600)
        deadline = time.monotonic() + timeout
        while True:
            try:
                fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
                break
            except BlockingIOError:
                remaining = deadline - time.monotonic()
                if remaining <= 0:
                    yield False
                    return
                time.sleep(min(0.05, remaining))
        try:
            yield True
        finally:
            fcntl.flock(fd, fcntl.LOCK_UN)
    finally:
        os.close(fd)


class StoreIncomplete(ValueError):
    """A populated sidecar has no readable matching print archive."""


def atomic_write(path, content):
    """Replace one file atomically, with private permissions even during writing."""
    path = Path(path)
    fd, temporary = tempfile.mkstemp(prefix="." + path.name + ".", dir=path.parent)
    try:
        with os.fdopen(fd, "wb") as stream:
            stream.write(content.encode("utf-8") if isinstance(content, str) else content)
            stream.flush()
            os.fsync(stream.fileno())
        os.replace(temporary, path)
    finally:
        if os.path.exists(temporary):
            os.unlink(temporary)


def unit(vector):
    vector = np.asarray(vector, dtype=np.float64)
    if vector.ndim != 1 or not np.all(np.isfinite(vector)):
        raise ValueError("a voice print must be a finite vector")
    norm = np.linalg.norm(vector)
    if norm <= 0:
        raise ValueError("a voice print must have nonzero length")
    return vector / norm


def group(vectors, threshold=0.5):
    """Reference agglomeration: merge the most alike mean prints repeatedly."""
    sums = [unit(vector).copy() for vector in vectors]
    if not sums:
        return []
    members = [[i] for i in range(len(sums))]
    cent = np.stack(sums)
    sim = cent @ cent.T
    np.fill_diagonal(sim, -np.inf)
    live = np.ones(len(sums), dtype=bool)
    while live.sum() > 1:
        masked = np.where(live[:, None] & live[None, :], sim, -np.inf)
        a, b = np.unravel_index(np.argmax(masked), masked.shape)
        if masked[a, b] < threshold:
            break
        sums[a] += sums[b]
        members[a] += members[b]
        live[b] = False
        centroid = unit(sums[a])
        row = np.stack([unit(sums[i]) if live[i] else np.zeros_like(sums[0])
                        for i in range(len(sums))]) @ centroid
        sim[a, :] = row
        sim[:, a] = row
        sim[a, a] = -np.inf
    return [(members[i], unit(sums[i])) for i in range(len(sums)) if live[i]]


class VoiceStore:
    """One seconds-weighted unit-vector part per voice and meeting.

    The NPZ keeps the public names/prints arrays plus parallel part_* arrays.
    A legacy print without parts becomes a single ``seed`` part; its historical
    meeting breakdown cannot be recovered from the old aggregate.
    """

    def __init__(self, home=None, model=None):
        self.directory = people_path(home) / "voices"
        self.path = self.directory / "titanet-small.npz"
        self.sidecar = self.directory / "titanet-small.json"
        self.metadata = {"model": str(model) if model else "titanet-small", "voices": []}
        self.names, self.prints, self.entries, self.parts = [], [], [], []
        saved_parts = None
        if self.sidecar.exists():
            self.metadata = json.loads(self.sidecar.read_text(encoding="utf-8"))
        populated = bool(self.metadata.get("voices"))
        if populated and not self.path.exists():
            raise StoreIncomplete("sidecar lists voices but print archive is missing")
        if self.path.exists():
            try:
                with np.load(self.path, allow_pickle=False) as data:
                    self.names = [str(name) for name in data["names"]]
                    self.prints = [np.array(vector, dtype=np.float64) for vector in data["prints"]]
                    fields = ("part_voices", "part_meetings", "part_seconds", "part_prints")
                    if any(field in data for field in fields):
                        saved_parts = [data[field].copy() for field in fields]
            except Exception as error:
                if populated:
                    raise StoreIncomplete("sidecar lists voices but print archive is unreadable") from error
                raise
            if len(self.names) != len(self.prints) or len(set(self.names)) != len(self.names):
                raise ValueError("invalid voice store: duplicate names or unequal arrays")
        by_name = {entry["name"]: entry for entry in self.metadata.get("voices", [])}
        for name in self.names:
            entry = dict(by_name.get(name, {}))
            entry.update(name=name, seconds=float(entry.get("seconds", 0)),
                         **{"from": list(dict.fromkeys(entry.get("from", [])))})
            self.entries.append(entry)
            self.parts.append({})
        if saved_parts is None:
            for index, entry in enumerate(self.entries):
                self.prints[index] = unit(self.prints[index])
                self.parts[index]["seed"] = self.part(self.prints[index], entry["seconds"])
        else:
            if len({len(array) for array in saved_parts}) != 1:
                raise ValueError("invalid voice store: unequal part arrays")
            for index, meeting, seconds, vector in zip(*saved_parts):
                if not 0 <= index < len(self.names) or int(index) != index:
                    raise ValueError("invalid voice store: part index")
                index, meeting = int(index), str(meeting)
                if meeting in self.parts[index]:
                    raise ValueError("invalid voice store: duplicate meeting part")
                # Preserve saved unit vectors exactly: re-normalizing on every
                # load can introduce rounding drift in otherwise identical runs.
                vector = np.array(vector, dtype=np.float64)
                if not np.allclose(vector, unit(vector), rtol=0, atol=1e-12):
                    raise ValueError("invalid voice store: non-unit part")
                seconds = float(seconds)
                if not np.isfinite(seconds) or seconds < 0:
                    raise ValueError("invalid voice store: part seconds")
                self.parts[index][meeting] = {"seconds": seconds, "vec": vector}
        for index in range(len(self.names)):
            self.refresh(index)
        if model is not None:
            self.metadata["model"] = str(model)

    def save(self):
        for index in range(len(self.names)):
            self.refresh(index)
        private_directory(self.directory.parent)
        private_directory(self.directory)
        # A file object prevents numpy from silently adding a .npz suffix.
        fd, temporary = tempfile.mkstemp(prefix=".titanet-small.", dir=self.directory)
        try:
            with os.fdopen(fd, "wb") as stream:
                parts = [(index, meeting, part["seconds"], part["vec"])
                         for index, mine in enumerate(self.parts) for meeting, part in mine.items()]
                np.savez(stream, names=np.asarray(self.names, dtype=str),
                         prints=np.stack(self.prints) if self.prints else np.empty((0, 0)),
                         part_voices=np.asarray([p[0] for p in parts], dtype=np.int64),
                         part_meetings=np.asarray([p[1] for p in parts], dtype=str),
                         part_seconds=np.asarray([p[2] for p in parts], dtype=np.float64),
                         part_prints=np.stack([p[3] for p in parts]) if parts else np.empty((0, 0)))
                stream.flush()
                os.fsync(stream.fileno())
            os.replace(temporary, self.path)
        finally:
            if os.path.exists(temporary):
                os.unlink(temporary)
        self.metadata["voices"] = self.entries
        atomic_write(self.sidecar, json.dumps(self.metadata, ensure_ascii=False, indent=2) + "\n")

    def add(self, name, vector, seconds, meeting, **metadata):
        self.names.append(name)
        self.prints.append(unit(vector))
        self.entries.append({"name": name, "seconds": float(seconds),
                             "from": [meeting], "named_by": None, "evidence": [], **metadata})
        self.parts.append({meeting: self.part(vector, seconds)})
        return len(self.names) - 1

    @staticmethod
    def part(vector, seconds):
        seconds = float(seconds)
        if not np.isfinite(seconds) or seconds < 0:
            raise ValueError("part seconds must be finite and nonnegative")
        return {"seconds": seconds, "vec": unit(vector)}

    def refresh(self, index):
        parts = self.parts[index]
        seconds = sum(part["seconds"] for part in parts.values())
        if seconds:
            self.prints[index] = unit(sum(part["vec"] * part["seconds"] for part in parts.values()))
        self.entries[index].update(seconds=seconds, **{"from": list(parts)})

    def fold(self, index, vector, seconds, meeting):
        """Replace this meeting's whole contribution, never append it twice."""
        self.parts[index][meeting] = self.part(vector, seconds)
        self.refresh(index)

    def remove(self, index):
        for collection in (self.names, self.prints, self.entries, self.parts):
            collection.pop(index)

    def replace_meeting(self, meeting, contributions):
        """Also retract parts for voices no longer heard in a successful rerun."""
        for index in reversed(range(len(self.names))):
            name = self.names[index]
            if name in contributions:
                part = contributions[name]
                self.fold(index, part["vec"], part["seconds"], meeting)
            else:
                self.parts[index].pop(meeting, None)
                self.refresh(index)
            if not self.parts[index] and re.fullmatch(r"Voice \d+", name):
                if not self.entries[index].get("named_by"):
                    self.remove(index)

    def merge(self, source, target):
        """Merge each meeting once, combining speech if both voices have a part."""
        for meeting, part in self.parts[source].items():
            if meeting in self.parts[target]:
                prior = self.parts[target][meeting]
                seconds = prior["seconds"] + part["seconds"]
                vector = prior["vec"] * prior["seconds"] + part["vec"] * part["seconds"]
                self.parts[target][meeting] = self.part(vector if seconds else prior["vec"], seconds)
            else:
                self.parts[target][meeting] = part
        self.refresh(target)
        self.remove(source)

    def match(self, vector, threshold):
        if not self.prints:
            return None, None
        scores = np.stack(self.prints) @ unit(vector)
        index = int(np.argmax(scores))
        score = float(scores[index])
        return (index if score >= threshold else None), score

    def unknown(self):
        used = set(self.names)
        number = 1
        while f"Voice {number}" in used:
            number += 1
        return f"Voice {number}"

    def own_microphone(self):
        return any(name == HOST_NAME and entry.get("source") == "own microphone"
                   for name, entry in zip(self.names, self.entries))

    def needs_microphone(self, meeting):
        return not self.own_microphone() or any(
            entry["name"] == HOST_NAME and entry.get("source") == "own microphone" and
            entry.get("microphone_meeting") == meeting for entry in self.entries)

    def replace_host(self, vector, seconds, meeting):
        for index in reversed(range(len(self.names))):
            if self.names[index] == HOST_NAME:
                self.remove(index)
        self.add(HOST_NAME, vector, seconds, meeting, source="own microphone",
                 microphone_meeting=meeting)


def vad(model=DEFAULT_VAD):
    import sherpa_onnx

    cfg = sherpa_onnx.VadModelConfig()
    cfg.silero_vad.model = str(model)
    cfg.silero_vad.min_silence_duration = 0.6
    cfg.silero_vad.min_speech_duration = 0.3
    cfg.silero_vad.max_speech_duration = 15
    cfg.sample_rate = RATE
    return sherpa_onnx.VoiceActivityDetector(cfg, buffer_size_in_seconds=60)


def others_track(mkv, title="Others", runner=None):
    """Return the audio ordinal, not ffprobe's absolute stream index."""
    runner = runner or subprocess.run
    result = runner(["ffprobe", "-v", "error", "-select_streams", "a", "-show_entries",
                     "stream=index:stream_tags=title", "-of", "json", str(mkv)],
                    capture_output=True, text=True, check=True)
    streams = json.loads(result.stdout)["streams"]
    for index, stream in enumerate(streams):
        if stream.get("tags", {}).get("title", "").casefold() == title.casefold():
            return index
    if not streams:
        raise ValueError("recording has no audio streams")
    return 1 if title.casefold() == "others" and len(streams) > 1 else 0


def segments(mkv, title="Others", *, vad_model=DEFAULT_VAD, detector_factory=None,
             track_selector=None, popen=None):
    """Reference pause cutting, with cleanup and the final partial VAD window."""
    detector = (detector_factory or vad)(vad_model)
    track = (track_selector or others_track)(mkv, title)
    proc = (popen or subprocess.Popen)(
        ["ffmpeg", "-v", "error", "-i", str(mkv), "-map", f"0:a:{track}",
         "-ac", "1", "-ar", str(RATE), "-f", "f32le", "-"], stdout=subprocess.PIPE)

    def ready():
        while not detector.empty():
            segment = detector.front
            yield segment.start / RATE, np.array(segment.samples, dtype=np.float32)
            detector.pop()

    try:
        window = detector.config.silero_vad.window_size
        buf = np.zeros(0, dtype=np.float32)
        raw_tail = b""
        while True:
            raw = proc.stdout.read(RATE * 4 * 10)
            if not raw:
                break
            raw = raw_tail + raw
            usable = len(raw) // 4 * 4
            raw_tail = raw[usable:]
            buf = np.concatenate([buf, np.frombuffer(raw[:usable], dtype=np.float32)])
            while len(buf) >= window:
                detector.accept_waveform(buf[:window])
                buf = buf[window:]
                yield from ready()
        if len(buf):
            detector.accept_waveform(np.pad(buf, (0, window - len(buf))))
        detector.flush()
        yield from ready()
        if proc.wait():
            raise RuntimeError("ffmpeg could not decode recording")
    finally:
        proc.stdout.close()
        if proc.poll() is None:
            proc.terminate()
            proc.wait()


def make_embedder(model):
    import sherpa_onnx

    cfg = sherpa_onnx.SpeakerEmbeddingExtractorConfig(model=str(model), num_threads=2)
    extractor = sherpa_onnx.SpeakerEmbeddingExtractor(cfg)

    def embed(samples):
        stream = extractor.create_stream()
        stream.accept_waveform(RATE, samples)
        stream.input_finished()
        return unit(extractor.compute(stream))

    return embed


def collect(recordings, segmenter, embedder, title):
    stretches = []
    for recording in recordings:
        match = RECORDING.match(recording.name)
        if not match:
            continue
        began = datetime.fromisoformat(f"{match[1]}T{match[2]}:{match[3]}:{match[4]}")
        for start, samples in segmenter(recording, title):
            duration = len(samples) / RATE
            stretches.append({"file": recording.name, "at": began + timedelta(seconds=float(start)),
                              "dur": duration, "vec": unit(embedder(samples))
                              if duration >= MIN_PRINT else None})
    return stretches


def cluster(stretches, threshold):
    seeds = [i for i, stretch in enumerate(stretches)
             if stretch["vec"] is not None and stretch["dur"] >= MIN_SEED]
    groups = group([stretches[i]["vec"] for i in seeds], threshold)
    groups.sort(key=lambda item: -sum(stretches[seeds[j]]["dur"] for j in item[0]))
    for index, (members, _) in enumerate(groups):
        for member in members:
            stretches[seeds[member]]["group"] = index
    if groups:
        cents = np.stack([centroid for _, centroid in groups])
        for stretch in stretches:
            if "group" not in stretch and stretch["vec"] is not None:
                scores = cents @ stretch["vec"]
                if scores.max() >= threshold:
                    stretch["group"] = int(np.argmax(scores))
    return [{"vec": centroid, "seconds": sum(stretch["dur"] for stretch in stretches
                                             if stretch.get("group") == index)}
            for index, (_, centroid) in enumerate(groups)]


def speech_part(stretches):
    """The unit, duration-weighted mean of all printed speech in a part."""
    return VoiceStore.part(sum(stretch["vec"] * stretch["dur"] for stretch in stretches),
                           sum(stretch["dur"] for stretch in stretches))


def read_transcript(folder, counts=None):
    lines, bad = [], 0
    for raw in (Path(folder) / "transcript.jsonl").read_bytes().splitlines():
        if not raw.strip():
            continue
        try:
            line = json.loads(raw.decode("utf-8"))
            if not isinstance(line, dict) or not all(
                    isinstance(line.get(key), str) for key in ("time", "iso", "speaker", "text")):
                raise ValueError("invalid transcript object")
            datetime.fromisoformat(line["iso"])
        except (ValueError, UnicodeError):
            bad += 1
            continue
        lines.append(line)
    if counts is not None:
        counts["bad_transcript_lines"] = bad
    return lines


def align(lines, stretches):
    """Reference constant clock shift (-20..20, half-second steps), then 2.5 s."""
    if not stretches:
        return 0.0, {}
    starts = np.array([stretch["at"].timestamp() for stretch in stretches])
    others = [(datetime.fromisoformat(line["iso"]).timestamp(), index)
              for index, line in enumerate(lines) if line.get("speaker") == "Others"]
    best_hits, shift = 0, 0.0
    for candidate in np.arange(-20, 20.5, 0.5):
        hits = sum(np.abs(starts + candidate - when).min() <= 1.0 for when, _ in others)
        if hits > best_hits:
            best_hits, shift = hits, float(candidate)
    matched = {}
    for when, index in others:
        distances = np.abs(starts + shift - when)
        nearest = int(np.argmin(distances))
        if distances[nearest] <= 2.5:
            matched[index] = nearest
    return shift, matched


def write_named(folder, lines, report):
    folder = Path(folder)
    # The diagnostic must survive even if a source markdown file is unreadable.
    atomic_write(folder / "voices.json", json.dumps(report, ensure_ascii=False, indent=2) + "\n")
    atomic_write(folder / "transcript.named.jsonl", "".join(
        json.dumps(line, ensure_ascii=False) + "\n" for line in lines))
    source = folder / "transcript.md"
    if source.exists():
        markdown = source.read_bytes().decode("utf-8")
        available = {}
        for line in lines:
            available.setdefault((line["time"], line["speaker"]), []).append(line)

        def replace(match):
            queue = available.get((match[2], match[3]), [])
            line = queue.pop(0) if queue else {}
            return match[1] + match[2] + " " + (line.get("who") or match[3]) + match[4]

        markdown = re.sub(r"(?m)^(\*\*)(\d\d:\d\d:\d\d) ([^\r\n]+?)(:\*\*)", replace, markdown)
    else:
        markdown = "\n\n".join(f'**{line["time"]} {line.get("who") or line["speaker"]}:** '
                                 f'{line["text"]}' for line in lines) + "\n"
    atomic_write(folder / "transcript.named.md", markdown)


def write_failure(folder, status):
    """Record failures even when the transcript itself cannot be read."""
    report = {"status": status, "bad_transcript_lines": 0}
    lines = []
    try:
        lines = [dict(line, who=HOST_NAME if line.get("speaker") == HOST_NAME else None,
                      voice_score=None) for line in read_transcript(folder, report)]
    except OSError:
        pass
    write_named(folder, lines, report)
    return report


def name_meeting(folder, people_home=None, model=None, threshold=0.5, match=0.55,
                 vad_model=None, *, min_voice_seconds=20, segmenter=None, embedder=None,
                 embedder_factory=None, lock_timeout=LOCK_TIMEOUT):
    """Name against frozen prints, then replace the meeting's stored parts.

    Report score is the cosine of the meeting part to the prior stored print.
    voice_score compares the individual stretch to that same prior print. Both
    are null for a newly created print. min_group_score is the unrounded minimum
    of the seed-centroid matching cosines, so arbitrary --match cutoffs remain
    directly comparable. Short printed stretches still attach at --threshold.
    """
    folder = Path(folder)
    home = people_path(people_home)
    model = Path(model).expanduser() if model else ROOT / "models" / "nemo_en_titanet_small.onnx"
    vad_model = Path(vad_model).expanduser() if vad_model else DEFAULT_VAD
    meeting, _ = meeting_info(folder)
    lines = []
    report = {"status": "ok", "meeting": meeting, "model": str(model),
              "threshold": threshold, "match": match, "min_voice_seconds": min_voice_seconds,
              "clock_shift_s": 0.0,
              "recordings": 0, "stretches": 0, "speech_seconds": 0.0,
              "bad_transcript_lines": 0, "others_lines": 0,
              "others_lines_matched": 0, "groups": 0, "voices": [],
              "too_little_speech": {"groups": 0, "seconds": 0.0, "lines": 0}}
    try:
        lines = [dict(line, who=HOST_NAME if line.get("speaker") == HOST_NAME else None,
                      voice_score=None) for line in read_transcript(folder, report)]
        report["others_lines"] = sum(line.get("speaker") == "Others" for line in lines)
        recordings = sorted(path for path in folder.glob("*.mkv") if RECORDING.match(path.name))
        report["recordings"] = len(recordings)
        if not 0 <= threshold <= 1 or not 0 <= match <= 1:
            raise ValueError("threshold and match must be in [0, 1]")
        if not np.isfinite(min_voice_seconds) or min_voice_seconds < 0:
            raise ValueError("min_voice_seconds must be finite and nonnegative")
        if not recordings:
            report["status"] = "no recording"
            return report
        if embedder is None:
            if not model.is_file():
                report["status"] = "missing model"
                return report
            embedder = (embedder_factory or make_embedder)(model)
        if segmenter is None:
            if not vad_model.is_file():
                report["status"] = "missing VAD model"
                return report
            segmenter = lambda recording, title: segments(recording, title, vad_model=vad_model)
        stretches = collect(recordings, segmenter, embedder, "Others")
        report.update(stretches=len(stretches),
                      speech_seconds=round(sum(stretch["dur"] for stretch in stretches), 2))
        groups = cluster(stretches, threshold)
        report["groups"] = len(groups)
        # This preview only decides whether microphone audio is needed. All
        # matching and mutation use a fresh store read under the shared lock.
        need_own = VoiceStore(home, model).needs_microphone(meeting)
        own_ready, own_part = False, None
        while True:
            if need_own and not own_ready:
                own = collect(recordings, segmenter, embedder, HOST_NAME)
                own_groups = cluster(own, threshold)
                if own_groups:
                    largest = max(range(len(own_groups)), key=lambda i: own_groups[i]["seconds"])
                    own_part = speech_part([stretch for stretch in own
                                            if stretch.get("group") == largest])
                own_ready = True
            with people_lock(home, lock_timeout) as locked:
                if not locked:
                    report["status"] = "store_busy"
                    return report
                store = VoiceStore(home, model)
                # Enrollment may have changed the host since the preview. Release
                # the lock before gathering any newly required microphone audio.
                if store.needs_microphone(meeting) and not own_ready:
                    need_own = True
                    continue
                prior_prints = {name: vector.copy() for name, vector in zip(store.names, store.prints)}
                contributions = {}
                if store.needs_microphone(meeting) and own_part is not None:
                    contributions[HOST_NAME] = own_part
                    if not store.own_microphone():
                        store.replace_host(own_part["vec"], own_part["seconds"], meeting)
                        prior_prints.pop(HOST_NAME, None)
                if not stretches or not groups:
                    store.replace_meeting(meeting, contributions)
                    store.save()
                    report["status"] = ("no speech on Others stream" if not stretches else
                                        "no speech long enough for a voice print")
                    return report
                # Freeze matches before folding, so results do not depend on processing order.
                decisions = [store.match(item["vec"], match) for item in groups]
                for item, (index, score) in zip(groups, decisions):
                    if index is None:
                        if item["seconds"] < min_voice_seconds:
                            item["label"] = None
                            report["too_little_speech"]["groups"] += 1
                            report["too_little_speech"]["seconds"] += item["seconds"]
                            continue
                        index = store.add(store.unknown(), item["vec"], item["seconds"], meeting)
                        score = None
                    item.update(label=store.names[index], group_score=score)
                labels = list(dict.fromkeys(item["label"] for item in groups if item["label"] is not None))
                meeting_parts = {}
                for label in labels:
                    mine = [stretch for stretch in stretches if stretch.get("group") is not None
                            and groups[stretch["group"]]["label"] == label]
                    part = speech_part(mine)
                    if label in contributions:
                        microphone = contributions[label]
                        part = VoiceStore.part(part["vec"] * part["seconds"] +
                                               microphone["vec"] * microphone["seconds"],
                                               part["seconds"] + microphone["seconds"])
                    meeting_parts[label] = contributions[label] = part
                store.replace_meeting(meeting, contributions)
                store.save()
                break
        report["too_little_speech"]["seconds"] = round(report["too_little_speech"]["seconds"], 2)
        shift, matches = align(lines, stretches)
        report["clock_shift_s"] = shift
        for line_index, stretch_index in matches.items():
            stretch = stretches[stretch_index]
            if stretch.get("group") is None:
                continue
            item = groups[stretch["group"]]
            if item["label"] is None:
                report["too_little_speech"]["lines"] += 1
                continue
            line = lines[line_index]
            line["who"] = item["label"]
            prior = prior_prints.get(item["label"])
            if prior is not None and stretch["vec"] is not None:
                line["voice_score"] = round(float(np.clip(stretch["vec"] @ prior, -1, 1)), 2)
            if line["who"] == HOST_NAME:
                line["note"] = f"{HOST_NAME}'s voice on the Others track"
            report["others_lines_matched"] += 1
        # Several separate groups can match one stored person. Report that voice once.
        for label in labels:
            mine = [item for item in groups if item["label"] == label]
            said = [line for line in lines if line.get("speaker") == "Others" and line["who"] == label]
            seconds = sum(item["seconds"] for item in mine)
            prior = prior_prints.get(label)
            score = (round(float(np.clip(meeting_parts[label]["vec"] @ prior, -1, 1)), 2)
                     if prior is not None else None)
            group_scores = [item["group_score"] for item in mine if item["group_score"] is not None]
            report["voices"].append({"label": label, "seconds": round(seconds, 2),
                                     "lines": len(said), "score": score, "groups": len(mine),
                                     "min_group_score": min(group_scores) if group_scores else None,
                                     "first": said[0]["time"] if said else None,
                                     "last": said[-1]["time"] if said else None})
        return report
    except StoreIncomplete:
        report["status"] = "store_incomplete"
        return report
    except ModuleNotFoundError as error:
        report["status"] = "missing sherpa_onnx" if error.name == "sherpa_onnx" else f"missing dependency: {error.name}"
        return report
    except Exception as error:
        report["status"] = f"error: {type(error).__name__}: {error}"
        return report
    finally:
        write_named(folder, lines, report)


def valid_name(name):
    return isinstance(name, str) and re.fullmatch(r"[^\W\d_]+(?:[-'’][^\W\d_]+)*", name) is not None


def enroll(folder, voice, name, evidence, people_home=None, *, named_by=None,
           namer=None, lock_timeout=LOCK_TIMEOUT, **name_options):
    if not valid_name(name):
        raise ValueError("name must be a first name, without spaces or path separators")
    with people_lock(people_home, lock_timeout) as locked:
        if not locked:
            return write_failure(folder, "store_busy")
        try:
            store = VoiceStore(people_home)
        except StoreIncomplete:
            return write_failure(folder, "store_incomplete")
        if voice not in store.names:
            raise ValueError(f"unknown stored voice: {voice}")
        source = store.names.index(voice)
        entry = store.entries[source]
        if name in store.names and name != voice:
            target = store.names.index(name)
            destination = store.entries[target]
            prior_evidence = destination.get("evidence", [])
            source_evidence = entry.get("evidence", [])
            prior_evidence = ((prior_evidence if isinstance(prior_evidence, list) else [prior_evidence]) +
                              (source_evidence if isinstance(source_evidence, list) else [source_evidence]))
            store.merge(source, target)
            entry = destination
        else:
            prior_evidence = entry.get("evidence", [])
            store.names[source] = name
            entry["name"] = name
        if not isinstance(prior_evidence, list):
            prior_evidence = [prior_evidence]
        entry["evidence"] = prior_evidence + (evidence if isinstance(evidence, list) else [evidence])
        entry["named_by"] = named_by or HOST_NAME
        store.save()
    if lock_timeout != LOCK_TIMEOUT:
        name_options["lock_timeout"] = lock_timeout
    return (namer or name_meeting)(folder, people_home=people_home, **name_options)


class QuietParser(argparse.ArgumentParser):
    def error(self, message):
        raise ValueError(message)


def parser():
    ap = QuietParser(description=__doc__)
    commands = ap.add_subparsers(dest="command", required=True, parser_class=QuietParser)
    for command in ("name", "enroll", "list"):
        child = commands.add_parser(command)
        child.add_argument("--people-home", type=Path)
        if command != "list":
            child.add_argument("--lock-timeout", type=float, default=LOCK_TIMEOUT)
            child.add_argument("folder", type=Path)
            child.add_argument("--model", type=Path)
            child.add_argument("--vad-model", type=Path)
            child.add_argument("--threshold", type=float, default=0.5)
            child.add_argument("--match", type=float, default=0.55)
            child.add_argument("--min-voice-seconds", type=float, default=20,
                               help="minimum meeting speech to create an unmatched voice (default: 20)")
        if command == "enroll":
            child.add_argument("--voice", required=True)
            child.add_argument("--name", required=True)
            child.add_argument("--evidence", required=True)
    return ap


def main(argv=None, **audio):
    args = None
    try:
        args = parser().parse_args(argv)
        options = vars(args).copy()
        command = options.pop("command")
        if command == "list":
            store = VoiceStore(options["people_home"])
            for entry in store.entries:
                print(f'{entry["name"]}\t{entry["seconds"]:g} seconds\t'
                      f'{len(entry["from"])} meetings\t{", ".join(entry["from"])}')
        elif command == "name":
            name_meeting(**options, **audio)
        else:
            enroll(**options, **audio)
    except BaseException as error:  # This end-of-meeting hook must always return 0.
        if isinstance(error, SystemExit) and error.code == 0:
            return 0
        if args is not None and getattr(args, "folder", None):
            try:
                write_failure(args.folder, f"error: {type(error).__name__}: {error}")
            except Exception:
                pass
        print(f"voices: {error}", file=sys.stderr)
    return 0


if __name__ == "__main__":
    sys.exit(main())
