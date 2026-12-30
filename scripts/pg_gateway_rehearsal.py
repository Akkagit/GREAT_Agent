"""Loopback Caddy tests with two clients. Mutates a disposable PostgreSQL lab clone."""

import asyncio
import hashlib
import json
import os
import secrets
import socket
import subprocess
import sys
import threading
import time
from contextlib import closing
from pathlib import Path
from tempfile import TemporaryDirectory
from uuid import uuid4

import httpx
import uvicorn
from great_agent.cli import build_app
from great_agent.config import AppSettings
from great_agent.connectors.models import digest
from great_agent.web_auth import COOKIE
from pg_rehearsal import account
from starlette.requests import ClientDisconnect, Request
from starlette.responses import JSONResponse, StreamingResponse


def exercise(settings, directory):
    if (
        not __debug__
        or settings.profile != "cloud"
        or settings.database.site != "lab"
        or not settings.database.database.startswith("great_lab_")
    ):
        raise RuntimeError("disposable lab configuration required")
    app = build_app(settings)
    uid, ticket = account(app.state.web_auth_store)
    owner = f"account:{uid}"
    repo = app.state.connector_repository
    token = secrets.token_urlsafe(32)
    auth = repo.begin_authorization(
        installation_id=str(uuid4()),
        name="Lab",
        platform="windows-x64",
        version="1.5.1",
        token_commitment=digest(token),
    )
    repo.lookup_authorization(owner, auth["user_code"])
    repo.approve_authorization(owner, auth["request_id"])
    repo.activate(auth["device_code"], token)
    device = repo.authenticate(token)

    async def proxy_probe(scope, receive, send):
        if scope["type"] == "http":
            request = Request(scope, receive)
            if request.url.path == "/lab/ip":
                return await JSONResponse({"ip": request.client.host})(
                    scope, receive, send
                )
            if request.url.path == "/lab/sse":

                async def body():
                    yield "data: first\n\n"
                    await asyncio.sleep(1.2)
                    yield "data: final\n\n"

                return await StreamingResponse(body(), media_type="text/event-stream")(
                    scope, receive, send
                )
            if (
                request.url.path == "/api/v1/solver-configurations"
                and request.method == "PUT"
            ):
                try:
                    size = len(await request.body())
                except ClientDisconnect:
                    return
                return await JSONResponse({"size": size})(scope, receive, send)
        return await app(scope, receive, send)

    def free():
        with closing(socket.socket()) as s:
            s.bind(("127.0.0.1", 0))
            return s.getsockname()[1]

    port = free()
    edge = free()
    cfg = uvicorn.Config(
        proxy_probe,
        host="127.0.0.1",
        port=port,
        access_log=False,
        log_level="warning",
        proxy_headers=True,
        forwarded_allow_ips="127.0.0.1",
    )
    server = uvicorn.Server(cfg)
    thread = threading.Thread(target=server.run, daemon=True)
    thread.start()
    flag = Path(directory)
    env = dict(
        PATH=os.environ["PATH"],
        HOME=directory,
        GREAT_BIND="127.0.0.1",
        GREAT_STATUS=str(flag),
        GREAT_LISTEN=f"http://:{edge}",
        GREAT_PORT=str(port),
    )
    caddyfile = Path(__file__).resolve().parents[1] / "deploy/linux/Caddyfile"
    cmd = ["caddy", "run", "--adapter", "caddyfile", "--config", str(caddyfile)]
    log = subprocess.DEVNULL
    proc = subprocess.Popen(cmd, env=env, stdout=log, stderr=log)

    def client(addr):
        return httpx.Client(
            transport=httpx.HTTPTransport(local_address=addr),
            base_url=f"http://127.0.0.1:{edge}",
            headers={
                "Host": "great-assistant.com",
                "Origin": "https://great-assistant.com",
                "X-Forwarded-For": "203.0.113.90",
            },
            timeout=15,
            follow_redirects=False,
        )

    try:
        with client("127.0.0.2") as a, client("127.0.0.3") as b:
            for i in range(100):
                if proc.poll() is not None:
                    raise RuntimeError("caddy exited")
                try:
                    if server.started and a.get("/lab/ip").status_code == 200:
                        break
                except httpx.TransportError:
                    pass
                time.sleep(0.08)
            ips = [c.get("/lab/ip").json()["ip"] for c in [a, b]]
            assert ips == ["127.0.0.2", "127.0.0.3"], ips
            print("two client addresses and spoof ignored")
            assert a.get("/api/v1/health").status_code == 401
            a.cookies.set(COOKIE, ticket)
            assert a.get("/api/v1/health").json() == {"status": "ok", "mode": "cloud"}
            assert (
                a.post(
                    "/api/v1/auth/touch", headers={"X-Great-Client": "desktop"}
                ).status_code
                == 200
            )
            assert (
                a.post(
                    "/api/v1/auth/touch", headers={"Origin": "https://example.invalid"}
                ).status_code
                == 403
            )
            assert (
                a.get("/api/v1/health", headers={"Host": "example.invalid"}).status_code
                != 200
            )
            path = "/api/v1/connectors/device/self"
            cred = {"Authorization": "Bearer " + token}
            assert b.get(path, headers=cred).status_code == 200
            repo.update_device(owner, device["device_id"], status="revoked")
            assert b.get(path, headers=cred).status_code in [401, 403]
            print("cookie, touch, host, origin, Bearer token and revocation passed")
            t = time.monotonic()
            with a.stream("GET", "/lab/sse") as r:
                it = r.iter_lines()
                assert next(it) == "data: first"
                first = time.monotonic() - t
                assert first < 1 and "data: final" in list(it)
            print("SSE first ms", round(first * 1000))
            for n in [4194304, 4194305]:
                r = a.put("/api/v1/solver-configurations", content=b"a" * n)
                print("body", n, r.status_code)
                assert r.status_code == (200 if n == 4194304 else 413)
            release = json.loads(
                (settings.release_root / "frontend/dist/home/release.json").read_text(
                    encoding="utf-8"
                )
            )
            assert a.get("/downloads/desktop-stable-win-x64.json").status_code == 200
            h = hashlib.sha256()
            size = 0
            with a.stream("GET", "/downloads/GREAT-Assistant-Setup-1.5.1-x64.exe") as r:
                assert r.status_code == 200 and not r.history
                for block in r.iter_bytes():
                    size += len(block)
                    h.update(block)
            assert h.hexdigest() == release["sha256"] and size == release["bytes"]
            print("desktop signed manifest, GET 200 hash and length ok", size)
            status = a.get("/api/v1/connectors/client/windows/status").json()
            assert status["available"]
            res = a.get("/api/v1/connectors/client/windows")
            assert (
                res.status_code == 200
                and hashlib.sha256(res.content).hexdigest() == status["sha256"]
            )
            print("connector manifest and GET ok", len(res.content))
            (flag / "maintenance").touch()
            for path in ["/api/v1/health", "/login"]:
                r = a.get(path)
                assert (
                    r.status_code == 503
                    and r.headers["retry-after"] == "30"
                    and r.headers["cache-control"] == "no-store"
                )
                if path.startswith("/api"):
                    assert r.json()["error"]["code"] == "MAINTENANCE"
                else:
                    assert "text/html" in r.headers["content-type"]
            (flag / "maintenance").unlink()
            assert a.get("/api/v1/health").status_code == 200
            print("maintenance JSON HTML 503, retained login ok")
    finally:
        proc.terminate()
        proc.wait(timeout=10)
        server.should_exit = True
        thread.join(10)


def main(settings):
    with TemporaryDirectory() as directory:
        exercise(settings, directory)


if __name__ == "__main__":
    main(AppSettings.load(Path(sys.argv[1]), {}))
