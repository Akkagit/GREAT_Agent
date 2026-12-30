"""Offline exercises. Run only against a disposable copy of an imported lab batch."""

import asyncio
import hmac
import json
import secrets
import sqlite3
from collections import Counter
from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager
from datetime import datetime, timedelta, timezone
from pathlib import Path
from threading import Barrier
from types import SimpleNamespace
from uuid import uuid4

from fastapi import HTTPException
from fastapi.testclient import TestClient
from great_agent import account_handover as handover
from great_agent.cli import build_app
from great_agent.config import RegistrationSmsSettings
from great_agent.connectors.models import TOOLS, ConnectorError, digest
from great_agent.db.conversation_repository import (
    ConversationConflict,
    ConversationRepository,
)
from great_agent.db.knowledge_chat_repository import KnowledgeChatConflict
from great_agent.db.models import ResultFileModel, TaskAttemptModel
from great_agent.knowledge.access import principal
from great_agent.pg.identity import join_identity
from great_agent.pg.runs import PgRun
from great_agent.pg.runtime import lock
from great_agent.registration_sms import RegistrationSms, SmsError
from great_agent.runtime.turn_skills import TurnSkills
from great_agent.web_auth import COOKIE, AuthStore, password_hash
from sqlalchemy import text

ORIGIN = "https://great-assistant.com"


def race(fn):
    gate = Barrier(2)

    def run(i):
        gate.wait(timeout=10)
        return fn(i)

    with ThreadPoolExecutor(2) as workers:
        return list(workers.map(run, [0, 1]))


@contextmanager
def as_user(owner):
    token = principal.set(owner)
    try:
        yield
    finally:
        principal.reset(token)


def account(auth):
    name = "lab" + secrets.token_hex(6)
    password = secrets.token_hex(12)
    salt = secrets.token_bytes(32)
    with auth.connect() as db:
        lock(db)
        uid = auth._insert_member(db, name, salt, password_hash(password, salt))
    ticket = auth.login(name, password, desktop=True)
    assert auth.touch_desktop(ticket) and auth.session(ticket)["id"] == uid
    return uid, ticket


def sms(auth):
    key = secrets.token_bytes(32)
    with auth.connect() as db:
        db.execute(
            "UPDATE registration_sms SET key_id=? WHERE id=1",
            (hmac.digest(key, b"key:v1", "sha256"),),
        )
        db.execute("DELETE FROM registration_send")

    class Mock:
        calls = 0

        def send(self, *_):
            self.calls += 1
            raise TimeoutError

    provider = Mock()
    svc = RegistrationSms(auth, RegistrationSmsSettings(monthly_limit=1), key, provider)

    def reserve(i):
        try:
            svc.send("1300000000" + str(i), "192.0.2." + str(i))
        except SmsError as e:
            return e.code

    assert sorted(race(reserve)) == ["SMS_MONTHLY_LIMIT", "SMS_UNAVAILABLE"]
    assert provider.calls == 1
    with auth.connect() as db:
        assert (
            db.execute("SELECT state FROM registration_send").fetchone()[0] == "unknown"
        )
    assert (
        reserve(0) in {"SMS_MONTHLY_LIMIT", "SMS_UNCONFIRMED"} and provider.calls == 1
    )


def access(app, ctx, uid, other):
    auth = app.state.web_auth_store
    kr = app.state.services.knowledge_service.repository
    first, second = "account:" + str(uid), "account:" + str(other)
    with as_user(first):
        library = kr.create_base("PG isolated library", "private")
    with as_user(second):
        assert library["id"] not in {b["id"] for b in kr.list_bases()}

    class Abort(Exception):
        pass

    for rollback in (True, False):
        try:
            with auth.connect() as db:
                lock(db)
                workspace = handover.Workspace(app)
                workspace.attach(db)
                tasks, _, revision = workspace.inspect(db, uid)
                assert tasks["libraries"] == 1
                db.execute("UPDATE account SET enabled=0 WHERE id=?", (uid,))
                handover.handle(
                    db, "transfer", {"id": uid}, tasks, revision, other, True
                )
                if rollback:
                    raise Abort
        except Abort:
            pass
        with auth.connect() as db:
            assert db.execute(
                "SELECT enabled FROM account WHERE id=?", (uid,)
            ).fetchone()[0] == int(rollback)
            assert db.execute(
                "SELECT owner FROM app.knowledge_base_access WHERE base_id=?",
                (library["id"],),
            ).fetchone()[0] == (first if rollback else second)


def identities(ctx, services):
    with ctx.sessions() as session:
        rows = session.query(PgRun).all()
        for r in rows:
            assert r.input_text == join_identity(
                r.identity_version, r.identity_kind, r.identity_payload
            )
    print("identity mappings", len(rows))
    repo = ConversationRepository(ctx.sessions)
    library = services.skill_library
    skill = next(s["id"] for s in library.list_skills() if s["enabled"])
    conv_id = services.conversation_service.ensure_conversation(new_conversation=True)
    if isinstance(conv_id, dict):
        conv_id = conv_id["id"]
    req = str(uuid4())
    scope = "chat:" + str(conv_id)

    def claim(_):
        try:
            run, _ = repo.claim(
                conv_id,
                "双频",
                req,
                60,
                turn_skills=TurnSkills(library, scope, [skill]),
            )
            return run.id
        except ConversationConflict:
            return None

    claims = [v for v in race(claim) if v]
    assert len(claims) == 1 and library.get_selection(scope) == [skill]
    with ctx.sessions.begin() as session:
        run = session.get(PgRun, claims[0])
        assert run.input_text.startswith("\0skills:")
        run.status, run.response_json = "completed", '{"cached":true}'
        repo.require(session, conv_id).active_run_id = None
    library.set_selection(scope, [])
    assert repo.claim(
        conv_id, "双频", req, 60, turn_skills=TurnSkills(library, scope, None)
    )[1] == {"cached": True}
    for msg, ids in (("双频", []), ("不同内容", None)):
        try:
            repo.claim(
                conv_id, msg, req, 60, turn_skills=TurnSkills(library, scope, ids)
            )
        except ConversationConflict:
            continue
        raise AssertionError("reused request with a different identity")
    assert library.get_selection(scope) == []
    with ctx.engine.connect() as db:
        assert (
            db.scalar(
                text("SELECT count(*) FROM conversation_events WHERE run_id=:r"),
                dict(r=claims[0]),
            )
            == 1
        )


def connector(repo, owner):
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
    instance = repo.create_service(owner, device_id=device["device_id"], scope={})
    repo.approve_service(
        device,
        instance["id"],
        scope=instance["scope"],
        allowed_tools=list(TOOLS),
        local_approval_digest="a" * 64,
    )
    for _ in range(2):
        repo.enqueue(owner, instance["id"], "zotero_list_items", {}, str(uuid4()))
    jobs = [j for j in race(lambda _: repo.claim(device)) if j]
    assert len(jobs) == 1
    job = jobs[0]
    repo.update_device(owner, device["device_id"], status="revoked")
    for attempt in (
        lambda: repo.authenticate(token),
        lambda: repo.complete(
            device,
            job["job_id"],
            job["lease_id"],
            job["attempt"],
            {"source_instance_id": job["service_instance_id"], "items": []},
        ),
    ):
        try:
            attempt()
        except ConnectorError:
            continue
        raise AssertionError("revoked credential accepted")


def retrieval(ctx, services):
    from great_agent.db.knowledge_chat_repository import KnowledgeChatScopeChanged

    chat = services.knowledge_chat_service
    repo = chat.repository
    with ctx.engine.connect() as c:
        base, doc = c.execute(
            text("""SELECT d.base_id,d.id FROM knowledge_documents d
            JOIN knowledge_base_access a ON a.base_id=d.base_id
            WHERE a.visibility='shared' AND d.enabled AND d.active_version_id IS NOT NULL ORDER BY d.id LIMIT 1""")
        ).one()
    conv = repo.create_conversation(base_id=base, document_ids=[doc])
    with repo.sessions() as s:
        snap = repo._snapshot(s, *repo._conversation(s, conv["id"]))

    async def exercise():
        result = await chat.retriever.search(snap, "GNSS PPP-B2b BDS-3")
        assert (
            result["mode"] == "hybrid"
            and result["items"]
            and all(i["document_id"] == doc for i in result["items"])
        )
        dense = chat.retriever.dense
        with ctx.engine.connect() as db:
            version, old = db.execute(
                text("""SELECT p.version_id,p.generation_id FROM knowledge_publications p
                 JOIN knowledge_index_generations g ON g.id=p.generation_id ORDER BY g.point_count LIMIT 1""")
            ).one()
        passage = dense.embedding.embed_passage
        dense.embedding.embed_passage = lambda value: [0.0] * 384
        try:
            await dense.build(version)
        except ValueError:
            pass
        else:
            raise AssertionError("published invalid vector")
        finally:
            dense.embedding.embed_passage = passage
        with ctx.engine.connect() as db:
            assert old == db.scalar(
                text(
                    "SELECT generation_id FROM knowledge_publications WHERE version_id=:v"
                ),
                {"v": version},
            )
        assert await dense.build(version) != old
        print(
            "invalid generation retained the previous publication, new generation published"
        )
        original = dense.embedding.embed_query

        def timeout(_):
            raise TimeoutError

        dense.embedding.embed_query = timeout
        try:
            degraded = await chat.retriever.search(snap, "GNSS PPP-B2b BDS-3")
            assert degraded["mode"] == "lexical_degraded" and degraded["warning"]
        finally:
            dense.embedding.embed_query = original
        with ctx.engine.begin() as c:
            c.execute(
                text("UPDATE knowledge_documents SET enabled=false WHERE id=:d"),
                dict(d=doc),
            )
        try:
            await chat.retriever.search(snap, "GNSS")
        except KnowledgeChatScopeChanged:
            pass
        else:
            raise AssertionError("revoked document")
        finally:
            with ctx.engine.begin() as c:
                c.execute(
                    text("UPDATE knowledge_documents SET enabled=true WHERE id=:d"),
                    dict(d=doc),
                )

    asyncio.run(exercise())


def history(app, settings):
    ctx = settings.store
    cr = ConversationRepository(ctx.sessions)
    kr = app.state.services.knowledge_chat_service.repository
    counts = Counter()
    with ctx.sessions() as db:
        rows = db.query(PgRun).all()
        files = [r.path for r in db.query(ResultFileModel)] + [
            r.log_path for r in db.query(TaskAttemptModel) if r.log_path
        ]
        assert all(
            Path(f).is_relative_to(settings.run_root) and Path(f).is_file()
            for f in files
        )
        print("ORM relocated", len(files))
        traces = dict(
            db.execute(
                text("SELECT run_id,snapshot_json FROM knowledge_retrieval_traces")
            ).all()
        )
        with ctx.engine.connect() as c:
            old = c.scalar(text("SELECT count(*) FROM model_usage_calls"))
        for r in rows:
            try:
                options = {}
                msg = r.input_text
                if r.id in traces:
                    snap = json.loads(traces[r.id])
                    options = dict(
                        analysis_depth=snap.get("analysis_depth"),
                        web_search=snap.get("web_search", False),
                        academic_search=snap.get("academic_search", False),
                    )
                    claim = kr.claim_turn
                else:
                    if msg.startswith("\0skills:"):
                        msg, _ = json.loads(msg.split(":", 1)[1])
                    if msg.startswith("\0settings:"):
                        msg, options["request_settings"] = json.loads(
                            msg.split(":", 1)[1]
                        )
                    if msg.startswith("\0execution:"):
                        msg, options["execution_preview_id"] = json.loads(
                            msg.split(":", 1)[1]
                        )
                    claim = cr.claim
                got = claim(r.conversation_id, msg, r.request_id, 60, **options)
                assert got[0].id == r.id
                counts[
                    ("knowledge" if r.id in traces else "ordinary") + ":" + r.status
                ] += 1
                try:
                    claim(r.conversation_id, "changed", r.request_id, 60, **options)
                except (KnowledgeChatConflict, ConversationConflict):
                    counts["conflicts"] += 1
                else:
                    raise AssertionError("content changed")
            except (KnowledgeChatConflict, ConversationConflict) as exc:
                raise AssertionError("historical replay mismatch") from exc
        with ctx.engine.connect() as c:
            assert c.scalar(text("SELECT count(*) FROM model_usage_calls")) == old
        print("replay", dict(counts), "total", len(rows), "no additional usage")
        assert counts["conflicts"] == len(rows)
    store = app.state.usage_store
    dt = datetime(2026, 12, 31, 16, tzinfo=timezone.utc)
    with ctx.engine.begin() as c:
        account = "lab" + uuid4().hex[:10]
        for us in [-1, 0, 1]:
            call = SimpleNamespace(
                id=uuid4(),
                model="lab",
                status="succeeded",
                input_tokens=1,
                output_tokens=1,
                first_ms=1,
                elapsed_ms=2,
                started=dt + timedelta(microseconds=us),
            )
            for _ in range(2):
                store.record_local("test", account, call)
        recorded = store.rows(dt, dt + timedelta(days=1), account=account)
        assert (
            len(recorded) == 2
            and len(store.rows(dt - timedelta(days=1), dt, account=account)) == 1
        )
        assert all(x["started"].tzinfo for x in recorded)
        print("boundary microseconds, UTC+8 New Year and usage idempotence ok")


def main(settings):
    if (
        not __debug__
        or settings.database.site != "lab"
        or not settings.database.database.startswith("great_lab_")
    ):
        raise RuntimeError("disposable great_lab_* database required")

    def block(*args, **kw):
        raise AssertionError("SQLite runtime connection")

    sqlite3.connect = block
    app = build_app(settings)
    ctx = settings.store
    auth = app.state.web_auth_store
    assert app.state.worker is None
    history(app, settings)
    a, ticket = account(auth)
    b, _ = account(auth)
    fresh = AuthStore(settings.project_root, database_path=ctx)
    key = secrets.token_hex(8)
    auth.rate_limit(key, limit=1)
    try:
        fresh.rate_limit(key, limit=1)
    except HTTPException as exc:
        assert exc.status_code == 429
    else:
        raise AssertionError("request quota lost across store restart")
    fresh.rate_limit(key + "-other", limit=1)
    repo = app.state.connector_repository
    repo.rate_limit(key, 1)
    try:
        repo.rate_limit(key, 1)
    except ConnectorError as exc:
        assert exc.status_code == 429
    else:
        raise AssertionError("missing device quota")
    print("accounts and shared rate limits ok")
    with TestClient(app, base_url=ORIGIN, headers={"Origin": ORIGIN}) as client:
        assert client.get("/api/v1/health").status_code == 401
        client.cookies.set(COOKIE, ticket)
        assert client.get("/api/v1/health").json()["mode"] == "cloud"
        assert client.get("/api/v1/readiness").status_code == 200
        from great_agent.pg.runtime import DatabaseContext, PermitLost

        rival = DatabaseContext(
            settings.database, settings.project_root, settings.run_root
        )
        try:
            rival.acquire_api()
        except PermitLost:
            pass
        else:
            raise AssertionError("second API admitted")
        finally:
            rival.release_api()
            rival.engine.dispose()
        assert (
            ctx.credentials.unprotect(ctx.credentials.protect("offline")) == "offline"
        )
        print("single API ownership and credential roundtrip ok")
        assert (
            client.post(
                "/api/v1/auth/touch", headers={"x-great-client": "desktop"}
            ).status_code
            == 200
        )
        for path in (
            "skills",
            "knowledge/bases",
            "connectors/devices",
            "research/sessions",
        ):
            response = client.get("/api/v1/" + path)
            assert response.status_code == 200, (path, response.status_code)
        assert client.post("/api/v1/research/sessions").status_code == 503
        assert (
            client.post("/api/v1/experiments/" + str(uuid4()) + "/run").status_code
            == 403
        )
        print("browser desktop and disabled operations ok")
        identities(ctx, app.state.services)
        print("same ID and frozen skill race ok")
        access(app, ctx, a, b)
        assert client.get("/api/v1/health").status_code == 401
        print("ownership rollback transfer and revocation ok")
        sms(auth)
        print("last SMS slot and uncertain receipt ok")
        connector(app.state.connector_repository, "account:" + str(b))
        print("Connector lease and revocation ok")
        retrieval(ctx, app.state.services)
        print("hybrid degradation and access change ok")
    ctx.engine.dispose()


if __name__ == "__main__":
    import sys
    from pathlib import Path

    from great_agent.config import AppSettings

    main(AppSettings.load(Path(sys.argv[1]), {}))
