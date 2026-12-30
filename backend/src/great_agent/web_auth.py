"""Shared-workspace browser accounts; authentication is separate from business data."""
from great_agent.pg import runtime as pg
from collections import deque
from contextlib import closing, contextmanager
import hashlib
import hmac
import json
import os
from pathlib import Path
import re
import secrets
import sqlite3
import stat
import threading
import time

from fastapi import HTTPException, Request
from starlette.concurrency import run_in_threadpool
from starlette.datastructures import Headers, MutableHeaders
from starlette.responses import HTMLResponse, JSONResponse, RedirectResponse

from great_agent.web_auth_pages import render_page
from great_agent import account_invitations as invites
from great_agent.public_site import is_home_request, workspace_query
from great_agent.registration_sms import SmsError, has_sms, open_sms

COOKIE = "great_session"
TTL = 8 * 60 * 60
DESKTOP_TTL = 24 * 60 * 60
DESKTOP_PREFIX = "desk."
USERNAME = re.compile(r"[A-Za-z0-9_.-]{1,64}\Z")


def fail(status, message):
    raise HTTPException(status_code=status, detail=message)


def password_hash(password, salt):
    return hashlib.pbkdf2_hmac("sha256", password.encode("utf-8"), salt, 600000)


def token_hash(token):
    return hashlib.sha256(token.encode("utf-8")).hexdigest()


def error_response(status, message):
    return JSONResponse({"error": {"message": message}}, status_code=status,
                        headers={"Cache-Control": "no-store"})


def sms_error_response(error):
    detail = {"message": error.detail, "code": error.code}
    headers = {"Cache-Control": "no-store"}
    if error.retry_after is not None:
        detail["retry_after"] = error.retry_after
        headers["Retry-After"] = str(error.retry_after)
    return JSONResponse({"error": detail}, status_code=error.status_code, headers=headers)


def _safe_auth_path(path):
    # Inspect the lexical path before resolving it, including Windows junctions.
    path = Path(path).absolute()
    for candidate in (path, *path.parents):
        try:
            info = candidate.lstat()
        except FileNotFoundError:
            continue
        if (stat.S_ISLNK(info.st_mode)
                or getattr(info, "st_file_attributes", 0) & 0x400):
            raise RuntimeError("Web authentication paths must not contain links or reparse points.")
    return path


SCHEMA_VERSION = 2


def _validate_database(db, *, allow_legacy=False):
    db.row_factory = sqlite3.Row
    if db.execute("PRAGMA quick_check").fetchone()[0] != "ok":
        raise ValueError()
    version = db.execute("PRAGMA user_version").fetchone()[0]
    if version == 0 and allow_legacy:
        if ({row["name"] for row in db.execute("PRAGMA table_info(account)")} !=
                {"id", "username", "salt", "password", "version"}
                or {row["name"] for row in db.execute("PRAGMA table_info(session)")} !=
                {"token", "version", "expires"}):
            raise ValueError()
        accounts = db.execute("SELECT id, username, salt, password, version FROM account").fetchall()
        db.execute("SELECT token, version, expires FROM session LIMIT 1")
        if len(accounts) != 1 or accounts[0]["id"] != 1:
            raise ValueError()
    elif version == SCHEMA_VERSION:
        accounts = db.execute("SELECT * FROM account").fetchall()
        db.execute("SELECT token, account_id, version, expires FROM session LIMIT 1")
        if db.execute("PRAGMA foreign_key_check").fetchone() is not None:
            raise ValueError()
        administrators = [row for row in accounts if row["role"] == "admin"]
        if len(administrators) != 1 or administrators[0]["enabled"] != 1:
            raise ValueError()
        if len({row["username"] for row in accounts}) != len(accounts):
            raise ValueError()
        for row in accounts:
            if (row["role"] not in {"admin", "member"} or row["enabled"] not in {0, 1}
                    or not isinstance(row["created_at"], (int, float)) or row["created_at"] <= 0):
                raise ValueError()
    else:
        raise ValueError()
    for row in accounts:
        if (not isinstance(row["id"], int) or row["id"] < 1
                or not isinstance(row["username"], str) or not USERNAME.fullmatch(row["username"])
                or not isinstance(row["salt"], bytes) or len(row["salt"]) != 32
                or not isinstance(row["password"], bytes) or len(row["password"]) != 32
                or not isinstance(row["version"], int) or row["version"] < 1):
            raise ValueError()
    return version


def validate_auth_database(path, *, allow_legacy=False):
    """Validate an existing auth database read-only, including backup copies."""
    path = _safe_auth_path(path)
    try:
        with closing(sqlite3.connect(path.as_uri() + "?mode=ro", uri=True, timeout=10)) as db:
            _validate_database(db, allow_legacy=allow_legacy)
    except (sqlite3.Error, ValueError, IndexError, TypeError):
        raise RuntimeError("Web authentication database requires manual recovery or explicit upgrade_web_auth.") from None


def _create_schema(db):
    db.execute("""CREATE TABLE account (
        id INTEGER PRIMARY KEY AUTOINCREMENT, username TEXT NOT NULL UNIQUE COLLATE BINARY,
        salt BLOB NOT NULL, password BLOB NOT NULL, version INTEGER NOT NULL CHECK(version>0),
        role TEXT NOT NULL CHECK(role IN ('admin','member')),
        enabled INTEGER NOT NULL CHECK(enabled IN (0,1)), created_at REAL NOT NULL)""")
    db.execute("""CREATE TABLE session (
        token TEXT PRIMARY KEY, account_id INTEGER NOT NULL REFERENCES account(id),
        version INTEGER NOT NULL, expires REAL NOT NULL)""")
    db.execute("CREATE INDEX session_account ON session(account_id)")
    db.execute(f"PRAGMA user_version={SCHEMA_VERSION}")


def _instance_database_path(root, database_path=None):
    root = _safe_auth_path(root).resolve()
    path = Path(database_path) if database_path is not None else root / "data/web_auth.db"
    if not path.is_absolute():
        path = root / path
    path = _safe_auth_path(path).resolve()
    if path == root or not path.is_relative_to(root):
        raise ValueError("Web authentication database must be inside project_root.")
    return path


def initialize_web_auth(root, *, database_path=None):
    """Run once by the owner; normal service startup never imports old credentials."""
    database_path = _instance_database_path(root, database_path)
    try:
        path = Path(root) / "deploy/local/gateway-owner-credentials.json"
        initial = json.loads(path.read_text(encoding="utf-8-sig"))
        username, password = initial["username"], initial["password"]
        if (not isinstance(username, str) or not USERNAME.fullmatch(username)
                or not isinstance(password, str) or not 1 <= len(password) <= 128):
            raise ValueError()
        password.encode("utf-8")  # Reject malformed Unicode before creating a database.
    except (OSError, ValueError, TypeError, KeyError):
        raise RuntimeError("Initial web credentials are missing or invalid.") from None
    salt = secrets.token_bytes(32)
    digest = password_hash(password, salt)
    path = database_path
    path.parent.mkdir(parents=True, exist_ok=True)
    # Exclusive creation: never overwrite an existing, empty or damaged database.
    descriptor = os.open(path, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600)
    os.close(descriptor)
    with closing(sqlite3.connect(path)) as db:
        with db:
            _create_schema(db)
            db.execute("INSERT INTO account VALUES (1, ?, ?, ?, 1, 'admin', 1, ?)",
                       (username, salt, digest, time.time()))


def upgrade_web_auth(root, *, database_path=None):
    """Offline, explicit migration; retain the existing owner and revoke old sessions."""
    path = _instance_database_path(root, database_path)
    validate_auth_database(path, allow_legacy=True)
    with closing(sqlite3.connect(path.as_uri() + "?mode=rw", uri=True, timeout=10)) as db:
        with db:
            pg.lock(db)
            if _validate_database(db, allow_legacy=True) == SCHEMA_VERSION:
                return False
            original = db.execute("SELECT * FROM account WHERE id=1").fetchone()
            db.execute("DROP TABLE session")
            db.execute("ALTER TABLE account RENAME TO legacy_account")
            _create_schema(db)
            db.execute("INSERT INTO account VALUES (1, ?, ?, ?, ?, 'admin', 1, ?)",
                       (original["username"], original["salt"], original["password"],
                        original["version"] + 1, time.time()))
            db.execute("DROP TABLE legacy_account")
            _validate_database(db)
    return True


def _validate_credentials(username, password, *, optional_password=False):
    if not isinstance(username, str) or not USERNAME.fullmatch(username):
        fail(400, "账号需为1–64位字母、数字、点、横线或下划线。")
    if not isinstance(password, str) or not (optional_password and password == "" or 12 <= len(password) <= 128):
        fail(400, "新密码需要12–128个字符。")
    try:
        password.encode("utf-8")
    except UnicodeError:
        fail(400, "密码包含无效的 Unicode 字符。")


def _user_summary(row):
    return {"id": row["id"], "username": row["username"], "role": row["role"],
            "enabled": bool(row["enabled"]), "created_at": row["created_at"]}


class AuthStore:
    def __init__(self, root, *, database_path=None):
        self.path = database_path if pg.postgres(database_path) else _instance_database_path(root, database_path)
        self.lock, self.attempts, self.buckets = threading.Lock(), deque(), {}
        if pg.postgres(self.path):
            return
        # Existing schema/account are mandatory: no fallback to old owner credentials.
        if not self.path.is_file():
            raise RuntimeError("Run initialize_web_auth once before starting the service.")
        validate_auth_database(self.path)
        with self.connect() as db:
            invites.install_tables(db)

    @contextmanager
    def connect(self):
        if pg.postgres(self.path):
            with self.path.store() as db:
                yield db
            return
        with closing(sqlite3.connect(self.path.as_uri() + "?mode=rw", uri=True, timeout=10)) as db:
            db.execute("PRAGMA foreign_keys=ON")
            db.row_factory = sqlite3.Row
            with db:
                yield db

    def rate_limit(self, key="default", *, limit=10):
        if pg.postgres(self.path):
            bucket = hashlib.sha256(key.encode("utf-8")).digest()
            with self.connect() as db:
                pg.lock(db)
                db.execute("DELETE FROM authn.request_limits WHERE occurred_at <= statement_timestamp()-interval '60 seconds'")
                total, local = db.execute("SELECT count(*), count(*) FILTER(WHERE bucket=?) FROM authn.request_limits",
                                          (bucket,)).fetchone()
                if total >= 120 or local >= limit:
                    fail(429, "尝试过于频繁，请一分钟后重试。")
                db.execute("INSERT INTO authn.request_limits(bucket,occurred_at) VALUES (?,clock_timestamp())", (bucket,))
            return
        now = time.monotonic()
        with self.lock:
            while self.attempts and self.attempts[0] <= now - 60:
                self.attempts.popleft()
            for bucket_key, values in list(self.buckets.items()):
                while values and values[0] <= now - 60:
                    values.popleft()
                if not values:
                    del self.buckets[bucket_key]
            # A per-identity bucket avoids one user's ordinary activity blocking
            # everyone; a bounded global ceiling still limits username rotation.
            digest = hashlib.sha256(key.encode("utf-8")).hexdigest()
            values = self.buckets.get(digest, deque())
            if len(self.attempts) >= 120 or len(values) >= limit:
                fail(429, "尝试过于频繁，请一分钟后重试。")
            self.attempts.append(now)
            values.append(now)
            self.buckets[digest] = values

    def session(self, token, db=None):
        # The prefix is part of the hashed token. A browser or probe token cannot
        # become renewable by changing a request header or prepending "desk.".
        if not isinstance(token, str) or not re.fullmatch(r"[A-Za-z0-9_-]{43}", token.removeprefix(DESKTOP_PREFIX)):
            return None
        if db is None:
            with self.connect() as connection:
                return self.session(token, connection)
        return db.execute("""SELECT a.*, s.expires AS session_expires FROM account a JOIN session s
            ON a.id=s.account_id AND a.version=s.version
            WHERE a.enabled=1 AND s.token=? AND s.expires>?""",
            (token_hash(token), time.time())).fetchone()

    @staticmethod
    def _issue_session(db, account_id, version, desktop):
        token = (DESKTOP_PREFIX if desktop else "") + secrets.token_urlsafe(32)
        ttl = DESKTOP_TTL if desktop else TTL
        now = time.time()
        db.execute("DELETE FROM session WHERE expires<=?", (now,))
        db.execute("INSERT INTO session VALUES (?, ?, ?, ?)",
                   (token_hash(token), account_id, version, now + ttl))
        return token

    def login(self, username, password, *, desktop=False, activation=False):
        with self.connect() as db:
            row = db.execute("SELECT * FROM account WHERE username=?", (username,)).fetchone()
        # Unknown usernames still pay the password derivation cost.
        digest = password_hash(password, row["salt"] if row else b"\x00" * 32)
        valid = hmac.compare_digest(digest, row["password"] if row else b"\x00" * 32)
        if not valid or row is None or (not row["enabled"] and not activation):
            fail(401, "账号或密码不正确。")
        with self.connect() as db:
            pg.lock(db)
            live = db.execute("SELECT version, enabled FROM account WHERE id=?", (row["id"],)).fetchone()
            if live is None or live["version"] != row["version"]:
                fail(401, "账号或密码不正确。")
            if not live["enabled"]:
                return invites.issue_ticket(db, row)
            return self._issue_session(db, row["id"], live["version"], desktop)

    def login_by_sms(self, complete_sms, *, desktop=False):
        with self.connect() as db:
            pg.lock(db)
            account_id, version = complete_sms(db)
            return self._issue_session(db, account_id, version, desktop)

    def touch_desktop(self, token):
        if not token.startswith(DESKTOP_PREFIX):
            return False
        with self.connect() as db:
            # Revalidate under the write lock so a concurrent logout, password
            # change or account suspension cannot be undone by a late click.
            pg.lock(db)
            if self.session(token, db) is None:
                return False
            now = time.time()
            return db.execute("UPDATE session SET expires=? WHERE token=? AND expires>?",
                              (now + DESKTOP_TTL, token_hash(token), now)).rowcount == 1

    def change(self, token, username, current, new_password):
        _validate_credentials(username, new_password, optional_password=True)
        row = self.session(token)
        if row is None:
            fail(401, "请重新登录。")
        if not hmac.compare_digest(password_hash(current, row["salt"]), row["password"]):
            fail(401, "当前密码不正确。")
        salt = secrets.token_bytes(32) if new_password else row["salt"]
        digest = password_hash(new_password, salt) if new_password else row["password"]
        with self.connect() as db:
            pg.lock(db)
            live = self.session(token, db)
            if live is None or live["version"] != row["version"]:
                fail(401, "请重新登录。")
            invites.check_name(db, username)
            try:
                db.execute("""UPDATE account SET username=?, salt=?, password=?,
                              version=version+1 WHERE id=?""", (username, salt, digest, row["id"]))
            except pg.INTEGRITY_ERRORS as exc:
                if not pg.unique_violation(exc, "uq_account_1", "account.username"):
                    raise
                fail(409, "用户名已存在，请换一个用户名。")
            db.execute("DELETE FROM session WHERE account_id=?", (row["id"],))

    def require_admin(self, token, db=None, *, current_password=None):
        row = self.session(token, db)
        if row is None:
            fail(401, "请重新登录。")
        if row["role"] != "admin":
            fail(403, "此操作仅限管理员。")
        if current_password is not None and not hmac.compare_digest(
                password_hash(current_password, row["salt"]), row["password"]):
            fail(401, "管理员当前密码不正确。")
        return row

    def list_users(self, token):
        with self.connect() as db:
            db.execute("BEGIN")
            self.require_admin(token, db)
            return [_user_summary(row) for row in db.execute("SELECT * FROM account ORDER BY id")]

    @staticmethod
    def _insert_member(db, username, salt, digest, *, enabled=True):
        invites.check_name(db, username)
        cursor = db.execute("""INSERT INTO account
            (username,salt,password,version,role,enabled,created_at)
            VALUES (?, ?, ?, 1, 'member', ?, ?) ON CONFLICT(username) DO NOTHING""" +
            (" RETURNING id" if pg.postgres(db) else ""),
            (username, salt, digest, int(enabled), time.time()))
        if cursor.rowcount != 1:
            fail(409, "用户名已存在，请换一个用户名。")
        return cursor.fetchone()[0] if pg.postgres(db) else cursor.lastrowid

    def register(self, username, password, *, desktop=False, bind_phone=None):
        _validate_credentials(username, password)
        salt = secrets.token_bytes(32)
        digest = password_hash(password, salt)
        # 创建普通成员和首次会话一起提交。重名或会话写入失败时均回滚。
        with self.connect() as db:
            pg.lock(db)
            invites.expire(db)
            if bind_phone is None and has_sms(db):
                fail(403, "请使用支持短信验证的版本注册。")
            account_id = self._insert_member(db, username, salt, digest)
            if bind_phone is not None:
                bind_phone(db, account_id)
            return self._issue_session(db, account_id, 1, desktop)

    def create_user(self, token, username, password, current_password):
        _validate_credentials(username, password)
        salt = secrets.token_bytes(32)
        digest = password_hash(password, salt)
        with self.connect() as db:
            pg.lock(db)
            self.require_admin(token, db, current_password=current_password)
            if has_sms(db):
                fail(403, "请通过手机号邀请创建账户。")
            account_id = self._insert_member(db, username, salt, digest)
            return _user_summary(db.execute("SELECT * FROM account WHERE id=?", (account_id,)).fetchone())

    def update_user(self, token, user_id, username, new_password, enabled, current_password, expected_version=None):
        _validate_credentials(username, new_password, optional_password=True)
        if type(enabled) is not bool or type(user_id) is not int or not 1 <= user_id <= 2**63 - 1:
            fail(400, "账号状态或编号不正确。")
        salt = secrets.token_bytes(32) if new_password else None
        digest = password_hash(new_password, salt) if new_password else None
        with self.connect() as db:
            pg.lock(db)
            admin = self.require_admin(token, db, current_password=current_password)
            target = db.execute("SELECT * FROM account WHERE id=?", (user_id,)).fetchone()
            if target is None:
                fail(404, "账号不存在。")
            if target["id"] == admin["id"] or target["role"] == "admin":
                fail(403, "管理员账号不允许在成员管理中修改。")
            if expected_version is not None and expected_version != str(target["version"]):
                fail(409, "账户已变化，请刷新列表后重试。")
            if db.execute("SELECT 1 FROM account_invitation WHERE account_id=?", (user_id,)).fetchone():
                fail(409, "待激活账户不能直接启用或修改。")
            invites.check_name(db, username)
            try:
                db.execute("""UPDATE account SET username=?, salt=?, password=?, enabled=?,
                    version=version+1 WHERE id=?""",
                           (username, salt if new_password else target["salt"],
                            digest if new_password else target["password"], int(enabled), user_id))
            except pg.INTEGRITY_ERRORS as exc:
                if not pg.unique_violation(exc, "uq_account_1", "account.username"):
                    raise
                fail(409, "用户名已存在，请换一个用户名。")
            db.execute("DELETE FROM session WHERE account_id=?", (user_id,))
            if not target["enabled"] and enabled:
                db.execute("UPDATE account_handover SET notified=NULL,archived=NULL WHERE account_id=?", (user_id,))
            return _user_summary(db.execute("SELECT * FROM account WHERE id=?", (user_id,)).fetchone())

    def create_probe_session(self, ttl=60):
        """Local maintenance only; callers must logout(token) in a finally block."""
        if isinstance(ttl, bool) or not isinstance(ttl, int) or not 1 <= ttl <= 60:
            raise ValueError("Probe lifetime must be an integer from 1 to 60 seconds.")
        token = secrets.token_urlsafe(32)
        with self.connect() as db:
            pg.lock(db)
            admin = db.execute("SELECT id,version FROM account WHERE role='admin' AND enabled=1 ORDER BY id LIMIT 1").fetchone()
            if admin is None:
                fail(503, "没有可用的管理员账号。")
            db.execute("DELETE FROM session WHERE expires<=?", (time.time(),))
            db.execute("INSERT INTO session VALUES (?, ?, ?, ?)",
                       (token_hash(token), admin["id"], admin["version"], time.time() + ttl))
        return token

    def logout(self, token):
        if token:
            with self.connect() as db:
                db.execute("DELETE FROM session WHERE token=?", (token_hash(token),))


class RevokedStream(Exception):
    pass


class AuthMiddleware:
    def __init__(self, app, store, hosts, public_paths=frozenset()):
        self.app, self.store, self.hosts = app, store, hosts
        self.public_paths = public_paths

    async def __call__(self, scope, receive, send):
        if scope["type"] != "http":
            if scope["type"] == "websocket":
                await send({"type": "websocket.close", "code": 1008})
                return
            await self.app(scope, receive, send)
            return
        headers = Headers(scope=scope)
        hosts = headers.getlist("host")
        if len(hosts) != 1 or hosts[0] not in self.hosts:
            await error_response(400, "无效的访问地址。")(scope, receive, send)
            return
        host = hosts[0]
        # Device-only bridge routes have no cookie authority and enforce their
        # own Bearer token (or one-use pairing code). Keep Host validation above.
        # This prefix must not contain any account-management/browser route.
        if scope['path'].startswith(('/api/v1/tool-bridge/device/', '/api/v1/connectors/device/')):
            await self.app(scope, receive, send)
            return
        if scope["method"] not in {"GET", "HEAD", "OPTIONS"}:
            if headers.getlist("origin") != [self.hosts[host]]:
                await error_response(403, "请求来源校验失败。")(scope, receive, send)
                return
        path = scope["path"]
        site_file = (scope["method"] in {"GET", "HEAD"} and path in self.public_paths
                     and (path != "/" or is_home_request(scope)))
        public = site_file or (scope["method"], path) in {
            ("GET", "/login"), ("POST", "/api/v1/auth/login"),
            ("POST", "/api/v1/auth/login/sms/send"), ("POST", "/api/v1/auth/login/sms"),
            ("GET", "/api/v1/auth/registration"), ("POST", "/api/v1/auth/register"),
            ("POST", "/api/v1/auth/activate/sms"), ("POST", "/api/v1/auth/activate"),
            ("POST", "/api/v1/auth/register/sms")}
        request = Request(scope)
        token = request.cookies.get(COOKIE, "")
        user = None if site_file else await run_in_threadpool(self.store.session, token)
        if path.startswith("/api/v1/admin/models") and (user is None or user["role"] != "admin"):
            await error_response(403, "此操作仅限管理员。")(scope, receive, send)
            return
        if not public and user is None:
            navigate = (scope["method"] == "GET" and not path.startswith("/api/") and
                        (path in {"/", "/account", "/admin/accounts"} or "text/html" in headers.get("accept", "")))
            query = workspace_query(request.query_params) if navigate and path == "/" else ""
            login_url = "/login?" + query if query else "/login"
            response = RedirectResponse(login_url, 303) if navigate else error_response(401, "请先登录。")
            response.headers["Cache-Control"] = "no-store"
            await response(scope, receive, send)
            return
        scope.setdefault("state", {})["web_auth_username"] = user["username"] if user else ""
        scope["state"]["web_auth_user_id"] = user["id"] if user else None
        scope["state"]["web_auth_role"] = user["role"] if user else ""
        if user is not None:
            if token.startswith(DESKTOP_PREFIX):
                scope["state"]["desktop_expires"] = user["session_expires"]
            scope["state"]["web_auth_revalidate"] = lambda: self.store.session(token)
        streaming = False

        async def guarded_send(message):
            nonlocal streaming
            if message["type"] == "http.response.start":
                outgoing = MutableHeaders(scope=message)
                from great_agent.frontend_delivery import cache_control
                outgoing["Cache-Control"] = cache_control(path, message['status'])
                outgoing["X-Content-Type-Options"] = "nosniff"
                outgoing["X-Frame-Options"] = "DENY"
                outgoing["Referrer-Policy"] = "same-origin"
                streaming = outgoing.get("content-type", "").startswith("text/event-stream")
            if streaming and message["type"] == "http.response.body":
                if await run_in_threadpool(self.store.session, token) is None:
                    await send({"type": "http.response.body", "body": b"", "more_body": False})
                    raise RevokedStream()
            await send(message)

        try:
            await self.app(scope, receive, guarded_send)
        except RevokedStream:
            pass


async def read_json(request, fields, *, optional=None):
    if request.headers.get("content-type", "").split(";")[0].strip().lower() != "application/json":
        fail(415, "请使用 JSON 请求。")
    declared_size = request.headers.get("content-length")
    if declared_size is not None:
        try:
            size = int(declared_size)
            if size < 0:
                raise ValueError()
        except ValueError:
            fail(400, "请求长度不正确。")
        if size > 4096:
            fail(413, "请求内容过大。")
    data = bytearray()
    async for chunk in request.stream():
        if len(data) + len(chunk) > 4096:
            fail(413, "请求内容过大。")
        data.extend(chunk)
    try:
        payload = json.loads(data.decode("utf-8"))
    except (ValueError, UnicodeError, RecursionError):
        fail(400, "JSON 格式不正确。")
    if optional and isinstance(payload, dict):
        fields = {**fields, **{key: limit for key, limit in optional.items() if key in payload}}
    if not isinstance(payload, dict) or set(payload) != set(fields):
        fail(400, "请求字段不正确。")
    for key, limit in fields.items():
        if limit is bool:
            if type(payload[key]) is not bool:
                fail(400, "账号状态必须为布尔值。")
        elif not isinstance(payload[key], str) or len(payload[key]) > limit:
            fail(400, "请求字段长度不正确。")
    try:
        for value in payload.values():
            if isinstance(value, str):
                value.encode("utf-8")
    except UnicodeError:
        fail(400, "请求包含无效的 Unicode 字符。")
    return payload


def install_web_auth(app, project_root, *, database_path=None, local_port=8765, public_paths=frozenset(),
                     registration_enabled=False, registration_sms=None):
    if isinstance(local_port, bool) or not isinstance(local_port, int) or not 1 <= local_port <= 65535:
        raise ValueError("Local authentication port must be an integer from 1 to 65535.")
    hosts = {
        "great-assistant.com": "https://great-assistant.com",
        f"127.0.0.1:{local_port}": f"http://127.0.0.1:{local_port}",
        f"localhost:{local_port}": f"http://localhost:{local_port}",
    }
    from .account_management import install_actions, list_accounts
    if pg.postgres(database_path):
        hosts = {"great-assistant.com": "https://great-assistant.com"}
    store = AuthStore(project_root, database_path=database_path)
    sms = None
    if registration_sms is not None and registration_sms.required:
        sms = open_sms(store, project_root, registration_sms)
        if sms is None:
            registration_enabled = False
    elif registration_enabled:
        # An already enrolled instance must not silently revert to password-only sign-up.
        with store.connect() as db:
            registration_enabled = not has_sms(db)
    app.state.web_auth_store = store
    app.add_middleware(AuthMiddleware, store=store, hosts=hosts, public_paths=public_paths)

    def clear_cookie(response, request):
        response.delete_cookie(COOKIE, path="/", httponly=True, samesite="strict",
                               secure=request.headers["host"] == "great-assistant.com")
        return response

    @app.get("/login", include_in_schema=False)
    async def login_page(request: Request):
        if request.state.web_auth_username:
            query = workspace_query(request.query_params) or "workspace=research"
            return RedirectResponse("/?" + query, 303)
        return HTMLResponse(render_page("login", registration_enabled=registration_enabled,
                                        sms_required=registration_enabled and sms is not None,
                                        sms_login_enabled=sms is not None))

    @app.get("/account", include_in_schema=False)
    async def account_page(request: Request):
        return HTMLResponse(render_page("account", request.state.web_auth_username,
                                        is_admin=request.state.web_auth_role == "admin"))

    @app.get("/api/v1/auth/me", include_in_schema=False)
    async def me(request: Request):
        info = {"id": request.state.web_auth_user_id, "username": request.state.web_auth_username,
                "role": request.state.web_auth_role}
        # Restore and periodic identity checks never update the expiry.
        expires = getattr(request.state, "desktop_expires", None)
        if expires is not None:
            info["remaining_ms"] = max(0, int((expires - time.time()) * 1000))
        if info["role"] == "member":
            try:
                tasks = await run_in_threadpool(list_accounts, app, store, request.cookies.get(COOKIE, ""), self_only=True)
                if tasks:
                    info["handover"] = tasks
            except (OSError, sqlite3.Error, HTTPException):
                pass  # A failed task lookup cannot revoke a valid login.
        return info

    @app.post("/api/v1/auth/touch", include_in_schema=False)
    async def touch(request: Request):
        token = request.cookies.get(COOKIE, "")
        if request.headers.getlist("x-great-client") != ["desktop"] or not token.startswith(DESKTOP_PREFIX):
            return error_response(403, "仅限桌面会话。")
        if not await run_in_threadpool(store.touch_desktop, token):
            return error_response(401, "请重新登录。")
        return {"ok": True}

    @app.get("/admin/accounts", include_in_schema=False)
    async def admin_page(request: Request):
        from great_agent.web_auth_admin_page import render_admin_page
        try:
            admin = await run_in_threadpool(store.require_admin, request.cookies.get(COOKIE, ""))
        except HTTPException as error:
            return error_response(error.status_code, error.detail)
        return HTMLResponse(render_admin_page(admin["username"]))

    @app.get("/api/v1/auth/users", include_in_schema=False)
    async def users(request: Request):
        try:
            result = await run_in_threadpool(list_accounts, app, store, request.cookies.get(COOKIE, ""))
        except (sqlite3.Error, OSError):
            return error_response(503, "无法确认交接状态，请稍后再试。")
        except HTTPException as error:
            return error_response(error.status_code, error.detail)
        return {"users": result}

    @app.post("/api/v1/auth/users", include_in_schema=False)
    async def create_user(request: Request):
        try:
            token = request.cookies.get(COOKIE, "")
            await run_in_threadpool(store.require_admin, token)
            await run_in_threadpool(store.rate_limit, f"mutation:{request.state.web_auth_user_id}", limit=30)
            data = await read_json(request, {"username": 64, "phone": 11, "password": 128, "current_password": 128})
            uid = await run_in_threadpool(invites.invite, store, token, sms, **data)
        except SmsError as exc:
            return sms_error_response(exc)
        except HTTPException as error:
            return error_response(error.status_code, error.detail)
        except sqlite3.Error:
            return error_response(503, "暂时无法创建账户，请刷新列表核对。")
        return JSONResponse({"ok": True, "id": uid, "pending": True}, status_code=201)

    @app.patch("/api/v1/auth/users/{user_id}", include_in_schema=False)
    async def update_user(user_id: int, request: Request):
        try:
            token = request.cookies.get(COOKIE, "")
            await run_in_threadpool(store.require_admin, token)
            await run_in_threadpool(store.rate_limit, f"mutation:{request.state.web_auth_user_id}", limit=30)
            data = await read_json(request, {"username": 64, "new_password": 128,
                                             "enabled": bool, "current_password": 128},
                                   optional={"expected_version": 20})
            result = await run_in_threadpool(store.update_user, token, user_id, data["username"],
                                            data["new_password"], data["enabled"], data["current_password"],
                                            data.get("expected_version"))
        except HTTPException as error:
            return error_response(error.status_code, error.detail)
        return {"ok": True, "user": result}

    def session_response(request, token, *, status=200):
        response = JSONResponse({"ok": True}, status_code=status)
        response.set_cookie(COOKIE, token, max_age=DESKTOP_TTL if token.startswith(DESKTOP_PREFIX) else TTL,
                            path="/", httponly=True, samesite="strict",
                            secure=request.headers["host"] == "great-assistant.com")
        return response

    install_actions(app, store, sms, session_response)

    @app.get("/api/v1/auth/registration", include_in_schema=False)
    async def registration():
        if sms is not None:
            # Older clients only know the password-only "enabled" flag.
            if registration_enabled:
                return {"enabled": False, "sms_enabled": True, "sms_login_enabled": True}
            return {"enabled": False, "sms_login_enabled": True}
        return {"enabled": registration_enabled}

    @app.post("/api/v1/auth/register/sms", include_in_schema=False)
    async def send_registration_sms(request: Request):
        if not registration_enabled or sms is None or request.state.web_auth_user_id is not None:
            return error_response(403, "当前无法发送注册短信。")
        try:
            await run_in_threadpool(store.rate_limit, "registration-sms", limit=10)
            data = await read_json(request, {"phone": 11, "consent": bool})
            if not data["consent"]:
                fail(400, "请先确认手机号的使用说明。")
            # Use the ASGI server's trusted peer resolution, never arbitrary forwarded headers.
            source = request.client.host if request.client else "unknown"
            reference = await run_in_threadpool(sms.send, data["phone"], source)
            return {"ok": True, "sms_id": reference}
        except SmsError as error:
            return sms_error_response(error)
        except HTTPException as error:
            return error_response(error.status_code, error.detail)
        except sqlite3.Error:
            return error_response(503, "短信验证暂时不可用，请稍后再试。")

    @app.post("/api/v1/auth/register", include_in_schema=False)
    async def register(request: Request):
        if not registration_enabled:
            return error_response(403, "当前服务未开放注册。")
        if request.state.web_auth_user_id is not None:
            return error_response(403, "请先退出当前账号。")
        try:
            # 共享反向代理下限制整个实例的注册成本，切换用户名也不增加额度。
            await run_in_threadpool(store.rate_limit, "registration", limit=10)
            fields = {"username": 64, "password": 128}
            if sms is not None:
                fields.update(phone=11, sms_id=32, code=6)
            data = await read_json(request, fields)
            desktop = request.headers.getlist("x-great-client") == ["desktop"]
            bind_phone = None
            if sms is not None:
                _validate_credentials(data["username"], data["password"])
                bind_phone = await run_in_threadpool(sms.verify, data["username"], data["phone"],
                                                     data["sms_id"], data["code"])
            token = await run_in_threadpool(store.register, data["username"], data["password"],
                                            desktop=desktop, bind_phone=bind_phone)
        except SmsError as error:
            return sms_error_response(error)
        except HTTPException as error:
            if error.status_code == 409:
                return error_response(409, "该账号不可用，请换一个账号。")
            return error_response(error.status_code, error.detail)
        except sqlite3.Error:
            return error_response(503, "暂时无法注册，请稍后再试。")
        return session_response(request, token, status=201)

    @app.post("/api/v1/auth/login/sms/send", include_in_schema=False)
    async def send_login_sms(request: Request):
        if sms is None or request.state.web_auth_user_id is not None:
            return error_response(403, "当前无法发送登录短信。")
        try:
            source = request.client.host if request.client else "unknown"
            await run_in_threadpool(store.rate_limit, "login-sms-send", limit=10)
            await run_in_threadpool(store.rate_limit, "login-sms-send:" + source, limit=10)
            data = await read_json(request, {"phone": 11, "consent": bool})
            if data["consent"] is not True:
                fail(400, "请先确认手机号的使用说明。")
            reference = await run_in_threadpool(sms.send_login, data["phone"], source)
            return {"ok": True, "sms_id": reference}
        except SmsError as error:
            return sms_error_response(error)
        except HTTPException as error:
            return error_response(error.status_code, error.detail)
        except sqlite3.Error:
            return error_response(503, "短信验证暂时不可用，请稍后再试。")

    @app.post("/api/v1/auth/login/sms", include_in_schema=False)
    async def login_sms(request: Request):
        if sms is None or request.state.web_auth_user_id is not None:
            return error_response(403, "当前无法使用短信登录。")
        try:
            data = await read_json(request, {"phone": 11, "sms_id": 32, "code": 6})
            await run_in_threadpool(store.rate_limit, "login-sms:" + data["phone"], limit=10)
            desktop = request.headers.getlist("x-great-client") == ["desktop"]
            complete = await run_in_threadpool(sms.verify_login, data["phone"], data["sms_id"], data["code"])
            token = await run_in_threadpool(store.login_by_sms, complete, desktop=desktop)
        except SmsError as error:
            return sms_error_response(error)
        except HTTPException as error:
            return error_response(error.status_code, error.detail)
        except sqlite3.Error:
            return error_response(503, "短信验证暂时不可用，请稍后再试。")
        return session_response(request, token)

    @app.post("/api/v1/auth/login", include_in_schema=False)
    async def login(request: Request):
        try:
            data = await read_json(request, {"username": 64, "password": 128})
            await run_in_threadpool(store.rate_limit, "login:" + data["username"])
            desktop = request.headers.getlist("x-great-client") == ["desktop"]
            token = await run_in_threadpool(store.login, data["username"], data["password"], desktop=desktop,
                                            activation=sms is not None)
            if isinstance(token, dict):
                return JSONResponse(token, status_code=202)
        except HTTPException as error:
            return error_response(error.status_code, error.detail)
        return session_response(request, token)

    @app.post("/api/v1/auth/account", include_in_schema=False)
    async def account(request: Request):
        try:
            await run_in_threadpool(store.rate_limit, f"mutation:{request.state.web_auth_user_id}", limit=30)
            data = await read_json(request, {"username": 64, "current_password": 128,
                                             "new_password": 128})
            if not USERNAME.fullmatch(data["username"]):
                fail(400, "账号需为1–64位字母、数字、点、横线或下划线。")
            if data["new_password"] and len(data["new_password"]) < 12:
                fail(400, "新密码至少需要12个字符。")
            if request.state.web_auth_role == "admin" and data["new_password"]:
                fail(403, "管理员密码仅允许在服务主机本地维护。")
            await run_in_threadpool(store.change, request.cookies.get(COOKIE, ""),
                                   data["username"], data["current_password"], data["new_password"])
        except HTTPException as error:
            return error_response(error.status_code, error.detail)
        return clear_cookie(JSONResponse({"ok": True}), request)

    @app.post("/api/v1/auth/logout", include_in_schema=False)
    async def logout(request: Request):
        await run_in_threadpool(store.logout, request.cookies.get(COOKIE, ""))
        return clear_cookie(RedirectResponse("/login", 303), request)
