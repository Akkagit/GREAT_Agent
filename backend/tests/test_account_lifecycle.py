"""Invitation, deletion and administrative safeguards. Only isolated SQLite and fake SMS."""
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
import sqlite3
from types import SimpleNamespace

import pytest
from fastapi import HTTPException
from great_agent.account_invitations import rotate_admin
from great_agent.connectors.repository import ConnectorRepository
from great_agent.knowledge.access import initialize
from great_agent.solver_config.store import ConfigurationStore
from great_agent.tools.store import ToolStore
from test_registration_sms import AUTH, CODE, LOGIN, OWNER, PHONE, SEND, SMS, USER, bound, login_challenge, setup

USERS = AUTH + "users"
ACT = AUTH + "activate"
NEW = "personal-fixture-pass"
CURRENT = {"current_password": OWNER["password"]}
CREATE = {**USER, **CURRENT, "phone": PHONE}


def signed(client):
    assert client.post(AUTH + "login", json=OWNER).status_code == 200
    return client


def rows(admin):
    result = admin.get(USERS)
    assert result.status_code == 200, result.text
    assert PHONE not in result.text and NEW not in result.text
    return result.json()["users"]


def action(admin, row, op, **kw):
    return admin.post(f"{USERS}/{row['id']}/{op}", json={**CURRENT, "revision": row["revision"],
                      "username": row["username"], **kw})


def toggle(admin, row):
    return admin.patch(f"{USERS}/{row['id']}", json={**CURRENT, "username": row["username"], "new_password": "",
                       "enabled": not row["enabled"], "expected_version": str(row["version"])})


def ticket(client):
    res = client.post(AUTH + "login", json=USER)
    assert res.status_code == 202 and "set-cookie" not in res.headers
    assert res.json()["activation_required"] and res.json()["phone_tail"] == PHONE[-4:]
    assert PHONE not in res.text and client.get(AUTH + "me").status_code == 401
    return res.json()["activation_key"]


def test_activation_only_after_phone_proof_and_new_password(setup):
    with setup.connect(enabled=False) as admin, setup.connect(enabled=False) as person:
        signed(admin)
        assert admin.post(USERS, json={**USER, **CURRENT}).status_code == 400
        assert admin.post(USERS, json={**CREATE, "phone": "12345678901"}).status_code == 400
        assert admin.post(USERS, json=CREATE).status_code == 201
        assert admin.post(USERS, json={**CREATE, "username": "other"}).status_code == 409
        row = rows(admin)[1]
        assert row["pending"] and not row["enabled"] and not row["phone_verified"] and row["phone_tail"] == "0001"
        assert 172799 < row["expires_at"] - row["created_at"] < 172801
        assert toggle(admin, row).status_code == 409
        key = ticket(person)
        data = {**SMS, "activation_key": key}
        assert person.post(ACT + "/sms", json={**data, "phone": "13800000002"}).status_code == 400
        assert person.post(ACT + "/sms", json={**data, "consent": False}).status_code == 400
        assert not setup.sends
        sent = person.post(ACT + "/sms", json=data)
        assert sent.status_code == 200, sent.text
        body = {"activation_key": key, "phone": PHONE, "code": CODE, "sms_id": sent.json()["sms_id"], "password": NEW}
        assert person.post(ACT, json={**body, "password": USER["password"]}).status_code == 400
        assert person.post(ACT, json={**body, "code": "000000"}).status_code == 422
        assert person.post(ACT, json=body, headers={"X-GREAT-Client": "desktop"}).status_code == 200
        assert person.get(AUTH + "me").json()["remaining_ms"] > 86340000
        row = rows(admin)[1]
        assert row["enabled"] and row["phone_verified"] and not row["pending"]
        person.post(AUTH + "logout")
        assert person.post(ACT, json=body).status_code == 409
        assert person.post(AUTH + "login", json=USER).status_code == 401
        assert person.post(AUTH + "login", json={**USER, "password": NEW}).status_code == 200
        for secret in (key, PHONE, NEW):
            assert secret.encode() not in setup.store.path.read_bytes()


def test_reservation_correct_cancel_expire(setup):
    with setup.connect() as admin, setup.connect() as client:
        signed(admin)
        assert admin.post(USERS, json=CREATE).status_code == 201
        before = rows(admin)[1]
        key = ticket(client)
        assert client.post(SEND, json=SMS).status_code == 409
        assert action(admin, before, "correct", phone="13800000002").status_code == 200
        assert client.post(ACT + "/sms", json={**SMS, "activation_key": key}).status_code == 409
        assert action(admin, before, "cancel").status_code == 409
        assert action(admin, rows(admin)[1], "cancel").status_code == 200
        assert admin.post(USERS, json=CREATE).status_code == 201
        assert rows(admin)[1]["id"] > before["id"]
        with setup.store.connect() as db:
            db.execute("UPDATE account_invitation SET expires=1")
        assert len(rows(admin)) == 1
        assert client.post(SEND, json=SMS).status_code == 200


def test_simultaneous_invites_have_one_winner(setup):
    with setup.connect() as a, setup.connect() as b, ThreadPoolExecutor(2) as pool:
        signed(a)
        signed(b)
        first = pool.submit(a.post, USERS, json=CREATE)
        second = pool.submit(b.post, USERS, json={**CREATE, "username": "second"})
        assert sorted([first.result().status_code, second.result().status_code]) == [201, 409]
        assert len(rows(a)) == 2


def test_expired_grant_no_session_and_closed_sms(setup):
    with setup.connect() as admin, setup.connect() as client:
        signed(admin)
        assert admin.post(USERS, json=CREATE).status_code == 201
        key = ticket(client)
        sent = client.post(ACT + "/sms", json={**SMS, "activation_key": key})
        body = {"activation_key": key, "phone": PHONE, "code": CODE, "sms_id": sent.json()["sms_id"], "password": NEW}
        with setup.store.connect() as db:
            db.execute("UPDATE account_invitation SET ticket_until=1")
        assert client.post(ACT, json=body).status_code == 409
        assert client.get(AUTH + "me").status_code == 401
        assert not setup.checks
        assert action(admin, rows(admin)[1], "cancel").status_code == 200
        with setup.store.connect() as db:
            assert db.execute("SELECT state FROM registration_send").fetchone()[0] == "closed"


def test_admin_local_only(setup):
    with setup.connect() as admin:
        signed(admin)
        assert action(admin, rows(admin)[0], "delete").status_code == 403
        assert admin.post(AUTH + "account", json={"username": "owner", **CURRENT, "new_password": NEW}).status_code == 403
        assert 'type="password"' not in admin.get("/account").text
        with pytest.raises(HTTPException):
            rotate_admin(setup.store, "owner", "wrong", NEW)
        rotate_admin(setup.store, "owner", OWNER["password"], NEW)
        assert admin.get(AUTH + "me").status_code == 401
        assert admin.post(AUTH + "login", json=OWNER).status_code == 401
        assert admin.post(AUTH + "login", json={**OWNER, "password": NEW}).status_code == 200


def test_legacy_binding_gets_tail_after_sms_login(bound):
    with bound.store.connect() as db:
        db.execute("DELETE FROM account_phone_tail")
    with bound.connect() as admin, bound.connect() as client:
        row = rows(signed(admin))[1]
        assert row["phone_verified"] and row["phone_tail"] is None
        assert client.post(LOGIN, json=login_challenge(client)).status_code == 200
        assert rows(admin)[1]["phone_tail"] == PHONE[-4:]


def test_real_workspace_notices_recheck_and_deletion(bound, tmp_path):
    path = tmp_path / "work.db"
    ToolStore(path)
    ConnectorRepository(path)
    initialize(path)
    configs = ConfigurationStore(tmp_path / "configs")
    with bound.connect() as admin, bound.connect() as person, closing(sqlite3.connect(path)) as work:
        for client in (admin, person):
            client.app.state.settings = SimpleNamespace(database_path=path)
            client.app.state.solver_configuration_store = configs
        signed(admin)
        assert person.post(AUTH + "login", json=USER).status_code == 200
        owner, user = rows(admin)
        assert action(admin, user, "delete").status_code == 409
        target = f"account:{user['id']}"
        folder = configs.owner_root(target) / "sample"
        (folder / "files").mkdir(parents=True)
        (folder / "revisions").mkdir()
        (folder / "original.xml").write_text("fixture")
        with work:
            work.executemany("INSERT INTO knowledge_base_access(base_id,owner,visibility) VALUES(?,?,?)",
                             [("a", target, "private"), ("shared", target, "shared")])
            work.execute("INSERT INTO tool_bridge_devices(connection_id,owner,token_hash) VALUES('c',?,'t')", (target,))
        assert action(admin, user, "notify").status_code == 409
        row = rows(admin)[1]
        assert row["tasks"] == {"devices": 1, "libraries": 1, "configs": 1}
        assert action(admin, row, "notify").status_code == 200
        assert person.get(AUTH + "me").json()["handover"] == row["tasks"]
        assert toggle(admin, row).status_code == 200
        assert person.get(AUTH + "me").status_code == 401
        row = rows(admin)[1]
        assert action(admin, row, "delete").status_code == 409
        with work:
            work.execute("INSERT INTO tool_bridge_jobs VALUES('j','c','lookup','{}','queued',NULL,9999999999)")
        assert action(admin, row, "revoke").status_code == 409
        row = rows(admin)[1]
        assert row["tasks"]["jobs"] == 1
        assert action(admin, row, "transfer", recipient=str(owner["id"]), authorized=True).status_code == 409
        assert action(admin, row, "revoke").status_code == 200
        assert work.execute("SELECT status FROM tool_bridge_jobs").fetchone() == ("cancelled",)
        recipient = str(owner["id"])
        row = rows(admin)[1]
        assert action(admin, row, "transfer", recipient=recipient, authorized=False).status_code == 403
        assert action(admin, row, "transfer", recipient=recipient, authorized=True).status_code == 200
        assert action(admin, rows(admin)[1], "archive").status_code == 200
        row = rows(admin)[1]
        assert not row["tasks"]
        assert action(admin, row, "delete", username="different").status_code == 409
        # An unavailable workspace and a late SQLite failure both leave the account intact.
        admin.app.state.settings = SimpleNamespace(database_path=tmp_path / "missing.db")
        assert action(admin, row, "delete").status_code == 503
        admin.app.state.settings = SimpleNamespace(database_path=path)
        with bound.store.connect() as db:
            db.execute("""CREATE TRIGGER bad_audit BEFORE INSERT ON account_audit
                           WHEN NEW.action='delete' BEGIN SELECT RAISE(ABORT,'rollback'); END""")
        assert action(admin, row, "delete").status_code == 503
        assert rows(admin)[1] == row
        with bound.store.connect() as db:
            assert db.execute("SELECT count(*) FROM registration_phone").fetchone()[0] == 1
            db.execute("DROP TRIGGER bad_audit")
        assert action(admin, row, "delete").status_code == 200
        assert len(rows(admin)) == 1
        assert (folder / "original.xml").is_file()
        assert work.execute("SELECT revoked FROM tool_bridge_devices").fetchone() == (1,)
        assert dict(work.execute("SELECT base_id, owner FROM knowledge_base_access")) == {
            "a": "account:" + recipient, "shared": target}
        assert admin.post(USERS, json=CREATE).status_code == 409
        assert admin.post(USERS, json={**CREATE, "username": "fresh"}).status_code == 201
        assert rows(admin)[1]["id"] > row["id"]
        with bound.store.connect() as db:
            assert db.execute("SELECT count(*) FROM registration_phone").fetchone()[0] == 0
            assert db.execute("SELECT count(*) FROM account_audit WHERE action='delete'").fetchone()[0] == 1
