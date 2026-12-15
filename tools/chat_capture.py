"""Zoom chat, saved with every meeting. Runs by itself when a meeting ends (or by hand: chat_capture.py <meeting folder>).

Keep chat links and passwords alongside the recording so they can be found after the meeting.
Zoom keeps its chat encrypted, but OBS records the whole screen, so whenever the chat panel is open the messages
are in the recording. This:
  1. scans each recording (OBS writes a full picture every 2 s), finds Zoom's chat panel by its
     "Who can see your messages?" line or its "Everyone" / "New chat" buttons (assets/zoom-chat-*.png),
     and keeps a picture of the panel each time its messages change: chat/<HH-MM-SS>.png
  2. asks Claude (headless `claude -p`) to read those pictures into messages
  3. Zoom shows a link's page title, not its address, so the address comes from browser history
     (Firefox, Brave, Chrome) when the host opened the link
  4. adds the pages the host opened in Firefox and what the host copied (copies.jsonl, noted by the GNOME extension),
     both only while recording: off the record means nothing is captured
  5. writes chat.md: links and passwords first, then pages opened, copies, and every chat message
The chat part only sees what was on screen: chat panel closed = nothing to read. Built for Zoom's light chat panel.
Existing files are never overwritten; a re-run adds chat-2.md.
"""
import filecmp, json, queue, re, shutil, sqlite3, subprocess, sys, tempfile, threading
from datetime import datetime, timedelta
from pathlib import Path

import cv2
import numpy as np

from config import ROOT, HOST_NAME
from claude_output import result_text


def marker(name):
    """A piece of Zoom's chat panel to look for, at full and half size."""
    full = cv2.imread(str(ROOT / "assets" / name), cv2.IMREAD_GRAYSCALE)
    return full, cv2.resize(full, None, fx=0.5, fy=0.5, interpolation=cv2.INTER_AREA)


FOOTER = marker("zoom-chat-footer.png")     # "Who can see your messages?"
HEADER = marker("zoom-chat-header.png")     # the "Everyone" and "New chat" buttons
MATCH = 0.8        # how alike a marker has to look
ROUGH = 0.55       # the same at half size, a first quick look (blurrier, so it scores lower)
DARK = 80          # Zoom's window around the white chat panel is darker than this
TIP = 300          # pictures take in this much to the panel's left: a link's address box pokes out that way
HISTORY = [        # (kind, glob under home) for each browser's history file
    ("firefox", "snap/firefox/common/.mozilla/firefox/*/places.sqlite"),
    ("firefox", ".mozilla/firefox/*/places.sqlite"),
    ("firefox", ".config/mozilla/firefox/*/places.sqlite"),
    ("firefox", ".var/app/org.mozilla.firefox/.mozilla/firefox/*/places.sqlite"),
    ("chrome", ".config/BraveSoftware/Brave-Browser/*/History"),
    ("chrome", ".config/google-chrome/*/History"),
]

PROMPT = """These are pictures of the Zoom chat panel, cut from the screen recording of the host's meeting
"{name}". Each file is named after the clock time it was on screen. Read every one with the Read tool, in order:
{paths}

The panel is the white column on the right of each picture. The same messages show up in several pictures (the
panel stayed open, or was scrolled). List every distinct message once, oldest first. Ignore the panel's own
buttons and labels, and anything outside the panel except a link's address box: Zoom shows a link as its page
title, and while the mouse is over the link a small box near it (often poking out to the left) shows the address.

Return ONLY a JSON object: {{"messages": [...]}}, each message an object with:
  "time":   the time Zoom shows by the sender's name (e.g. "03:57 PM"); messages grouped under that name share
            it. "" if no time shows for it
  "seen":   name of the first picture it is in, without .png
  "sender": the name Zoom shows for it ("{host_name}" if Zoom marks it as the host's: "Me", "You" or their name); "" if no
            name shows (e.g. cut off above the panel). Never guess
  "to":     "Everyone", or the person's name for a private message, if shown; else ""
  "text":   the message exactly as written, line breaks as \\n. Copy passwords, codes and addresses character by
            character: tell l (lower-case L), I (capital i), 1 and ! apart, and 0 from O. Where it is cut off
            (above the panel's top, behind something), put … there
  "links":  list of {{"text": the link as shown, "address": the full address if any picture's address box shows
            it, else ""}} for each link in it; leave out a link whose beginning is cut off
  "secrets": list of {{"what": a short label ("Password", "Passcode", "Meeting ID", "PIN"; the message's own word if
            it gives one), "value": exactly the code, "unsure": at most 10 words on which of its characters you
            could not read for certain, else ""}} for each password, passcode, PIN, access code or meeting ID
            in it; [] if none
"""


# ---------- 1. find the chat panel in the recording -------------------------------------------


def frames(mkv):
    """(seconds into the recording, BGR picture) for each full picture OBS wrote (one every 2 s)."""
    w, h = map(int, subprocess.run(["ffprobe", "-v", "error", "-select_streams", "v:0", "-show_entries",
                                    "stream=width,height", "-of", "csv=p=0", str(mkv)],
                                   capture_output=True, text=True).stdout.split(",")[:2])
    ff = subprocess.Popen(["ffmpeg", "-v", "info", "-nostats", "-skip_frame", "nokey", "-i", str(mkv), "-an",
                           "-fps_mode", "passthrough", "-vf", "showinfo", "-pix_fmt", "bgr24", "-f", "rawvideo", "-"],
                          stdout=subprocess.PIPE, stderr=subprocess.PIPE)
    times = queue.Queue()

    def read_times():                   # showinfo prints each picture's time before the picture comes out
        for line in ff.stderr:
            m = re.search(rb"pts_time:\s*([\d.]+)", line)
            if m:
                times.put(float(m.group(1)))

    threading.Thread(target=read_times, daemon=True).start()
    size = w * h * 3
    while True:
        buf = ff.stdout.read(size)
        if len(buf) < size:
            break
        yield times.get(timeout=60), np.frombuffer(buf, np.uint8).reshape(h, w, 3)
    ff.wait()


def to_dark(line, start, step, run):
    """Index of the first of `run` dark pixels in a row, going from start by step; the edge if none."""
    i = start
    while 0 <= i < len(line):
        seg = line[i:i + run] if step > 0 else line[max(0, i - run + 1):i + 1]
        if len(seg) == run and (seg < DARK).all():
            return i
        i += step
    return max(0, min(i, len(line)))


def locate(gray, small, mark):
    """Top-left corner of a marker (FOOTER or HEADER) on screen, or None."""
    full, half = mark
    _, score, _, (x, y) = cv2.minMaxLoc(cv2.matchTemplate(small, half, cv2.TM_CCOEFF_NORMED))
    if score < ROUGH:
        return None
    h, w = full.shape
    x0, y0 = max(0, 2 * x - 6), max(0, 2 * y - 6)
    win = gray[y0:y0 + h + 12, x0:x0 + w + 12]
    if win.shape[0] < h or win.shape[1] < w:
        return None
    _, score, _, (dx, dy) = cv2.minMaxLoc(cv2.matchTemplate(win, full, cv2.TM_CCOEFF_NORMED))
    return (x0 + dx, y0 + dy) if score >= MATCH else None


def dark_edge(gray, left, right, start, step):
    """First row going from start by step where 4 rows in a row are dark right across the panel (Zoom's
    title bar above it, the screen below the window); a link's address box poking into a column does not count."""
    dark = np.median(gray[:, left + 2:right - 2], axis=1) < DARK
    run, y = 0, start
    while 0 <= y < len(dark):
        run = run + 1 if dark[y] else 0
        if run == 4:
            return y - 3 * step
        y += step
    return None


def find_panel(gray):
    """Zoom's chat panel as (left, top, right, messages_end, bottom), or None if it is not on screen.
    Found by its footer line or its header buttons; the host's camera circle often covers one of them."""
    small = cv2.resize(gray, None, fx=0.5, fy=0.5, interpolation=cv2.INTER_AREA)
    foot, head = locate(gray, small, FOOTER), locate(gray, small, HEADER)
    if not foot and not head:
        return None
    H, W = gray.shape
    (mx, my), (mh, mw) = (foot, FOOTER[0].shape) if foot else (head, HEADER[0].shape)
    row = gray[my + mh // 2]
    left = to_dark(row, mx - 1, -1, 6) + 1
    right = to_dark(row, mx + mw, 1, 6)
    if not 250 <= right - left <= 1000:            # popped-out chat window: no dark edge to follow
        left, right = max(0, mx - 90), min(W, mx + 350)
    if head:
        top = dark_edge(gray, left, right, head[1] - 4, -1)
        top = max(0, head[1] - 120) if top is None else top + 1
    else:
        top = dark_edge(gray, left, right, foot[1] - 4, -1)
        top = max(0, foot[1] - 700) if top is None or foot[1] - top < 150 else top + 1
    if foot:
        end, bottom = foot[1], min(H, foot[1] + FOOTER[0].shape[0] + 8)
    else:
        bottom = dark_edge(gray, left, right, head[1] + HEADER[0].shape[0], 1)
        end = bottom = min(H, head[1] + 700) if bottom is None else bottom
    return left, top, right, end, bottom


def changed(a, b):
    """Did the messages change? A mouse pointer moving over the panel does not count."""
    if b is None or a.shape != b.shape:
        return True
    diff = cv2.dilate((cv2.absdiff(a, b) > 40).astype(np.uint8), np.ones((7, 7), np.uint8))
    n, _, stats, _ = cv2.connectedComponentsWithStats(diff)
    return any(stats[i, cv2.CC_STAT_WIDTH] > 40 or stats[i, cv2.CC_STAT_HEIGHT] > 48 for i in range(1, n))


def scan(mkv, start, out):
    """Save a picture of the chat panel into out/ each time its messages change. Returns the pictures."""
    saved, last, held = [], None, None

    def keep(t, crop):
        path = out / f"{start + timedelta(seconds=t):%H-%M-%S}.png"
        n = 2
        while path.exists():
            path = path.with_name(f"{path.stem.split('_')[0]}_{n}.png")
            n += 1
        cv2.imwrite(str(path), crop)
        saved.append(path)

    for t, frame in frames(mkv):
        gray = cv2.cvtColor(frame, cv2.COLOR_BGR2GRAY)
        panel = find_panel(gray)
        if panel is None:
            if held and (cv2.absdiff(held[2], last) > 40).sum() > 50:   # last look before it closed
                keep(held[0], held[1])
            held = None
            continue
        left, top, right, foot, bottom = panel
        messages = gray[top:foot - 2, left:right]
        picture = frame[top:bottom, max(0, left - TIP):right].copy()
        if changed(messages, last):
            keep(t, picture)
            last, held = messages, None
        else:
            held = (t, picture, messages)
    if held and (cv2.absdiff(held[2], last) > 40).sum() > 50:
        keep(held[0], held[1])
    return saved


# ---------- 2. Claude reads the pictures -----------------------------------------------------------


def read_pictures(pictures, name, work):
    paths = "\n".join(str(p) for p in pictures)
    res = subprocess.run(["bash", "-ic", "claude -p --output-format json --allowedTools Read"],
                         input=PROMPT.format(host_name=HOST_NAME, name=name, paths=paths), capture_output=True, text=True,
                         cwd=work, timeout=900)
    reply = result_text(res)
    return json.loads(reply[reply.index("{"): reply.rindex("}") + 1])["messages"]


# ---------- 3. browser history: link addresses, and the pages the host opened -------------------------------


def tidy(title):
    """A page title without the "💤" a browser add-on puts in front of it."""
    return re.sub(r"^[^\w\[(\"'“]+", "", title or "")


def plain(title):
    return " ".join(tidy(title).replace("…", " ").replace("...", " ").split()).casefold()


def histories(work):
    """[(kind, connection)] to a copy of every browser's history (browsers lock the real ones)."""
    dbs = []
    for n, (kind, pattern) in enumerate(HISTORY):
        for i, db in enumerate(Path.home().glob(pattern)):
            copy = work / f"history-{n}-{i}.sqlite"
            shutil.copy2(db, copy)
            for extra in ("-wal", "-journal"):
                if Path(f"{db}{extra}").exists():
                    shutil.copy2(f"{db}{extra}", f"{copy}{extra}")
            dbs.append((kind, sqlite3.connect(copy)))
    return dbs


def browser_history(dbs):
    """[(title, address, last visited)] from every browser."""
    rows = []
    for kind, con in dbs:
        q = ("SELECT title, url, last_visit_date / 1000000 FROM moz_places" if kind == "firefox" else
             "SELECT title, url, last_visit_time / 1000000 - 11644473600 FROM urls")
        try:
            rows += [(t or "", u, v or 0) for t, u, v in con.execute(q)]
        except sqlite3.Error as e:
            print(f"history: {e}")
    return rows


def pages_opened(dbs, spans):
    """[(when, title, address)] for each page opened in Firefox while recording, first time only, in order.
    Leaves out reloads, downloads, frames inside pages and the hops of a redirect."""
    found = {}
    for kind, con in dbs:
        if kind != "firefox":
            continue
        for start, end in spans:
            try:
                rows = con.execute("SELECT v.visit_date / 1000000, p.url, p.title FROM moz_historyvisits v "
                                   "JOIN moz_places p ON p.id = v.place_id WHERE v.visit_date BETWEEN ? AND ? "
                                   "AND v.visit_type NOT IN (4, 7, 8, 9) AND p.hidden = 0",
                                   (int(start * 1e6), int(end * 1e6))).fetchall()
            except sqlite3.Error as e:
                print(f"history: {e}")
                continue
            for t, url, title in rows:
                if url.startswith("http") and (url not in found or t < found[url][0]):
                    found[url] = (t, tidy(title), url)
    return sorted(found.values())


def address(link, history, when):
    """(the link's full web address, where it came from): what Zoom showed or, failing that, the browser history
    (the page the host opened with this title, or the address that starts the same when Zoom cut it short)."""
    text = link.strip()
    cut = text.endswith(("…", "..."))                       # Zoom cut it short
    stem = text.rstrip(".…")
    if re.match(r"(https?://)?[\w-]+(\.[\w-]+)+(/\S*)?$", stem):
        url = stem if stem.startswith("http") else "https://" + stem
        if not cut:
            return url, ""
        found = [(abs(v - when), u) for t, u, v in history if len(url) > 25 and u.startswith(url)]
    else:
        want = plain(text)
        found = [(abs(v - when), u) for t, u, v in history
                 if t and (plain(t) == want or (cut and len(want) > 15 and plain(t).startswith(want)))]
    return (min(found)[1], " (from browser history)") if found else ("", "")


# ---------- 4. chat.md ---------------------------------------------------------------------------------


def unique(path: Path) -> Path:
    n = 2
    out = path
    while out.exists():
        out = path.with_name(f"{path.stem}-{n}{path.suffix}")
        n += 1
    return out


APPS = {"zoom": "Zoom", "firefox": "Firefox", "brave": "Brave", "chrome": "Chrome", "terminal": "Terminal",
        "code": "VS Code"}    # the app's window class contains the key


def app_name(wm_class):
    low = (wm_class or "").lower()
    return next((name for key, name in APPS.items() if key in low), wm_class or "?")


def write_chat(folder, messages, pictures, history, started, pages, copies, unread=False):
    def when(m):
        if m.get("time"):
            return m["time"]
        try:
            return f"seen {datetime.strptime((m.get('seen') or '')[:8], '%H-%M-%S'):%I:%M %p}"
        except (TypeError, ValueError):
            return "time unknown"

    who = lambda m: f"{m.get('sender') or 'someone'}, {when(m)}"
    pic = lambda m: f"chat/{m.get('seen')}.png"
    lines = [f"# Chat, links and copies: {folder.name}", "",
             "_The Zoom chat is read from the screen recording, so only what was on screen while the chat panel was "
             "open (pictures in chat/; check a password against its picture). Pages opened and copies: only while "
             "recording._", ""]
    links = [(m, l) for m in messages for l in m.get("links", [])]
    if links:
        lines += ["## Links in the chat", ""]
        for m, l in links:
            shown = (l.get("address") or "").strip()
            whole = shown and not shown.endswith(("…", "..."))
            url, note = (shown, "") if whole else address(shown or l["text"], history, started)
            if not url and (shown or l["text"]).startswith("http"):
                url, note = shown or l["text"], f" (cut off on screen; see {pic(m)})"
            if url == l["text"].strip():
                lines.append(f"- {url}{note} ({who(m)})")
            else:
                lines.append(f"- **{l['text']}** ({who(m)})  ")
                lines.append(f"  {url}{note}" if url else
                             f"  address not on screen and not opened in a browser; see {pic(m)}")
        lines.append("")
    secrets = [(m, c) for m in messages for c in m.get("secrets", [])]
    if secrets:
        lines += ["## Passwords and codes in the chat", ""]
        for m, c in secrets:
            unsure = f"; unsure: {c['unsure']}" if c.get("unsure") else ""
            lines.append(f"- {c.get('what') or 'Code'}: `{c['value']}` ({who(m)}{unsure}; picture {pic(m)})")
        lines.append("")
    if pages:
        lines += ["## Pages you opened in Firefox", ""]
        for t, title, url in pages:
            lines += [f"- {datetime.fromtimestamp(t):%I:%M %p} **{title or url}**  ", f"  {url}"]
        lines.append("")
    if copies:
        lines += ["## What you copied", ""]
        for c in copies:
            text = c["text"].strip()
            if len(text) > 1500:
                text = text[:1500] + f" … ({len(text) - 1500} more characters in copies.jsonl)"
            head = f"- {datetime.strptime(c['time'], '%H:%M:%S'):%I:%M %p}, from {app_name(c.get('app'))}:"
            rows = text.split("\n")
            lines += [f"{head} {rows[0]}"] if len(rows) == 1 else \
                [head, *(f"  > {r}  " if r.strip() else "  >" for r in rows)]
        lines.append("")
    lines += ["## Chat messages", ""]
    if unread:
        lines.append("Claude could not read the chat pictures this time (see chat.log); they are in chat/. "
                     "To try again: tools/chat_capture.py on this folder.")
    elif not messages:
        lines.append("The chat panel was open but no messages were in it." if pictures else
                     "The chat panel was never open on screen, so there was nothing to read.")
    for m in messages:
        to = f" to {m['to']}" if m.get("to") and m["to"] != "Everyone" else ""
        head = f"**{when(m)} {m.get('sender') or 'someone'}{to}:**"
        text = m["text"].strip().split("\n")
        lines += [f"{head} {text[0]}", ""] if len(text) == 1 else \
            [head, *(f"> {t}  " if t.strip() else ">" for t in text), ""]
    out = unique(folder / "chat.md")
    out.write_text("\n".join(lines).rstrip() + "\n")
    return out


def copies_noted(folder):
    """What the GNOME extension noted the host copying while recording (copies.jsonl)."""
    copies = []
    try:
        for line in (folder / "copies.jsonl").read_text().splitlines():
            try:
                copies.append(json.loads(line))
            except ValueError:
                pass
    except FileNotFoundError:
        pass
    return [c for c in copies if c.get("text") and c.get("time")]


def current(folder):
    """The meeting folder, even if the summary has renamed it meanwhile (it adds the title to the name)."""
    if folder.exists():
        return folder
    return next(iter(sorted(folder.parent.glob(folder.name[:15] + "*"))), folder)


def main():
    folder = Path(sys.argv[1]).resolve()
    recordings = []
    for mkv in sorted(folder.glob("*.mkv")):
        try:
            recordings.append((mkv, datetime.strptime(mkv.stem.replace(" ", "_"), "%Y-%m-%d_%H-%M-%S")))
        except ValueError:
            pass
    if not recordings:
        print("no recordings")
        return
    spans = [(start.timestamp(), mkv.stat().st_mtime) for mkv, start in recordings]   # while recording
    with tempfile.TemporaryDirectory(prefix="zoom-chat-") as tmp:     # the summary may rename the folder meanwhile
        work = Path(tmp)
        (work / "chat").mkdir()
        pictures = []
        for mkv, start in recordings:
            pictures += scan(mkv, start, work / "chat")
            print(f"{mkv.name}: {len(pictures)} picture(s) of the chat so far")
        dest = current(folder) / "chat"                 # pictures first, so they are kept even if Claude fails
        for p in pictures:
            target = dest / p.name
            if target.exists() and filecmp.cmp(p, target, shallow=False):
                continue
            dest.mkdir(exist_ok=True)
            shutil.copy2(p, unique(target))
        unread = False
        try:
            messages = read_pictures(pictures, folder.name, work / "chat") if pictures else []
        except Exception as e:                          # still write the pages and copies
            print(f"Claude could not read the pictures: {e!r}")
            messages, unread = [], True
        dbs = histories(work)
        history = browser_history(dbs) if any(m.get("links") for m in messages) else []
        pages = pages_opened(dbs, spans)
        for _, con in dbs:
            con.close()
        folder = current(folder)
        copies = copies_noted(folder)
        out = write_chat(folder, messages, pictures, history, spans[0][0], pages, copies, unread)
    print(f"{out}: {len(messages)} chat message(s) from {len(pictures)} picture(s), {len(pages)} page(s) opened, "
          f"{len(copies)} copy(ies)")
    if messages or pages or copies:
        subprocess.run(["notify-send", "-a", "Zoom meeting", "Chat, links and copies saved",
                        f"{out.relative_to(folder.parent)}"], check=False)


if __name__ == "__main__":
    main()
