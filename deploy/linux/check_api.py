"""Start the installed API on a free loopback port. Sample short authenticated requests."""

import asyncio
import math
import os
import socket
import subprocess
import sys
import tempfile
import time
from collections import Counter
from contextlib import closing
from pathlib import Path

import httpx
from great_agent.cli import build_app
from great_agent.config import AppSettings
from great_agent.web_auth import COOKIE


async def sample(settings, tickets, child, seconds):
    headers = {
        "Host": "great-assistant.com",
        "Origin": "https://great-assistant.com",
        "X-Great-Client": "desktop",
    }
    url = "http://127.0.0.1:" + str(settings.port)
    async with httpx.AsyncClient(
        base_url=url, headers=headers, trust_env=False
    ) as client:
        for _ in range(300):
            if child.poll() is not None:
                raise RuntimeError("API exited before probe")
            try:
                if (await client.get("/api/v1/health")).status_code == 401:
                    break
            except httpx.TransportError:
                pass
            await asyncio.sleep(0.1)
        else:
            raise TimeoutError("startup")
        assert (await client.get("/login")).status_code == 200
    print("installed CLI listening on loopback, anonymous health 401, login 200")
    for workers, duration in [
        (1, 3),
        (1, seconds),
        (5, seconds),
        (10, min(15, seconds)),
    ]:
        counts, latencies = Counter(), []
        end = time.monotonic() + duration

        async def run(i):
            routes = [
                "health",
                "knowledge/bases",
                "skills",
                "connectors/devices",
                "auth/touch",
            ]
            async with httpx.AsyncClient(
                base_url=url,
                headers=headers,
                cookies={COOKIE: tickets[i]},
                trust_env=False,
                timeout=15,
            ) as client:
                while time.monotonic() < end:
                    path = routes[i % len(routes)]
                    start = time.monotonic()
                    res = await client.request(
                        "POST" if path == "auth/touch" else "GET", "/api/v1/" + path
                    )
                    latencies.append(time.monotonic() - start)
                    counts[res.status_code] += 1
                    await asyncio.sleep(0.28)
                    i += 1

        await asyncio.gather(*(run(i) for i in range(workers)))
        p95 = sorted(latencies)[math.ceil(len(latencies) * 0.95) - 1]
        print(
            workers,
            "clients",
            duration,
            "seconds",
            dict(counts),
            "p95_ms",
            round(p95 * 1000, 2),
        )
        assert set(counts) <= ({200, 429} if workers > 5 else {200})


def main(config, seconds):
    settings = AppSettings.load(config, {})
    if (
        not __debug__
        or settings.profile != "cloud"
        or settings.database.site != "lab"
        or not settings.database.database.startswith("great_lab_")
        or settings.host != "127.0.0.1"
        or not 1 <= seconds <= 600
    ):
        raise RuntimeError("disposable lab clone required")
    sys.path.insert(0, str(settings.release_root / "scripts"))
    from pg_rehearsal import account

    if Path(sys.executable).parent != settings.release_root / ".venv/bin":
        raise ValueError("run from installed Linux venv")
    app = build_app(settings)
    auth = app.state.web_auth_store
    tickets = [account(auth)[1] for _ in range(10)]
    with closing(socket.socket()) as sock:
        sock.bind(("127.0.0.1", 0))
        port = sock.getsockname()[1]
    with tempfile.TemporaryDirectory() as td:
        # Edit only the top-level listen port in the private temporary file.
        temp = Path(td) / "probe.toml"
        raw = config.read_text(encoding="utf-8")
        temp.write_text(
            raw.replace("port = " + str(settings.port), "port = " + str(port), 1),
            encoding="utf-8",
        )
        patched = AppSettings.load(temp, {})
        assert patched.port == port and patched.database == settings.database
        for command in ("worker", "research-worker", "migrate"):
            check = subprocess.run(
                ["great-agent", command, "--config", str(temp)],
                stdout=subprocess.DEVNULL,
                stderr=subprocess.PIPE,
                timeout=30,
            )
            assert check.returncode == 2 and b"disabled" in check.stderr
        print("solver worker, research worker and SQLite migration denied")
        with subprocess.Popen(
            [
                str(Path(sys.executable).with_name("great-agent")),
                "api",
                "--config",
                str(temp),
            ],
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            env={**os.environ, "PYTHONPATH": ""},
        ) as child:
            try:
                asyncio.run(sample(patched, tickets, child, seconds))
            finally:
                child.terminate()
                child.wait(timeout=40)
                for ticket in tickets:
                    auth.logout(ticket)
    settings.store.engine.dispose()


if __name__ == "__main__":
    main(Path(sys.argv[1]), int(sys.argv[2]) if len(sys.argv) > 2 else 45)
