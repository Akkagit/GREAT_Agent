from concurrent.futures import ThreadPoolExecutor
import json
import os
from pathlib import Path
import stat
import threading
import time
from types import SimpleNamespace

from fastapi import FastAPI, HTTPException
from fastapi.testclient import TestClient
import pytest
from starlette.responses import StreamingResponse
from starlette.staticfiles import StaticFiles

from great_agent.app import create_app
from great_agent.config import AppSettings
from great_agent import web_auth
from great_agent.web_auth import AuthStore, COOKIE, initialize_web_auth, install_web_auth

ORIGIN = "http://127.0.0.1:8765"
PASSWORD = "isolated-fixture-password!"


def write_initial_credentials(root: Path, password=PASSWORD):
    path = root / "deploy/local/gateway-owner-credentials.json"
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps({"username": "owner", "password": password}), encoding="utf-8-sig")


@pytest.fixture
def auth_root(tmp_path):
    write_initial_credentials(tmp_path)
    initialize_web_auth(tmp_path)
    return tmp_path


@pytest.fixture
def store(auth_root):
    return AuthStore(auth_root)


@pytest.fixture
def auth_app(auth_root):
    app = FastAPI()
    install_web_auth(app, auth_root)

    @app.get("/")
    @app.get("/api/v1/private")
    @app.get("/api/v1/health")
    async def private():
        return {"private": True}

    static = auth_root / "static"
    static.mkdir()
    (static / "document.pdf").write_bytes(b"%PDF-private-fixture")
    app.mount("/static", StaticFiles(directory=static))
    return app


@pytest.fixture
def client(auth_app):
    with TestClient(auth_app, base_url=ORIGIN, follow_redirects=False) as client:
        yield client


def login(client, username="owner", password=PASSWORD):
    return client.post("/api/v1/auth/login", json={"username": username, "password": password},
                       headers={"Origin": str(client.base_url).rstrip("/")})


def change(client, username="renamed", current=PASSWORD, password=""):
    return client.post("/api/v1/auth/account",
                       json={"username": username, "current_password": current,
                             "new_password": password},
                       headers={"Origin": ORIGIN})


def test_anonymous_routes_files_and_docs_are_protected(client):
    for path in ("/api/v1/health", "/api/v1/private", "/static/document.pdf", "/docs", "/openapi.json"):
        assert client.get(path).status_code == 401
    assert client.get("/api/v1/private", headers={"Accept": "text/html"}).status_code == 401
    for path in ("/", "/account"):
        response = client.get(path)
        assert response.status_code == 303
        assert response.headers["location"] == "/login"
        assert response.headers["cache-control"] == "no-store"
    assert client.get("/login").status_code == 200
    assert client.head("/login").status_code == 401


def test_host_and_origin_validation_has_no_loopback_bypass(client):
    assert client.get("/api/v1/private", headers={"Host": "evil.example"}).status_code == 400
    assert client.get("/login", headers=[("Host", "localhost:8765"),
                                        ("Host", "127.0.0.1:8765")]).status_code == 400
    for origin in (None, "null", "https://evil.example", "http://localhost:8765"):
        headers = {} if origin is None else {"Origin": origin}
        response = client.post("/api/v1/auth/login", json={"username": "owner", "password": PASSWORD},
                               headers=headers)
        assert response.status_code == 403
    assert client.get("/api/v1/private", headers={"X-Forwarded-For": "127.0.0.1"}).status_code == 401


def test_login_cookie_logout_and_database_storage(client, store, auth_root):
    wrong_user = login(client, username="nobody")
    wrong_password = login(client, password="wrong")
    assert wrong_user.status_code == wrong_password.status_code == 401
    assert wrong_user.json() == wrong_password.json()
    response = login(client)
    assert response.json() == {"ok": True}
    cookie = response.headers["set-cookie"]
    assert all(value in cookie for value in ("HttpOnly", "SameSite=strict", "Path=/", "Max-Age=28800"))
    assert "Secure" not in cookie
    token = client.cookies.get(COOKIE)
    with store.connect() as db:
        session = db.execute("SELECT * FROM session").fetchone()
        account = db.execute("SELECT * FROM account").fetchone()
    assert session["token"] != token and len(session["token"]) == 64
    assert isinstance(account["password"], bytes) and len(account["password"]) == 32
    assert PASSWORD.encode() not in store.path.read_bytes()
    assert token.encode() not in store.path.read_bytes()
    assert client.get("/static/document.pdf").content == b"%PDF-private-fixture"
    assert client.get("/api/v1/private").headers["cache-control"] == "no-store"
    assert client.get("/account").status_code == 200
    response = client.post("/api/v1/auth/logout", headers={"Origin": ORIGIN})
    assert response.status_code == 303 and response.headers["location"] == "/login"
    assert store.session(token) is None
    assert client.get("/api/v1/private").status_code == 401


def test_public_cookie_secure_ignores_forwarded_headers(auth_app):
    with TestClient(auth_app, base_url="https://great-assistant.com") as client:
        response = client.post("/api/v1/auth/login", json={"username": "owner", "password": PASSWORD},
                               headers={"Origin": "https://great-assistant.com",
                                        "X-Forwarded-Proto": "http"})
        assert response.status_code == 200
        assert "Secure" in response.headers["set-cookie"]


@pytest.mark.parametrize(("content", "content_type", "expected"), [
    (b'{"username":"owner","password":"\\ud800"}', "application/json", 400),
    (b'{"username":"owner","password":"\xff"}', "application/json", 400),
    (b"{", "application/json", 400),
    (b"[" * 1200 + b"]" * 1200, "application/json", 400),
    (b"[]", "application/json", 400),
    (b'{"username":"owner","password":42}', "application/json", 400),
    (json.dumps({"username": "owner", "password": "x" * 129}).encode(), "application/json", 400),
    (b"{}", "application/json", 400),
    (b"{}", "text/plain", 415),
    (b"x" * 4097, "application/json", 413),
])
def test_invalid_login_bodies_fail_cleanly(client, content, content_type, expected):
    response = client.post("/api/v1/auth/login", content=content,
                           headers={"Origin": ORIGIN, "Content-Type": content_type})
    assert response.status_code == expected
    assert response.json()["error"]["message"]


def test_chunked_body_cannot_evade_limit_and_bad_lengths_are_rejected(client):
    response = client.post("/api/v1/auth/login", content=iter([b"x" * 2048, b"x" * 2049]),
                           headers={"Origin": ORIGIN, "Content-Type": "application/json"})
    assert response.status_code == 413
    response = client.post("/api/v1/auth/login", content=b"{}",
                           headers={"Origin": ORIGIN, "Content-Type": "application/json",
                                    "Content-Length": "-1"})
    assert response.status_code == 400


def test_login_limit_is_per_username(client):
    for _ in range(10):
        assert login(client, password="wrong").status_code == 401
    assert login(client).status_code == 429
    assert login(client, username="unrelated").status_code == 401


def test_username_change_requires_current_password_and_revokes_all_sessions(client, store):
    assert login(client).status_code == 200
    first_token = client.cookies.get(COOKIE)
    second_token = store.login("owner", PASSWORD)
    assert change(client, current="wrong").status_code == 401
    assert store.session(first_token) is not None
    assert change(client, username=".").json() == {"ok": True}
    assert store.session(first_token) is store.session(second_token) is None
    assert client.get("/api/v1/private").status_code == 401
    assert login(client, username=".").status_code == 200
    assert login(client).status_code == 401


def test_password_change_persists_without_reimporting_original_credentials(client, auth_root):
    assert login(client).status_code == 200
    assert change(client, password="short").status_code == 400
    assert change(client, password="replacement-fixture-password!").status_code == 403
    assert 'name="new_password"' not in client.get("/account").text
    from great_agent.account_invitations import rotate_admin
    rotate_admin(AuthStore(auth_root), "owner", PASSWORD, "replacement-fixture-password!")
    assert client.get("/api/v1/auth/me").status_code == 401
    restarted = AuthStore(auth_root)
    with pytest.raises(HTTPException) as rejected:
        restarted.login("owner", PASSWORD)
    assert rejected.value.status_code == 401
    assert restarted.session(restarted.login("owner", "replacement-fixture-password!")) is not None


DESKTOP = {"Origin": ORIGIN, "X-GREAT-Client": "desktop"}


def desktop_login(client):
    response = client.post("/api/v1/auth/login", headers=DESKTOP,
                           json={"username": "owner", "password": PASSWORD})
    assert response.json() == {"ok": True}
    assert "Max-Age=86400" in response.headers["set-cookie"]
    return client.cookies.get(COOKIE)


def test_desktop_only_user_activity_slides_deadline(client, store, monkeypatch):
    # Keep HTTP cookie handling on the real clock. Advance only the auth store.
    now = 2_000_000_000
    monkeypatch.setattr(web_auth, "time", SimpleNamespace(time=lambda: now, monotonic=time.monotonic))
    token = desktop_login(client)
    assert token.startswith("desk.")
    assert store.session(token[5:]) is None
    assert client.get("/api/v1/auth/me").json()["remaining_ms"] == 86_400_000
    now += 8 * 3600
    assert client.get("/api/v1/private", headers=DESKTOP).status_code == 200
    assert client.get("/api/v1/auth/me", headers=DESKTOP).json()["remaining_ms"] == 57_600_000
    now += 16 * 3600 - 1
    assert client.post("/api/v1/auth/touch", headers={"Origin": ORIGIN}).status_code == 403
    assert client.post("/api/v1/auth/touch", headers={"X-GREAT-Client": "desktop"}).status_code == 403
    assert client.get("/api/v1/auth/me").json()["remaining_ms"] == 1000
    assert client.post("/api/v1/auth/touch", headers=DESKTOP).json() == {"ok": True}
    now += 7
    assert client.post("/api/v1/auth/touch", headers=DESKTOP).status_code == 200
    now += 86_399
    assert client.get("/api/v1/auth/me").json()["remaining_ms"] == 1000
    now += 1
    assert client.post("/api/v1/auth/touch", headers=DESKTOP).status_code == 401
    assert not store.touch_desktop(token)
    assert client.get("/api/v1/auth/me").status_code == 401


def test_web_and_maintenance_sessions_cannot_be_extended(client, store):
    assert login(client).is_success
    token = client.cookies.get(COOKIE)
    before = store.session(token)["session_expires"]
    assert before <= time.time() + 28_800
    assert store.session("desk." + token) is None
    assert "remaining_ms" not in client.get("/api/v1/auth/me", headers=DESKTOP).json()
    assert client.post("/api/v1/auth/touch", headers=DESKTOP).status_code == 403
    assert not store.touch_desktop(token)
    assert store.session(token)["session_expires"] == before
    probe = store.create_probe_session()
    assert not store.touch_desktop(probe)
    assert store.session(probe)["session_expires"] <= time.time() + 60
    desktop = desktop_login(client)
    assert client.post("/api/v1/auth/logout", headers=DESKTOP).status_code == 303
    assert not store.touch_desktop(desktop)
    assert store.session(token)["session_expires"] == before


@pytest.mark.parametrize("change", ["version=version+1", "enabled=0"])
def test_desktop_touch_rechecks_account_in_transaction(client, store, change):
    token = desktop_login(client)
    with store.connect() as db:
        db.execute(f"UPDATE account SET {change} WHERE id=1")
    assert not store.touch_desktop(token)
    assert client.post("/api/v1/auth/touch", headers=DESKTOP).status_code == 401


def test_expiry_and_short_lived_local_probe_sessions(store):
    before = time.time()
    token = store.create_probe_session(ttl=30)
    assert store.session(token) is not None
    with store.connect() as db:
        row = db.execute("SELECT token, expires FROM session").fetchone()
        assert row["token"] != token
        assert before + 30 <= row["expires"] <= time.time() + 30
        db.execute("UPDATE session SET expires=0")
    assert store.session(token) is None
    token = store.create_probe_session()
    store.logout(token)
    assert store.session(token) is None
    for ttl in (0, 61, True, 1.5):
        with pytest.raises(ValueError):
            store.create_probe_session(ttl)


def test_explicit_initialization_never_overwrites_existing_database(auth_root):
    original = (auth_root / "data/web_auth.db").read_bytes()
    with pytest.raises(FileExistsError):
        initialize_web_auth(auth_root)
    assert (auth_root / "data/web_auth.db").read_bytes() == original


def test_missing_database_is_never_recreated_by_normal_startup(tmp_path):
    write_initial_credentials(tmp_path)
    with pytest.raises(RuntimeError, match="initialize_web_auth"):
        AuthStore(tmp_path)
    assert not (tmp_path / "data/web_auth.db").exists()


def test_backup_validation_is_read_only_and_never_creates_missing_files(auth_root):
    path = auth_root / "data/web_auth.db"
    before = path.read_bytes(), path.stat().st_mtime_ns
    assert web_auth.validate_auth_database(path) is None
    assert (path.read_bytes(), path.stat().st_mtime_ns) == before
    missing = auth_root / "missing.db"
    with pytest.raises(RuntimeError):
        web_auth.validate_auth_database(missing)
    assert not missing.exists()


def test_auth_paths_reject_windows_reparse_points(auth_root, monkeypatch):
    original = Path.lstat

    def with_reparse(path):
        info = original(path)
        if path == auth_root / "data":
            return SimpleNamespace(st_mode=info.st_mode, st_file_attributes=0x400)
        return info

    monkeypatch.setattr(Path, "lstat", with_reparse)
    for action in (lambda: AuthStore(auth_root), lambda: initialize_web_auth(auth_root),
                   lambda: web_auth.validate_auth_database(auth_root / "data/web_auth.db")):
        with pytest.raises(RuntimeError, match="reparse"):
            action()


def test_auth_paths_reject_symlinked_database_and_directory(auth_root):
    linked_root = auth_root / "linked-project"
    linked_root.mkdir()
    write_initial_credentials(linked_root)
    leaf = auth_root / "linked.db"
    try:
        leaf.symlink_to(auth_root / "data/web_auth.db")
        (linked_root / "data").symlink_to(auth_root / "data", target_is_directory=True)
    except OSError:
        pytest.skip("This platform cannot create symbolic links in the test account.")
    for action in (lambda: AuthStore(linked_root), lambda: initialize_web_auth(linked_root),
                   lambda: AuthStore(auth_root, database_path=leaf),
                   lambda: initialize_web_auth(auth_root, database_path=leaf),
                   lambda: web_auth.validate_auth_database(leaf)):
        with pytest.raises(RuntimeError, match="links"):
            action()


@pytest.mark.skipif(os.name == "nt", reason="Windows uses ACLs rather than POSIX permission bits.")
def test_new_auth_database_is_owner_only_on_posix(auth_root):
    assert stat.S_IMODE((auth_root / "data/web_auth.db").stat().st_mode) == 0o600


@pytest.mark.parametrize("damage", ["empty-file", "corrupt-file", "missing-account", "invalid-account"])
def test_damaged_database_fails_closed(auth_root, damage):
    path = auth_root / "data/web_auth.db"
    if damage in {"missing-account", "invalid-account"}:
        with AuthStore(auth_root).connect() as db:
            if damage == "missing-account":
                db.execute("DELETE FROM account")
            else:
                db.execute("UPDATE account SET password='invalid-hash'")
    else:
        path.write_bytes(b"" if damage == "empty-file" else b"not-a-sqlite-database")
    with pytest.raises(RuntimeError, match="manual recovery"):
        AuthStore(auth_root)


def test_legacy_nonempty_password_can_be_imported_once(tmp_path):
    write_initial_credentials(tmp_path, password="old")
    initialize_web_auth(tmp_path)
    store = AuthStore(tmp_path)
    assert store.session(store.login("owner", "old")) is not None


def test_invalid_legacy_unicode_does_not_create_database(tmp_path):
    write_initial_credentials(tmp_path, password="\ud800")
    with pytest.raises(RuntimeError, match="invalid"):
        initialize_web_auth(tmp_path)
    assert not (tmp_path / "data/web_auth.db").exists()


def test_concurrent_old_login_cannot_restore_revoked_sessions(store, monkeypatch):
    token = store.login("owner", PASSWORD)
    entered, release = threading.Event(), threading.Event()
    original_hash = web_auth.password_hash

    def delayed_hash(password, salt):
        digest = original_hash(password, salt)
        if threading.current_thread().name.startswith("stale-login"):
            entered.set()
            assert release.wait(5)
        return digest

    monkeypatch.setattr(web_auth, "password_hash", delayed_hash)
    with ThreadPoolExecutor(max_workers=1, thread_name_prefix="stale-login") as executor:
        future = executor.submit(store.login, "owner", PASSWORD)
        try:
            assert entered.wait(5)
            store.change(token, "new-owner", PASSWORD, "")
        finally:
            release.set()
        with pytest.raises(HTTPException) as rejected:
            future.result(timeout=5)
    assert rejected.value.status_code == 401
    assert store.session(token) is None
    with store.connect() as db:
        assert db.execute("SELECT count(*) FROM session").fetchone()[0] == 0


def test_sse_revocation_stops_further_events_and_closes_generator(auth_app, store):
    token = store.login("owner", PASSWORD)
    stopped = []

    @auth_app.get("/api/v1/events")
    async def events():
        async def generate():
            try:
                yield b"data: first\n\n"
                store.logout(token)
                yield b"data: forbidden\n\n"
                yield b"data: never\n\n"
            finally:
                stopped.append(True)
        return StreamingResponse(generate(), media_type="text/event-stream")

    with TestClient(auth_app, base_url=ORIGIN) as client:
        client.cookies.set(COOKIE, token)
        response = client.get("/api/v1/events")
        assert response.status_code == 200
        assert response.content == b"data: first\n\n"
    assert stopped == [True]


def test_create_app_default_and_enabled_static_route_integration(valid_config):
    settings = AppSettings.load(valid_config, {})
    assert settings.web_auth_enabled is False
    with TestClient(create_app(settings)) as client:
        assert client.get("/api/v1/health").status_code == 200
    write_initial_credentials(settings.project_root)
    initialize_web_auth(settings.project_root)
    dist = settings.project_root / "frontend/dist"
    dist.mkdir(parents=True)
    (dist / "index.html").write_text("<html>private-index</html>", encoding="utf-8")
    settings.web_auth_enabled = True
    with TestClient(create_app(settings), base_url=ORIGIN, follow_redirects=False) as client:
        assert client.get("/api/v1/health").status_code == 401
        assert client.get("/login").status_code == 200
        assert client.get("/").status_code == 303
        assert login(client).status_code == 200
        assert "private-index" in client.get("/").text


def test_trial_port_credentials_and_sessions_are_isolated_from_production(valid_config):
    settings = AppSettings.load(valid_config, {})
    settings.web_auth_enabled = True
    root = settings.project_root
    write_initial_credentials(root)
    initialize_web_auth(root)
    production_store = AuthStore(root)
    trial_settings = settings.model_copy(update={
        "database_path": root / "data/trial/great_agent.db", "port": 8766,
    })
    trial_auth_path = trial_settings.database_path.with_name("web_auth.db")
    initialize_web_auth(root, database_path=trial_auth_path)
    trial_store = AuthStore(root, database_path=trial_auth_path)
    setup_token = trial_store.login("owner", PASSWORD)
    trial_password = "separate-trial-fixture-password!"
    trial_store.change(setup_token, "trial-owner", PASSWORD, trial_password)
    assert production_store.path == root / "data/web_auth.db"
    assert trial_store.path == root / "data/trial/web_auth.db"

    with TestClient(create_app(settings), base_url=ORIGIN) as production:
        with TestClient(create_app(trial_settings), base_url="http://127.0.0.1:8766") as trial:
            assert trial.get("/login").status_code == 200
            assert trial.get("/api/v1/health").status_code == 401
            assert production.get("/login", headers={"Host": "127.0.0.1:8766"}).status_code == 400
            assert trial.get("/login", headers={"Host": "127.0.0.1:8765"}).status_code == 400
            assert trial.post("/api/v1/auth/login", json={"username": "trial-owner", "password": trial_password},
                              headers={"Origin": ORIGIN}).status_code == 403
            assert login(trial).status_code == 401
            assert login(production, "trial-owner", trial_password).status_code == 401
            assert login(production).status_code == 200
            production_token = production.cookies.get(COOKIE)
            assert login(trial, "trial-owner", trial_password).status_code == 200
            trial_token = trial.cookies.get(COOKIE)
            assert trial.get("/api/v1/health").status_code == 200
            assert production.get("/api/v1/health").status_code == 200
            assert production_store.session(trial_token) is None
            assert trial_store.session(production_token) is None
            production.cookies.clear()
            production.cookies.set(COOKIE, trial_token)
            trial.cookies.clear()
            trial.cookies.set(COOKIE, production_token)
            assert production.get("/api/v1/health").status_code == 401
            assert trial.get("/api/v1/health").status_code == 401


@pytest.mark.parametrize("outside", ["..", "../escaped-web-auth.db"])
def test_custom_auth_database_must_remain_inside_project(auth_root, outside):
    for action in (lambda: AuthStore(auth_root, database_path=outside),
                   lambda: initialize_web_auth(auth_root, database_path=outside)):
        with pytest.raises(ValueError, match="inside project_root"):
            action()


def test_relative_custom_auth_database_is_resolved_against_project(auth_root):
    relative = Path("data/trial/web_auth.db")
    initialize_web_auth(auth_root, database_path=relative)
    store = AuthStore(auth_root, database_path=relative)
    assert store.path == auth_root / relative
    assert store.session(store.login("owner", PASSWORD)) is not None
