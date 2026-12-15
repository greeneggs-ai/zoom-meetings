#!/usr/bin/env python3
"""Keep verified working observations and recurring patterns for meeting people."""

from collections import Counter
import json
import os
from pathlib import Path
try:
    from .config import HOST_NAME, get, path as config_path, ROOT
    from .claude_output import result_text
except ImportError:
    from config import HOST_NAME, get, path as config_path, ROOT
    from claude_output import result_text
import re
import shlex
import subprocess
import sys
import traceback

try:
    from . import voices
except ImportError:  # Running ``python3 tools/people.py`` directly.
    import voices


RULES = f"""Working facts only: what this person asked, decided, pushed back on, liked, committed to, and the words they use.
No age, family, religion, health, private life, personality-type labels or insults. Quote exactly; never
paraphrase inside quotes. Write every line as if the person will read it. Lines by "{HOST_NAME}" (the host) are not observations about
anyone else. Ignore voices that are talking near a microphone but not to the meeting; mark them background.
Name an unnamed voice only when the transcript shows who it is at least twice (addressed by name and answering, or
naming themselves); otherwise leave the name null."""

GROUPS = (("asked", "Asked"), ("decided", "Decided"), ("pushed_back", "Pushed back"),
          ("liked", "Liked"), ("committed", "Committed"), ("words", "Words they use"))
UNKNOWN = re.compile(r"^Voice [1-9]\d*$")
HEADING = re.compile(r"(?m)^## [^\r\n]*(?:\r?\n|$)")
DATED = re.compile(r"^## (\d{4}-\d\d-\d\d)(?:\s|$)")


def read_text(path):
    # Path.read_text translates CRLF, which would change unrelated file bytes.
    return Path(path).read_bytes().decode("utf-8")


def sections(text):
    headings = list(HEADING.finditer(text))
    return [(heading.start(), headings[i + 1].start() if i + 1 < len(headings) else len(text),
             heading.group().rstrip("\r\n")) for i, heading in enumerate(headings)]


def dated_sections(text):
    return [(DATED.match(title)[1], text[start:end])
            for start, end, title in sections(text) if DATED.match(title)]


def meeting_count(text):
    identities = []
    for _, section in dated_sections(text):
        marker = re.search(r"<!-- meeting ([^\r\n<>]+) -->", section)
        identities.append(marker[1] if marker else section.splitlines()[0])
    return len(set(identities))


def too_early(count):
    return f'Too early: {count} {"meeting" if count == 1 else "meetings"} so far.'


def update_count(text):
    for start, end, title in sections(text):
        if title == "## Patterns so far":
            block = text[start:end]
            block = re.sub(r"(?m)^Too early:[^\r\n]*", too_early(meeting_count(text)), block, count=1)
            return text[:start] + block + text[end:]
    return text


def replace_patterns(text, body):
    for start, end, title in sections(text):
        if title == "## Patterns so far":
            header = HEADING.match(text, start).group()
            if not header.endswith("\n"):
                header += "\n"
            return text[:start] + header + body + "\n\n" + text[end:]
    raise ValueError("person file has no Patterns so far block")


def write_person(home, name, folder, observations, *, lock_timeout=voices.LOCK_TIMEOUT):
    if not voices.valid_name(name):
        raise ValueError("invalid first name")
    home = voices.people_path(home)
    with voices.people_lock(home, lock_timeout) as locked:
        if not locked:
            log(folder, "store_busy")
            return None
        path = home / f"{name}.md"
        text = read_text(path) if path.exists() else (
            f"# {name}\nRole: not recorded\n\n## Patterns so far\nToo early: 0 meetings so far.\n\n")
        meeting, title = voices.meeting_info(folder)
        marker = f"<!-- meeting {meeting} -->"
        replacement = f"## {meeting[:10]}" + (f" {title}" if title else "") + f"\n{marker}\n\n"
        for key, label in GROUPS:
            items = observations.get(key, [])
            if items:
                replacement += f"**{label}**\n"
                for item in items:
                    replacement += (f'- "{item}"\n' if key == "words" else
                                    f'- "{item["quote"]}" ({item["time"]})\n')
                replacement += "\n"
        for start, end, _ in sections(text):
            if marker in text[start:end].splitlines():
                text = text[:start] + replacement + text[end:]
                break
        else:
            separator = "" if not text or text.endswith("\n\n") else ("\n" if text.endswith("\n") else "\n\n")
            text += separator + replacement
        voices.atomic_write(path, update_count(text))
        return path


def log(folder, message):
    path = Path(folder) / "people.log"
    fd = os.open(path, os.O_WRONLY | os.O_APPEND | os.O_CREAT, 0o600)
    with os.fdopen(fd, "a", encoding="utf-8") as stream:
        os.chmod(path, 0o600)
        stream.write(message.rstrip("\n") + "\n")


def log_drops(folder, drops):
    log(folder, "Dropped items: " + json.dumps(dict(sorted(drops.items())), sort_keys=True))


def normalized(value):
    if not isinstance(value, str):
        return ""
    return " ".join(re.sub(r"[^\w\s]", "", value.casefold()).split())


def has_quote(quote, text):
    quote = normalized(quote)
    return bool(quote) and f" {quote} " in f" {normalized(text)} "


def clock(value):
    if not isinstance(value, str) or not re.fullmatch(r"\d\d:\d\d:\d\d", value):
        return None
    hours, minutes, seconds = map(int, value.split(":"))
    if hours > 23 or minutes > 59 or seconds > 59:
        return None
    return hours * 3600 + minutes * 60 + seconds


def close_time(first, second):
    first, second = clock(first), clock(second)
    if first is None or second is None:
        return False
    difference = abs(first - second)
    return min(difference, 86400 - difference) <= 5


def verify_quote(item, lines, person=None, *, evidence=False):
    """Return a line index and a diagnostic for every rejected quote."""
    if not isinstance(item, dict) or not normalized(item.get("quote")) or clock(item.get("time")) is None:
        return None, "invalid_quote_item"
    if "\n" in item["quote"] or "\r" in item["quote"]:
        return None, "multiline_quote"
    speaker = item.get("speaker") if evidence else person
    if not isinstance(speaker, str) or not speaker:
        return None, "missing_speaker"
    quoted = [i for i, line in enumerate(lines) if has_quote(item["quote"], line.get("text", ""))]
    if not quoted:
        return None, "quote_not_found"
    spoken = [i for i in quoted if lines[i].get("who") == speaker]
    if not spoken:
        return None, "wrong_speaker"
    nearby = [i for i in spoken if close_time(item["time"], lines[i].get("time"))]
    return (nearby[0], None) if nearby else (None, "time_outside_5s")


def run_claude(prompt, runner=None):
    model = os.environ.get("PEOPLE_MODEL") or get("people_model")
    command = "claude -p --output-format json"
    if model:
        command += " --model " + shlex.quote(model)
    result = (runner or subprocess.run)(["bash", "-ic", command],
                                        input=prompt, capture_output=True, text=True, timeout=900)
    reply = result_text(result)
    if not isinstance(reply, str):
        raise ValueError("claude result must be text")
    first, last = reply.find("{"), reply.rfind("}")
    if first < 0 or last < first:
        raise ValueError("claude result contains no JSON object")
    payload = json.loads(reply[first:last + 1])
    if not isinstance(payload, dict):
        raise ValueError("claude reply must be an object")
    return payload


def known_people(home):
    known = []
    for path in sorted(voices.people_path(home).glob("*.md")):
        lines = read_text(path).splitlines()
        title = next((line for line in lines if line.startswith("# ")), "# " + path.stem)
        role = next((line for line in lines if line.startswith("Role:")), "Role: not recorded")
        known.append(title + "\n" + role)
    return "\n\n".join(known) or "(none recorded)"


def meeting_prompt(folder, home, lines):
    labels = sorted({line["who"] for line in lines if isinstance(line.get("who"), str)
                     and UNKNOWN.fullmatch(line["who"])})
    schema = {"people": {"<Name>": {key: (["phrase"] if key == "words" else
                                          [{"quote": "...", "time": "HH:MM:SS"}])
                                    for key, _ in GROUPS}},
              "voices": {"Voice 1": {"name": None, "sure": False, "background": False,
                                       "evidence": [{"quote": "...", "time": "HH:MM:SS",
                                                     "speaker": "<who said it>"}]}}}
    return (RULES + "\n\nReturn only a JSON object of this shape:\n" + json.dumps(schema) +
            "\nUse first names. All observation quotes must belong to that person's own lines.\n"
            "For a voice name, provide at least two distinct transcript lines as evidence.\n\n"
            "Known people:\n" + known_people(home) + "\n\nUnnamed voices in this meeting:\n" +
            json.dumps(labels) + "\n\nTranscript:\n" + read_text(Path(folder) / "transcript.named.md"))


def named_current(folder):
    named = Path(folder) / "transcript.named.jsonl"
    if not named.is_file() or not (Path(folder) / "transcript.named.md").is_file():
        return False
    sources = list(Path(folder).glob("*.mkv"))
    source = Path(folder) / "transcript.jsonl"
    if source.exists():
        sources.append(source)
    return all(named.stat().st_mtime_ns > path.stat().st_mtime_ns for path in sources)


def read_named(folder):
    return [json.loads(line) for line in read_text(Path(folder) / "transcript.named.jsonl").splitlines()
            if line.strip()]


def count_person_items(data):
    if not isinstance(data, dict):
        return 1
    return sum(len(value) if isinstance(value, list) else 1 for value in data.values())


def apply_voice_reply(reply, lines, folder, home, drops, *, enroller=None, namer=None,
                      lock_timeout=voices.LOCK_TIMEOUT):
    if not isinstance(reply, dict):
        drops["invalid_voices_object"] += 1
        return set()
    heard = {line.get("who") for line in lines}
    background = set()
    accepted = []
    with voices.people_lock(home, lock_timeout) as locked:
        if not locked:
            log(folder, "store_busy")
            return None
        store = voices.VoiceStore(home)
        changed = False
        for label, data in reply.items():
            if not isinstance(data, dict):
                drops["invalid_voice_item"] += 1
                continue
            if not UNKNOWN.fullmatch(label) or label not in heard or label not in store.names:
                drops["voice_not_heard"] += 1
                continue
            if data.get("background") is True:
                store.entries[store.names.index(label)]["background"] = True
                changed = True
                background.add(label)
                if data.get("name") is not None:
                    drops["voice_is_background"] += 1
                continue
            if store.entries[store.names.index(label)].get("background") is True:
                background.add(label)
                if data.get("name") is not None:
                    drops["voice_is_background"] += 1
                continue
            if data.get("name") is None:
                continue
            if data.get("sure") is not True:
                drops["voice_not_sure"] += 1
                continue
            if data.get("background") is not False:
                drops["voice_background_not_false"] += 1
                continue
            name = data["name"]
            if not voices.valid_name(name):
                drops["invalid_voice_name"] += 1
                continue
            evidence = data.get("evidence")
            if not isinstance(evidence, list):
                drops["invalid_voice_evidence"] += 1
                continue
            verified, seen = [], set()
            for item in evidence:
                index, reason = verify_quote(item, lines, evidence=True)
                if reason:
                    drops["voice_evidence_" + reason] += 1
                elif index in seen:
                    drops["voice_evidence_duplicate_line"] += 1
                else:
                    seen.add(index)
                    verified.append(item)
            if len(verified) < 2:
                drops["voice_needs_two_quotes"] += 1
                continue
            accepted.append((label, name, verified))
        if changed:
            store.save()
    for label, name, evidence in accepted:
        result = (enroller or voices.enroll)(
            folder, label, name, evidence, people_home=home,
            named_by="claude (verified transcript evidence)",
            namer=namer or voices.name_meeting, lock_timeout=lock_timeout)
        if isinstance(result, dict) and result.get("status") in ("store_busy", "store_incomplete"):
            log(folder, result["status"])
            return None
    # Include background flags from previous meetings, not just this reply.
    for entry in voices.VoiceStore(home).entries:
        if entry.get("background") is True:
            background.add(entry["name"])
    return background


def filter_people(reply, lines, background, drops):
    if not isinstance(reply, dict):
        drops["invalid_people_object"] += 1
        return {}
    result = {}
    for name, data in reply.items():
        if name == HOST_NAME or UNKNOWN.fullmatch(name) or name in background:
            reason = "excluded_host" if name == HOST_NAME else (
                "excluded_background" if name in background else "excluded_unnamed")
            drops[reason] += count_person_items(data)
            continue
        if not voices.valid_name(name) or not isinstance(data, dict):
            drops["invalid_person"] += count_person_items(data)
            continue
        kept = {}
        for key, value in data.items():
            if key not in dict(GROUPS):
                drops["unknown_observation_group"] += len(value) if isinstance(value, list) else 1
                continue
            if not isinstance(value, list):
                drops["invalid_observation_group"] += 1
                continue
            kept[key] = []
            for item in value:
                if key == "words":
                    if not isinstance(item, str) or "\n" in item or "\r" in item or not normalized(item):
                        drops["invalid_words_item"] += 1
                    elif sum(line.get("who") == name and has_quote(item, line.get("text", ""))
                             for line in lines) < 2:
                        drops["words_need_two_lines"] += 1
                    else:
                        kept[key].append(item)
                else:
                    _, reason = verify_quote(item, lines, name)
                    if reason:
                        drops[reason] += 1
                    else:
                        kept[key].append({"quote": item["quote"], "time": item["time"]})
        if any(kept.values()):
            result[name] = kept
    return result


def meeting(folder, people_home=None, no_claude=False, *, runner=None, namer=None, enroller=None,
            lock_timeout=voices.LOCK_TIMEOUT):
    folder = Path(folder)
    home = voices.people_path(people_home)
    if not named_current(folder):
        options = {} if lock_timeout == voices.LOCK_TIMEOUT else {"lock_timeout": lock_timeout}
        result = (namer or voices.name_meeting)(folder, people_home=home, **options)
        if isinstance(result, dict) and result.get("status") in ("store_busy", "store_incomplete"):
            log(folder, result["status"])
            return
    lines = read_named(folder)
    prompt = meeting_prompt(folder, home, lines)
    if no_claude:
        print(prompt)
        return
    reply = run_claude(prompt, runner)
    drops = Counter()
    background = apply_voice_reply(reply.get("voices", {}), lines, folder, home, drops,
                                  enroller=enroller, namer=namer, lock_timeout=lock_timeout)
    if background is None:
        return
    lines = read_named(folder)  # Enrollment re-runs naming before quote validation.
    people = filter_people(reply.get("people", {}), lines, background, drops)
    log_drops(folder, drops)
    for name, observations in people.items():
        if write_person(home, name, folder, observations, lock_timeout=lock_timeout) is None:
            return


def patterns_prompt(name, text):
    return (RULES + f"\n\nFind recurring working patterns for {name} from these dated sections.\n"
            'Return only {"patterns": [{"pattern": "...", "count": 3, '
            '"dates": ["YYYY-MM-DD", "YYYY-MM-DD"]}]}.\n'
            "Use only supported dates and counts.\n\n" +
            "\n".join(section for _, section in dated_sections(text)))


def filter_patterns(reply, dates, drops):
    items = reply.get("patterns")
    if not isinstance(items, list):
        drops["invalid_patterns_list"] += 1
        return None
    kept = []
    for item in items:
        if not isinstance(item, dict):
            drops["invalid_pattern"] += 1
            continue
        pattern, count, listed = item.get("pattern"), item.get("count"), item.get("dates")
        if not isinstance(pattern, str) or not pattern.strip() or "\n" in pattern or "\r" in pattern:
            drops["invalid_pattern_text"] += 1
        elif type(count) is not int or count < 3:
            drops["pattern_count_below_three"] += 1
        elif not isinstance(listed, list) or not all(isinstance(date, str) for date in listed):
            drops["invalid_pattern_dates"] += 1
        elif len(set(listed)) < 2:
            drops["pattern_needs_two_dates"] += 1
        elif any(date not in dates for date in listed):
            drops["pattern_unknown_date"] += 1
        else:
            kept.append({"pattern": pattern.strip(), "count": count, "dates": list(dict.fromkeys(listed))})
    return kept


def patterns(name, people_home=None, no_claude=False, *, runner=None,
             lock_timeout=voices.LOCK_TIMEOUT):
    if not voices.valid_name(name):
        raise ValueError("invalid first name")
    path = voices.people_path(people_home) / f"{name}.md"
    text = read_text(path)
    prompt = patterns_prompt(name, text)
    if no_claude:
        print(prompt)
        return
    reply = run_claude(prompt, runner)
    drops = Counter()
    if not isinstance(reply.get("patterns"), list):
        drops["invalid_patterns_list"] += 1
        log_drops(voices.people_path(people_home), drops)
        return
    with voices.people_lock(people_home, lock_timeout) as locked:
        if not locked:
            log(voices.people_path(people_home), "store_busy")
            return
        # The model call may overlap a meeting writer. Preserve its new sections
        # and re-check supporting dates against the current file before writing.
        text = read_text(path)
        kept = filter_patterns(reply, {date for date, _ in dated_sections(text)}, drops)
        count = meeting_count(text)
        body = "\n".join(f'- {item["pattern"]} ({item["count"]} times: {", ".join(item["dates"])})'
                         for item in kept) if count >= 3 and kept else too_early(count)
        voices.atomic_write(path, replace_patterns(text, body))
    # Patterns has no meeting-folder argument; report its drop counts beside the person files.
    log_drops(voices.people_path(people_home), drops)


def parser():
    ap = voices.QuietParser(description=__doc__)
    ap.add_argument("folder", nargs="?", type=Path)
    ap.add_argument("--patterns", metavar="NAME")
    ap.add_argument("--people-home", type=Path)
    ap.add_argument("--lock-timeout", type=float, default=voices.LOCK_TIMEOUT)
    ap.add_argument("--no-claude", action="store_true")
    return ap


def main(argv=None, *, runner=None, namer=None, enroller=None):
    args = None
    try:
        args = parser().parse_args(argv)
        if bool(args.folder) == bool(args.patterns):
            raise ValueError("supply a meeting folder or --patterns NAME")
        if args.patterns:
            patterns(args.patterns, args.people_home, args.no_claude, runner=runner,
                     lock_timeout=args.lock_timeout)
        else:
            meeting(args.folder, args.people_home, args.no_claude, runner=runner,
                    namer=namer, enroller=enroller, lock_timeout=args.lock_timeout)
    except BaseException as error:  # Even an interrupted hook must not fail its caller.
        if isinstance(error, SystemExit) and error.code == 0:
            return 0
        # Recover the folder after a parser error, too, where it is unambiguous.
        folder = getattr(args, "folder", None)
        if folder is None and args is None:
            arguments = list(sys.argv[1:] if argv is None else argv)
            if arguments and not arguments[0].startswith("-"):
                folder = Path(arguments[0])
        destination = folder or voices.people_path(getattr(args, "people_home", None))
        try:
            log(destination, traceback.format_exc())
        except Exception:
            print(traceback.format_exc(), file=sys.stderr)
    return 0


if __name__ == "__main__":
    sys.exit(main())
