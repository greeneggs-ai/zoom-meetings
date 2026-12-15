"""Tests the 5 subject lines at the top of the wrap-up email and the signature picture in place of a sign-off
without asking Claude: a stand-in for `claude -p` gives summarize.py a made-up answer, in a
made-up meeting folder inside the scratch folder.
5 lines: a box above the letter, the rest as before. None, 4, 6 or a blank one: the email exactly as before, the
summary still written, and 1 line in the log.
Style follows the voice guide. The prompt asks for duck words; duck-words.md holds the 2 lists, or 1 log line says why not.
Signature: the signature picture is inside the page, the same bytes as the signature picture,
shown 105 x 24. A "Cheers!" / "Test Sender" sign-off the model wrote anyway is replaced by it.
No sign-off: above the FWIW line, or at the end. Never twice. Picture file missing or holding no picture: the
email without it, and 1 line in the log.
Never touches meetings/ or the project's voice-guide.md and deletes nothing.
Usage: .venv/bin/python tools/summarize_test.py <empty scratch folder>"""
import base64, contextlib, html, io, json, os, re, subprocess, sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
# Load defaults before importing the writer, without reading personal config.json.
import types
ROOT = Path(__file__).resolve().parent.parent
config = types.ModuleType("config")
config.ROOT = ROOT
config.SETTINGS = json.loads((ROOT / "config.example.json").read_text())
config.HOST_NAME = config.SETTINGS["host_name"]
config.get = config.SETTINGS.__getitem__
config.path = lambda key: ROOT / config.get(key)
sys.modules["config"] = config
import summarize
from PIL import Image

SUBJECT = "Fries With That"
BODY = ("<p>Hey folks,</p><p>Test recap: 3 things.</p><p>Cheers!<br>Test Sender</p>"
        "<p>FWIW, this is extra test text.</p>")
SIG = None
PICS = None
SIGNED = None
DUCKS = {"positive": [f"Fries {n}" for n in range(1, 13)], "negative": [f"Hold the pickles {n}" for n in range(1, 13)]}
FIVE = ["an attendee demo and 3 next steps", "Do You Want Fries With That?", "Q&A: Hold the Pickles",
        "Order Up: 3 Things to Try", "A test plan and next steps"]


def old_email(subject, body):
    """The email exactly as summarize.py writes it without the box of subject lines."""
    return ("<!doctype html><html><head><meta charset='utf-8'>"
            f"<title>{subject}</title></head><body>"
            f"<p><b>Subject:</b> {subject}</p><hr>"
            f"<div style='font-family: Arial, sans-serif; font-size: 14px;'>{body}</div></body></html>\n")


def pictures(text):
    """The pictures inside a page, as bytes, in page order."""
    return [base64.b64decode(b) for b in re.findall(r'<img[^>]*src="data:image/png;base64,([A-Za-z0-9+/=]+)"', text)]


def run(out, case, lines, body=BODY, ducks=DUCKS, subject=SUBJECT, notes=None, exit_code=0, chatter=False):
    """One write-up in a new folder. Returns (email text or None, log text, prompt sent, summary.md written?)."""
    folder = out / case / "2026-11-13_1000_Test-Meeting"          # already named, so summarize.py won't rename it
    folder.mkdir(parents=True)
    (folder / "transcript.md").write_text(f"**10:00:01 {summarize.HOST_NAME}:** Test meeting.\n")
    answer = {"title": "Test Meeting", "summary_md": "## Decisions\n- none\n", "email_subject": subject,
              "email_html": body, "spoken_style_notes": notes or []}
    if ducks is not None:
        answer["duck_words"] = ducks
    if lines is not None:
        answer["subject_lines"] = lines
    sent, real_run, log = {}, subprocess.run, io.StringIO()

    def fake_run(cmd, *a, **k):
        if "claude -p" in " ".join(cmd):
            sent["prompt"] = k.get("input", "")
            stdout = json.dumps({"result": json.dumps(answer)})
            if chatter:
                stdout = 'shell startup\n{"result": "old result"}\n' + stdout + '\nshell done\n'
            return subprocess.CompletedProcess(cmd, exit_code, stdout, "test CLI failed" if exit_code else "")
        if "--out" in cmd:
            Path(cmd[cmd.index("--out") + 1]).write_bytes(b"invalid GIF")
        return subprocess.CompletedProcess(cmd, 0, "", "")             # notify-send: no pop-up during a test

    subprocess.run, sys.argv = fake_run, ["summarize.py", str(folder)]
    try:
        with contextlib.redirect_stdout(log), contextlib.redirect_stderr(log):
            summarize.main()
    except Exception as e:
        log.write(f"summarize.py stopped: {type(e).__name__}: {e}\n")
    finally:
        subprocess.run = real_run
    emails = sorted(folder.glob("email-summary-*.html"))
    return (emails[0].read_text() if emails else None), log.getvalue(), sent.get("prompt", ""), (folder / "summary.md").exists()


def main():
    if len(sys.argv) != 2:
        sys.exit("Usage: .venv/bin/python tools/summarize_test.py <empty scratch folder>")
    out = Path(sys.argv[1])
    if out.exists() and (not out.is_dir() or any(out.iterdir())):    # never delete anything: an empty or new folder only
        sys.exit(f"{out} is not an empty folder. Give this test a new or empty scratch folder; it deletes nothing.")
    out.mkdir(parents=True, exist_ok=True)
    global SIG, PICS, SIGNED
    SIG = out / "signature"
    SIG.mkdir()
    image = SIG / "signature.png"
    Image.new("RGB", (210, 48), "navy").save(image)
    PICS = ('<img alt="Signature" width="105" height="24" '
            f'src="data:image/png;base64,{base64.b64encode(image.read_bytes()).decode()}">')
    summarize.SIGNATURES = SIG / "signature_inline.html"
    summarize.SIGNATURES.write_text(PICS)
    SIGNED = BODY.replace("<p>Cheers!<br>Test Sender</p>", f"<p>{PICS}</p>")
    config.SETTINGS["banner_command"] = ""
    os.environ.update(NO_OPEN="1", NO_VOICES="1")
    results = []

    def check(label, cond):
        results.append(bool(cond))
        print(f"{'PASS' if cond else 'FAIL'}  {label}")

    old = old_email(SUBJECT, SIGNED)
    top, rest = old.split("<body>", 1)
    top += "<body>"

    email, log, prompt, summary = run(out, "five", FIVE)
    check("the prompt asks the model for subject_lines", '"subject_lines"' in prompt)
    fits = email is not None and email.startswith(top) and email.endswith(rest)
    block = email[len(top):len(email) - len(rest)] if fits else ""
    check("5 lines: a box is the first thing in the page, the rest exactly as before", fits and block.startswith("<div"))
    check("5 lines: headed 'Subject line, 5 to pick from'", "<b>Subject line, 5 to pick from</b>" in block)
    check("5 lines: 1 numbered list of the 5, in order",
          block.count("<ol") == 1 and re.findall(r"<li>(.*?)</li>", block) == [html.escape(s) for s in FIVE])
    check("5 lines: nothing in the log", log.strip() == "")
    check("5 lines: summary.md written", summary)

    for case, lines in (("missing", None), ("four", FIVE[:4]), ("six", FIVE + ["One more"]), ("blank", FIVE[:4] + [" "])):
        email, log, _, summary = run(out, case, lines)
        said = [l for l in log.splitlines() if l.strip()]
        check(f"{case}: email written exactly as before", email == old)
        check(f"{case}: summary.md written", summary)
        check(f"{case}: 1 log line says the subject lines are missing",
              len(said) == 1 and said[0].startswith("Subject lines missing"))
        if said:
            print(f"      log: {said[0]}")

    # the fun afterthought and the duck words
    check("the prompt follows the voice guide for style", "Follow the voice guide for wording, spelling, formatting and any closing afterthought." in prompt)
    check("the prompt asks for duck_words, 12 positive and 12 negative", '"duck_words"' in prompt and "exactly 12 each" in prompt)
    words = (out / "five" / "2026-11-13_1000_Test-Meeting" / "duck-words.md")
    check("duck-words.md written: both lists, numbered 1 to 12, in order",
          words.exists() and words.read_text() == "# Duck banner words: pick 3 to 6 of each\n\n## Positive\n"
          + "".join(f"{n}. Fries {n}\n" for n in range(1, 13)) + "\n## Negative\n"
          + "".join(f"{n}. Hold the pickles {n}\n" for n in range(1, 13)))
    for case, ducks in (("noducks", None), ("halfducks", {"positive": ["Fries"], "negative": []})):
        email, log, _, summary = run(out, case, FIVE, ducks=ducks)
        said = [l for l in log.splitlines() if l.strip()]
        check(f"{case}: email and summary still written, no duck-words.md",
              email is not None and summary and not (out / case / "2026-11-13_1000_Test-Meeting" / "duck-words.md").exists())
        check(f"{case}: 1 log line says the duck words are missing", len(said) == 1 and said[0].startswith("Duck words missing"))
        if said:
            print(f"      log: {said[0]}")

    config.SETTINGS["banner_command"] = "test-banner"
    try:
        email, log, _, summary = run(out, "badbanner", FIVE)
        check("bad generated banner: email and summary survive with a clear message",
              email is not None and summary and log.startswith("Banner skipped:") and "is not a GIF" in log)
    finally:
        config.SETTINGS["banner_command"] = ""

    # the signature picture
    email, log, prompt, _ = run(out, "signed", FIVE)
    check("signed: the prompt tells the model to add no pictures itself", "add no pictures yourself" in prompt)
    check("signed: 1 picture inside the page, the same bytes as the signature picture",
          email is not None and pictures(email) == [(SIG / "signature.png").read_bytes()])
    check("signed: no picture the page would have to fetch",
          email is not None and email.count("<img") == 1 and not re.search(r"<img[^>]*src=[\"'](?!data:)", email))
    check("signed: shown 105 x 24, the signature picture",
          email is not None and 'width="105" height="24"' in email)
    check("signed: the prompt tells the model to write no sign-off", "Write no sign-off" in prompt)
    check("signed: the picture in place of the sign-off, above the FWIW line; no 'Cheers!', no name line",
          email is not None and f"<p>{PICS}</p><p>FWIW" in email and "Cheers" not in email and "Test Sender" not in email)
    check("signed: nothing in the log", log.strip() == "")
    check("'Cheers!' alone: replaced by the picture",
          summarize.with_signatures("<p>Hey</p><p>Cheers!</p><p>FWIW, x</p>") == (f"<p>Hey</p><p>{PICS}</p><p>FWIW, x</p>", None))
    check("a 'Cheers' inside the recap is left alone, only the last sign-off paragraph goes",
          summarize.with_signatures("<p>Cheers is a word in this test.</p><p>Cheers,<br>the host</p>")
          == (f"<p>Cheers is a word in this test.</p><p>{PICS}</p>", None))
    check("no sign-off: a paragraph of its own above the FWIW line",
          summarize.with_signatures("<p>Hey</p><p>FWIW, x</p>") == (f"<p>Hey</p><p>{PICS}</p><p>FWIW, x</p>", None))
    check("no sign-off, no FWIW line: a paragraph of its own at the end",
          summarize.with_signatures("<p>Hey</p>") == (f"<p>Hey</p><p>{PICS}</p>", None))
    for signoff in ("Thanks,", "Best!", "Regards", "Test Sender", "Thanks,<br>Test Sender"):
        check(f"generic sign-off {signoff}: replaced by the picture",
              summarize.with_signatures(f"<p>Test recap.</p><p>{signoff}</p>")
              == (f"<p>Test recap.</p><p>{PICS}</p>", None))
    check("already signed: not signed twice", summarize.with_signatures(SIGNED) == (SIGNED, None))
    real, linked = summarize.SIGNATURES, out / "linked-picture.html"
    linked.write_text('<img alt="The signature picture" src="https://example.com/signature.png">\n')
    try:
        summarize.SIGNATURES = linked
        check("picture file links to a picture instead of holding it: the letter unchanged, with the reason",
              summarize.with_signatures(BODY) == (BODY, "linked-picture.html does not hold a picture carried inside it"))
        summarize.SIGNATURES = out / "no-such-file.html"
        email, log, _, summary = run(out, "nopics", FIVE)
        said = [l for l in log.splitlines() if l.strip()]
        check("picture file missing: email written with the letter as the model gave it",
              email is not None and BODY in email and "<img" not in email)
        check("picture file missing: summary.md written", summary)
        check("picture file missing: 1 log line says the signature is missing",
              len(said) == 1 and said[0].startswith("Signature missing"))
        if said:
            print(f"      log: {said[0]}")
    finally:
        summarize.SIGNATURES = real
    real = summarize.SIGNATURES
    summarize.SIGNATURES = None
    try:
        email, log, _, summary = run(out, "signature-off", FIVE)
        check("empty signature setting skips cleanly", summary and email == old_email(SUBJECT, BODY).replace(
              "<body>", "<body>" + summarize.subject_block({"subject_lines": FIVE})[0]) and not log.strip())
    finally:
        summarize.SIGNATURES = real
    subject = '<Topic & "next steps">'
    email, log, _, summary = run(out, "shell-chatter", FIVE, subject=subject, chatter=True,
                                notes=[None, {}, 7, False, " "])
    check("shell messages and nontext style notes do not stop the write-up", summary and email is not None and not log.strip())
    check("subject is escaped in the title and visible heading", email is not None
          and f"<title>{html.escape(subject)}</title>" in email
          and f"<b>Subject:</b> {html.escape(subject)}" in email and subject not in email)
    email, log, _, summary = run(out, "claude-failed", FIVE, exit_code=2)
    check("failed Claude logs stderr and never uses its stdout", email is None and not summary
          and "test CLI failed" in log and "exit 2" in log)
    real_root = summarize.ROOT
    try:
        summarize.ROOT = out
        (out / "voice-guide.md").write_text("# Test voice guide\n")
        note = "Keep each point short and concrete."
        email, log, _, summary = run(out, "single-note", FIVE, notes=note)
        guide = (out / "voice-guide.md").read_text()
        check("a string style note becomes one complete note", summary and email is not None
              and not log.strip() and guide.endswith(f"- {note}\n") and "- K\n" not in guide)
    finally:
        summarize.ROOT = real_root
    print("RESULT:", "PASS" if all(results) else f"FAIL ({results.count(False)} of {len(results)} checks)", f"(files in {out})")
    sys.exit(0 if all(results) else 1)


if __name__ == "__main__":
    main()
