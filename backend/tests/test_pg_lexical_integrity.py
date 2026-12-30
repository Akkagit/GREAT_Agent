"""No database required. Live corruption and snapshot tests run in check_pg.sh."""

import importlib.util
import sqlite3
from concurrent.futures import ThreadPoolExecutor
from contextlib import nullcontext
from pathlib import Path
from threading import Barrier
from time import sleep
from unittest.mock import MagicMock

import psycopg
import pytest

from great_agent.pg import lexical_audit, lexical_index
from great_agent.pg.lexical_terms import tokens


@pytest.mark.parametrize("status", ["queued", "parsing", "indexing"])
def test_archive_refuses_pending_checkpoints_only(monkeypatch, status):
    # Exercise the real archive gate and its portable job query without PG.
    class Cursor(sqlite3.Cursor):
        def execute(self, query, args=()):
            return super().execute(query.replace("%s", "?"), args)

    conn = sqlite3.connect(":memory:")
    try:
        conn.execute("ATTACH DATABASE ':memory:' AS app")
        conn.execute(
            "CREATE TABLE app.knowledge_jobs(status, error_code, error_message)"
        )
        conn.execute("CREATE TABLE app.lexical_generations(generation, analyzer)")
        conn.executemany(
            "INSERT INTO app.knowledge_jobs VALUES (?,?,?)",
            [
                (status, None, None),
                (status, "historical", "old message"),
                (status, "ingestion_retry", '{"checkpoint":null}'),
                (status, "ingestion_retry", '{"stage":"reservation"}'),
                ("failed", "ingestion_retry", '{"checkpoint":"retired"}'),
            ],
        )
        db = MagicMock()
        db.cursor.side_effect = lambda **kw: nullcontext(conn.cursor(factory=Cursor))
        monkeypatch.setattr(lexical_index, "_active", lambda cur: (1, "bm25-v2"))
        monkeypatch.setattr(
            lexical_index, "_validate", lambda *a, **kw: {"generation": 1}
        )
        assert lexical_index.verify_lexical(db, retained=True) == {"generation": 1}
        conn.execute(
            "INSERT INTO app.knowledge_jobs VALUES (?, 'ingestion_retry', ?)",
            (status, '{"checkpoint":"digest"}'),
        )
        assert lexical_index.verify_lexical(db) == {"generation": 1}
        with pytest.raises(RuntimeError, match="pending ingestion checkpoint"):
            lexical_index.verify_lexical(db, retained=True)
    finally:
        conn.close()


def test_probe_shares_scan_per_database_generation_and_analyzer():
    cache = lexical_index.ProbeCache()
    key = ("lab", 3, "bm25-v2")
    ready = Barrier(6)
    calls = []

    def scan():
        calls.append(True)
        sleep(0.01)

    def probe(_):
        ready.wait(timeout=5)
        cache.check(key, scan)

    with ThreadPoolExecutor(max_workers=6) as executor:
        list(executor.map(probe, range(6)))
    assert len(calls) == 1
    for changed in (
        ("lab", 3, "bm25-v3"),
        ("lab", 4, "bm25-v3"),
        ("other", 4, "bm25-v3"),
    ):
        cache.check(changed, scan)
    assert len(calls) == 4
    with pytest.raises(RuntimeError):
        cache.check(key, MagicMock(side_effect=RuntimeError("bad coverage")))
    cache.check(key, scan)
    assert len(calls) == 5


def test_backup_permission_drift_reported_separately_from_readiness(
    monkeypatch, caplog
):
    cache = lexical_index.ProbeCache()
    grants = MagicMock(side_effect=[True, False])
    monkeypatch.setattr(lexical_index, "_backup_grants", grants)
    monkeypatch.setattr(lexical_index, "monotonic", MagicMock(side_effect=[1, 2, 62]))
    for _ in range(3):
        cache.warn_backup_drift(None)
    assert grants.call_count == 2
    assert "pg_backup_grants_invalid" in caplog.text


@pytest.mark.parametrize("profile", sorted(lexical_index.COMPATIBLE))
@pytest.mark.parametrize(
    "body", ["PPP-AR C29", "标 称 有 效 期", "thermo-\nmeter", "钟"]
)
def test_publication_reuses_rows_and_preserves_independent_reconstruction(
    profile, body
):
    section = "B2b 章 节"
    cur = MagicMock()
    cur.fetchone.return_value = (1,)
    assert (
        lexical_index._write(
            cur, 1, "v", profile, rows=[("key", body, section)], publish=True
        )
        == 1
    )
    assert not any("knowledge_chunks" in c.args[0] for c in cur.execute.call_args_list)
    assert cur.executemany.call_args.args[1] == [
        lexical_audit.phrase_record("key", tokens(body), tokens(section))
    ]
    writes = cur.copy.return_value.__enter__.return_value.write_row.call_args_list
    terms = {c.args[0][3]: c.args[0][4] for c in writes if len(c.args[0]) == 5}
    dl, expected = lexical_index._analyzer(profile)(body, section)
    assert terms == expected
    assert writes[0].args[0] == (1, "v", "key", dl)


@pytest.mark.parametrize("bad", [True, False])
def test_backup_audit_and_dump_share_live_snapshot(monkeypatch, tmp_path, bad):
    path = Path(__file__).resolve().parents[2] / "deploy/linux/backup_manifest.py"
    spec = importlib.util.spec_from_file_location("backup_manifest", path)
    helper = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(helper)
    monkeypatch.setenv("PGDATABASE", "lab")
    monkeypatch.setenv("INSTANCE", str(tmp_path / "instance"))
    seen = []
    db = MagicMock()
    db.__enter__.return_value = db
    db.__exit__.side_effect = lambda *a: seen.append("closed")

    def execute(sql, args=None):
        if "SET TRANSACTION" in sql:
            assert "REPEATABLE READ" in sql and "READ ONLY" in sql
            seen.append("readonly")
        elif "pg_export_snapshot" in sql:
            seen.append("export")
            return MagicMock(fetchone=lambda: ("snapshot-id",))
        else:
            assert "great_backup" in sql and args == ("lab",)
            return MagicMock(fetchone=lambda: (True,))

    def verify(conn, *, retained):
        assert conn is db and retained
        seen.append("verified")
        if bad:
            raise RuntimeError("bad postings")

    def dump(cmd, *, check):
        assert cmd[0] == "pg_dump" and check
        assert cmd[cmd.index("--snapshot") + 1] == "snapshot-id"
        seen.append("dump")

    db.execute.side_effect = execute
    db.cursor.return_value = nullcontext(object())
    monkeypatch.setattr(psycopg, "connect", lambda: db)
    monkeypatch.setattr(
        lexical_index, "require_grants", lambda cur: seen.append("grants")
    )
    monkeypatch.setattr(lexical_index, "verify_lexical", verify)
    monkeypatch.setattr(helper, "metadata", lambda conn: {} if conn is db else None)
    monkeypatch.setattr(helper, "references", lambda conn: {} if conn is db else None)
    monkeypatch.setattr(helper, "inventory", lambda *a, **kw: {})
    monkeypatch.setattr(helper.subprocess, "run", dump)
    monkeypatch.setattr(helper, "write_manifest", lambda stage: seen.append("manifest"))
    if bad:
        with pytest.raises(RuntimeError, match="bad postings"):
            helper.checked_dump(tmp_path)
        assert seen == ["readonly", "grants", "verified", "closed"]
    else:
        helper.checked_dump(tmp_path)
        assert seen == [
            "readonly",
            "grants",
            "verified",
            "export",
            "dump",
            "closed",
            "manifest",
        ]
