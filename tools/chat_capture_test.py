"""Check Claude output, incomplete chat timestamps and newer Firefox profiles without Zoom.
Usage: python tools/chat_capture_test.py <empty scratch folder>
"""
import contextlib
import io
import json
from pathlib import Path
import sqlite3
import subprocess
import sys
from unittest.mock import patch

import chat_capture as chat
import people
from claude_output import result_text


def main():
    out = Path(sys.argv[1]).resolve()
    if out.exists() and any(out.iterdir()):
        sys.exit("Give this test an empty scratch folder.")
    out.mkdir(parents=True, exist_ok=True)
    answer = [{"text": "A chat message"}]
    stdout = 'startup message\n{"result": "old result"}\n' + json.dumps({"result": json.dumps({"messages": answer})}) + '\nshell done\n{}\n[]\nnull\n42\n"text"\n'
    completed = subprocess.CompletedProcess([], 0, stdout, "")
    with patch.object(chat.subprocess, "run", return_value=completed) as run:
        assert chat.read_pictures([out / "picture.png"], "Test", out) == answer
        assert run.call_args.args[0][:2] == ["bash", "-ic"]
    print("PASS: chat reads the last JSON line after shell startup messages")
    assert people.run_claude("test", runner=lambda *a, **k: completed) == {"messages": answer}
    for reply, exception in (({"result": {}, "is_error": False}, ValueError),
                             ({"result": "failure", "is_error": True}, RuntimeError)):
        response = subprocess.CompletedProcess([], 0, json.dumps(reply), "")
        try:
            people.run_claude("test", runner=lambda *a, **k: response)
        except exception:
            pass
        else:
            raise AssertionError("invalid Claude result was accepted")
    print("PASS: people uses the shared result parser and rejects error results and nontext replies")
    log = io.StringIO()
    with patch.object(chat.subprocess, "run", return_value=subprocess.CompletedProcess([], 2, stdout, "test CLI failed")), \
            contextlib.redirect_stderr(log):
        try:
            chat.read_pictures([], "Test", out)
        except RuntimeError:
            pass
        else:
            raise AssertionError("failed Claude stdout was accepted")
    assert "test CLI failed" in log.getvalue() and "exit 2" in log.getvalue()
    for stdout in ("", "shell message only\n", '{}\n[]\nnull\n42\n"text"\n'):
        try:
            result_text(subprocess.CompletedProcess([], 0, stdout, ""))
        except ValueError:
            pass
        else:
            raise AssertionError("missing JSON was accepted")
    print("PASS: failed Claude logs stderr; missing JSON raises a clear error")

    messages = [{"text": "Missing timestamp"}]
    messages += [{"text": f"Message {i}", "seen": seen} for i, seen in enumerate((None, "", "bad", 3, "01-02-03_2"))]
    messages[1]["links"] = [{"text": "https://example.com", "address": "https://example.com"}]
    messages[2]["secrets"] = [{"what": "Code", "value": "123"}]
    messages.append({"text": "Known time", "time": "03:00 PM"})
    path = chat.write_chat(out, messages, [], [], 0, [], [])
    text = path.read_text()
    assert all(m["text"] in text for m in messages)
    assert "time unknown" in text and "seen 01:02 AM" in text and "03:00 PM" in text
    print("PASS: missing, empty and invalid seen values keep every chat message, link and code")

    home, work = out / "profile-root", out / "history"
    work.mkdir()
    for layout in (".config/mozilla/firefox", ".var/app/org.mozilla.firefox/.mozilla/firefox"):
        profile = home / layout / "test/places.sqlite"
        profile.parent.mkdir(parents=True)
        with sqlite3.connect(profile) as con:
            con.executescript("CREATE TABLE moz_places (id, title, url, last_visit_date, hidden);"
                              "CREATE TABLE moz_historyvisits (place_id, visit_date, visit_type);"
                              "INSERT INTO moz_places VALUES (1, 'Example', 'https://example.com', 2000000, 0);"
                              "INSERT INTO moz_historyvisits VALUES (1, 2000000, 1);")
    with patch.object(Path, "home", return_value=home):
        dbs = chat.histories(work)
    try:
        assert len(dbs) == 2 and all(kind == "firefox" for kind, _ in dbs)
        assert chat.browser_history(dbs) == [("Example", "https://example.com", 2)] * 2
        assert chat.pages_opened(dbs, [(1, 3)]) == [(2, "Example", "https://example.com")]
    finally:
        for _, con in dbs:
            con.close()
    print("PASS: newer and Flatpak Firefox profiles supply history links and opened pages")


if __name__ == "__main__":
    main()
