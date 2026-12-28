"""Shared accounts keep sessions and administrative permissions per user."""
import json
from pathlib import Path
import sqlite3
import threading
from concurrent.futures import ThreadPoolExecutor

from fastapi import FastAPI, HTTPException, Request
from fastapi.testclient import TestClient
import pytest
from starlette.responses import StreamingResponse

from great_agent import web_auth

ORIGIN = "http://127.0.0.1:8765"
PASSWORD = "test-admin-password-2026!"
MEMBER_PASSWORD = "test-member-password-2026!"


@pytest.fixture
def root(tmp_path):
    initial = tmp_path / "deploy/local/gateway-owner-credentials.json"
    initial.parent.mkdir(parents=True)
    initial.write_text(json.dumps({"username": "owner", "password": PASSWORD}), encoding="utf-8")
    web_auth.initialize_web_auth(tmp_path)
    return tmp_path


@pytest.fixture
def store(root):
    return web_auth.AuthStore(root)


@pytest.fixture
def app(root):
    app = FastAPI()
    web_auth.install_web_auth(app, root)

    @app.get("/api/v1/shared")
    async def shared(request: Request):
        return {"user_id": request.state.web_auth_user_id, "role": request.state.web_auth_role}

    return app


@pytest.fixture
def client(app):
    with TestClient(app, base_url=ORIGIN, follow_redirects=False) as client:
        assert client.post("/api/v1/auth/login", headers={"Origin": ORIGIN},
                           json={"username": "owner", "password": PASSWORD}).status_code == 200
        yield client


def test_current_identity_has_stable_id_and_admin_role(client):
    response = client.get("/api/v1/auth/me")
    assert response.status_code == 200
    assert response.json() == {"id": 1, "username": "owner", "role": "admin"}
    assert client.get("/api/v1/shared").json() == {"user_id": 1, "role": "admin"}


def create_member(store, username="member"):
    admin = store.login("owner", PASSWORD)
    user = store.create_user(admin, username, MEMBER_PASSWORD, PASSWORD)
    return admin, user, store.login(username, MEMBER_PASSWORD)


def test_admin_create_list_and_member_direct_route_protection(client, store):
    created = client.post("/api/v1/auth/users", headers={"Origin": ORIGIN}, json={
        "username": "member", "password": MEMBER_PASSWORD, "current_password": PASSWORD})
    assert created.status_code == 400
    user = store.create_user(client.cookies.get(web_auth.COOKIE), "member", MEMBER_PASSWORD, PASSWORD)
    assert set(user) == {"id", "username", "role", "enabled", "created_at"}
    assert user["role"] == "member" and user["enabled"] is True and user["id"] != 1
    users = client.get("/api/v1/auth/users").json()["users"]
    assert [row["username"] for row in users] == ["owner", "member"]
    assert PASSWORD not in json.dumps(users) and MEMBER_PASSWORD not in json.dumps(users)
    member = store.login("member", MEMBER_PASSWORD)
    client.cookies.clear()
    client.cookies.set(web_auth.COOKIE, member)
    assert client.get("/api/v1/auth/me").json() == {"id": user["id"], "username": "member", "role": "member"}
    assert client.get("/api/v1/shared").status_code == 200
    for path in ("/api/v1/auth/users", "/admin/accounts"):
        assert client.get(path).status_code == 403
    assert client.post("/api/v1/auth/users", headers={"Origin": ORIGIN}, json={}).status_code == 403
    assert client.patch("/api/v1/auth/users/1", headers={"Origin": ORIGIN}, json={}).status_code == 403


def test_anonymous_registration_is_not_available(app):
    with TestClient(app, base_url=ORIGIN, follow_redirects=False) as anonymous:
        assert anonymous.post("/api/v1/auth/users", headers={"Origin": ORIGIN}, json={}).status_code == 401
        assert anonymous.get("/admin/accounts").status_code == 303


def test_admin_write_password_required_and_self_management_refused(client, store):
    payload = {"username": "member", "password": MEMBER_PASSWORD, "current_password": "wrong", "phone": "13800000000"}
    assert client.post("/api/v1/auth/users", headers={"Origin": ORIGIN}, json=payload).status_code == 401
    assert len(store.list_users(client.cookies.get(web_auth.COOKIE))) == 1
    patch = {"username": "owner", "new_password": "", "enabled": False, "current_password": PASSWORD}
    assert client.patch("/api/v1/auth/users/1", headers={"Origin": ORIGIN}, json=patch).status_code == 403
    assert store.session(client.cookies.get(web_auth.COOKIE))["role"] == "admin"


@pytest.mark.parametrize("enabled", [0, 1, "false", None, [], {}])
def test_enabled_flag_rejects_non_boolean_json(client, enabled):
    response = client.patch("/api/v1/auth/users/2", headers={"Origin": ORIGIN}, json={
        "username": "member", "new_password": "", "enabled": enabled, "current_password": PASSWORD})
    assert response.status_code == 400


def test_duplicate_names_and_failed_update_preserve_existing_session(client, store):
    admin, user, member = create_member(store)
    with pytest.raises(HTTPException) as rejected:
        store.create_user(admin, "member", MEMBER_PASSWORD, PASSWORD)
    assert rejected.value.status_code == 409
    response = client.patch(f"/api/v1/auth/users/{user['id']}", headers={"Origin": ORIGIN}, json={
        "username": "owner", "new_password": "replacement-password-2026!",
        "enabled": False, "current_password": PASSWORD})
    assert response.status_code == 409
    assert store.session(member) is not None
    assert store.login("member", MEMBER_PASSWORD)
    assert len(store.list_users(admin)) == 2


def test_member_personal_change_revokes_only_own_sessions(store):
    admin, user, member = create_member(store)
    another = store.login("member", MEMBER_PASSWORD)
    other_user = store.create_user(admin, "other", MEMBER_PASSWORD, PASSWORD)
    other_token = store.login("other", MEMBER_PASSWORD)
    store.change(member, "renamed_member", MEMBER_PASSWORD, "updated-member-password-2026!")
    assert store.session(member) is None and store.session(another) is None
    assert store.session(admin)["id"] == 1
    assert store.session(other_token)["id"] == other_user["id"]
    new_token = store.login("renamed_member", "updated-member-password-2026!")
    assert store.session(new_token)["id"] == user["id"]
    with pytest.raises(HTTPException) as rejected:
        store.login("member", MEMBER_PASSWORD)
    assert rejected.value.status_code == 401


def test_admin_reset_disable_enable_keeps_other_accounts_authenticated(client, store):
    admin, user, member = create_member(store)
    user_id = user["id"]
    payload = {"username": "renamed", "new_password": "replacement-password-2026!",
               "enabled": True, "current_password": PASSWORD}
    result = client.patch(f"/api/v1/auth/users/{user_id}", headers={"Origin": ORIGIN}, json=payload)
    assert result.status_code == 200 and result.json()["user"]["id"] == user_id
    assert store.session(member) is None and store.session(admin) is not None
    member = store.login("renamed", payload["new_password"])
    disabled = store.update_user(admin, user_id, "renamed", "", False, PASSWORD)
    assert disabled["enabled"] is False and store.session(member) is None
    with pytest.raises(HTTPException) as rejected:
        store.login("renamed", payload["new_password"])
    assert rejected.value.status_code == 401
    store.update_user(admin, user_id, "renamed", "", True, PASSWORD)
    assert store.session(store.login("renamed", payload["new_password"]))["id"] == user_id
    assert store.session(admin) is not None


def test_stale_admin_token_cannot_create_or_update_users(store):
    admin, user, member = create_member(store)
    store.change(admin, "owner", PASSWORD, "changed-admin-password-2026!")
    for action in (
        lambda: store.create_user(admin, "new", MEMBER_PASSWORD, PASSWORD),
        lambda: store.update_user(admin, user["id"], "member", "", False, PASSWORD),
    ):
        with pytest.raises(HTTPException) as rejected:
            action()
        assert rejected.value.status_code == 401
    assert store.session(member) is not None


def make_legacy(root):
    path = root / "data/web_auth.db"
    salt = b"s" * 32
    digest = web_auth.password_hash(PASSWORD, salt)
    with sqlite3.connect(path) as db:
        db.execute("DROP TABLE session")
        db.execute("DROP TABLE account")
        db.execute("PRAGMA user_version=0")
        db.execute("CREATE TABLE account (id INTEGER PRIMARY KEY CHECK(id=1), username TEXT NOT NULL, salt BLOB NOT NULL, password BLOB NOT NULL, version INTEGER NOT NULL)")
        db.execute("CREATE TABLE session (token TEXT PRIMARY KEY, version INTEGER NOT NULL, expires REAL NOT NULL)")
        db.execute("INSERT INTO account VALUES (1,'original-owner',?,?,7)", (salt, digest))
        db.execute("INSERT INTO session VALUES ('legacy-session',7,9999999999)")
    return path, salt, digest


def test_explicit_legacy_upgrade_preserves_original_credentials_and_revokes_sessions(root):
    path, salt, digest = make_legacy(root)
    before = path.read_bytes()
    with pytest.raises(RuntimeError, match="upgrade_web_auth"):
        web_auth.AuthStore(root)
    web_auth.validate_auth_database(path, allow_legacy=True)
    assert path.read_bytes() == before
    assert web_auth.upgrade_web_auth(root) is True
    store = web_auth.AuthStore(root)
    with store.connect() as db:
        row = db.execute("SELECT * FROM account").fetchone()
        assert row["id"] == 1 and row["username"] == "original-owner"
        assert row["password"] == digest and row["salt"] == salt and row["version"] == 8
        assert row["role"] == "admin" and row["enabled"] == 1
        assert db.execute("SELECT COUNT(*) FROM session").fetchone()[0] == 0
    token = store.login("original-owner", PASSWORD)
    assert web_auth.upgrade_web_auth(root) is False
    assert store.session(token) is not None
    assert store.create_user(token, "member", MEMBER_PASSWORD, PASSWORD)["id"] == 2


def test_failed_legacy_migration_rolls_back_entire_database(root, monkeypatch):
    path, _, _ = make_legacy(root)
    def broken(db):
        db.execute("CREATE TABLE partial_migration (id INTEGER)")
        raise RuntimeError("simulated migration interruption")
    monkeypatch.setattr(web_auth, "_create_schema", broken)
    with pytest.raises(RuntimeError, match="simulated"):
        web_auth.upgrade_web_auth(root)
    web_auth.validate_auth_database(path, allow_legacy=True)
    with sqlite3.connect(path) as db:
        assert db.execute("PRAGMA user_version").fetchone()[0] == 0
        assert db.execute("SELECT count(*) FROM session").fetchone()[0] == 1
        assert db.execute("SELECT name FROM sqlite_master WHERE name IN ('legacy_account','partial_migration')").fetchall() == []


def test_probe_session_targets_admin_even_after_username_change(store):
    admin, user, member = create_member(store)
    store.change(admin, "different-owner-name", PASSWORD, "")
    probe = store.create_probe_session()
    assert store.session(probe)["id"] == 1 and store.session(probe)["role"] == "admin"
    store.logout(probe)
    assert store.session(member)["id"] == user["id"]


def test_sse_stops_only_when_its_own_account_is_disabled(app, store):
    admin, user, member = create_member(store)
    stopped = []
    @app.get("/api/v1/events")
    async def events():
        async def generate():
            try:
                yield b"data: shared\n\n"
                store.update_user(admin, user["id"], "member", "", False, PASSWORD)
                yield b"data: forbidden\n\n"
            finally:
                stopped.append(True)
        return StreamingResponse(generate(), media_type="text/event-stream")
    with TestClient(app, base_url=ORIGIN) as member_client:
        member_client.cookies.set(web_auth.COOKIE, member)
        assert member_client.get("/api/v1/events").content == b"data: shared\n\n"
    assert stopped == [True] and store.session(admin) is not None


def test_concurrent_login_cannot_revive_disabled_user(store, monkeypatch):
    admin, user, _ = create_member(store)
    entered, release = threading.Event(), threading.Event()
    original_hash = web_auth.password_hash
    def delayed(password, salt):
        digest = original_hash(password, salt)
        if threading.current_thread().name.startswith("stale-member"):
            entered.set()
            assert release.wait(5)
        return digest
    monkeypatch.setattr(web_auth, "password_hash", delayed)
    with ThreadPoolExecutor(max_workers=1, thread_name_prefix="stale-member") as pool:
        future = pool.submit(store.login, "member", MEMBER_PASSWORD)
        try:
            assert entered.wait(5)
            store.update_user(admin, user["id"], "member", "", False, PASSWORD)
        finally:
            release.set()
        with pytest.raises(HTTPException) as rejected:
            future.result(timeout=5)
        assert rejected.value.status_code == 401


def test_concurrent_duplicate_account_creation_has_one_winner(store):
    admin = store.login("owner", PASSWORD)
    def create():
        try:
            return store.create_user(admin, "duplicate", MEMBER_PASSWORD, PASSWORD)["username"]
        except HTTPException as error:
            return error.status_code
    with ThreadPoolExecutor(max_workers=2) as pool:
        results = list(pool.map(lambda _: create(), range(2)))
    assert sorted(results, key=str) == [409, "duplicate"]
    assert len(store.list_users(admin)) == 2


def test_rate_limit_scopes_users_but_bounds_rotating_names(store, monkeypatch):
    clock = [100.0]
    monkeypatch.setattr(web_auth.time, "monotonic", lambda: clock[0])
    for _ in range(10):
        store.rate_limit("login:one")
    with pytest.raises(HTTPException) as rejected:
        store.rate_limit("login:one")
    assert rejected.value.status_code == 429
    for index in range(110):
        store.rate_limit(f"login:other-{index}")
    with pytest.raises(HTTPException):
        store.rate_limit("login:one-more")
    assert len(store.buckets) <= 120
    clock[0] += 61
    store.rate_limit("login:new-window")
    assert len(store.buckets) == 1


def test_cross_origin_admin_mutation_and_overlarge_ids_fail_cleanly(client):
    payload = {"username": "member", "new_password": "", "enabled": True, "current_password": PASSWORD}
    assert client.patch("/api/v1/auth/users/2", headers={"Origin": "https://evil.example"}, json=payload).status_code == 403
    assert client.patch("/api/v1/auth/users/999999999999999999999999", headers={"Origin": ORIGIN}, json=payload).status_code == 400


@pytest.mark.parametrize("enabled", [True, False])
def test_validation_rejects_second_admin_even_when_disabled(root, store, enabled):
    admin, user, _ = create_member(store)
    with store.connect() as db:
        db.execute("UPDATE account SET role='admin',enabled=? WHERE id=?", (int(enabled), user["id"]))
    for action in (lambda: web_auth.AuthStore(root),
                   lambda: web_auth.validate_auth_database(store.path, allow_legacy=True)):
        with pytest.raises(RuntimeError, match="manual recovery"):
            action()


def test_legacy_detection_rejects_damaged_version_metadata_without_migration(root, store):
    with store.connect() as db:
        db.execute("PRAGMA user_version=0")
    before = store.path.read_bytes()
    with pytest.raises(RuntimeError, match="manual recovery"):
        web_auth.upgrade_web_auth(root)
    assert store.path.read_bytes() == before
