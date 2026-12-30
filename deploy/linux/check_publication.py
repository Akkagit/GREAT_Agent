"""Exercise actual publication and competing desktop writes on disposable lab clones."""

import argparse
from concurrent.futures import ThreadPoolExecutor
import hashlib
import math
import os
from pathlib import Path
import secrets
import threading
import time

from sqlalchemy import event, text

from great_agent.config import AppSettings
from great_agent.db.knowledge_repository import KnowledgeRepository
from great_agent.knowledge.types import ParsedDocument
from great_agent.pg.runtime import DatabaseContext, lock
from great_agent.web_auth import AuthStore, password_hash


def payload(blocks):
    pages, elements, chunks = [], [], []
    for i, body in enumerate(blocks):
        page, number = i // 6, str(i // 6 + 1)
        if i % 6 == 0:
            pages.append(
                dict(
                    page_index=page,
                    page_label=number,
                    raw_text="\n".join(blocks[i : i + 6]),
                )
            )
        fields = dict(text=body, locations=[dict(page_index=page, page_label=number)])
        elements.append(dict(id=str(i), kind="paragraph", **fields))
        chunks.append(dict(ordinal=i, kind="text", element_ids=[str(i)], **fields))
    return ParsedDocument(
        parser={"name": "lab", "version": "1"},
        pages=pages,
        elements=elements,
        chunks=chunks,
    ).model_dump(mode="json")


def measure(ctx, blocks, readers, auth, token, scope):
    repo = KnowledgeRepository(ctx.sessions)
    owner = "lab" + secrets.token_hex(8)
    blocks = [*blocks]
    blocks[0] += " " + owner
    parsed = payload(blocks)
    raw = "\n".join(blocks).encode()
    digest = hashlib.sha256(raw).hexdigest()
    base = repo.create_base(owner)
    upload = repo.register_upload(
        base["id"],
        digest,
        len(raw),
        "text/plain",
        f"blobs/{digest}.txt",
        "lab.txt",
        "pdfplumber",
    )
    job = repo.claim_job(owner)
    assert job and job["document_id"] == upload["document"]["id"]
    acquired = []
    publishing = threading.get_ident()

    def observe(conn, cursor, statement, args, context, many):
        if (
            threading.get_ident() == publishing
            and "ops.gates" in statement
            and "FOR UPDATE" in statement
        ):
            acquired.append(time.monotonic())

    go = threading.Barrier(readers + 1, timeout=15)
    done = threading.Event()

    def client(i):
        times = []
        go.wait()
        while True:
            begin = time.monotonic()
            if i % 3 == 0:
                assert auth.touch_desktop(token)
            elif i % 3 == 1:
                with ctx.sessions.begin() as session:
                    lock(session)
            else:
                assert repo.search(scope, "GNSS GPS PPP BDS OSB", limit=1)["items"]
            times.append((time.monotonic() - begin) * 1000)
            if done.wait(0.16):
                return times

    event.listen(ctx.engine, "after_cursor_execute", observe)
    try:
        with ThreadPoolExecutor(readers) as pool:
            runs = [pool.submit(client, i) for i in range(readers)]
            try:
                go.wait()
                start = time.monotonic()
                assert repo.publish_job(job["id"], owner, parsed)
                finish = time.monotonic()
            finally:
                done.set()
            times = sorted(ms for task in runs for ms in task.result())
    finally:
        event.remove(ctx.engine, "after_cursor_execute", observe)
    assert acquired
    print(
        "publication",
        len(blocks),
        readers,
        "clients",
        len(times),
        "requests",
        "total_s",
        round(finish - start, 3),
        "writer_to_return_ms",
        round(1000 * (finish - min(acquired)), 2),
        "clients_p95_ms",
        round(times[math.ceil(len(times) * 0.95) - 1], 2),
        "max_ms",
        round(max(times), 2),
        flush=True,
    )


def main(args):
    config = AppSettings.load(args.config, {})
    db = config.database
    if (
        not __debug__
        or config.profile != "cloud"
        or db.site != "lab"
        or not db.database.startswith("great_lab_publish_")
        or db.database != os.environ["PGDATABASE"]
        or db.socket != Path(os.environ["PGHOST"])
        or db.port != int(os.environ["PGPORT"])
    ):
        raise RuntimeError("new disposable publication clone required")
    ctx = DatabaseContext(db, config.project_root, config.run_root)
    try:
        with ctx.engine.connect() as c:
            assert not c.scalar(
                text("""SELECT 1 FROM app.knowledge_jobs
            WHERE status IN ('queued','parsing','indexing') LIMIT 1""")
            )
            scope, version = c.execute(
                text("""SELECT d.base_id,c.version_id
                FROM app.knowledge_documents d JOIN app.knowledge_chunks c ON c.version_id=d.active_version_id
                JOIN app.knowledge_base_access a ON a.base_id=d.base_id
                WHERE d.enabled AND a.visibility='shared' AND a.publication_status='published'
                AND c.text<>'' GROUP BY d.base_id,c.version_id ORDER BY count(*) DESC LIMIT 1""")
            ).one()
            largest = c.scalars(
                text("""SELECT text FROM app.knowledge_chunks
                WHERE version_id=:v ORDER BY ordinal"""),
                {"v": version},
            ).all()
        auth = AuthStore(config.project_root, database_path=ctx)
        name, pw, salt = (
            "lab" + secrets.token_hex(5),
            secrets.token_hex(12),
            secrets.token_bytes(32),
        )
        with auth.connect() as unit:
            lock(unit)
            auth._insert_member(unit, name, salt, password_hash(pw, salt))
        token = auth.login(name, pw, desktop=True)
        words = " ".join(f"B{i:04}" for i in range(420))
        for n in args.sizes:
            measure(
                ctx, [words] * n if n else largest, args.clients, auth, token, scope
            )
        print("gate", ctx.metrics.snapshot(), flush=True)
    finally:
        ctx.engine.dispose()


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("config", type=Path)
    parser.add_argument("--clients", type=int, choices=(5, 10), required=True)
    parser.add_argument(
        "--sizes",
        type=int,
        nargs="+",
        choices=(0, 240, 510, 900),
        default=[0, 240, 510, 900],
        help="0 replays the largest shared version",
    )
    main(parser.parse_args())
