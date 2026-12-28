"""Offline tests only. No real PNVS calls, production accounts or user secrets."""
from concurrent.futures import ThreadPoolExecutor
import json
import os
from pathlib import Path
import shutil
import subprocess
from threading import Event
from types import SimpleNamespace

from fastapi import FastAPI
from fastapi.testclient import TestClient
import pytest

from great_agent import registration_sms as sms, sms_provider
from great_agent.config import RegistrationSmsSettings
from great_agent.web_auth import AuthStore, initialize_web_auth, install_web_auth

BASE = "https://great-assistant.com"
AUTH = "/api/v1/auth/"
SEND, REGISTER = AUTH + "register/sms", AUTH + "register"
LOGIN_SEND, LOGIN = AUTH + "login/sms/send", AUTH + "login/sms"
PHONE = "13800000001"
SMS = {"phone": PHONE, "consent": True}
USER = {"username": "new_member", "password": "fixture-password"}
OWNER = {"username": "owner", "password": "fixture-password"}
CODE = "081426"


class FakeProvider:
    def __init__(self):
        self.sends, self.checks = [], []
        self.fail = False

    def send(self, phone, reference):
        self.sends.append((phone, reference))
        if self.fail:
            raise TimeoutError(phone)

    def check(self, phone, code, reference):
        self.checks.append((phone, code, reference))
        if self.fail:
            raise TimeoutError(code)
        return code == CODE


@pytest.fixture
def setup(tmp_path, monkeypatch):
    owner = tmp_path / "deploy/local/gateway-owner-credentials.json"
    owner.parent.mkdir(parents=True)
    owner.write_text(json.dumps(OWNER))
    initialize_web_auth(tmp_path)
    service = FakeProvider()
    service.now = 1784000000
    monkeypatch.setattr(sms, "time", SimpleNamespace(time=lambda: service.now))
    monkeypatch.setattr(sms, "load_credentials", lambda root: {"phone_key": "ab"*32})
    monkeypatch.setattr(sms, "Pnvs", lambda _: service)

    def open_client(*, enabled=True, required=True, **limits):
        app = FastAPI()
        install_web_auth(app, tmp_path, registration_enabled=enabled,
                         registration_sms=RegistrationSmsSettings(required=required, **limits))
        return TestClient(app, base_url=BASE, headers={"Origin": BASE}, follow_redirects=False)

    service.connect = open_client
    service.store = AuthStore(tmp_path)
    return service


def registration(client):
    response = client.post(SEND, json=SMS)
    assert response.status_code == 200 and response.headers["cache-control"] == "no-store"
    assert set(response.json()) == {"ok", "sms_id"}
    return {**USER, "phone": PHONE, "code": CODE, "sms_id": response.json()["sms_id"]}


@pytest.fixture
def bound(setup):
    with setup.connect() as client:
        assert client.post(REGISTER, json=registration(client)).status_code == 201
        client.post(AUTH + "logout")
    setup.sends.clear()
    setup.checks.clear()
    setup.now += 60
    return setup


def login_challenge(client):
    response = client.post(LOGIN_SEND, json=SMS)
    assert response.status_code == 200 and response.headers["cache-control"] == "no-store"
    assert set(response.json()) == {"ok", "sms_id"}
    assert PHONE not in response.text and CODE not in response.text
    return {"phone": PHONE, "code": CODE, "sms_id": response.json()["sms_id"]}


def assert_sms_error(response, status, code):
    assert response.status_code == status and response.json()["error"]["code"] == code
    assert PHONE not in response.text and CODE not in response.text
    assert "set-cookie" not in response.headers


@pytest.mark.parametrize("desktop", [False, True])
def test_login_sessions_and_replay(bound, desktop):
    with bound.connect() as client:
        data = login_challenge(client)
        headers = {"X-GREAT-Client": "desktop"} if desktop else {}
        response = client.post(LOGIN, json=data, headers=headers)
        assert response.status_code == 200 and response.json() == {"ok": True}
        assert response.headers["cache-control"] == "no-store"
        cookie = response.headers["set-cookie"]
        assert ("Max-Age=86400" if desktop else "Max-Age=28800") in cookie
        assert "HttpOnly" in cookie and "Secure" in cookie and "SameSite=strict" in cookie
        assert client.cookies["great_session"].startswith("desk.") is desktop
        me = client.get(AUTH + "me").json()
        assert me["username"] == USER["username"] and me["role"] == "member"
        assert ("remaining_ms" in me) is desktop
        assert client.post(LOGIN_SEND, json=SMS).status_code == 403
        assert client.post(LOGIN, json=data).status_code == 403
        client.post(AUTH + "logout")
        assert_sms_error(client.post(LOGIN, json=data), 422, "SMS_EXPIRED")
        assert len(bound.checks) == 1
    contents = bound.store.path.read_bytes()
    assert PHONE.encode() not in contents and CODE.encode() not in contents


def test_login_send_rejects_invalid_requests_and_throttles_unbound_numbers(setup):
    with setup.connect() as client:
        for endpoint in (LOGIN_SEND, LOGIN):
            assert client.post(endpoint, json={}, headers={"Origin": "https://other.example"}).status_code == 403
            assert client.post(endpoint, json={}, headers={"Host": "other.example"}).status_code == 400
        for change in ({"consent": False}, {"consent": 1}, {"phone": "123"}, {"other": True}):
            assert client.post(LOGIN_SEND, json=SMS | change).status_code == 400
        for n in range(6):
            response = client.post(LOGIN_SEND, json=SMS | {"phone": f"1380000000{n}"})
            assert_sms_error(response, 404, "PHONE_NOT_BOUND")
        assert client.post(LOGIN_SEND, json=SMS).status_code == 429
    assert setup.sends == []
    with setup.store.connect() as db:
        assert db.execute("SELECT count(*) FROM registration_send").fetchone()[0] == 0


@pytest.mark.parametrize("change,status,code", [
    ("UPDATE account SET enabled=0 WHERE role='member'", 403, "ACCOUNT_DISABLED"),
    ("DELETE FROM registration_phone", 404, "PHONE_NOT_BOUND"),
])
def test_login_revoked_before_send_or_check(bound, change, status, code):
    with bound.connect() as client:
        data = login_challenge(client)
        bound.sends.clear()
        with bound.store.connect() as db:
            db.execute(change)
        assert_sms_error(client.post(LOGIN_SEND, json=SMS), status, code)
        assert_sms_error(client.post(LOGIN, json=data), status, code)
        assert bound.sends == bound.checks == []
        assert client.get(AUTH + "me").status_code == 401
    with bound.store.connect() as db:
        assert [tuple(r) for r in db.execute(
            "SELECT state, attempts FROM registration_send WHERE purpose='login'")] == [("closed", 0)]


def test_login_rechecks_account_after_provider(bound):
    def disable(*args):
        with bound.store.connect() as db:
            db.execute("UPDATE account SET enabled=0 WHERE role='member'")
        return True

    bound.check = disable
    with bound.connect() as client:
        assert_sms_error(client.post(LOGIN, json=login_challenge(client)), 403, "ACCOUNT_DISABLED")
        assert client.get(AUTH + "me").status_code == 401


def test_cross_purpose_replay_never_calls_provider(bound):
    with bound.connect() as client:
        signup = registration(client)
        data = {key: signup[key] for key in ("phone", "code", "sms_id")}
        assert_sms_error(client.post(LOGIN, json=data), 422, "SMS_EXPIRED")
        bound.now += 60
        login = login_challenge(client)
        other = USER | {"username": "different"}
        assert_sms_error(client.post(REGISTER, json=other | login), 422, "SMS_EXPIRED")
        assert_sms_error(client.post(REGISTER, json=other | data), 422, "SMS_EXPIRED")
        assert bound.checks == []
        assert client.post(LOGIN, json=login).status_code == 200


def test_login_without_registration(bound):
    with bound.connect(enabled=False) as client:
        assert client.get(AUTH + "registration").json() == {"enabled": False, "sms_login_enabled": True}
        page = client.get("/login").text
        assert 'id="tab-sms"' in page and 'id="switch-mode"' not in page
        assert client.post(SEND, json=SMS).status_code == 403
        assert client.post(REGISTER, json=USER).status_code == 403
        assert client.post(LOGIN, json=login_challenge(client)).status_code == 200


def test_upgrade_legacy_send_table_preserves_pending_registration(setup):
    with setup.connect() as client:
        data = registration(client)
    with setup.store.connect() as db:
        db.execute("ALTER TABLE registration_send DROP COLUMN purpose")
        assert len(db.execute("PRAGMA table_info(registration_send)").fetchall()) == 6
    with setup.connect() as client:
        with setup.store.connect() as db:
            assert db.execute("SELECT purpose FROM registration_send").fetchone()[0] == "register"
        assert client.post(REGISTER, json=data).status_code == 201
    setup.now += 60
    with setup.connect() as client:
        assert client.post(LOGIN, json=login_challenge(client)).status_code == 200


@pytest.mark.parametrize("limits,expected", [
    ({"monthly_limit": 1}, "SMS_MONTHLY_LIMIT"),
    ({"daily_per_phone": 1}, "SMS_DAILY_LIMIT"),
    ({"hourly_per_ip": 1}, "SMS_NETWORK_LIMIT"),
])
def test_login_shares_registration_quotas(bound, limits, expected):
    with bound.connect(**limits) as client:
        assert_sms_error(client.post(LOGIN_SEND, json=SMS), 429, expected)
        assert bound.sends == []


def test_login_cooldown_invalid_codes_expiry_and_limit(bound):
    with bound.connect() as client:
        bound.now -= 20
        response = client.post(LOGIN_SEND, json=SMS)
        assert_sms_error(response, 429, "SMS_COOLDOWN")
        assert response.headers["Retry-After"] == "20"
        bound.now += 20
        data = login_challenge(client)
        assert_sms_error(client.post(SEND, json=SMS), 429, "SMS_COOLDOWN")
        # The malformed phone belongs to its own bucket. The other three count toward this number's ten.
        for change in ({"phone": "123"}, {"sms_id": "A"*32}, {"code": "abcdef"}, {"code": "123"}):
            assert_sms_error(client.post(LOGIN, json=data | change), 422, "SMS_EXPIRED")
        for i in range(5):
            result = client.post(LOGIN, json=data | {"code": "000000"})
            assert_sms_error(result, 422, "SMS_INVALID" if i < 4 else "SMS_EXPIRED")
        assert_sms_error(client.post(LOGIN, json=data), 422, "SMS_EXPIRED")
        bound.now += 60
        new = login_challenge(client)
        bound.now += 300
        assert_sms_error(client.post(LOGIN, json=new), 422, "SMS_EXPIRED")
        assert client.post(LOGIN, json=new).status_code == 429
        assert len(bound.checks) == 5


def test_login_provider_failure_and_retry(bound):
    with bound.connect() as client:
        bound.fail = True
        assert_sms_error(client.post(LOGIN_SEND, json=SMS), 503, "SMS_UNAVAILABLE")
        bound.now += 60
        bound.fail = False
        data = login_challenge(client)
        bound.fail = True
        assert_sms_error(client.post(LOGIN, json=data), 503, "SMS_UNAVAILABLE")
        bound.fail = False
        assert client.post(LOGIN, json=data).status_code == 200


def test_login_session_failure_rolls_back_consumption(bound):
    with bound.store.connect() as db:
        db.execute("CREATE TRIGGER reject_session BEFORE INSERT ON session BEGIN SELECT RAISE(ABORT, 'fail'); END")
    with bound.connect() as client:
        data = login_challenge(client)
        response = client.post(LOGIN, json=data)
        assert response.status_code == 503 and "set-cookie" not in response.headers
        assert client.get(AUTH + "me").status_code == 401
        assert_sms_error(client.post(LOGIN, json=data), 422, "SMS_EXPIRED")
    with bound.store.connect() as db:
        assert db.execute("SELECT count(*) FROM session").fetchone()[0] == 0
        assert db.execute("SELECT state FROM registration_send WHERE purpose='login'").fetchone()[0] == "checking"


def test_required_for_all_clients_and_existing_members_still_login(setup):
    with setup.connect() as client:
        assert client.get(AUTH + "registration").json() == {
            "enabled": False, "sms_enabled": True, "sms_login_enabled": True}
        assert 'id="send-sms"' in client.get("/login").text
        for headers in ({}, {"X-GREAT-Client": "desktop"}):
            assert client.post(REGISTER, json=USER, headers=headers).status_code == 400
        for data in (SMS | {"phone": "x"*11}, SMS | {"consent": False}, SMS | {"consent": 1},
                     SMS | {"template": "other"}):
            assert client.post(SEND, json=data).status_code == 400
        assert client.post(SEND, json=SMS, headers={"Origin": "https://other.example"}).status_code == 403
        assert setup.sends == []
        assert client.post(AUTH + "login", json=OWNER).status_code == 200
        assert client.post(SEND, json=SMS).status_code == 403
        assert client.post(AUTH + "users", json=USER | {"current_password": OWNER["password"]}).status_code == 400
        invite = USER | {"current_password": OWNER["password"], "phone": PHONE}
        assert client.post(AUTH + "users", json=invite).status_code == 201


def test_registration_replay_binding_and_desktop_session(setup):
    with setup.connect() as client:
        body = registration(client)
        assert client.post(REGISTER, json=body | {"phone": "13900000000"}).status_code == 422
        assert client.post(REGISTER, json=body | {"sms_id": "e"*32}).status_code == 422
        assert client.post(REGISTER, json=body | {"username": "owner"}).status_code == 409
        assert not setup.checks
        response = client.post(REGISTER, json=body, headers={"X-GREAT-Client": "desktop"})
        assert response.status_code == 201 and "Max-Age=86400" in response.headers["set-cookie"]
        assert client.get(AUTH + "me").json()["role"] == "member"
        client.post(AUTH + "logout")
        assert client.post(REGISTER, json=body | {"username": "again"}).status_code == 422
        assert len(setup.checks) == 1
        setup.now += 61
        other = registration(client) | {"username": "again"}
        result = client.post(REGISTER, json=other)
        assert result.status_code == 409 and result.json()["error"]["code"] == "PHONE_BOUND"
        assert client.post(AUTH + "login", json=USER).status_code == 200
    with setup.store.connect() as db:
        assert db.execute("SELECT count(*) FROM registration_phone").fetchone()[0] == 1
        assert db.execute("SELECT count(*) FROM account").fetchone()[0] == 2
    assert PHONE.encode() not in setup.store.path.read_bytes()
    assert CODE.encode() not in setup.store.path.read_bytes()


def test_cooldown_replacement_attempts_expiry(setup):
    with setup.connect() as client:
        first = registration(client)
        setup.now += 23
        cooldown = client.post(SEND, json=SMS)
        assert cooldown.status_code == 429 and cooldown.headers["Retry-After"] == "37"
        assert cooldown.json()["error"]["code"] == "SMS_COOLDOWN"
        assert cooldown.json()["error"]["retry_after"] == 37
        setup.now += 37
        second = registration(client)
        assert client.post(REGISTER, json=first).status_code == 422
        for attempt in range(5):
            result = client.post(REGISTER, json=second | {"code": "000000"})
            assert result.status_code == 422
            assert result.json()["error"]["code"] == ("SMS_INVALID" if attempt < 4 else "SMS_EXPIRED")
        assert client.post(REGISTER, json=second).status_code == 422
        setup.now += 61
        third = registration(client)
        setup.now += 300
        assert client.post(REGISTER, json=third).status_code == 422
        assert len(setup.checks) == 5


@pytest.mark.parametrize("limits, expected", [
    ({"monthly_limit": 1}, "SMS_MONTHLY_LIMIT"),
    ({"daily_per_phone": 1}, "SMS_DAILY_LIMIT"),
    ({"hourly_per_ip": 1}, "SMS_NETWORK_LIMIT"),
])
def test_refused_resend_preserves_code_across_restart(setup, limits, expected):
    with setup.connect(**limits) as client:
        original = registration(client)
    setup.now += 61
    with setup.connect(**limits) as client:
        result = client.post(SEND, json=SMS)
        assert result.status_code == 429 and result.json()["error"]["code"] == expected
        assert "retry-after" not in result.headers
        assert client.post(REGISTER, json=original).status_code == 201
        assert len(setup.sends) == len(setup.checks) == 1


@pytest.mark.parametrize("login", [False, True])
def test_resend_while_cloud_check_is_pending(setup, login, request):
    if login:
        request.getfixturevalue("bound")
    challenge = login_challenge if login else registration
    endpoint = LOGIN if login else REGISTER
    started, release = Event(), Event()
    check = setup.check

    def delayed_check(*args):
        started.set()
        assert release.wait(10)
        return check(*args)

    setup.check = delayed_check
    with setup.connect() as a, setup.connect() as b, ThreadPoolExecutor(1) as pool:
        original = challenge(a)
        pending = pool.submit(a.post, endpoint, json=original)
        try:
            assert started.wait(10)
            setup.now += 61
            replacement = challenge(b)
        finally:
            release.set()
        assert pending.result().json()["error"]["code"] == "SMS_EXPIRED"
        assert a.get(AUTH + "me").status_code == 401
        assert b.post(endpoint, json=replacement).status_code == (200 if login else 201)
        assert b.get(AUTH + "me").json()["username"] == USER["username"]


def test_durable_limits_and_timeout_no_resend(setup):
    setup.fail = True
    with setup.connect(monthly_limit=1) as client:
        response = client.post(SEND, json=SMS)
        assert response.status_code == 503 and PHONE not in response.text
    setup.now += 7200
    with setup.connect(monthly_limit=1) as client:
        assert client.post(SEND, json=SMS | {"phone": "13900000000"}).status_code == 429
        assert client.post(AUTH + "login", json=OWNER).status_code == 200
    assert len(setup.sends) == 1
    setup.now += 32*86400
    setup.fail = False
    with setup.connect(monthly_limit=1) as client:
        body = registration(client)
        setup.fail = True
        result = client.post(REGISTER, json=body)
        assert result.status_code == 503 and CODE not in result.text
        assert result.json()["error"]["code"] == "SMS_UNAVAILABLE"
        assert client.get(AUTH + "me").status_code == 401


def test_per_ip_and_phone_limits_and_warning(setup, caplog):
    with setup.connect(monthly_limit=2, hourly_per_ip=1, daily_per_phone=1) as client:
        registration(client)
        setup.now += 120
        different = SMS | {"phone": "13800000002"}
        assert client.post(SEND, json=different, headers={"X-Forwarded-For": "192.0.2.1"}).status_code == 429
        setup.now += 3601
        assert client.post(SEND, json=SMS).status_code == 429
        assert client.post(SEND, json=different).status_code == 200
        assert "2 / 2" in caplog.text and PHONE not in caplog.text


def test_concurrent_send_and_check(setup):
    with setup.connect() as a, setup.connect() as b, ThreadPoolExecutor(2) as pool:
        calls = list(pool.map(lambda c: c.post(SEND, json=SMS), (a, b)))
        assert sorted(x.status_code for x in calls) == [200, 429]
        assert len(setup.sends) == 1
        body = USER | {"phone": PHONE, "sms_id": setup.sends[0][1], "code": CODE}
        futures = [pool.submit(c.post, REGISTER, json=body | {"username": name}) for c, name in ((a,"a"), (b,"b"))]
        assert sorted(f.result().status_code for f in futures) == [201, 422]
        assert len(setup.checks) == 1


def test_disabled_unconfigured_and_wrong_key_fail_closed(setup, monkeypatch):
    with setup.connect(enabled=False) as client:
        assert client.post(SEND, json=SMS).status_code == 403
    with setup.connect() as client:
        registration(client)
    monkeypatch.setattr(sms, "load_credentials", lambda _: {"phone_key": "bc"*32})
    with setup.connect() as client, setup.connect(required=False) as missing_flag:
        for service in (client, missing_flag):
            assert service.get(AUTH + "registration").json() == {"enabled": False}
            assert service.post(SEND, json=SMS).status_code == 403
            assert service.post(LOGIN_SEND, json=SMS).status_code == 403
            assert service.post(LOGIN, json={}).status_code == 403
            assert 'id="tab-sms"' not in service.get("/login").text
            assert service.post(REGISTER, json=USER).status_code == 403
            assert service.post(AUTH + "login", json=OWNER).status_code == 200
    monkeypatch.setattr(sms, "load_credentials", sms_provider.load_credentials)
    with setup.connect() as client:
        assert client.post(REGISTER, json=USER).status_code == 403


def test_session_write_failure_rolls_back_phone_and_account(setup):
    with setup.store.connect() as db:
        db.execute("CREATE TRIGGER reject_session BEFORE INSERT ON session BEGIN SELECT RAISE(ABORT, 'fail'); END")
    with setup.connect() as client:
        assert client.post(REGISTER, json=registration(client)).status_code == 503
    with setup.store.connect() as db:
        assert db.execute("SELECT count(*) FROM registration_phone").fetchone()[0] == 0
        assert db.execute("SELECT count(*) FROM account").fetchone()[0] == 1


def test_private_sdk_diagnostics(monkeypatch, caplog, capsys):
    import logging
    from requests import Response
    from requests.sessions import Session
    from urllib.parse import parse_qs, urlparse

    calls = []

    def local_response(self, request, **kwargs):
        url = urlparse(request.url)
        assert url.scheme == "https" and url.hostname == "dypnsapi.aliyuncs.com"
        assert kwargs["verify"] and kwargs["timeout"] == (3.5, 7.5)
        calls.append(parse_qs(url.query))
        logging.getLogger("urllib3.connectionpool").warning("%s", request.url)
        response = Response()
        response.status_code = 200
        response.headers["Content-Type"] = "application/json"
        response._content = b'{"Code":"OK","Success":true,"Model":{"BizId":"mock","VerifyResult":"PASS"}}'
        return response

    monkeypatch.setenv("DEBUG", "sdk")
    monkeypatch.setattr(Session, "send", local_response)
    provider = sms_provider.Pnvs(dict(access_id="offline-test", access_secret="offline-secret",
                                      signature="fixture", template="100001", scheme=""))
    provider.send(PHONE, "reference")
    assert provider.check(PHONE, CODE, "reference")
    assert len(calls) == 2 and calls[1]["VerifyCode"] == [CODE] and calls[0]["PhoneNumber"] == [PHONE]
    output = capsys.readouterr()
    text = caplog.text + output.err + output.out
    for value in (PHONE, CODE, "offline-test", "offline-secret"):
        assert value not in text


def test_official_sdk_requests_use_cloud_codes_and_explicit_pass(monkeypatch):
    provider = sms_provider.Pnvs(dict(access_id="offline-test", access_secret="offline-secret",
                                      signature="fixture", template="100001", scheme="test-only"))
    sent = []
    def capture(request, runtime):
        assert runtime.autoretry is False and runtime.max_attempts == 1
        sent.append(request.to_map())
        return SimpleNamespace(body=SimpleNamespace(code="OK", success=True, model=SimpleNamespace(
            verify_result="PASS" if getattr(request, "verify_code", None) == CODE else "UNKNOWN")))
    monkeypatch.setattr(provider.client, "send_sms_verify_code_with_options", capture)
    monkeypatch.setattr(provider.client, "check_sms_verify_code_with_options", capture)
    provider.send(PHONE, "reference")
    assert not provider.check(PHONE, "000000", "reference")
    assert provider.check(PHONE, CODE, "reference")
    assert sent[0]["ReturnVerifyCode"] is False and sent[0]["AutoRetry"] == 0
    assert sent[0]["CodeLength"] == 6 and sent[0]["ValidTime"] == 300
    assert json.loads(sent[0]["TemplateParam"]) == {"code": "##code##", "min": "5"}
    assert all(row["SchemeName"] == "test-only" and row["PhoneNumber"] == PHONE for row in sent)


@pytest.mark.skipif(os.name != "nt", reason="Windows per-user DPAPI")
def test_secret_rotation_preserves_phone_key(tmp_path):
    sms_provider.save_credentials(tmp_path, "fixture-id", "test-secret", "test", "100001")
    key = sms_provider.load_credentials(tmp_path)["phone_key"]
    sms_provider.save_credentials(tmp_path, "fixture-2", "test-secret2", "new", "100001")
    stored = sms_provider.credential_path(tmp_path).read_bytes()
    assert b"test-secret" not in stored and key.encode() not in stored
    assert sms_provider.load_credentials(tmp_path)["phone_key"] == key


def test_config_integration(valid_config, monkeypatch):
    from great_agent.app import create_app
    from great_agent.config import AppSettings
    config = valid_config.read_text(encoding="utf-8")
    valid_config.write_text("web_auth_enabled=true\nweb_registration_enabled=true\n" + config
                            + "\n[registration_sms]\nrequired=true\nmonthly_limit=2\n", encoding="utf-8")
    settings = AppSettings.load(valid_config, {})
    initial = settings.project_root / "deploy/local/gateway-owner-credentials.json"
    initial.parent.mkdir(parents=True)
    initial.write_text(json.dumps(OWNER))
    initialize_web_auth(settings.project_root, database_path=settings.database_path.with_name("web_auth.db"))
    monkeypatch.setattr(sms, "load_credentials", lambda root: {"phone_key": "ab"*32})
    monkeypatch.setattr(sms, "Pnvs", lambda _: FakeProvider())
    with TestClient(create_app(settings), base_url=BASE, headers={"Origin": BASE}) as client:
        body = registration(client)
        assert client.post(REGISTER, json=body).status_code == 201
        assert client.get(AUTH + "me").json()["username"] == USER["username"]


def test_browser_sms_registration(setup):
    root = Path(__file__).resolve().parents[2]
    if not shutil.which("node") or not (root / "frontend/node_modules/jsdom").is_dir():
        pytest.skip("Browser script checks require Node.js and jsdom")
    with setup.connect() as client:
        page = client.get("/login").text
    script = r"""
const {JSDOM}=require('./frontend/node_modules/jsdom'), assert=require('node:assert/strict')
const dom=new JSDOM(require('node:fs').readFileSync(0,'utf8'),{url:'https://great-assistant.com/login',runScripts:'outside-only'})
const w=dom.window,id=name=>w.document.getElementById(name),calls=[],dest=[]
let now = w.Date.now()
w.Date.now=()=>now
w.fetch=async(url,opts)=>{
  if(opts.method!=='POST')return {status:401}
  calls.push([url,JSON.parse(opts.body)])
  if(calls.length===2)return {ok:false,status:429,text:async()=>JSON.stringify({error:{
    code:'SMS_COOLDOWN',message:'请稍后再试。',retry_after:17}})}
  return {ok:true,text:async()=>JSON.stringify({ok:true,sms_id:'f'.repeat(32)})}
}
new w.Function('location',w.document.querySelector('script').textContent)({hash:'',search:'',replace:x=>dest.push(x)})
id('switch-mode').click()
id('username').value='student'
id('password').value=id('new_password_confirm').value='fixture-password'
id('phone').value='13800000001'
id('send-sms').click()
assert.equal(calls.length,0)
w.document.querySelector('[name=consent]').click()
id('send-sms').click()
setImmediate(()=>{
  assert.equal(id('send-sms').disabled,true)
  assert.deepEqual(calls,[['/api/v1/auth/register/sms',{phone:'13800000001',consent:true}]])
  id('code').value='081426'
  now+=61000
  id('send-sms').disabled=false
  id('send-sms').click()
  setImmediate(()=>{
    assert.match(id('send-sms').textContent,/17 秒/)
    assert.match(id('message').textContent,/原验证码/)
    assert.equal(id('code').value,'081426')
    id('auth-form').requestSubmit()
    setImmediate(()=>{
      assert.deepEqual(calls[2],['/api/v1/auth/register',{username:'student',password:'fixture-password',
        phone:'13800000001',sms_id:'f'.repeat(32),code:'081426'}])
      assert.deepEqual(dest,['/?workspace=research'])
      assert.equal(id('phone').value+id('code').value,'')
      w.close()
    })
  })
})
"""
    result = subprocess.run(["node", "-e", script], input=page, cwd=root, encoding="utf-8",
                            capture_output=True, timeout=90)
    assert result.returncode == 0, result.stderr


def test_browser_sms_login_and_bound_phone(setup):
    root = Path(__file__).resolve().parents[2]
    if not shutil.which("node") or not (root / "frontend/node_modules/jsdom").is_dir():
        pytest.skip("Browser script checks require Node.js and jsdom")
    with setup.connect() as client:
        page = client.get("/login").text
    script = r"""
const {JSDOM} = require('./frontend/node_modules/jsdom')
const assert = require('node:assert/strict')
const dom = new JSDOM(require('node:fs').readFileSync(0,'utf8'), {
  url:'https://great-assistant.com/login?workspace=knowledge#connector_code=abcdefgh', runScripts:'outside-only'
})
const w=dom.window, doc=w.document, id=name=>doc.getElementById(name), calls=[], dest=[]
const settle=()=>new Promise(resolve=>setImmediate(resolve))
const consent=doc.querySelector('[name=consent]'), send=id('send-sms'), form=id('auth-form')
const phone='13800000001', code='081426', sms_id='a'.repeat(32)
let now=w.Date.now(), error
w.Date.now=()=>now
w.fetch=async(url,opts)=>{
  if(opts.method!=='POST')return {status:200}
  calls.push([url,JSON.parse(opts.body)])
  const status=error?.status || 200
  const data=error ? {error} : {ok:true,sms_id}
  error=null
  return {ok:status===200,status,text:async()=>JSON.stringify(data)}
}
new w.Function('location',doc.querySelector('script').textContent)({
  hash:w.location.hash,search:w.location.search,replace:x=>dest.push(x)
})
async function check(){
  assert.equal(new Set([...doc.querySelectorAll('[id]')].map(el=>el.id)).size,doc.querySelectorAll('[id]').length)
  assert.equal(id('tab-password').getAttribute('aria-selected'),'true')
  assert.ok(id('sms-fields').disabled && id('sms-fields').hidden)
  id('password').value='old'
  id('tab-sms').click()
  assert.equal(id('password').value,'')
  assert.ok(id('password-fields').disabled && !id('sms-fields').disabled)
  assert.equal(doc.activeElement,id('phone'))
  id('tab-password').click()
  assert.ok(!id('password-fields').disabled && id('sms-fields').disabled)
  id('switch-mode').click()
  assert.ok(id('login-tabs').hidden && !id('registration-confirm-fields').disabled)
  assert.match(id('consent-text').textContent,/注册短信/)
  id('username').value='student'
  id('password').value=id('new_password_confirm').value='fixture-password'
  id('phone').value=phone
  consent.click()
  send.click()
  await settle()
  id('code').value=code
  error={status:409,code:'PHONE_BOUND',message:'已绑定'}
  form.requestSubmit()
  await settle()
  assert.match(id('message').textContent,/直接改用手机验证码登录/)
  const shortcut=id('switch-to-sms-login')
  assert.equal(shortcut.hidden,false)
  shortcut.click()
  assert.ok(shortcut.hidden && !id('login-tabs').hidden && id('registration-confirm-fields').disabled)
  assert.equal(id('tab-sms').getAttribute('aria-selected'),'true')
  assert.match(id('consent-text').textContent,/登录短信/)
  assert.equal(id('phone').value,phone)
  assert.equal(id('password').value+id('new_password_confirm').value+id('code').value,'')
  assert.ok(!consent.checked && send.disabled)
  assert.equal(doc.activeElement,consent)
  consent.click()
  id('code').value=code
  form.requestSubmit()
  assert.equal(calls.length,2)
  assert.match(id('message').textContent,/请先获取/)
  now+=61000
  send.disabled=false
  send.click()
  await settle()
  assert.deepEqual(calls[2],['/api/v1/auth/login/sms/send',{phone,consent:true}])
  assert.ok(send.disabled)
  id('code').value=code
  now+=61000
  send.disabled=false
  error={status:429,code:'SMS_COOLDOWN',message:'请稍后再试。',retry_after:17}
  send.click()
  await settle()
  assert.match(send.textContent,/17 秒/)
  assert.equal(id('code').value,code)
  error={status:422,code:'SMS_INVALID',message:'验证码不正确。'}
  form.requestSubmit()
  await settle()
  assert.equal(id('code').value,'')
  assert.equal(doc.activeElement,id('code'))
  id('code').value=code
  error={status:422,code:'SMS_EXPIRED',message:'已失效'}
  form.requestSubmit()
  await settle()
  id('code').value=code
  form.requestSubmit()
  assert.equal(calls.length,6)
  assert.match(id('message').textContent,/请先获取/)
  now+=18000
  send.disabled=false
  send.click()
  await settle()
  w.sessionStorage.setItem('knowledge-draft:old','private')
  id('username').value=''
  id('code').value=code
  form.requestSubmit()
  await settle()
  assert.deepEqual(calls[7],['/api/v1/auth/login/sms',{phone,code,sms_id}])
  assert.deepEqual(dest,['/?workspace=knowledge#connector_code=abcdefgh'])
  assert.equal(id('phone').value+id('code').value,'')
  assert.equal(w.sessionStorage.getItem('knowledge-draft:old'),null)
}
check().finally(()=>w.close()).catch(e=>{console.error(e);process.exitCode=1})
"""
    result = subprocess.run(["node", "-e", script], input=page, cwd=root, encoding="utf-8",
                            capture_output=True, timeout=90)
    assert result.returncode == 0, result.stderr
