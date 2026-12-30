"""Send artificial request bodies to the loopback gateway and a byte-counting upstream."""

import os
import socket
import subprocess
import time
from contextlib import closing
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from tempfile import TemporaryDirectory
from threading import Thread

import httpx


class Sink(BaseHTTPRequestHandler):
    def log_message(self, *args):
        pass

    def do_POST(self):
        remaining = int(self.headers["content-length"])
        try:
            while remaining:
                part = self.rfile.read(min(remaining, 131072))
                if not part:
                    return
                remaining -= len(part)
            self.send_response(204)
            self.end_headers()
        except ConnectionError:
            pass


def run():
    if not __debug__:
        raise RuntimeError("assertions must be enabled")
    with (
        TemporaryDirectory() as root,
        ThreadingHTTPServer(("127.0.0.1", 0), Sink) as server,
    ):
        thread = Thread(target=server.serve_forever, daemon=True)
        thread.start()
        with closing(socket.socket()) as sock:
            sock.bind(("127.0.0.1", 0))
            port = sock.getsockname()[1]
        env = dict(
            PATH=os.environ["PATH"],
            HOME=root,
            GREAT_STATUS=root,
            GREAT_LISTEN=f"http://:{port}",
            GREAT_BIND="127.0.0.1",
            GREAT_PORT=str(server.server_port),
        )
        cmd = [
            "caddy",
            "run",
            "--adapter",
            "caddyfile",
            "--config",
            str(Path(__file__).with_name("Caddyfile")),
        ]
        with subprocess.Popen(
            cmd, env=env, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL
        ) as proc:
            try:
                with httpx.Client(
                    base_url=f"http://127.0.0.1:{port}/api/v1/",
                    headers={"Host": "great-assistant.com"},
                    timeout=25,
                    trust_env=False,
                ) as client:
                    for _ in range(80):
                        try:
                            if client.post("ping", content=b"a").status_code == 204:
                                break
                        except httpx.TransportError:
                            pass
                        time.sleep(0.1)
                    for path, mib in [
                        ("solver-configurations", 4),
                        ("skills/upload", 34),
                        ("knowledge/bases/x/documents", 52),
                        ("knowledge/creation-sessions/x/files", 52),
                        ("solver-configurations/x/files", 65),
                    ]:
                        for extra, expected in [(0, 204), (1, 413)]:
                            n = mib * 1024 * 1024 + extra
                            res = client.post(path, content=b"x" * n)
                            assert res.status_code == expected, (
                                path,
                                n,
                                res.status_code,
                            )
                            if expected == 413:
                                assert res.json()["error"]["code"] == "UPLOAD_TOO_LARGE"
                        print(path, mib, "MiB accepted, +1 rejected")
            finally:
                proc.terminate()
                proc.wait(timeout=10)
                server.shutdown()
                thread.join(timeout=5)


if __name__ == "__main__":
    run()
