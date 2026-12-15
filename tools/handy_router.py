"""Ctrl+Shift+Space in Handy -> the meeting's Claude window.

Handy's second shortcut ("transcribe with post-processing") sends the dictated text to an
"AI clean-up" service before pasting it. Handy is pointed at this small local service instead
(custom provider, http://127.0.0.1:8779/v1), so nothing leaves the computer:
  - meeting running: the text is typed into the meeting Claude session (tmux "zoommeeting") and
    sent; Handy is given back nothing to paste, so it doesn't land in whatever window has focus
The meeting starts this service and stops it at the end. Voice requests work during meetings only.
"""
import hmac, json, os, re, secrets, subprocess, sys, time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

sys.path.insert(0, str(Path(__file__).parent))
import meeting

PORT = 8779
EMPTY = ""      # what Handy pastes when the text went to Claude


def router_key(env_file=None):
    """Keep one local key in .env, readable only by its owner."""
    env_file = Path(env_file) if env_file is not None else meeting.ROOT / ".env"
    fd = os.open(env_file, os.O_RDWR | os.O_CREAT, 0o600)
    with os.fdopen(fd, "r+") as stream:
        # Concurrent starts must use the same key.
        import fcntl
        fcntl.flock(stream, fcntl.LOCK_EX)
        os.fchmod(stream.fileno(), 0o600)
        text = stream.read()
        for line in text.splitlines():
            name, sep, value = line.partition("=")
            if sep and name.strip() == "HANDY_ROUTER_KEY" and value.strip():
                return value.strip()
        key = secrets.token_urlsafe(24)
        entry = f"HANDY_ROUTER_KEY={key}\n"
        if re.search(r"^HANDY_ROUTER_KEY\s*=.*$", text, re.M):
            text = re.sub(r"^HANDY_ROUTER_KEY\s*=.*$", lambda _: entry.rstrip("\n"), text, flags=re.M)
            stream.seek(0)
            stream.write(text)
            stream.truncate()
        else:
            stream.write(("\n" if text and not text.endswith("\n") else "") + entry)
        return key


def server(port=PORT, env_file=None):
    httpd = ThreadingHTTPServer(("127.0.0.1", port), Handler)
    httpd.router_key = router_key(env_file)
    return httpd


def meeting_running():
    return bool(meeting.load().get("folder")) and subprocess.run(
        ["tmux", "has-session", "-t", meeting.CLAUDE_TMUX], capture_output=True).returncode == 0


def dictated_text(body):
    msgs = body.get("messages") or []
    text = "\n".join(m.get("content", "") if isinstance(m.get("content"), str) else
                     " ".join(p.get("text", "") for p in m.get("content", []) if isinstance(p, dict))
                     for m in msgs if m.get("role") == "user")
    m = re.search(r"<transcript>\s*(.*?)\s*</transcript>", text, re.S)
    return (m.group(1) if m else text).strip()


class Handler(BaseHTTPRequestHandler):
    def _json(self, obj, code=200):
        data = json.dumps(obj).encode()
        self.send_response(code)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)

    def authorized(self):
        expected = f"Bearer {self.server.router_key}".encode()
        if not hmac.compare_digest(self.headers.get("Authorization", "").encode(), expected):
            self._json({"error": "Unauthorized"}, 401)
            return False
        return True

    def parse_request(self):
        # Authenticate before dispatch, including unsupported HTTP methods.
        return super().parse_request() and self.authorized()

    def do_GET(self):                       # Handy asks which "models" exist
        self._json({"object": "list", "data": [{"id": "meeting-claude", "object": "model", "owned_by": "local"}]})

    def do_POST(self):
        if self.headers.get_content_type() != "application/json":
            self._json({"error": "Expected application/json"}, 415)
            return
        try:
            body = json.loads(self.rfile.read(int(self.headers.get("Content-Length", 0))) or b"{}")
            if not isinstance(body, dict):
                raise ValueError("Expected an object")
        except (ValueError, UnicodeDecodeError):
            self._json({"error": "Invalid JSON"}, 400)
            return
        text = dictated_text(body)
        out = text
        if text and meeting_running():
            meeting.send_to_claude(text)
            meeting.focus_claude()                 # attendees watching the screen see it happen
            state = meeting.load()
            meeting.log(state, f"to Claude: {text}")
            meeting.notify("Sent to meeting Claude", text)
            out = EMPTY
        self._json({"id": f"local-{time.time()}", "object": "chat.completion", "created": int(time.time()),
                    "model": "meeting-claude",
                    "choices": [{"index": 0, "finish_reason": "stop",
                                 "message": {"role": "assistant", "content": out}}]})

    def log_message(self, *args):
        pass


if __name__ == "__main__":
    server().serve_forever()
