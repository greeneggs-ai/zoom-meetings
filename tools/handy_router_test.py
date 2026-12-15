"""Check the router's key and HTTP rules, then repeat over a free local port if allowed."""
import http.client
import io
import json
from pathlib import Path
import tempfile
import threading
from types import SimpleNamespace

import handy_router as router

DATA = '{"messages":[{"role":"user","content":"Test request"}]}'


def check_requests(request, key, sent):
    sent.clear()
    for auth in (None, "Bearer wrong"):
        headers = {"Content-Type": "application/json"}
        if auth:
            headers["Authorization"] = auth
        assert request(headers)[0] == 401
    headers = {"Authorization": f"Bearer {key}"}
    assert request(headers)[0] == 415
    assert request({**headers, "Content-Type": "text/plain"})[0] == 415
    assert not sent
    headers["Content-Type"] = "application/json; charset=utf-8"
    status, body = request(headers)
    assert status == 200 and body["choices"][0]["message"]["content"] == ""
    assert sent == ["Test request"]
    assert request(headers, "{")[0] == 400
    assert request({}, method="GET")[0] == 401
    assert request({}, method="DELETE")[0] == 401


def main():
    with tempfile.TemporaryDirectory() as scratch:
        env = Path(scratch) / ".env"
        fresh = router.router_key(env)
        assert len(fresh) == 32 and env.stat().st_mode & 0o777 == 0o600
        env.write_text("OBS_WS_PASSWORD=\nHANDY_ROUTER_KEY=\n")
        env.chmod(0o644)
        key = router.router_key(env)
        assert len(key) == 32 and router.router_key(env) == key
        assert env.stat().st_mode & 0o777 == 0o600
        assert env.read_text().count("HANDY_ROUTER_KEY=") == 1
        assert f"HANDY_ROUTER_KEY={key}\n" in env.read_text()
        print("PASS: an empty key is filled once and reused")
        assert "OBS_WS_PASSWORD=\n" in env.read_text()
        sent = []
        router.meeting_running = lambda: True
        router.meeting.send_to_claude = sent.append
        router.meeting.focus_claude = lambda: None
        router.meeting.load = lambda: {}
        router.meeting.log = lambda *args: None
        router.meeting.notify = lambda *args: None

        # Exercise the real HTTP parser and handler even when the sandbox blocks sockets.
        def memory_request(headers, data=DATA, method="POST"):
            wire = (f"{method} /v1/chat/completions HTTP/1.0\r\n"
                    f"Content-Length: {len(data.encode())}\r\n"
                    + "".join(f"{name}: {value}\r\n" for name, value in headers.items())
                    + "\r\n" + data).encode()

            class Connection:
                response = b""

                def makefile(self, *args):
                    return io.BytesIO(wire)

                def sendall(self, data):
                    self.response += data

            connection = Connection()
            router.Handler(connection, ("127.0.0.1", 0), SimpleNamespace(router_key=key))
            head, body = connection.response.split(b"\r\n\r\n", 1)
            return int(head.split()[1]), json.loads(body)

        check_requests(memory_request, key, sent)
        print("PASS: key creation, private file, 401, 415, valid delivery and invalid JSON through the HTTP handler")
        try:
            httpd = router.server(0, env)
        except PermissionError:
            print("SKIP: listening-server integration needs permission to open a local socket")
            return
        worker = threading.Thread(target=httpd.serve_forever, daemon=True)
        worker.start()

        def request(headers, data=DATA, method="POST"):
            conn = http.client.HTTPConnection(*httpd.server_address, timeout=3)
            try:
                conn.request(method, "/v1/chat/completions", body=data, headers=headers)
                reply = conn.getresponse()
                return reply.status, json.loads(reply.read())
            finally:
                conn.close()

        try:
            check_requests(request, key, sent)
            print("PASS: 401, 415 and valid delivery over a free local port")
        finally:
            httpd.shutdown()
            worker.join(3)
            httpd.server_close()


if __name__ == "__main__":
    main()
