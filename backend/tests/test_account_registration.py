"""Self-registration uses the existing member role and separate browser/desktop sessions."""
from concurrent.futures import ThreadPoolExecutor
import json
from pathlib import Path
import shutil
import sqlite3
import subprocess

from fastapi import FastAPI, HTTPException
from fastapi.testclient import TestClient
import pytest

from great_agent.web_auth import AuthStore, COOKIE, initialize_web_auth, install_web_auth
from great_agent.web_auth_pages import render_page


ORIGIN = "https://great-assistant.com"
API = "/api/v1/auth"
FORM = {"username": "GNSS.lab-01_a", "password": "fixture-only-password"}


@pytest.fixture
def root(tmp_path):
    owner = tmp_path / "deploy/local/gateway-owner-credentials.json"
    owner.parent.mkdir(parents=True)
    owner.write_text(json.dumps({"username": "owner", "password": "owner-fixture"}), encoding="utf-8")
    initialize_web_auth(tmp_path)
    return tmp_path


def service(root, enabled=True):
    app = FastAPI()
    install_web_auth(app, root, registration_enabled=enabled)
    return TestClient(app, base_url=ORIGIN, headers={"Origin": ORIGIN}, follow_redirects=False)


def test_disabled_is_enforced_by_service(root):
    with service(root, False) as client:
        assert client.get(API + "/registration").json() == {"enabled": False}
        assert 'id="switch-mode"' not in client.get("/login").text
        assert client.post(API + "/register", json=FORM).status_code == 403
        assert client.post(API + "/users", json=FORM).status_code == 401
        assert client.get(API + "/me").status_code == 401


def test_register_desktop_then_browser_and_disable(root):
    store = AuthStore(root)
    with service(root) as client:
        policy = client.get(API + "/registration")
        assert policy.json() == {"enabled": True} and policy.headers["cache-control"] == "no-store"
        assert 'id="switch-mode"' in client.get("/login").text
        response = client.post(API + "/register", headers={"X-GREAT-Client": "desktop"}, json=FORM)
        assert response.status_code == 201 and response.json() == {"ok": True}
        assert all(v in response.headers["set-cookie"] for v in ("HttpOnly", "Secure", "SameSite=strict", "Max-Age=86400"))
        token = client.cookies.get(COOKIE)
        assert token.startswith("desk.") and FORM["password"].encode() not in store.path.read_bytes()
        info = client.get(API + "/me").json()
        assert 0 < info.pop("remaining_ms") <= 86400000
        assert info == {"username": FORM["username"], "role": "member", "id": 2}
        assert client.get(API + "/users").status_code == 403
        assert client.post(API + "/register", json=FORM).status_code == 403
        assert client.cookies.get(COOKIE) == token
        assert client.post(API + "/logout").status_code == 303
        assert store.session(token) is None
        assert client.post(API + "/register", json=FORM).status_code == 409
        assert client.post(API + "/login", json=FORM).is_success
        assert client.get(API + "/me").json() == info
        admin = store.login("owner", "owner-fixture")
        store.update_user(admin, 2, FORM["username"], "", False, "owner-fixture")
        assert client.get(API + "/me").status_code == 401
        assert client.post(API + "/register", json=FORM).status_code == 409
        assert client.post(API + "/login", json=FORM).status_code == 401
        assert len(store.list_users(admin)) == 2


def test_origin_payload_and_browser_session(root):
    with service(root) as client:
        for headers, status in [({"Origin": "https://other.example"}, 403), ({"Host": "other.example"}, 400)]:
            assert client.post(API + "/register", json=FORM, headers=headers).status_code == status
        for invalid in [{"role": "admin"}, {"enabled": True}, {"repeat": FORM["password"]},
                        {"username": "a b"}, {"username": "x"*65}, {"password": "x"*11},
                        {"password": "x"*129}, {"password": 123}]:
            assert client.post(API + "/register", json=FORM | invalid).status_code == 400
        assert not client.cookies.get(COOKIE)
        response = client.post(API + "/register", json=FORM)
        assert response.status_code == 201 and "Max-Age=28800" in response.headers["set-cookie"]
        assert client.get(API + "/me").json()["role"] == "member"
        assert client.post(API + "/touch", headers={"X-GREAT-Client": "desktop"}).status_code == 403


def test_registration_budget_is_separate_from_normal_logins(root):
    with service(root) as client:
        for i in range(10):
            assert client.post(API + "/register", json={"username": str(i), "password": "x"}).status_code == 400
        assert client.post(API + "/register", json=FORM).status_code == 429
        assert client.post(API + "/login", json={"username": "owner", "password": "owner-fixture"}).status_code == 200


def test_same_name_can_only_be_registered_once(root):
    store = AuthStore(root)
    def register(_):
        try:
            store.register(**FORM)
            return 201
        except HTTPException as error:
            return error.status_code
    with ThreadPoolExecutor(max_workers=2) as pool:
        assert sorted(pool.map(register, range(2))) == [201, 409]
    with store.connect() as db:
        assert db.execute("SELECT count(*) FROM session").fetchone()[0] == 1


def test_no_orphan_account_on_session_write_failure(root):
    store = AuthStore(root)
    with store.connect() as db:
        db.execute("CREATE TRIGGER reject_session BEFORE INSERT ON session BEGIN SELECT RAISE(ABORT, 'fail'); END")
    with pytest.raises(sqlite3.IntegrityError):
        store.register(**FORM)
    with store.connect() as db:
        assert db.execute("SELECT username FROM account").fetchall()[0][0] == "owner"
        assert db.execute("SELECT count(*) FROM account").fetchone()[0] == 1


def test_login_signup_switch_and_submit():
    project = Path(__file__).resolve().parents[2]
    if not shutil.which("node") or not (project / "frontend/node_modules/jsdom").is_dir():
        pytest.skip("This browser test requires the frontend dependencies.")
    script = r"""
const assert = require('node:assert/strict')
const {JSDOM} = require('./frontend/node_modules/jsdom')
const dom = new JSDOM(require('node:fs').readFileSync(0,'utf8'), {
  url:'https://great-assistant.com/login?workspace=knowledge', runScripts:'outside-only'
})
const w=dom.window, id=name=>w.document.getElementById(name), requests=[], destinations=[]
w.fetch=async(url,opts)=>{
  if(opts.method!=='POST')return {status:401}
  requests.push([url,JSON.parse(opts.body)])
  return {status:201,ok:true,text:async()=>'{"ok":true}'}
}
new w.Function('location',w.document.querySelector('script').textContent)({
  hash:'',search:w.location.search,replace:url=>destinations.push(url)
})
id('username').value='new_user'
id('password').value='old'
id('switch-mode').click()
assert.equal(id('password').value,'')
assert.equal(id('registration-fields').disabled,false)
id('password').value='example-password'
id('new_password_confirm').value='mismatch'
id('auth-form').requestSubmit()
assert.match(id('message').textContent,/不一致/)
assert.equal(requests.length,0)
id('switch-mode').click()
assert.equal(id('username').value,'new_user')
assert.equal(id('new_password_confirm').value,'')
assert.equal(id('registration-fields').disabled,true)
id('switch-mode').click()
id('password').value=id('new_password_confirm').value='example-password'
id('auth-form').requestSubmit()
setImmediate(()=>{
  assert.deepEqual(requests,[['/api/v1/auth/register',{username:'new_user',password:'example-password'}]])
  assert.deepEqual(destinations,['/?workspace=knowledge'])
  assert.equal(id('new_password_confirm').value,'')
  dom.window.close()
})
"""
    result = subprocess.run(["node", "-e", script], input=render_page("login", registration_enabled=True),
                            cwd=project, capture_output=True, text=True, encoding="utf-8", timeout=30)
    assert result.returncode == 0, result.stdout + result.stderr
