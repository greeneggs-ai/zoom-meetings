"""Tests tools/add_duck.py on a made-up email in the scratch folder: the duck lands under the final paragraph inside the page,
the same bytes as the GIF; a second run replaces it instead of adding another; the older "The duck banner" tag is
replaced too; the rest of the email is left byte for byte; over 3 MB warns but still adds. Deletes nothing.
Usage: .venv/bin/python tools/add_duck_test.py <empty scratch folder>"""
import base64, html, re, subprocess, sys
from pathlib import Path
from PIL import Image

sys.path.insert(0, str(Path(__file__).resolve().parent))
import add_duck

LETTER = ("<!doctype html><html><head><meta charset='utf-8'><title>T</title></head><body><p><b>Subject:</b> T</p><hr>"
          "<div style='font-family: Arial, sans-serif; font-size: 14px;'><p>Hey folks,</p><p><img alt=\"The signature picture\" "
          "src=\"data:image/png;base64,AAAA\"></p><p>Extra test text.</p>")
END = "</div></body></html>\n"


def gif(path, colour, size=(824, 151)):
    Image.new("RGB", size, colour).save(path)
    return path


def ducks(page):
    return [base64.b64decode(b) for b in re.findall(r'src="data:image/gif;base64,([A-Za-z0-9+/=]+)"', page)]


def main():
    if len(sys.argv) != 2:
        sys.exit(__doc__.split("Usage: ")[1])
    out = Path(sys.argv[1])
    if out.exists() and (not out.is_dir() or any(out.iterdir())):
        sys.exit(f"{out} is not an empty folder; this test deletes nothing.")
    out.mkdir(parents=True, exist_ok=True)
    results = []

    def check(label, cond):
        results.append(bool(cond))
        print(f"{'PASS' if cond else 'FAIL'}  {label}")

    email = out / "email.html"
    email.write_text(LETTER + END)
    a, b = gif(out / "a.gif", "green"), gif(out / "b.gif", "red")
    did, warn = add_duck.add(email, a, "The duck banner: Test win / Test delay")
    page = email.read_text()
    check("1st run: the duck is inside the page, the same bytes as the GIF", ducks(page) == [a.read_bytes()])
    check("1st run: under the final paragraph, before the end of the letter",
          page.index("<p>Extra test text.") < page.index("data:image/gif") and page.endswith(END))
    check("1st run: shown 600 x 110, alt text as given",
          '<img alt="The duck banner: Test win / Test delay" width="600" height="110"' in page)
    check("1st run: the rest of the email byte for byte", re.sub(r"<p><img alt=\"The duck banner[^>]*></p>", "", page) == LETTER + END)
    check("1st run: no warning", warn is None and did.startswith("added"))
    alt = 'Custom "banner" & <text> with an apostrophe\'s mark'
    add_duck.add(email, a, alt)
    check("alt text escapes quotes, ampersands and angle brackets",
          f'alt="{html.escape(alt, quote=True)}"' in email.read_text())
    check("custom alt text keeps the banner marker", 'data-banner="1"' in email.read_text())
    add_duck.add(email, b)
    page = email.read_text()
    check("2nd run: replaced, not doubled", ducks(page) == [b.read_bytes()] and page.count("<img") == 2)
    old = LETTER + '<p><img alt="The duck banner: Test banner" width="600" height="110" src="data:image/gif;base64,R0lG"></p>' + END
    email.write_text(old)
    did, _ = add_duck.add(email, a)
    check("the older 'The duck banner' tag is replaced too", did.startswith("replaced") and ducks(email.read_text()) == [a.read_bytes()])
    big = out / "big.gif"
    big.write_bytes(a.read_bytes() + b"\0" * (3 * 1024 * 1024))       # a valid GIF with padding after its end
    _, warn = add_duck.add(email, big)
    check("over 3 MB: still added, with a warning", warn and "over the 3 MB cap" in warn and ducks(email.read_text()) == [big.read_bytes()])
    bad = out / "bad.gif"
    bad.write_bytes(b"plain text")
    for page_text, banner_path in ((LETTER + END, bad), ("<p>wrong ending</p>", a),
                                   (LETTER + old[len(LETTER):-len(END)] * 2 + END, a)):
        email.write_text(page_text)
        try:
            add_duck.add(email, banner_path)
        except ValueError:
            check("invalid banner or page raises ValueError and leaves the email alone", email.read_text() == page_text)
        else:
            check("invalid banner or page raises ValueError", False)
    failed = subprocess.run([sys.executable, str(Path(add_duck.__file__)), str(email), str(bad)],
                            capture_output=True, text=True)
    check("CLI prints an invalid GIF error and exits 1", failed.returncode == 1
          and "is not a GIF" in failed.stderr and "Traceback" not in failed.stderr)
    # Optional external banner programs receive phrases as separate arguments, including shell punctuation.
    real_get = add_duck.get
    words = out / "duck-words.md"
    words.write_text("## Positive\n1. A win; $(literal)\n## Negative\n1. No thanks\n")
    generated = out / "generated-email.html"
    generated.write_text(LETTER + END)
    calls = []

    def banner(args, **kwargs):
        calls.append((args, kwargs))
        gif(Path(args[args.index("--out") + 1]), "green")

    try:
        add_duck.get = lambda key: ""
        check("empty banner command skips without invoking a program",
              add_duck.generate_and_add(generated, words, runner=banner).startswith("Banner skipped") and not calls)
        add_duck.get = lambda key: '"banner tool" --theme meeting'
        add_duck.generate_and_add(generated, words, runner=banner)
        check("banner command receives selected words literally and a GIF output path",
              calls[0][0][:7] == ["banner tool", "--theme", "meeting", "--pos", "A win; $(literal)", "--neg", "No thanks"]
              and calls[0][0][7] == "--out")
        newer = out / "duck-words-2.md"
        newer.write_text("## Positive\n1. New win\n## Negative\n1. New delay\n")
        import os
        os.utime(newer, ns=(words.stat().st_mtime_ns + 1_000_000, words.stat().st_mtime_ns + 1_000_000))
        add_duck.generate_and_add(generated, runner=banner)
        check("a re-run uses the newest word file", calls[-1][0][4:7] == ["New win", "--neg", "New delay"])
        check("generated GIF is embedded inside the email", len(ducks(generated.read_text())) == 1)
    finally:
        add_duck.get = real_get
    print("RESULT:", "PASS" if all(results) else f"FAIL ({results.count(False)} of {len(results)} checks)", f"(files in {out})")
    sys.exit(0 if all(results) else 1)


if __name__ == "__main__":
    main()
