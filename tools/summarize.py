"""End-of-meeting write-up. Runs by itself when a meeting ends (or by hand: summarize.py <meeting folder>).

Reads the live transcript (the host vs Others), voice-guide.md and any copied Downloads, and asks
Claude (headless `claude -p`) for:
  summary.md                            key takeaways per person, decisions, action items,
                                        the host's commitments, open questions, coaching notes
  email-summary-<date-time>.html        a follow-up email draft in the host's voice, opening with
                                        5 subject lines to pick from and signed with the
                                        signature picture, which is inside the page
  duck-words.md                         12 positive and 12 negative words for the duck banner under
                                        the email, for the host to cut to 3-6 of each
Existing files are never overwritten; a re-run adds a numbered copy.
"""
import html, json, os, re, subprocess, sys
from datetime import datetime
from pathlib import Path

from config import ROOT, HOST_NAME, get, path as config_path
from claude_output import result_text

SIGNATURES = config_path("signature_html") if get("signature_html") else None   # the picture, inside the HTML itself

PROMPT = """You are writing up a Zoom meeting for the host, whose transcript label is "{host_name}".
Below are the host's voice guide, meeting transcript and names of files saved during the meeting.
"{host_name}" is the host's own microphone. "Others" mixes everyone else together.
Use names only when the transcript makes them clear; otherwise say "an attendee".
Speech-to-text can mishear names. Use spellings from the voice guide when supported by context.

Return ONLY a JSON object with exactly these keys:
  "title": 3-6 word meeting name, plain words (used in file names)
  "summary_md": Markdown with these sections:
      ## Key takeaways (one short list per person, starting with the host)
      ## Decisions
      ## Action items (who / what / by when, if said)
      ## Host commitments
      ## Open questions
      ## Coaching (talk vs listen balance, interruptions, hesitation or pushback,
         unanswered questions; quote a transcript time stamp for each so the host can replay it)
      Keep it tight. No filler. Times as they appear in the transcript (HH:MM:SS).
  "email_subject": a subject line in the host's style
  "email_html": a short follow-up email from the host to the other attendees, in the host's voice.
      Follow any recap example in the voice guide for shape, never facts.
      Follow the voice guide for wording, spelling, formatting and any closing afterthought.
      Tags allowed: <p>, <ul>, <li>, <br>, <b>, <i>, <u>, <a href='...'> (only addresses in the
      transcript), and <span> for formatting requested in the voice guide.
      Put HTML attributes in single quotes so the JSON stays valid.
      Write no sign-off and no name line: the signature picture goes there afterwards;
      add no pictures yourself.
      It is a DRAFT for the host to edit and send.
  "subject_lines": exactly 5 subject lines for that email. Plain text, each at most 60 characters
      (about 8 words). Single quotes inside, never double quotes. Each must be true to email_html.
      Digits, not number words. Follow the voice guide. The first is plain: what the meeting covered.
      The other 4 have more wit, in the host's voice. Use interests from the voice guide only where
      they fit; never force them. No song lyrics or private details about people. Humor aims at
      the host or the situation. Do not repeat subject lines in email_html.
  "duck_words": words for a picture banner reacting to the meeting. An object with "positive"
      and "negative" lists, exactly 12 each, for the host to cut to 3-6 of each. Each at most
      4 words and about 25 characters so it reads on a small sign. Positive: ideas, wins or wishes.
      Negative: clever ways to say no, ideally a pun on a positive one. Aim at the host or an idea,
      never at other people. Single quotes only inside them so the JSON stays valid.
  "spoken_style_notes": 0-5 NEW observations about how the host talks and thinks, taken only
      from "{host_name}" lines: phrases, framing, decisions, pushback, jokes. Skip anything
      already in the voice guide. Empty list if nothing new.

=== VOICE GUIDE ===
{voice}

=== FILES SAVED DURING THE MEETING ===
{files}

=== TRANSCRIPT ({folder}) ===
{transcript}
"""


def unique(path: Path) -> Path:
    n = 2
    out = path
    while out.exists():
        out = path.with_name(f"{path.stem}-{n}{path.suffix}")
        n += 1
    return out


def subject_block(data):
    """Show 5 subject lines above the letter. Return (HTML, None), or ("", reason) for invalid input."""
    try:
        lines = data.get("subject_lines")
        if not isinstance(lines, list):
            return "", "no list"
        blank = sum(not (isinstance(s, str) and s.strip()) for s in lines)
        if len(lines) != 5 or blank:
            return "", f"{len(lines)}" + (f" with {blank} blank" if blank else "")
        items = "".join(f"<li>{html.escape(s.strip())}</li>" for s in lines)
        return ("<div style='font-family: Arial, sans-serif; font-size: 13px; color: #555; "
                "border: 1px dashed #bbb; padding: 0 12px; margin-bottom: 12px;'>"
                "<p style='margin: 8px 0 4px;'><b>Subject line, 5 to pick from</b></p>"
                f"<ol style='margin: 0 0 8px;'>{items}</ol></div>"), None
    except Exception as e:
        return "", f"an error ({type(e).__name__})"


def duck_words(data):
    """Write numbered positive and negative banner words for the host to trim. Return (Markdown, reason)."""
    try:
        got = data.get("duck_words")
        if not isinstance(got, dict):
            return "", "no positive/negative lists"
        lists = {k: [s.strip() for s in got.get(k) or [] if isinstance(s, str) and s.strip()] for k in ("positive", "negative")}
        if not all(lists.values()):
            return "", "an empty list"
        out = "# Duck banner words: pick 3 to 6 of each\n"
        for k, items in lists.items():
            out += f"\n## {k.capitalize()}\n" + "".join(f"{n}. {s}\n" for n, s in enumerate(items, 1))
        return out, None
    except Exception as e:
        return "", f"an error ({type(e).__name__})"


def with_signatures(body):
    """Embed the signature picture so it travels with copy and paste. Replace a sign-off if present;
    otherwise put it above the FWIW afterthought or at the end. Return the unchanged letter and a reason
    if the picture cannot be added. Never raises."""
    try:
        if SIGNATURES is None or "data:image" in body:                                    # already signed: never twice
            return body, None
        pics = SIGNATURES.read_text().strip()
        if not pics.count("<img") or pics.count("<img") != pics.count('src="data:image/png;base64,'):
            return body, f"{SIGNATURES.name} does not hold a picture carried inside it"
        paragraphs = list(re.finditer(r"<p>(.*?)</p>", body, re.I | re.S))
        afterthought = next((p.start() for p in reversed(paragraphs)
                             if re.match(r"\s*(?:FWIW|BTW|FYI)\b", p[1])), len(body))
        endings = [p for p in paragraphs if p.end() <= afterthought]
        start = afterthought
        for paragraph in reversed(endings):
            text = re.sub(r"<br\s*/?>", "\n", paragraph[1], flags=re.I).strip()
            closing = re.fullmatch(r"(?:cheers|thanks|best(?: regards)?|kind regards|regards)[!,.]?(?:\s*\n[\w '’.-]+)?", text, re.I)
            name = re.fullmatch(r"[A-Z][a-z'’-]+(?: [A-Z][a-z'’-]+){0,3}", text)
            if not closing and not (name and text not in {"Hey", "Hello", "Hi"}):
                break
            start = paragraph.start()
        if start < afterthought:
            return body[:start] + f"<p>{pics}</p>" + body[afterthought:], None
        at = afterthought
        return body[:at] + f"<p>{pics}</p>" + body[at:], None
    except Exception as e:
        return body, f"an error ({type(e).__name__})"


def voices_after(folder: Path):
    """Optionally name voices and keep working notes in the configured people_dir.
    Runs separately so the write-up stands even if voice naming fails. Log: voices.log. NO_VOICES=1 skips it."""
    try:
        py, model = ROOT / ".venv" / "bin" / "python", ROOT / "models" / "nemo_en_titanet_small.onnx"
        if not get("speaker_naming") or os.environ.get("NO_VOICES") or not (py.exists() and model.exists() and (ROOT / "tools" / "voices.py").exists()):
            return
        # Use the chosen notes model, or the CLI default.
        env = dict(os.environ)
        if os.environ.get("PEOPLE_MODEL") or get("people_model"):
            env["ANTHROPIC_MODEL"] = os.environ.get("PEOPLE_MODEL") or get("people_model")
        # the model is asked only when at least 1 voice was heard on the "Others" track (a sound check has none)
        cmd = ('nice -n 19 "$0" tools/voices.py name "$2" --model "$1"; '
               'grep -q \'"label":\' "$2/voices.json" 2>/dev/null && nice -n 19 "$0" tools/people.py "$2"')
        subprocess.Popen(["bash", "-c", cmd, str(py), str(model), str(folder)], cwd=ROOT, env=env,
                         start_new_session=True, stdin=subprocess.DEVNULL,
                         stdout=open(folder / "voices.log", "a"), stderr=subprocess.STDOUT)
    except Exception:
        pass


def main():
    folder = Path(sys.argv[1]).resolve()
    try:
        transcript = (folder / "transcript.md").read_text()
        files = "\n".join(p.name for p in sorted((folder / "downloads").glob("*"))) if (folder / "downloads").exists() else "(none)"
        guide = ROOT / "voice-guide.md"
        voice = (guide if guide.exists() else ROOT / "voice-guide.example.md").read_text()
        prompt = PROMPT.format(host_name=HOST_NAME, voice=voice, files=files,
                               folder=folder.name, transcript=transcript)
        res = subprocess.run(["bash", "-ic", "claude -p --output-format json"], input=prompt,
                             capture_output=True, text=True, cwd=ROOT, timeout=900)
        reply = result_text(res)
        data = json.loads(reply[reply.index("{"): reply.rindex("}") + 1])

        stamp = folder.name[:15]                                    # YYYY-MM-DD_HHMM
        summary = unique(folder / "summary.md")
        summary.write_text(f"# {data['title']}\n\n_{folder.name}_\n\n{data['summary_md']}\n")
        block, missing = subject_block(data)                        # "" when missing: the email as before
        letter, unsigned = with_signatures(data["email_html"])      # as the model wrote it when it can't be added
        email = unique(folder / f"email-summary-{stamp}.html")
        subject = html.escape(data["email_subject"])
        email.write_text(
            "<!doctype html><html><head><meta charset='utf-8'>"
            f"<title>{subject}</title></head><body>{block}"
            f"<p><b>Subject:</b> {subject}</p><hr>"
            f"<div style='font-family: Arial, sans-serif; font-size: 14px;'>{letter}</div></body></html>\n")
        if missing:
            print(f"Subject lines missing: wanted 5 from the model, got {missing}; {email.name} was written without them.",
                  flush=True)
        if unsigned:
            print(f"Signature missing: {unsigned}; {email.name} was written without it.", flush=True)
        words, why = duck_words(data)
        if words:
            word_file = unique(folder / "duck-words.md")
            word_file.write_text(words)
            if get("banner_command"):
                try:
                    from add_duck import generate_and_add
                    print(generate_and_add(email, word_file), flush=True)
                except Exception as e:
                    print(f"Banner skipped: {e}", flush=True)
        else:
            print(f"Duck words missing: {why}; no duck-words.md written.", flush=True)

        notes = data.get("spoken_style_notes") or []
        if isinstance(notes, str):
            notes = [notes]
        notes = [n for n in notes if isinstance(n, str) and n.strip()]
        if notes:
            guide = ROOT / "voice-guide.md"
            text = voice
            if "## Spoken style (learned from meetings)" not in text:
                text = text.rstrip() + "\n\n## Spoken style (learned from meetings)\n"
            text += f"\n### {datetime.now():%Y-%m-%d} - {folder.name}\n" + "".join(f"- {n}\n" for n in notes)
            guide.write_text(text)

        # give the folder its meeting name, unless it already has one
        if len(folder.name) == 15 and data.get("title"):
            safe = "".join(ch if ch.isalnum() or ch in " -" else "" for ch in data["title"]).strip().replace(" ", "-")[:60]
            target = folder.with_name(f"{folder.name}_{safe}")
            if safe and not target.exists():
                folder.rename(target)
                folder = target
        subprocess.run(["notify-send", "-a", "Zoom meeting", "Meeting summary ready", str(folder)], check=False)
        if not os.environ.get("NO_OPEN"):
            subprocess.Popen(["xdg-open", str(folder)], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    finally:
        # after the folder has its final name, so the voice step never works in a folder that moves under it
        voices_after(folder)


if __name__ == "__main__":
    main()
