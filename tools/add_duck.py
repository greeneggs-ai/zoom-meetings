"""Embed a GIF banner under the email's afterthought, shown 600 px wide.
An existing banner is replaced; the rest of the email stays byte for byte.
Warn when the GIF exceeds 3 MB. Without a GIF argument, banner_command can create one
from duck-words.md using one --pos / --neg per phrase and --out for the destination.
An empty command skips creation. Any supplied GIF can still be embedded.
Usage: python tools/add_duck.py <email-summary.html> [banner.gif] [alt text]"""
import base64, html, re, shlex, subprocess, sys
from config import ROOT, get
from pathlib import Path
from PIL import Image

CAP = 3 * 1024 * 1024          # keep email pictures small enough to copy and send
SHOWN = 600                    # px wide in the email; the GIF is 824, so it stays sharp on a dense screen
END = "</div></body></html>"
BANNER = re.compile(r"""<p><img\b(?=[^>]*(?:\sdata-banner=["']1["']|\salt="The duck banner[^"]*"))[^>]*></p>""")


def add(email: Path, gif: Path, alt="The duck banner"):
    """Returns (what happened, warning or None)."""
    data = gif.read_bytes()
    if data[:6] not in (b"GIF87a", b"GIF89a"):
        raise ValueError(f"{gif} is not a GIF.")
    w, h = Image.open(gif).size
    tag = (f'<p><img alt="{html.escape(alt, quote=True)}" width="{SHOWN}" height="{round(h * SHOWN / w)}" '
           f'data-banner="1" style="display:block;max-width:100%;height:auto" src="data:image/gif;base64,{base64.b64encode(data).decode()}"></p>')
    page = email.read_text()
    found = BANNER.findall(page)
    if len(found) > 1:
        raise ValueError(f"{email.name} holds {len(found)} duck banners; fix it by hand.")
    if found:
        page, did = page.replace(found[0], tag), "replaced the duck"
    elif page.rstrip().endswith(END):
        at = page.rindex(END)
        page, did = page[:at] + tag + page[at:], "added the duck at the bottom"
    else:
        raise ValueError(f"{email.name} does not end the way summarize.py writes it ({END}); add the duck by hand.")
    email.write_text(page)
    warn = f"the GIF is {len(data):,} bytes, over the 3 MB cap" if len(data) > CAP else None
    return f"{did}: {gif.name}, {len(data):,} bytes, {w}x{h} shown {SHOWN} wide", warn


def generate_and_add(email: Path, words: Path = None, runner=None):
    """Run the optional banner command with selected positive/negative phrases, then embed its GIF."""
    command = get("banner_command")
    if not command:
        return "Banner skipped: banner_command is empty."
    if words is None:
        candidates = list(email.parent.glob("duck-words*.md"))
        if not candidates:
            raise ValueError("No duck-words files in the meeting folder")
        words = max(candidates, key=lambda p: (p.stat().st_mtime_ns, p.name))
    phrases = {"positive": [], "negative": []}
    section = None
    for line in words.read_text().splitlines():
        if line.startswith("## "):
            section = line[3:].strip().lower()
        elif section in phrases:
            item = re.match(r"^(?:[0-9]+[.)]|[-*])\s+(.+)$", line)
            if item:
                phrases[section].append(item[1].strip())
    if not all(phrases.values()):
        raise ValueError("duck-words.md needs both positive and negative phrases")
    from summarize import unique
    gif = unique(email.parent / "duck.gif").resolve()
    args = shlex.split(command)
    for section, flag in (("positive", "--pos"), ("negative", "--neg")):
        for phrase in phrases[section]:
            args += [flag, phrase]
    args += ["--out", str(gif)]
    (runner or subprocess.run)(args, cwd=ROOT, check=True, timeout=900)
    did, warn = add(email, gif)
    return did + (f"; WARNING: {warn}" if warn else "")


def main():
    if len(sys.argv) not in (2, 3, 4):
        sys.exit(__doc__.split("Usage: ")[1])
    email = Path(sys.argv[1]).resolve()
    if len(sys.argv) == 2:
        print(generate_and_add(email))
        return
    did, warn = add(email, Path(sys.argv[2]), *sys.argv[3:])
    print(did)
    if warn:
        print(f"WARNING: {warn}")


if __name__ == "__main__":
    try:
        main()
    except (ValueError, OSError, subprocess.SubprocessError) as error:
        print(error, file=sys.stderr)
        sys.exit(1)
