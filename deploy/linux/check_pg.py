"""Regression checks exclusively for the temporary, synthetic check_pg.sh cluster."""

import asyncio
import os
import secrets
import sqlite3
import time
from concurrent.futures import ThreadPoolExecutor
from io import BytesIO
from pathlib import Path
from threading import Barrier
from uuid import uuid4
from zipfile import ZipFile

import psycopg
from cryptography.fernet import Fernet
from fastapi import HTTPException
from fastapi.testclient import TestClient
from great_agent.cli import build_app
from great_agent.config import AppSettings
from great_agent.connectors.models import digest
from great_agent.db.knowledge_chat_repository import KnowledgeChatScopeChanged
from great_agent.db.knowledge_repository import KnowledgeRepository, _lexical_terms
from great_agent.knowledge.access import principal
from great_agent.knowledge.storage import KnowledgeStorage
from great_agent.pg.file_access import prepare
from great_agent.pg.lexical_index import (
    activate_lexical,
    bootstrap_lexical,
    check_lexical,
    index_version,
    rebuild_lexical,
    verify_lexical,
)
from great_agent.pg.runtime import lock
from great_agent.pg.search import INDEX, PgVectorIndex, index_record
from great_agent.registration_sms import RegistrationSms, SmsError
from great_agent.skills.library import SkillLibrary
from great_agent.skills.sources import SourceArchive
from great_agent.web_auth import COOKIE, password_hash
from sqlalchemy import text

# Query and independent expected evidence. Ordinals are stable labels, not scores.
CASES = [
    ("精密单点定位", "PPP convergence analysis"),
    ("卫星轨道", "Precise orbit determination"),
    ("卫星钟差", "Atomic clock corrections"),
    ("电离层", "Ionospheric delay modeling"),
    ("对流层", "Tropospheric wet delay"),
    ("北斗", "BeiDou observations"),
    ("模糊度固定", "Integer ambiguity resolution"),
    ("PPP", "精密单点定位收敛性能"),
    ("orbital", "卫星轨道预报"),
    ("clock", "卫星钟差估计"),
    ("ionosphere", "电离层延迟改正"),
    ("troposphere", "对流层参数"),
    ("BDS", "北斗广播星历"),
    ("ambiguities", "模糊度解算"),
    ("PPP-B2b", "PPP-B2b signal"),
    ("PPP-AR", "PPP-AR processing"),
    ("BDS-3", "BDS-3 satellites"),
    ("C2I", "C2I 伪距"),
    ("C1P", "C1P code bias"),
    ("L1频率", "L1频率偏差"),
    ("B1C", "北斗 B1C"),
    ("IGS", "IGS 全球测站"),
    ("周跳", "载波周跳检测"),
    ("多路径", "伪距多路径误差"),
    ("星历表", "星历表数据格式"),
    ("高程", "天线高程改正"),
    ("钟", "钟"),
    ("轴", "天线相位轴"),
    ("弧", "连续弧段"),
    ("站", "站"),
]


def seed(root, release):
    instance = root / "instance"
    instance.mkdir(mode=0o700)
    prepare(instance, initialize=True)
    (instance / "private").write_bytes(secrets.token_bytes(12))
    (instance / "runs" / "new.log").write_bytes(b"synthetic")
    storage = KnowledgeStorage(instance / "data/knowledge")
    blob = storage.store_bytes(b"%PDF-1.4 synthetic", "paper.pdf")
    keys = root / "keys"
    (keys / "app_key").write_bytes(Fernet.generate_key())
    for name in ("backup_key", "db_password", "reader"):
        (keys / name).write_text(secrets.token_hex(24))
    (keys / "pgpass").write_text(
        "*:"
        + os.environ["PGPORT"]
        + ":*:great_backup:"
        + (keys / "reader").read_text()
        + "\n"
    )
    with psycopg.connect() as db:
        assert db.info.dbname == "great_lab_ci" and db.execute(
            "show data_directory"
        ).fetchone()[0] == str(root / "cluster")
        for user, key in (("great_api", "db_password"), ("great_backup", "reader")):
            db.execute(
                psycopg.sql.SQL("CREATE ROLE {} LOGIN PASSWORD {}").format(
                    psycopg.sql.Identifier(user),
                    psycopg.sql.Literal((keys / key).read_text()),
                )
            )
        db.execute("INSERT INTO ops.site VALUES(true,'lab','synthetic',false)")
        db.execute(
            """INSERT INTO authn.account(username,salt,password,version,role,enabled,created_at)
          VALUES ('labadmin',%s,%s,1,'admin',1,0)""",
            (secrets.token_bytes(32), secrets.token_bytes(32)),
        )
        db.execute("INSERT INTO app.knowledge_bases VALUES ('base','test',now())")
        db.execute(
            "INSERT INTO app.knowledge_base_access(base_id,owner,visibility) VALUES ('base','account:1','shared')"
        )
        db.execute(
            """INSERT INTO app.knowledge_blobs VALUES ('blob',%s,%s,'application/pdf',%s,now())""",
            (blob["sha256"], blob["size_bytes"], blob["original_relpath"]),
        )
        db.execute(
            """INSERT INTO app.knowledge_documents VALUES ('doc','base','blob','paper.pdf',true,'ready',NULL,now(),now())"""
        )
        db.execute("""INSERT INTO app.knowledge_jobs(id,document_id,parser_name,request_id,status,created_at)
             VALUES ('job','doc','local','request','ready',now())""")
        db.execute(
            """INSERT INTO app.knowledge_versions VALUES ('ver','doc','job','ready','hash','local','1','{}','{}','null','[]',now())"""
        )
        db.execute("UPDATE app.knowledge_documents SET active_version_id='ver'")
        for i, (_, body) in enumerate(CASES):
            db.execute(
                """INSERT INTO app.knowledge_chunks VALUES (%s,'ver','doc',%s,'text','',%s,'[]','[]','[]')""",
                (str(i), i, body),
            )
            db.execute(INDEX, index_record(dict(id=str(i), text=body, section="")))
    config = (release / "deploy/linux/api.toml.example").read_text()
    for key, value in (
        ("/srv/great/instance", str(instance)),
        ("/srv/great/current", str(release)),
        ("/run/postgresql", str(root)),
        ("5432", os.environ["PGPORT"]),
        ("great_lab_api", "great_lab_ci"),
        ("replace-with-verified-batch", "synthetic"),
        ("permit_writes = false", "permit_writes = true"),
        ("embedding_enabled = true", "embedding_enabled = false"),
    ):
        config = config.replace(key, value)
    (root / "config.toml").write_text(config)


def publish_later(db):
    db.execute("SET LOCAL ROLE great_api")
    db.execute("""INSERT INTO app.knowledge_jobs
        (id,document_id,parser_name,request_id,status,created_at)
        VALUES ('later','doc','local','later','ready',now())""")
    db.execute("""INSERT INTO app.knowledge_versions
        VALUES ('new','doc','later','ready','hash2','local','1','{}','{}','null','[]',now())""")
    db.execute("""INSERT INTO app.knowledge_chunks VALUES
        ('new1','new','doc',0,'text','GNSS','C59 C59 C61','[]','[]','[]'),
        ('copy','new','doc',1,'text','','','[]','[]','[]')""")
    assert index_version(db, "new") == index_version(db, "new") == 1
    assert verify_lexical(db)["chunks"] == len(CASES) + 1
    db.execute("RESET ROLE")


def check_shell_mapping(db):
    """A local copy must resolve each ordinal to exactly one canonical body."""
    with db.transaction(force_rollback=True):
        db.execute(
            """INSERT INTO app.knowledge_artifacts VALUES
            ('artifact','blob','p','c','f','e','h',0,0,%s,'ver','ver',now())""",
            (len(CASES),),
        )
        db.execute("""INSERT INTO app.knowledge_jobs
            (id,document_id,parser_name,request_id,status,created_at)
            VALUES ('shell-job','doc','local','copy','ready',now())""")
        db.execute("""INSERT INTO app.knowledge_versions VALUES
            ('shell','doc','shell-job','ready','hash3','local','1','{}','{}','null','[]',now())""")
        db.execute("""INSERT INTO app.knowledge_artifact_bindings (version_id,artifact_id)
            VALUES ('ver','artifact'), ('shell','artifact')""")
        db.execute("""INSERT INTO app.knowledge_chunks
            SELECT 'shell-'||id,'shell','doc',ordinal,'','','','[]','[]','[]'
            FROM app.knowledge_chunks WHERE version_id='ver'""")
        result = verify_lexical(db)
        assert result["empty_chunks"] == result["chunks"] == len(CASES)
        for mutation in (
            "UPDATE app.knowledge_chunks SET ordinal=9999 WHERE id='shell-0'",
            "DELETE FROM app.knowledge_artifact_bindings WHERE version_id='shell'",
            "DELETE FROM app.knowledge_chunks WHERE id='shell-1'",
        ):
            with db.transaction(force_rollback=True):
                db.execute(mutation)
                try:
                    verify_lexical(db)
                except RuntimeError as exc:
                    assert "mapping" in str(exc)
                else:
                    raise AssertionError("invalid local evidence mapping was accepted")


def lexical():
    with psycopg.connect() as db:
        before = verify_lexical(db)
        check_shell_mapping(db)
        assert before["generation"] == 2 and before["chunks"] == len(CASES)
        assert check_lexical(db, "great_api", None) == 2
        assert check_lexical(db, "great_api", 2) == 2
        assert before["versions"] == 1 and before["postings"] > 0
        assert before["zero_term_chunks"] > 0  # legitimate one-character bodies
        for mutation, reason in (
            (
                "UPDATE app.lexical_postings SET tf=tf+1 WHERE generation=1",
                "term frequency",
            ),
            (
                "DELETE FROM app.lexical_postings WHERE generation=1; "
                "DELETE FROM app.lexical_df WHERE generation=1",
                "missing lexical postings",
            ),
            (
                "UPDATE app.lexical_chunks SET dl=dl+CASE WHEN chunk_id='0' THEN 1 ELSE -1 END "
                "WHERE generation=1 AND chunk_id IN ('0','1')",
                "document length",
            ),
            ("DELETE FROM app.knowledge_terms WHERE chunk_id='0'", "phrase coverage"),
            (
                "UPDATE app.knowledge_terms SET terms=''::tsvector WHERE chunk_id='0'",
                "phrase record",
            ),
            ("DELETE FROM app.knowledge_chunks WHERE id='0'", "coverage"),
            (
                "UPDATE app.lexical_generations SET analyzer='unknown' WHERE generation=1",
                "incompatible",
            ),
            ("REVOKE SELECT ON ops.site FROM great_api", "API grants"),
            ("REVOKE SELECT ON app.lexical_df FROM great_backup", "backup grants"),
            ("GRANT INSERT ON app.lexical_state TO great_backup", "backup grants"),
        ):
            with db.transaction(force_rollback=True):
                db.execute(mutation)
                try:
                    activate_lexical(db, 1)
                except RuntimeError as exc:
                    assert reason in str(exc), (reason, str(exc))
                else:
                    raise AssertionError(
                        "invalid generation or grants escaped verification"
                    )
                assert db.execute(
                    "SELECT generation FROM app.lexical_state"
                ).fetchone() == (2,)
        with db.transaction(force_rollback=True):
            db.execute("REVOKE SELECT ON ops.site FROM great_api")
            for op in (activate_lexical, bootstrap_lexical):
                try:
                    op(db)
                except RuntimeError:
                    pass
                else:
                    raise AssertionError("maintenance masqueraded as a fresh import")
        with db.transaction(force_rollback=True):
            db.execute("UPDATE app.lexical_postings SET tf=tf+1 WHERE generation=2")
            try:
                index_version(db, "ver")
            except RuntimeError as exc:
                assert "term frequency" in str(exc)
            else:
                raise AssertionError("conflicting retry accepted bad statistics")
        with db.transaction(force_rollback=True):
            # A later publication belongs to generation 2. Reactivating 1 must
            # fill that version first, skipping the local, empty evidence row.
            publish_later(db)
            assert activate_lexical(db, 1)["chunks"] == len(CASES) + 1
            assert verify_lexical(db)["generation"] == 1
        assert verify_lexical(db) == before
        with db.transaction(force_rollback=True):
            db.execute("REVOKE INSERT ON app.lexical_postings FROM great_api")
            try:
                activate_lexical(db, 1)
            except RuntimeError as exc:
                assert "grants" in str(exc)
            else:
                raise AssertionError("switched generation with missing API grants")
            assert verify_lexical(db) == before
        with db.transaction(force_rollback=True):
            db.execute("UPDATE app.lexical_df SET df=df+1 WHERE generation=1")
            try:
                activate_lexical(db, 1)
            except RuntimeError as exc:
                assert "document frequencies" in str(exc)
            else:
                raise AssertionError("corrupt generation was activated")
            assert verify_lexical(db) == before
        with db.transaction(force_rollback=True):
            db.execute(
                "DELETE FROM app.lexical_chunks WHERE generation=2 AND chunk_id='0'"
            )
            try:
                check_lexical(db, "great_api", 1)
            except RuntimeError as exc:
                assert "coverage" in str(exc)
            else:
                raise AssertionError("missing canonical body escaped startup checks")
    print("PG lexical upgrade, grants, catch-up, rollback and corruption checks OK")


def lexical_race():
    with psycopg.connect() as publisher, psycopg.connect() as builder:
        assert verify_lexical(publisher)["generation"] == 1
        publish_later(publisher)
        builder.execute("SET LOCAL lock_timeout='10s'")
        pid = builder.info.backend_pid
        with ThreadPoolExecutor(max_workers=1) as pool:
            future = pool.submit(rebuild_lexical, builder)
            # The unpublished version was invisible to the first backfill.
            # Wait until the switch actually blocks on the publication lock.
            deadline = time.monotonic() + 8
            while (
                publisher.execute(
                    """SELECT 1 FROM pg_locks WHERE pid=%s AND locktype='advisory'
                   AND classid=18765 AND objid=2 AND NOT granted""",
                    (pid,),
                ).fetchone()
                is None
            ):
                assert not future.done() and time.monotonic() < deadline
                time.sleep(0.01)
            publisher.commit()
            rebuilt = future.result(timeout=10)
        assert rebuilt["chunks"] == len(CASES) + 1
        assert verify_lexical(publisher)["generation"] == 1
        builder.commit()
        assert rebuilt["generation"] != 1 and verify_lexical(publisher) == rebuilt
    print("concurrent lexical publication and atomic generation switch OK")


def retrieval(app, ctx, owner):
    repo = app.state.services.knowledge_chat_service.repository
    ordinary = KnowledgeRepository(ctx.sessions)
    who = principal.set(owner)
    try:
        conv = repo.create_conversation(base_id="base", document_ids=["doc"])
        with repo.sessions() as s:
            snap = repo._snapshot(s, *repo._conversation(s, conv["id"]))
        old = sqlite3.connect(":memory:")
        old.execute(
            "CREATE VIRTUAL TABLE original USING fts5(body,section,tokenize='unicode61')"
        )
        old.executemany("INSERT INTO original VALUES (?, '')", [(t,) for _, t in CASES])
        baseline = 0
        for i, (q, _) in enumerate(CASES):
            query = " OR ".join('"' + word + '"' for word in _lexical_terms(q))
            baseline += i in [
                r[0]
                for r in old.execute(
                    "SELECT rowid-1 FROM original WHERE original MATCH ? ORDER BY bm25(original),rowid LIMIT 5",
                    (query,),
                )
            ]
            items = ordinary.search("base", q, limit=5)["items"]
            hits = repo.search_snapshot(snap, q, limit=5)["items"]
            assert [r["chunk_id"] for r in items] == [r["chunk_id"] for r in hits]
            assert str(i) in [r["chunk_id"] for r in hits], i
        old.close()
        for query in (
            "钟？",
            "GPS 钟",
            "模 糊 度 固 定 如何实现？",
            "卫星钟差改正的原理是什么？",
        ):
            assert ordinary.search("base", query, limit=5)["items"], query
        assert not ordinary.search("base", "the nonexistent999999")["items"]
        from great_agent.pg.search import lexical_coverage

        with ctx.sessions() as session:
            cov = lexical_coverage(
                session,
                "base",
                "PPP C999999",
                [str(i) for i in range(len(CASES))],
                ["doc"],
                ["ver"],
            )
            assert cov and 0 < max(cov.values()) < 1

        assert not repo.search_snapshot(snap, "quasar")["items"]
        assert not ordinary.search("base", "钟", ["excluded"])["items"]
        with ctx.engine.begin() as c:
            c.execute(
                text(
                    "UPDATE app.knowledge_base_access SET visibility='private' WHERE base_id='base'"
                )
            )
        try:
            repo.search_snapshot(snap, "钟")
        except KnowledgeChatScopeChanged:
            pass
        else:
            raise AssertionError("snapshot still visible after revocation")
        with ctx.engine.begin() as c:
            c.execute(
                text(
                    "UPDATE app.knowledge_base_access SET visibility='shared' WHERE base_id='base'"
                )
            )
        print(
            "synthetic lexical @5 FTS5",
            baseline,
            "PG and snapshot",
            len(CASES),
            "revocation OK",
        )
    finally:
        principal.reset(who)


class Encoder:
    fingerprint = tokenizer_fingerprint = config_fingerprint = "stub"

    def __init__(self, barrier=None):
        self.barrier = barrier

    def split_passage(self, body):
        if self.barrier:
            self.barrier.wait(timeout=10)
            self.barrier = None
        return [{"start": 0, "end": len(body), "offset_unit": "unicode_codepoint"}]

    def embed_query(self, q):
        return self.embed_passage(q)

    def embed_passage(self, _):
        return [1.0] + [0.0] * 383


def publication(app, ctx):
    repo = app.state.services.knowledge_chat_service.repository

    def build(barrier):
        return asyncio.run(PgVectorIndex(repo, Encoder(barrier)).build("ver"))

    with ctx.engine.begin() as holder:
        lock(holder)
        first = build(None)
    barrier = Barrier(2)
    with ThreadPoolExecutor(2) as executor:
        jobs = [executor.submit(build, barrier) for _ in range(2)]
        errors = [j.exception() for j in jobs if j.exception()]
        assert len(errors) == 1 and "superseded publication" in str(errors[0]), errors
        winner = next(j.result() for j in jobs if not j.exception())
    with ctx.engine.connect() as c:
        assert (
            first
            != winner
            == c.scalar(text("SELECT generation_id FROM app.knowledge_publications"))
        )
        assert (
            c.scalar(text("SELECT count(*) FROM app.knowledge_index_generations")) == 2
        )
        assert c.scalar(
            text("SELECT count(*) FROM app.knowledge_segment_vectors")
        ) == 2 * len(CASES)
    assert ctx.metrics.snapshot()["publication.wait"]["count"] == 4
    print("parallel publication under global lock, stale rollback and metrics OK")


def verify(root):
    config = AppSettings.load(root / "config.toml", {})
    assert (
        config.database.site == "lab"
        and config.database.database == "great_lab_ci"
        and config.database.socket == root
    )
    app = build_app(config)
    auth = app.state.web_auth_store
    repo = app.state.connector_repository
    ctx = config.store
    content = BytesIO()
    with ZipFile(content, "w") as z:
        z.writestr(
            "demo/SKILL.md",
            "---\nname: demo\ndescription: Synthetic fixture\n---\nLocal test only.",
        )
    lib = SkillLibrary(root / "instance/data/skills", database=ctx)
    package = SourceArchive("zip", "demo.zip", "1", "1", "", content.getvalue())
    lib.prepare(package, "account:2")
    for _ in range(7):
        preview = lib.prepare(package, "account:1")
    with ctx.engine.connect() as conn:
        assert dict(
            conn.execute(
                text("SELECT actor,count(*) FROM skill.previews GROUP BY actor")
            ).all()
        ) == {"account:1": 5, "account:2": 1}
    lib.install(
        preview["preview_id"],
        preview["candidates"][0]["entry_path"],
        actor="account:1",
        is_admin=True,
    )

    def make(name):
        pw = secrets.token_hex(12)
        salt = secrets.token_bytes(32)
        with auth.connect() as conn:
            lock(conn)
            return auth._insert_member(conn, name, salt, password_hash(pw, salt)), pw

    u, pw = make("labone")
    v, _ = make("labtwo")
    owner = f"account:{u}"
    ticket = auth.login("labone", pw, desktop=True)
    token = secrets.token_urlsafe(32)
    origin = "https://great-assistant.com"
    with TestClient(app, base_url=origin, headers={"Origin": origin}) as client:
        client.cookies.set(COOKIE, ticket)
        ids = []
        for _ in range(2):
            a = repo.begin_authorization(
                installation_id=str(uuid4()),
                name="lab",
                platform="windows-x64",
                version="1.5.1",
                token_commitment=digest(token),
            )
            repo.lookup_authorization(owner, a["user_code"])
            repo.approve_authorization(owner, a["request_id"])
            ids.append(a["device_code"])

        def activate(code):
            return client.post(
                "/api/v1/connectors/device/authorizations/activate",
                json={"device_code": code, "token": token},
            )

        assert activate(ids[0]).status_code == activate(ids[0]).status_code == 200
        conflict = activate(ids[1])
        assert (
            conflict.status_code == 409
            and conflict.json()["detail"]["code"] == "TOKEN_ALREADY_BOUND"
        )
        with ctx.engine.connect() as c:
            assert c.scalar(text("SELECT count(*) FROM app.connector_devices")) == 1
        res = client.post(
            "/api/v1/auth/account",
            json=dict(username="labtwo", current_password=pw, new_password=""),
        )
        assert (
            res.status_code == 409
            and "用户名已存在" in res.text
            and auth.session(ticket)
        )
        try:
            make("labone")
        except HTTPException as e:
            assert e.status_code == 409 and "用户名已存在" in e.detail
        else:
            raise AssertionError("duplicate username accepted")
        for dig, uid, expected in [
            (b"a", u, None),
            (b"a", v, "PHONE_BOUND"),
            (b"b", u, "ACCOUNT_PHONE_BOUND"),
        ]:
            try:
                with auth.connect() as c:
                    lock(c)
                    RegistrationSms.bind_verified(
                        c, dig, "13000000000", uid, int(time.time())
                    )
                assert expected is None
            except SmsError as exc:
                assert (exc.status_code, exc.code) == (409, expected)

        def touch():
            return client.post(
                "/api/v1/auth/touch", headers={"X-Great-Client": "desktop"}
            )

        with ctx.engine.begin() as c:
            lock(c, version_id="ver")
            assert touch().status_code == 200
        with ctx.engine.begin() as c:
            lock(c)
            assert touch().status_code == 503
            assert client.get("/api/v1/health").status_code == 200
        assert ctx.metrics.snapshot()["writer.busy"]["count"] == 1
        assert touch().status_code == 200
        assert "pg_locks" not in client.get("/api/v1/diagnostics").json()
        print("PG device, username, phone, independent renewal and lock timeout OK")
        retrieval(app, ctx, owner)
        before = ctx.metrics.snapshot()["publication.wait"]["count"]
        assert before == 1
        publication(app, ctx)
        # Exercise real pgvector, lexical coverage, mapping and fusion SQL.
        from great_agent.knowledge.retrieval import KnowledgeRetriever

        chat = app.state.services.knowledge_chat_service.repository
        actor = principal.set(owner)
        try:
            conv = chat.create_conversation(base_id="base", document_ids=["doc"])
            with chat.sessions() as session:
                snap = chat._snapshot(session, *chat._conversation(session, conv["id"]))
            dense = PgVectorIndex(chat, Encoder())
            hybrid = KnowledgeRetriever(chat, config.knowledge, root, dense=dense)
            result = asyncio.run(hybrid.search(snap, "PPP-B2b 有哪些信号？"))
            stats = result["semantic_coverage"]
            assert (
                stats["fused"]
                and stats["parent_count"] == 20
                and stats["vector_count"] == len(CASES)
            )
            assert any("fusion_score" in record for record in result["candidates"])
        finally:
            principal.reset(actor)
    ctx.engine.dispose()


if __name__ == "__main__":
    import sys

    root = Path(os.environ["PGHOST"])
    if (
        not __debug__
        or not root.name.startswith("great-ci.")
        or root.parent != Path("/var/tmp")
        or root.stat().st_uid != os.geteuid()
        or os.environ["PGDATABASE"] != "great_lab_ci"
    ):
        raise RuntimeError("private test cluster required")
    if sys.argv[1:] == ["seed"]:
        seed(root, Path(os.environ["RELEASE"]))
    elif sys.argv[1:] == ["lexical"]:
        lexical()
    elif sys.argv[1:] == ["lexical-race"]:
        lexical_race()
    elif sys.argv[1:] == ["verify"]:
        verify(root)
    else:
        raise ValueError("unknown check")
