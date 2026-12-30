"""Run only in a disposable lab. Use ASGI, local E5 and an actual PDF child."""

import argparse
import asyncio
import math
import os
import secrets
import time
from collections import Counter
from pathlib import Path

import httpx
import psutil
from great_agent.cli import build_app
from great_agent.config import AppSettings
from great_agent.pg.runtime import lock
from great_agent.web_auth import COOKIE, password_hash
from sqlalchemy import text


def desktop(auth):
    name, password, salt = (
        "load" + secrets.token_hex(5),
        secrets.token_hex(12),
        secrets.token_bytes(32),
    )
    with auth.connect() as db:
        lock(db)
        auth._insert_member(db, name, salt, password_hash(password, salt))
    return auth.login(name, password, desktop=True)


async def probe(app, tickets, seconds, workers, pdf, version):
    service = app.state.services.knowledge_chat_service
    start = time.monotonic()
    stop = start + seconds
    ms = []
    codes = Counter()
    ops = Counter()
    available = []
    swap = psutil.swap_memory()
    routes = ["health", "knowledge/bases", "skills", "connectors/devices", "auth/touch"]
    origin = "https://great-assistant.com"

    async def user(i):
        async with httpx.AsyncClient(
            transport=httpx.ASGITransport(app=app),
            base_url=origin,
            trust_env=False,
            headers={"Origin": origin, "X-Great-Client": "desktop"},
            cookies={COOKIE: tickets[i]},
        ) as client:
            while time.monotonic() < stop:
                path = routes[i % len(routes)]
                t = time.monotonic()
                resp = await client.request(
                    "POST" if path == "auth/touch" else "GET", "/api/v1/" + path
                )
                ms.append(1000 * (time.monotonic() - t))
                codes[resp.status_code] += 1
                ops[path] += 1
                i += 1
                await asyncio.sleep(0.28)

    async def repeat(name, interval, task):
        while time.monotonic() < stop:
            await task()
            ops[name] += 1
            await asyncio.sleep(max(0, min(interval, stop - time.monotonic())))

    async def render():
        data = await service.formula_service._render(
            pdf, dict(page_index=0, bbox=[55, 100, 285, 175])
        )
        assert data.startswith(b"\x89PNG")

    async def sample():
        available.append(psutil.virtual_memory().available)

    jobs = [user(i) for i in range(workers)]
    if workers > 1:
        jobs.extend(
            [
                repeat("pdf", 10, render),
                repeat("index", 15, lambda: service.retriever.dense.build(version)),
            ]
        )
    await asyncio.gather(*jobs, repeat("memory", 1, sample))
    end_swap = psutil.swap_memory()
    print(
        "mixed",
        workers,
        seconds,
        dict(codes),
        "p95_ms",
        round(sorted(ms)[math.ceil(0.95 * len(ms)) - 1], 2),
        "pdf",
        ops["pdf"],
        "index",
        ops["index"],
        "touch",
        ops["auth/touch"],
        "free_MiB",
        min(available) // 2**20,
        "swap_IO",
        end_swap.sin - swap.sin + end_swap.sout - swap.sout,
        flush=True,
    )
    assert set(codes) <= ({200, 429} if workers > 5 else {200}) and 200 in codes
    if workers > 1:
        assert ops["pdf"] and ops["index"] and ops["auth/touch"]


async def main(config, seconds, repeats, largest):
    settings = AppSettings.load(config, {})
    db = settings.database
    if (
        not __debug__
        or settings.profile != "cloud"
        or db.site != "lab"
        or settings.host != "127.0.0.1"
        or db.database != os.environ["PGDATABASE"]
        or not db.database.startswith("great_lab_")
        or not 5 <= seconds <= 600
        or not 1 <= repeats <= 3
    ):
        raise RuntimeError("disposable lab required")
    app = build_app(settings)
    ctx = settings.store
    with ctx.engine.connect() as c:
        version, points = c.execute(
            text("""SELECT p.version_id,g.point_count FROM app.knowledge_publications p
          JOIN app.knowledge_index_generations g ON p.generation_id=g.id ORDER BY (CASE WHEN :largest THEN -g.point_count ELSE g.point_count END),p.version_id LIMIT 1"""),
            dict(largest=largest),
        ).one()
        rel = c.scalar(
            text("""SELECT original_relpath FROM app.knowledge_blobs
             WHERE media_type='application/pdf' ORDER BY size_bytes DESC LIMIT 1""")
        )
    assert version and rel
    print("publication points", points, flush=True)
    service = app.state.services.knowledge_chat_service
    pdf = service.formula_service.storage.original_path(rel)
    tickets = [desktop(app.state.web_auth_store) for _ in range(10)]
    async with app.router.lifespan_context(app):
        await probe(app, tickets, 5, 5, pdf, version)
        for _ in range(repeats):
            for workers in (1, 5):
                await probe(app, tickets, seconds, workers, pdf, version)
                print("locks", ctx.metrics.snapshot(), flush=True)
        await probe(app, tickets, min(60, seconds), 10, pdf, version)
        stats = ctx.metrics.snapshot()
        print("final", stats, flush=True)
        assert set(stats) <= {
            "writer.wait",
            "writer.until_checkin",
            "publication.wait",
            "publication.until_checkin",
            "sms.wait",
            "sms.until_checkin",
        }


if __name__ == "__main__":
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("config", type=Path)
    p.add_argument("--seconds", type=int, default=600)
    p.add_argument("--repeats", type=int, default=3)
    p.add_argument(
        "--largest",
        action="store_true",
        help="Publish the largest document for a sustained encoding load",
    )
    a = p.parse_args()
    asyncio.run(main(a.config, a.seconds, a.repeats, a.largest))
