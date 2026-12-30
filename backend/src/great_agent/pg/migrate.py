"""One-shot, offline baseline. Refuse unknown tables and partially populated targets."""

from __future__ import annotations

import argparse
import hashlib
import json
import math
import sys
from collections import Counter
from contextlib import closing
from datetime import datetime, timezone
from pathlib import Path, PureWindowsPath

import psycopg
from psycopg.rows import dict_row

from .identity import join_identity, split_identity
from .lexical_index import (
    REVISION,
    activate_lexical,
    bootstrap_lexical,
    prune_lexical,
    rebuild_lexical,
    rebuild_phrases,
    verify_lexical,
)
from .snapshot import SOURCES, digest, readonly

HERE = Path(__file__).parent
TABLES = json.loads((HERE / "contract.json").read_text("utf-8"))
NEW = {t for t in TABLES if t.startswith("cloud_model_")} | {"tool_zotero_research"}
DROP_ROWS = {
    "session",
    "connector_runtime",
    "connector_service_runtime",
    "worker_heartbeats",
    "previews",
    "connector_requests",
    "tool_bridge_pairs",
    "tool_bridge_pair_status",
}
DEFER = {
    "experiments": "current_revision_id",
    "daily_tasks": "active_attempt_id",
    "knowledge_documents": "active_version_id",
    "plan_proposals": "source_proposal_id",
    "research_runs": "retry_of",
}
PATHS = {"result_files": "path", "task_attempts": "log_path"}
UTC = timezone.utc


def require(ok, name):
    if not ok:
        raise ValueError(name)


def full(t):
    return TABLES[t]["schema"] + "." + t


def canonical(v):
    if isinstance(v, bytes):
        return ["bytes", v.hex()]
    if isinstance(v, float):
        require(math.isfinite(v), "non-finite")
        return ["float", v.hex()]
    if isinstance(v, datetime):
        return ["utc", v.astimezone(UTC).isoformat(timespec="microseconds")]
    return [type(v).__name__, v]


def checksum(t, rows):
    key = TABLES[t]["pk"]
    h = hashlib.sha256()
    for row in sorted(rows, key=lambda r: tuple(r[k] for k in key)):
        pairs = [(k, canonical(row[k])) for k in sorted(row)]
        h.update(
            json.dumps(pairs, ensure_ascii=False, separators=(",", ":")).encode()
            + b"\n"
        )
    return len(rows), h.hexdigest()


def normalize(t, row, source_runs, runs, files):
    for k, value in list(row.items()):
        if value is None:
            continue
        typ = TABLES[t]["types"].get(k)
        if typ == "boolean":
            require(value in (0, 1), t + "." + k)
            row[k] = bool(value)
        elif typ == "double precision":
            row[k] = float(value)
        elif typ == "timestamptz":
            dt = datetime.fromisoformat(value)
            if dt.tzinfo is None:
                require(not t.startswith(("model_usage", "tool_")), t + "." + k)
                dt = dt.replace(tzinfo=UTC)
            row[k] = dt.astimezone(UTC)
        elif typ == "bigint":
            require(type(value) is int, t + "." + k)
        elif k == "input_text" and t == "conversation_runs":
            fields = split_identity(value)
            require(join_identity(*fields).encode() == value.encode(), "identity")
            del row[k]
            row.update(
                zip(("identity_version", "identity_kind", "identity_payload"), fields)
            )
        elif isinstance(value, str):
            require("\0" not in value, t + "." + k)
            if k == PATHS.get(t):
                rel = PureWindowsPath(value).relative_to(PureWindowsPath(source_runs))
                require(
                    ".." not in rel.parts and "runs/" + rel.as_posix() in files,
                    "path mapping",
                )
                row[k] = rel.as_posix()
    if t == "registration_send":
        row["state"] = "closed"
    if t == "connector_authorizations":
        row["expires"] = 0.0
    return row


def validate_relations(rows):
    for child, col, parent, back in [
        ("experiments", "current_revision_id", "plan_revisions", "experiment_id"),
        ("daily_tasks", "active_attempt_id", "task_attempts", "task_id"),
        (
            "knowledge_documents",
            "active_version_id",
            "knowledge_versions",
            "document_id",
        ),
        ("conversations", "active_run_id", "conversation_runs", "conversation_id"),
        ("research_sessions", "active_run_id", "research_runs", "session_id"),
    ]:
        owners = {r["id"]: r[back] for r in rows[parent]}
        require(
            all(r[col] is None or owners.get(r[col]) == r["id"] for r in rows[child]),
            child,
        )
    jobs = {r["id"]: r["document_id"] for r in rows["knowledge_jobs"]}
    require(
        all(
            jobs.get(r["job_id"]) == r["document_id"]
            for r in rows["knowledge_versions"]
        ),
        "version/job",
    )
    for t in ("research_runs", "plan_proposals"):
        chain = {r["id"]: r[DEFER[t]] for r in rows[t]}
        for key in chain:
            seen = set()
            while key is not None:
                require(key in chain and key not in seen, t + " reference")
                seen.add(key)
                key = chain[key]
    require(
        not any(
            r["state"] in {"leased", "running", "queued"}
            for r in rows["connector_jobs"]
        ),
        "active connectors",
    )
    require(
        not any(
            r["status"] in {"parsing", "running", "queued", "indexing"}
            for r in rows["knowledge_jobs"]
        ),
        "active ingestion",
    )


def read_batch(args):
    root = args.snapshot.resolve(strict=True)
    files = json.loads((root / "files.json").read_text("utf-8"))
    for name, expected in files.items():
        path = (root / name).resolve(strict=True)
        require(path.is_relative_to(root) and digest(path) == expected, "file checksum")
    rows, sequences, delta = {}, {}, {}
    counts = {}
    for schema in SOURCES:
        require(schema + ".db" in files, "unbound source")
        with closing(readonly(root / (schema + ".db"), frozen=True)) as db:
            known = {t for t, x in TABLES.items() if x["schema"] == schema}
            actual = {
                r[1]
                for r in db.execute("pragma table_list")
                if r[0] == "main" and r[2] == "table" and not r[1].startswith("sqlite_")
            }
            require(
                not (actual - known or known - actual - NEW),
                "source inventory " + schema,
            )
            require(
                not db.execute("pragma foreign_key_check").fetchone(), schema + " FK"
            )
            if db.execute(
                "select 1 from sqlite_master where name='sqlite_sequence'"
            ).fetchone():
                sequences.update(db.execute("select name,seq from sqlite_sequence"))
            for t in sorted(actual):
                spec = TABLES[t]
                info = list(db.execute(f'pragma table_info("{t}")'))
                require([a[1] for a in info] == spec["columns"], "columns " + t)
                require(
                    [a[1] for a in sorted(info, key=lambda a: a[5]) if a[5]]
                    == spec["pk"],
                    "key " + t,
                )
                require(
                    sorted(
                        [r[3], r[2], r[4]]
                        for r in db.execute(f'pragma foreign_key_list("{t}")')
                    )
                    == sorted(spec["refs"]),
                    "references " + t,
                )
                extra = ",rowid AS created_order" if spec["ordered"] else ""
                cur = db.execute(f'SELECT *{extra} FROM "{t}"')
                keys = [c[0] for c in cur.description]
                rows[t] = [
                    normalize(t, dict(zip(keys, r)), args.source_runs, args.runs, files)
                    for r in cur
                ]
                counts[t] = len(rows[t])
                if t in DROP_ROWS and rows[t]:
                    delta[t] = -len(rows[t])
                    rows[t] = []
    require(rows["alembic_version"] == [{"version_num": "0014"}], "SQLite revision")
    validate_relations(rows)
    bases = {r["base_id"] for r in rows["knowledge_base_access"]}
    missing = [r for r in rows["knowledge_bases"] if r["id"] not in bases]
    require(len(missing) == args.legacy_shared, "unapproved implicit libraries")
    for r in missing:
        rows["knowledge_base_access"].append(
            dict(
                base_id=r["id"],
                owner="",
                visibility="shared",
                source_type="local_files",
                publication_status="published",
            )
        )
    owners = {r["session_id"] for r in rows["research_session_access"]}
    for r in rows["research_sessions"]:
        if r["id"] not in owners:
            rows["research_session_access"].append(
                dict(
                    session_id=r["id"],
                    actor="local",
                    creation_key=None,
                    creation_hash=None,
                )
            )
    for t in ("knowledge_base_access", "research_session_access"):
        delta[t] = len(rows[t]) - counts[t]
    print(
        json.dumps(
            dict(
                tables=len(counts),
                source_rows=sum(counts.values()),
                files=len(files),
                changes=delta,
                identities=dict(
                    Counter(r["identity_kind"] for r in rows["conversation_runs"])
                ),
                pending=sum(
                    r["status"] == "pending" for r in rows["research_model_calls"]
                ),
            )
        )
    )
    return rows, sequences


def order(tables):
    waiting = set(tables)
    while waiting:
        ready = sorted(
            t
            for t in waiting
            if not any(
                parent in waiting and k != DEFER.get(t)
                for k, parent, _ in TABLES[t]["refs"]
            )
        )
        require(ready, "unexpected cycle")
        yield from ready
        waiting.difference_update(ready)


def verify(db, rows=None):
    results = {}
    for r in db.execute("SELECT * FROM ops.source_digest"):
        t = r["source_table"]
        actual = list(db.execute("SELECT * FROM " + full(t)))
        expected = (r["n"], r["digest"])
        require(
            checksum(t, actual) == expected
            and (rows is None or checksum(t, rows[t]) == expected),
            "digest " + t,
        )
        results[t] = len(actual)
    require(set(results) >= TABLES.keys() - NEW, "incomplete verification")
    refs = {
        (r["child"], r["col"], r["parent"], r["target"])
        for r in db.execute("""
       SELECT c.relname child,a.attname col,p.relname parent,b.attname target FROM pg_constraint f
       JOIN pg_class c ON f.conrelid=c.oid JOIN pg_namespace n ON c.relnamespace=n.oid
       JOIN pg_class p ON f.confrelid=p.oid JOIN pg_attribute a ON a.attrelid=c.oid AND a.attnum=f.conkey[1]
       JOIN pg_attribute b ON b.attrelid=p.oid AND b.attnum=f.confkey[1]
       WHERE f.contype='f' AND n.nspname IN ('app','authn','skill') AND f.convalidated""")
    }
    require(
        {(t, *ref) for t, x in TABLES.items() for ref in x["refs"]}
        == {r for r in refs if r[0] in TABLES},
        "foreign key graph",
    )
    n = db.execute("""SELECT count(*) n FROM app.knowledge_message_citations c
        JOIN app.knowledge_versions v ON v.id=c.version_id AND v.document_id=c.document_id
        LEFT JOIN app.knowledge_chunks k ON k.id=c.chunk_id AND k.version_id=v.id
        LEFT JOIN app.knowledge_pages p ON p.id=c.page_id AND p.version_id=v.id
        WHERE (c.source_kind='page' AND p.id IS NOT NULL) OR (c.source_kind='chunk' AND k.id IS NOT NULL)""").fetchone()[
        "n"
    ]
    require(n == results["knowledge_message_citations"], "citation links")
    print(
        json.dumps(
            dict(
                verified=len(results),
                target_rows=sum(results.values()),
                citations=n,
                usage=results["model_usage_calls"],
                permissions=results["knowledge_base_access"],
            )
        )
    )


def load(db, args, rows, sequences):
    require(
        not db.execute(
            "SELECT 1 FROM pg_namespace WHERE nspname IN ('ops','app','authn','skill')"
        ).fetchone(),
        "target not empty",
    )
    require(
        db.execute("SELECT 1 FROM pg_extension WHERE extname='vector'").fetchone(),
        "missing vector",
    )
    db.execute((HERE / "pg_0001.sql").read_text("utf-8"))
    db.execute((HERE / "pg_0002.sql").read_text("utf-8"))
    db.execute(
        "INSERT INTO ops.site VALUES (true,%s,%s,false)", (args.site, args.batch)
    )
    with db.cursor() as cur:
        for t in order(rows):
            batch = rows[t]
            if t in NEW:
                cur.execute("DELETE FROM " + full(t))
            if batch:
                cols = list(batch[0])
                query = f"INSERT INTO {full(t)} ({','.join(cols)}) VALUES ({','.join(['%s'] * len(cols))})"
                cur.executemany(
                    query,
                    [
                        tuple(None if k == DEFER.get(t) else r[k] for k in cols)
                        for r in batch
                    ],
                )
            cur.execute(
                "INSERT INTO ops.source_digest VALUES (%s,%s,%s)",
                (t, *checksum(t, batch)),
            )
        for t, k in DEFER.items():
            cur.executemany(
                f"UPDATE {full(t)} SET {k}=%s WHERE id=%s",
                [(r[k], r["id"]) for r in rows[t] if r[k] is not None],
            )
        for t, batch in rows.items():
            k = "created_order" if TABLES[t]["ordered"] else TABLES[t]["serial"]
            if k:
                high = max([sequences.get(t, 0)] + [r[k] for r in batch])
                cur.execute(
                    "SELECT setval(pg_get_serial_sequence(%s,%s),%s,%s)",
                    (full(t), k, max(1, high), high > 0),
                )
    verify(db, rows)
    print(json.dumps(bootstrap_lexical(db)))


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument(
        "action",
        choices=[
            "preflight",
            "import-sqlite",
            "verify",
            "reindex",
            "verify-lexical",
            "reindex-lexical",
            "activate-lexical",
            "reindex-phrases",
            "prune-lexical",
            "verify-archive",
        ],
    )
    parser.add_argument("--snapshot", type=Path)
    parser.add_argument("--source-runs")
    parser.add_argument("--runs", type=Path)
    parser.add_argument("--legacy-shared", type=int, default=0)
    parser.add_argument("--site", required=True)
    parser.add_argument("--database", required=True)
    parser.add_argument("--batch", required=True)
    parser.add_argument("--model", type=Path)
    parser.add_argument("--tokenizer", type=Path)
    parser.add_argument("--generation", type=int)
    args = parser.parse_args()
    if (args.action in {"activate-lexical", "prune-lexical"}) != (
        args.generation is not None
    ):
        parser.error("--generation is required for activation and pruning only")
    rows = None
    if args.snapshot:
        require(
            args.runs and args.runs.is_absolute() and args.source_runs,
            "run roots required",
        )
        rows, seq = read_batch(args)
    if args.action == "preflight":
        require(rows, "snapshot required")
        return
    with psycopg.connect(row_factory=dict_row) as db:
        require(
            db.info.dbname == args.database
            and db.info.server_version // 10000 == 18
            and db.execute(
                "SELECT inet_server_addr() IS NULL AS local_socket"
            ).fetchone()["local_socket"],
            "wrong local database",
        )
        db.execute("SET LOCAL TIME ZONE 'UTC'")
        if args.action == "import-sqlite":
            require(rows, "snapshot required")
            load(db, args, rows, seq)
            return
        require(
            db.execute(
                """SELECT 1 FROM ops.site WHERE site=%s AND batch=%s AND NOT writable
                   AND (SELECT version_num FROM ops.alembic_version)=%s FOR SHARE""",
                (args.site, args.batch, REVISION),
            ).fetchone(),
            "wrong revision or not offline batch",
        )
        if args.action == "verify":
            verify(db, rows)
            print(json.dumps(verify_lexical(db)))
        elif args.action == "verify-lexical":
            print(json.dumps(verify_lexical(db)))
        elif args.action == "verify-archive":
            print(json.dumps(verify_lexical(db, retained=True)))
        elif args.action == "reindex-phrases":
            print(json.dumps(rebuild_phrases(db)))
        elif args.action == "prune-lexical":
            print(json.dumps(prune_lexical(db, args.generation)))
        elif args.action == "reindex-lexical":
            print(json.dumps(rebuild_lexical(db)))
        elif args.action == "activate-lexical":
            print(json.dumps(activate_lexical(db, args.generation)))
        elif args.action == "reindex":
            verify_lexical(db)
            db.commit()
            from great_agent.knowledge.embedding import OnnxE5Embedding

            from .search import rebuild

            print(
                rebuild(
                    OnnxE5Embedding(args.model, args.tokenizer),
                    args.database,
                    args.site,
                    args.batch,
                )
            )


if __name__ == "__main__":
    try:
        main()
    except psycopg.Error as exc:
        sys.exit(
            f"database error {exc.sqlstate} {exc.diag.table_name or ''} {exc.diag.constraint_name or ''}"
        )
