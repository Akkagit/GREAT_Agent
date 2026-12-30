"""Durable, fenced outbound jobs. No transport or local filesystem authority is inferred."""
from __future__ import annotations
from great_agent.pg import runtime as pg

from contextlib import contextmanager
from datetime import datetime, timezone
import hmac
import base64
import json
from pathlib import Path
import re
import secrets
import sqlite3
import time
from uuid import UUID, uuid4

from .models import CATALOG, TOOLS, ConnectorError, Scope, digest, encoded, validate_arguments

ACTIVE = ("queued", "leased", "running")
MAX_PDF = 50 * 1024 * 1024
MAX_RESULT = 4 * 1024 * 1024
SCHEMA = """
CREATE TABLE IF NOT EXISTS connector_schema_version (version INTEGER PRIMARY KEY);
INSERT OR IGNORE INTO connector_schema_version VALUES (1);
CREATE TABLE IF NOT EXISTS connector_authorizations (
 request_id TEXT PRIMARY KEY,device_code_hash TEXT UNIQUE NOT NULL,user_code_hash TEXT UNIQUE NOT NULL,
 token_commitment TEXT NOT NULL,installation_id TEXT NOT NULL,name TEXT NOT NULL,platform TEXT NOT NULL,
 version TEXT NOT NULL,owner TEXT,account_label TEXT,status TEXT NOT NULL,expires REAL NOT NULL,device_id TEXT,launch_request_id TEXT);
CREATE TABLE IF NOT EXISTS connector_authorization_views (request_id TEXT NOT NULL,owner TEXT NOT NULL,PRIMARY KEY(request_id,owner));
CREATE TABLE IF NOT EXISTS connector_requests (id TEXT PRIMARY KEY,owner TEXT NOT NULL,expires REAL NOT NULL,authorization_id TEXT);
CREATE TABLE IF NOT EXISTS connector_launch_receipts (request_id TEXT PRIMARY KEY,device_id TEXT NOT NULL,boot_id TEXT NOT NULL,created_at REAL NOT NULL);
CREATE TABLE IF NOT EXISTS connector_runtime (device_id TEXT PRIMARY KEY,build_id TEXT,boot_id TEXT,observed_at REAL NOT NULL);
CREATE TABLE IF NOT EXISTS connector_service_runtime (instance_id TEXT PRIMARY KEY,provider_version TEXT,policy_digest TEXT,catalog_digest TEXT);
CREATE TABLE IF NOT EXISTS connector_rate_limits (bucket TEXT PRIMARY KEY,count INTEGER NOT NULL,expires REAL NOT NULL);
CREATE TABLE IF NOT EXISTS connector_devices (
 device_id TEXT PRIMARY KEY,owner TEXT NOT NULL,installation_id TEXT NOT NULL,token_hash TEXT UNIQUE NOT NULL,
 name TEXT NOT NULL,platform TEXT NOT NULL,version TEXT NOT NULL,status TEXT NOT NULL,last_seen REAL NOT NULL);
CREATE TABLE IF NOT EXISTS service_instances (
 id TEXT PRIMARY KEY,owner TEXT NOT NULL,device_id TEXT NOT NULL,provider_id TEXT NOT NULL,name TEXT NOT NULL,
 scope TEXT NOT NULL,enabled INTEGER NOT NULL,status TEXT NOT NULL,health TEXT NOT NULL,error_code TEXT,
 checked_at REAL,legacy_connection_id TEXT UNIQUE NOT NULL,source_id TEXT UNIQUE NOT NULL,
 request_id TEXT,request_digest TEXT,UNIQUE(owner,request_id));
CREATE TABLE IF NOT EXISTS service_grants (
 instance_id TEXT PRIMARY KEY,owner TEXT NOT NULL,revision INTEGER NOT NULL,allowed_tools TEXT NOT NULL,
 scope TEXT NOT NULL,local_approval_digest TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS connector_jobs (
 job_id TEXT PRIMARY KEY,owner TEXT NOT NULL,device_id TEXT NOT NULL,service_instance_id TEXT NOT NULL,
 request_id TEXT NOT NULL,request_digest TEXT NOT NULL,kind TEXT NOT NULL,tool_name TEXT NOT NULL,
 arguments TEXT NOT NULL,grant_revision INTEGER NOT NULL,scope TEXT NOT NULL,state TEXT NOT NULL,
 attempt INTEGER NOT NULL,lease_id TEXT,lease_expires_at REAL,deadline_at REAL NOT NULL,created_at REAL NOT NULL,
 result TEXT,result_digest TEXT,error_code TEXT,finished_at REAL,UNIQUE(owner,request_id));
CREATE INDEX IF NOT EXISTS connector_queue ON connector_jobs(device_id,state,created_at);
CREATE TABLE IF NOT EXISTS connector_artifacts (
 artifact_id TEXT PRIMARY KEY,job_id TEXT NOT NULL,lease_id TEXT NOT NULL,attempt INTEGER NOT NULL,owner TEXT NOT NULL,
 sha256 TEXT NOT NULL,size_bytes INTEGER NOT NULL,filename TEXT NOT NULL,created_at REAL NOT NULL);
CREATE TABLE IF NOT EXISTS connector_migrations (
 legacy_connection_id TEXT PRIMARY KEY,owner TEXT NOT NULL,instance_id TEXT NOT NULL,created_at REAL NOT NULL,
 replacement_connection_id TEXT NOT NULL,state TEXT NOT NULL);
"""


class ConnectorRepository:
    def __init__(self, path, *, account_validator=None, clock=time.time, initialize=True):
        self.path = (path if pg.postgres(path) else Path(path))
        self.account_validator = account_validator
        self.clock = clock
        self.files = self.path.parent / "connector_staging"
        if not initialize or pg.postgres(path):
            return
        self.path.parent.mkdir(parents=True, exist_ok=True)
        # Existing tool tables remain authoritative for the legacy global switch.
        from great_agent.tools.store import ToolStore
        ToolStore(self.path)
        with self.db() as db:
            db.executescript(SCHEMA)
            from .operations import SCHEMA as OPERATION_SCHEMA
            db.executescript(OPERATION_SCHEMA)
            if [r[0] for r in db.execute("SELECT version FROM connector_schema_version")] != [1]:
                raise RuntimeError("Unsupported connector schema")

    @contextmanager
    def db(self):
        if pg.postgres(self.path):
            with self.path.store() as db:
                yield db
            return
        db = sqlite3.connect(self.path, timeout=15)
        db.row_factory = sqlite3.Row
        try:
            with db:
                yield db
        finally:
            db.close()

    def _account(self, owner):
        if self.account_validator is not None and not self.account_validator(owner):
            raise ConnectorError("ACCOUNT_DISABLED", "设备所属账号已停用或不可用。", 401)

    @staticmethod
    def _global(db):
        row = db.execute("SELECT enabled FROM tool_services WHERE id='zotero'").fetchone()
        if not row or not row[0]:
            raise ConnectorError("SERVICE_DISABLED", "Zotero 服务已被管理员停用。", 409)

    def rate_limit(self, key, limit, seconds=60):
        now = self.clock()
        bucket = digest(key)
        with self.db() as db:
            pg.lock(db)
            db.execute("DELETE FROM connector_rate_limits WHERE expires<=?", (now,))
            row = db.execute("SELECT count FROM connector_rate_limits WHERE bucket=?", (bucket,)).fetchone()
            if row and row[0] >= limit:
                raise ConnectorError("RATE_LIMITED", "请求过于频繁，请稍后重试。", 429)
            db.execute("INSERT INTO connector_rate_limits VALUES (?,1,?) ON CONFLICT(bucket) DO UPDATE SET count=connector_rate_limits.count+1", (bucket, now + seconds))

    def create_request(self, owner):
        self._account(owner)
        ident, expires = str(uuid4()), self.clock() + 600
        with self.db() as db:
            db.execute("INSERT INTO connector_requests VALUES (?,?,?,NULL)", (ident, owner, expires))
        return {"request_id": ident, "expires_at": expires, "status": "pending",
                "launch_url": "great-assistant://connector/open?request_id=" + ident}

    def request(self, owner, identifier):
        self._account(owner)
        with self.db() as db:
            row = db.execute("SELECT * FROM connector_requests WHERE id=? AND owner=?", (identifier, owner)).fetchone()
            if not row:
                raise ConnectorError("NOT_FOUND", "连接请求不存在。", 404)
            auth = db.execute("SELECT status,device_id FROM connector_authorizations WHERE request_id=?", (row["authorization_id"],)).fetchone()
            receipt = db.execute('SELECT device_id FROM connector_launch_receipts WHERE request_id=?', (identifier,)).fetchone()
            return {"request_id": identifier, "expires_at": row["expires"], "authorization_id": row["authorization_id"],
                    "device_id": receipt['device_id'] if receipt else auth["device_id"] if auth else None,
                    "status": 'completed' if receipt else auth["status"] if auth else "expired" if row["expires"] <= self.clock() else "pending"}

    def acknowledge_request(self, device, identifier, boot_id):
        with self.db() as db:
            pg.lock(db)
            self._device(db, device['device_id'], device['owner'], active=False)
            row = db.execute('SELECT * FROM connector_requests WHERE id=? AND owner=?', (identifier, device['owner'])).fetchone()
            if not row:
                raise ConnectorError('REQUEST_ACCOUNT_MISMATCH', '请使用发起连接请求的账号。', 403)
            old = db.execute('SELECT device_id FROM connector_launch_receipts WHERE request_id=?', (identifier,)).fetchone()
            if old and old['device_id'] != device['device_id']:
                raise ConnectorError('REQUEST_ALREADY_ACKNOWLEDGED', '此唤起请求已由另一台设备响应。')
            if not old:
                if row['expires'] <= self.clock():
                    raise ConnectorError('REQUEST_EXPIRED', '网页连接请求已过期，请重新打开助手。')
                if row['authorization_id']:
                    auth = db.execute('SELECT device_id FROM connector_authorizations WHERE request_id=?', (row['authorization_id'],)).fetchone()
                    if not auth or auth['device_id'] != device['device_id']:
                        raise ConnectorError('REQUEST_IN_AUTHORIZATION', '此请求正在配对，请完成原配对流程。')
                db.execute('INSERT INTO connector_launch_receipts VALUES (?,?,?,?)', (identifier, device['device_id'], boot_id, self.clock()))
        return self.request(device['owner'], identifier)

    def begin_authorization(self, *, installation_id, name, platform, version, token_commitment, launch_request_id=None, bootstrap_secret=None):
        if not re.fullmatch(r"[a-f0-9]{64}", token_commitment):
            raise ConnectorError("INVALID_COMMITMENT", "设备凭据承诺无效。", 422)
        identifier, code = str(uuid4()), secrets.token_urlsafe(32)
        alphabet = "23456789ABCDEFGHJKLMNPQRSTUVWXYZ"
        short = "".join(secrets.choice(alphabet) for _ in range(8))
        if bootstrap_secret:
            # A separate high-entropy capability makes a lost begin reply
            # recoverable. Neither the final bearer nor raw codes are stored.
            message = encoded([installation_id, token_commitment, launch_request_id]).encode()
            code = base64.urlsafe_b64encode(hmac.digest(bootstrap_secret.encode(), b'device:' + message, 'sha256')).decode().rstrip('=')
            raw = hmac.digest(bootstrap_secret.encode(), b'user:' + message, 'sha256')
            short = ''.join(alphabet[b % len(alphabet)] for b in raw[:8])
        expires = self.clock() + 600
        with self.db() as db:
            pg.lock(db)
            old = db.execute('SELECT * FROM connector_authorizations WHERE device_code_hash=?', (digest(code),)).fetchone()
            if old:
                return {'request_id': old['request_id'], 'device_code': code, 'user_code': short[:4] + '-' + short[4:],
                        'expires_at': old['expires'], 'interval': 5}
            if launch_request_id:
                launch = db.execute("SELECT * FROM connector_requests WHERE id=? AND expires>?", (launch_request_id, self.clock())).fetchone()
                acknowledged = db.execute('SELECT 1 FROM connector_launch_receipts WHERE request_id=?', (launch_request_id,)).fetchone()
                if not launch or launch["authorization_id"] or acknowledged:
                    raise ConnectorError("INVALID_REQUEST", "网页连接请求已过期或已经使用。", 409)
            if db.execute("SELECT 1 FROM connector_devices WHERE token_hash=?", (token_commitment,)).fetchone():
                raise ConnectorError("TOKEN_ALREADY_BOUND", "设备凭据已绑定，请恢复设备身份。", 409)
            db.execute("INSERT INTO connector_authorizations VALUES (?,?,?,?,?,?,?,?,NULL,NULL,'pending',?,NULL,?)",
                       (identifier, digest(code), digest(short), token_commitment, installation_id, name, platform, version, expires, launch_request_id))
            if launch_request_id:
                db.execute("UPDATE connector_requests SET authorization_id=? WHERE id=?", (identifier, launch_request_id))
        return {"request_id": identifier, "device_code": code, "user_code": short[:4] + "-" + short[4:],
                "expires_at": expires, "expires_in": 600, "interval": 5, "verification_uri": "/#connector_code=" + short[:4] + "-" + short[4:]}

    def _auth_public(self, row):
        status = row["status"]
        if status in {"pending", "approved"} and row["expires"] <= self.clock():
            status = "expired"
        return {"request_id": row["request_id"], "name": row["name"], "status": status, "expires_at": row["expires"],
                "account_label": row["account_label"], "device_id": row["device_id"]}

    def authorization_status(self, code):
        with self.db() as db:
            row = db.execute("SELECT * FROM connector_authorizations WHERE device_code_hash=?", (digest(code),)).fetchone()
            if not row:
                raise ConnectorError("INVALID_DEVICE_CODE", "设备授权请求不存在。", 401)
            return self._auth_public(row)

    def lookup_authorization(self, owner, user_code):
        self._account(owner)
        code = user_code.upper().replace("-", "").replace(" ", "")
        with self.db() as db:
            row = db.execute("SELECT * FROM connector_authorizations WHERE user_code_hash=?", (digest(code),)).fetchone()
            if not row or row["owner"] not in (None, owner):
                raise ConnectorError("INVALID_USER_CODE", "短码无效或不属于当前账号。", 404)
            db.execute("INSERT INTO connector_authorization_views(request_id,owner) VALUES (?,?) ON CONFLICT(request_id,owner) DO NOTHING", (row["request_id"], owner))
            return {**self._auth_public(row), "user_code": code[:4] + "-" + code[4:]}

    def authorization(self, owner, identifier):
        self._account(owner)
        with self.db() as db:
            row = db.execute("""SELECT a.* FROM connector_authorizations a WHERE a.request_id=? AND
                (a.owner=? OR (a.owner IS NULL AND (EXISTS(SELECT 1 FROM connector_authorization_views v WHERE v.request_id=a.request_id AND v.owner=?)
                 OR EXISTS(SELECT 1 FROM connector_requests r WHERE r.id=a.launch_request_id AND r.owner=?))))""", (identifier, owner, owner, owner)).fetchone()
            if not row:
                raise ConnectorError("NOT_FOUND", "授权请求不存在，请输入助手显示的短码。", 404)
            return self._auth_public(row)

    def approve_authorization(self, owner, identifier, label="", *, reject=False):
        self.authorization(owner, identifier)
        with self.db() as db:
            pg.lock(db)
            row = db.execute("SELECT * FROM connector_authorizations WHERE request_id=?", (identifier,)).fetchone()
            if row["owner"] not in (None, owner):
                raise ConnectorError("NOT_FOUND", "授权请求不存在。", 404)
            if row["expires"] <= self.clock():
                raise ConnectorError("AUTHORIZATION_EXPIRED", "短码已过期，请在助手重新申请。", 410)
            expected = "rejected" if reject else "approved"
            if row["status"] == expected:
                return self._auth_public(row)
            if row["status"] != "pending":
                raise ConnectorError("AUTHORIZATION_FINAL", "此授权已经处理。", 409)
            if row["launch_request_id"]:
                launch = db.execute("SELECT owner FROM connector_requests WHERE id=?", (row["launch_request_id"],)).fetchone()
                if not launch or launch[0] != owner:
                    raise ConnectorError("ACCOUNT_MISMATCH", "请使用发起连接的同一个网页账号。", 403)
            db.execute("UPDATE connector_authorizations SET owner=?,account_label=?,status=? WHERE request_id=?", (owner, label, expected, identifier))
            return self._auth_public(db.execute("SELECT * FROM connector_authorizations WHERE request_id=?", (identifier,)).fetchone())

    def activate(self, device_code, token):
        if not 40 <= len(token) <= 256:
            raise ConnectorError("INVALID_TOKEN", "设备凭据长度无效。", 422)
        with self.db() as db:
            pg.lock(db)
            row = db.execute("SELECT * FROM connector_authorizations WHERE device_code_hash=?", (digest(device_code),)).fetchone()
            if not row or not secrets.compare_digest(row["token_commitment"], digest(token)):
                raise ConnectorError("INVALID_DEVICE_CODE", "设备授权或凭据无效。", 401)
            if row["status"] == "activated":
                return self._device_public(self._device(db, row["device_id"], row["owner"], active=False))
            if row["expires"] <= self.clock():
                raise ConnectorError("AUTHORIZATION_EXPIRED", "设备授权已过期。", 410)
            if row["status"] != "approved":
                raise ConnectorError("AUTHORIZATION_PENDING" if row["status"] == "pending" else "AUTHORIZATION_REJECTED", "请先在网页确认本次设备授权。", 409)
            self._account(row["owner"])
            identifier = str(uuid4())
            # Two already approved authorizations may carry the same commitment.
            # Only a token collision is a user error; all other constraints propagate.
            result = db.execute("INSERT INTO connector_devices VALUES (?,?,?,?,?,?,?,'active',?) "
                                "ON CONFLICT(token_hash) DO NOTHING",
                                (identifier, row["owner"], row["installation_id"], digest(token),
                                 row["name"], row["platform"], row["version"], self.clock()))
            if result.rowcount != 1:
                raise ConnectorError("TOKEN_ALREADY_BOUND", "此凭据已绑定另一设备。", 409) from None
            db.execute("UPDATE connector_authorizations SET status='activated',device_id=? WHERE request_id=?", (identifier, row["request_id"]))
            return self._device_public(self._device(db, identifier, row["owner"]))

    def _device(self, db, identifier, owner=None, *, active=True):
        row = db.execute("SELECT * FROM connector_devices WHERE device_id=?", (identifier,)).fetchone()
        if not row or owner is not None and row["owner"] != owner:
            raise ConnectorError("DEVICE_NOT_FOUND", "设备不存在。", 404)
        self._account(row["owner"])
        if row["status"] == "revoked":
            raise ConnectorError("DEVICE_REVOKED", "设备授权已撤销。", 401)
        if active and row["status"] != "active":
            raise ConnectorError("DEVICE_PAUSED", "设备已暂停。", 409)
        return row

    def authenticate(self, token, *, active=True):
        if not token or len(token) > 256:
            raise ConnectorError("DEVICE_UNAUTHORIZED", "需要有效设备凭据。", 401)
        with self.db() as db:
            row = db.execute("SELECT device_id FROM connector_devices WHERE token_hash=?", (digest(token),)).fetchone()
            if not row:
                raise ConnectorError("DEVICE_UNAUTHORIZED", "设备凭据无效。", 401)
            return dict(self._device(db, row[0], active=active))

    def _device_public(self, row):
        value = {k: row[k] for k in ("device_id", "owner", "name", "platform", "version", "status", "last_seen")}
        value["online"] = row["status"] == "active" and self.clock() - row["last_seen"] < 45
        return value

    def list_devices(self, owner):
        self._account(owner)
        with self.db() as db:
            values = [self._device_public(r) for r in db.execute(f"SELECT * FROM connector_devices WHERE owner=? ORDER BY {pg.creation_order(db)}", (owner,))]
            for value in values:
                runtime = db.execute('SELECT build_id,boot_id FROM connector_runtime WHERE device_id=?', (value['device_id'],)).fetchone()
                if runtime:
                    value.update(dict(runtime))
            return values

    def update_device(self, owner, identifier, *, name=None, status=None):
        self._account(owner)
        with self.db() as db:
            pg.lock(db)
            row = db.execute("SELECT * FROM connector_devices WHERE device_id=? AND owner=?", (identifier, owner)).fetchone()
            if not row:
                raise ConnectorError("DEVICE_NOT_FOUND", "设备不存在。", 404)
            if row["status"] == "revoked" and status != "revoked":
                raise ConnectorError("DEVICE_REVOKED", "已撤销的设备需要重新绑定。", 409)
            if status not in (None, "active", "paused", "revoked"):
                raise ConnectorError("INVALID_STATE", "无效设备状态。", 422)
            db.execute("UPDATE connector_devices SET name=?,status=? WHERE device_id=?", (name or row["name"], status or row["status"], identifier))
            if status in {"paused", "revoked"}:
                db.execute("UPDATE connector_jobs SET state='cancelled',finished_at=? WHERE device_id=? AND state IN ('queued','leased','running')", (self.clock(), identifier))
            return self._device_public(db.execute("SELECT * FROM connector_devices WHERE device_id=?", (identifier,)).fetchone())

    @staticmethod
    def _scope(value):
        try:
            return Scope.model_validate(value).model_dump()
        except ValueError:
            raise ConnectorError("INVALID_SCOPE", "文献库授权范围无效。", 422) from None

    def create_service(self, owner, *, device_id, provider_id="great-zotero", name="Zotero", scope=None, request_id=None):
        self._account(owner)
        if provider_id != "great-zotero":
            raise ConnectorError("PROVIDER_NOT_ALLOWED", "此服务尚未进入可信目录。", 403)
        scope = self._scope(scope or {})
        request_digest = digest(encoded({"device_id": device_id, "provider_id": provider_id, "name": name, "scope": scope}))
        with self.db() as db:
            pg.lock(db)
            self._global(db)
            self._device(db, device_id, owner)
            if request_id:
                old = db.execute("SELECT * FROM service_instances WHERE owner=? AND request_id=?", (owner, request_id)).fetchone()
                if old:
                    if old["request_digest"] != request_digest:
                        raise ConnectorError("IDEMPOTENCY_CONFLICT", "同一请求标识不能更改服务参数。", 409)
                    return self._service_public(db, old)
            identifier, connection, source = str(uuid4()), str(uuid4()), str(uuid4())
            db.execute("INSERT INTO service_instances VALUES (?,?,?,?,?,?,1,'pending_local','pending_local',NULL,NULL,?,?,?,?)",
                       (identifier, owner, device_id, provider_id, name, encoded(scope), connection, source, request_id, request_digest))
            db.execute("INSERT INTO tool_connections VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?)",
                       (connection, owner, name, "connector", scope["library_type"], scope["library_id"], scope["collection_key"], "[]", "", 1, "pending_local", None, datetime.now(timezone.utc).isoformat()))
            return self._service_public(db, db.execute("SELECT * FROM service_instances WHERE id=?", (identifier,)).fetchone())

    def _service_public(self, db, row):
        value = dict(row)
        value["scope"] = json.loads(value["scope"])
        value["enabled"] = bool(value["enabled"])
        value.pop("request_digest", None)
        grant = db.execute("SELECT * FROM service_grants WHERE instance_id=?", (row["id"],)).fetchone()
        value.update(grant_revision=grant["revision"] if grant else 0, allowed_tools=json.loads(grant["allowed_tools"]) if grant else [])
        value['local_approval_digest'] = grant['local_approval_digest'] if grant else None
        value['provider_policy_digest'] = CATALOG['policy_digest']
        runtime = db.execute('SELECT provider_version,policy_digest,catalog_digest FROM connector_service_runtime WHERE instance_id=?', (row['id'],)).fetchone()
        if runtime:
            value['runtime'] = dict(runtime)
        return value

    def list_services(self, owner, device_id=None):
        self._account(owner)
        with self.db() as db:
            rows = db.execute("SELECT * FROM service_instances WHERE owner=?" + (" AND device_id=?" if device_id else ""), (owner, device_id) if device_id else (owner,)).fetchall()
            return [self._service_public(db, row) for row in rows]

    def service(self, owner, identifier):
        self._account(owner)
        with self.db() as db:
            row = db.execute("SELECT * FROM service_instances WHERE id=? AND owner=?", (identifier, owner)).fetchone()
            if not row:
                raise ConnectorError("SERVICE_NOT_FOUND", "服务实例不存在。", 404)
            return self._service_public(db, row)

    def service_by_connection(self, connection_id, owner):
        self._account(owner)
        with self.db() as db:
            row = db.execute("SELECT * FROM service_instances WHERE legacy_connection_id=? AND owner=?", (connection_id, owner)).fetchone()
            if not row:
                raise ConnectorError("SERVICE_NOT_FOUND", "来源不存在。", 404)
            return self._service_public(db, row)

    def approve_service(self, device, identifier, *, scope, allowed_tools, local_approval_digest):
        scope = self._scope(scope)
        if not allowed_tools or set(allowed_tools) - TOOLS.keys() or not re.fullmatch(r"[a-f0-9]{64}", local_approval_digest):
            raise ConnectorError("INVALID_GRANT", "本机授权无效。", 422)
        with self.db() as db:
            pg.lock(db)
            self._device(db, device["device_id"], device["owner"])
            self._global(db)
            row = db.execute("SELECT * FROM service_instances WHERE id=? AND device_id=? AND owner=?", (identifier, device["device_id"], device["owner"])).fetchone()
            if not row:
                raise ConnectorError("SERVICE_NOT_FOUND", "服务实例不存在。", 404)
            if json.loads(row["scope"]) != scope:
                raise ConnectorError("SCOPE_MISMATCH", "本机批准范围与网页选择不一致。", 403)
            grant = db.execute("SELECT * FROM service_grants WHERE instance_id=?", (identifier,)).fetchone()
            tools_json = encoded(sorted(set(allowed_tools)))
            if grant and grant["allowed_tools"] == tools_json and grant["local_approval_digest"] == local_approval_digest:
                return self._service_public(db, row)
            revision = grant["revision"] + 1 if grant else 1
            db.execute("INSERT INTO service_grants(instance_id,owner,revision,allowed_tools,scope,local_approval_digest) VALUES (?,?,?,?,?,?) ON CONFLICT(instance_id) DO UPDATE SET owner=excluded.owner,revision=excluded.revision,allowed_tools=excluded.allowed_tools,scope=excluded.scope,local_approval_digest=excluded.local_approval_digest", (identifier, device["owner"], revision, tools_json, encoded(scope), local_approval_digest))
            db.execute("UPDATE service_instances SET status='ready' WHERE id=?", (identifier,))
            db.execute("UPDATE tool_connections SET status='connected' WHERE id=?", (row["legacy_connection_id"],))
            db.execute("UPDATE connector_jobs SET state='cancelled',finished_at=? WHERE service_instance_id=? AND state IN ('queued','leased','running')", (self.clock(), identifier))
            return self._service_public(db, db.execute("SELECT * FROM service_instances WHERE id=?", (identifier,)).fetchone())

    def set_service_enabled(self, owner, identifier, enabled):
        self.service(owner, identifier)
        with self.db() as db:
            pg.lock(db)
            db.execute("UPDATE service_instances SET enabled=? WHERE id=? AND owner=?", (int(enabled), identifier, owner))
            db.execute("UPDATE tool_connections SET enabled=? WHERE id=(SELECT legacy_connection_id FROM service_instances WHERE id=?)", (int(enabled), identifier))
            if not enabled:
                db.execute("UPDATE connector_jobs SET state='cancelled',finished_at=? WHERE service_instance_id=? AND state IN ('queued','leased','running')", (self.clock(), identifier))
        return self.service(owner, identifier)

    def heartbeat(self, device, services=(), *, version=None, build_id=None, boot_id=None):
        with self.db() as db:
            pg.lock(db)
            current = self._device(db, device["device_id"], device["owner"], active=False)
            db.execute("UPDATE connector_devices SET last_seen=? WHERE device_id=?", (self.clock(), current["device_id"]))
            if version:
                db.execute('UPDATE connector_devices SET version=? WHERE device_id=?', (version, current['device_id']))
            if build_id or boot_id:
                db.execute('INSERT INTO connector_runtime(device_id,build_id,boot_id,observed_at) VALUES (?,?,?,?) ON CONFLICT(device_id) DO UPDATE SET build_id=excluded.build_id,boot_id=excluded.boot_id,observed_at=excluded.observed_at', (current['device_id'], build_id, boot_id, self.clock()))
            for health in services:
                if health.get('policy_digest'):
                    instance = db.execute('SELECT id FROM service_instances WHERE id=? AND device_id=? AND owner=?',
                        (health['id'], current['device_id'], current['owner'])).fetchone()
                    if instance:
                        db.execute('INSERT INTO connector_service_runtime(instance_id,provider_version,policy_digest,catalog_digest) VALUES (?,?,?,?) ON CONFLICT(instance_id) DO UPDATE SET provider_version=excluded.provider_version,policy_digest=excluded.policy_digest,catalog_digest=excluded.catalog_digest',
                            (health['id'], health.get('provider_version'), health['policy_digest'], health.get('catalog_digest')))
                    if health['policy_digest'] != CATALOG['policy_digest']:
                        health = {**health, 'status': 'error', 'error_code': 'PROVIDER_POLICY_MISMATCH'}
                db.execute("UPDATE service_instances SET health=?,error_code=?,checked_at=? WHERE id=? AND device_id=? AND owner=?",
                           (health["status"], health.get("error_code"), self.clock(), health["id"], current["device_id"], current["owner"]))
            cancelled = [r[0] for r in db.execute("SELECT job_id FROM connector_jobs WHERE device_id=? AND state IN ('cancelled','expired') AND finished_at>?", (current["device_id"], self.clock() - 86400))]
        return {"device": {**self._device_public(current), "last_seen": self.clock(), 'version': version or current['version']}, "services": self.list_services(current["owner"], current["device_id"]), "cancelled_job_ids": cancelled}

    def _authorized_service(self, db, owner, identifier, *, revision=None):
        self._account(owner)
        self._global(db)
        row = db.execute("SELECT * FROM service_instances WHERE id=? AND owner=?", (identifier, owner)).fetchone()
        if not row:
            raise ConnectorError("SERVICE_NOT_FOUND", "服务实例不存在。", 404)
        self._device(db, row["device_id"], owner)
        connection = db.execute("SELECT enabled FROM tool_connections WHERE id=? AND owner=?", (row["legacy_connection_id"], owner)).fetchone()
        if not row["enabled"] or not connection or not connection[0]:
            raise ConnectorError("SERVICE_DISABLED", "服务实例已停用。", 409)
        grant = db.execute("SELECT * FROM service_grants WHERE instance_id=? AND owner=?", (identifier, owner)).fetchone()
        if not grant or revision is not None and grant["revision"] != revision:
            raise ConnectorError("GRANT_REQUIRED", "本机服务需要重新批准授权。", 403)
        runtime = db.execute('SELECT policy_digest FROM connector_service_runtime WHERE instance_id=?', (identifier,)).fetchone()
        if runtime and runtime[0] != CATALOG['policy_digest']:
            raise ConnectorError('PROVIDER_POLICY_MISMATCH', '设备服务版本与后台不兼容，请更新助手。', 409)
        return row, grant

    def enqueue(self, owner, service_id, tool_name, arguments, request_id):
        validate_arguments(tool_name, arguments)
        with self.db() as db:
            pg.lock(db)
            service, grant = self._authorized_service(db, owner, service_id)
            if tool_name not in json.loads(grant["allowed_tools"]):
                raise ConnectorError("TOOL_NOT_ALLOWED", "此工具未获本机批准。", 403)
            scope = json.loads(grant["scope"])
            # Requested collection may narrow an unscoped grant, never widen it.
            if scope["collection_key"] and any(arguments.get(k) not in (None, "", scope["collection_key"]) for k in ("collection", "collection_key")):
                raise ConnectorError("SCOPE_MISMATCH", "请求超出获准分类。", 403)
            payload = {"device_id": service["device_id"], "service": service_id, "kind": "mcp.tool.call", "tool_name": tool_name,
                       "arguments": arguments, "grant_revision": grant["revision"], "scope": scope}
            request_digest = digest(encoded(payload))
            old = db.execute("SELECT * FROM connector_jobs WHERE owner=? AND request_id=?", (owner, request_id)).fetchone()
            if old:
                if old["request_digest"] != request_digest:
                    raise ConnectorError("IDEMPOTENCY_CONFLICT", "同一请求标识不能改变调用内容。", 409)
                return self._job_public(old)
            self._expire(db)
            pending = db.execute("SELECT COUNT(*) FROM connector_jobs WHERE device_id=? AND state='queued'", (service["device_id"],)).fetchone()[0]
            if pending >= 8:
                raise ConnectorError("DEVICE_BUSY", "设备等待队列已满，请稍后重试。", 429)
            identifier, now = str(uuid4()), self.clock()
            db.execute("""INSERT INTO connector_jobs(job_id,owner,device_id,service_instance_id,request_id,request_digest,kind,tool_name,
                arguments,grant_revision,scope,state,attempt,deadline_at,created_at) VALUES (?,?,?,?,?,?,?,?,?,?,?,'queued',0,?,?)""",
                       (identifier, owner, service["device_id"], service_id, request_id, request_digest, "mcp.tool.call", tool_name,
                        encoded(arguments), grant["revision"], encoded(scope), now + (300 if tool_name == "zotero_prepare_attachment" else 90), now))
            return self._job_public(db.execute("SELECT * FROM connector_jobs WHERE job_id=?", (identifier,)).fetchone())

    def _expire(self, db):
        now = self.clock()
        db.execute("UPDATE connector_jobs SET state='expired',finished_at=? WHERE state IN ('queued','leased','running') AND deadline_at<=?", (now, now))
        db.execute("UPDATE connector_jobs SET state='expired',finished_at=? WHERE state IN ('leased','running') AND lease_expires_at<=? AND attempt>=2", (now, now))
        db.execute("UPDATE connector_jobs SET state='queued' WHERE state IN ('leased','running') AND lease_expires_at<=? AND attempt<2", (now,))

    def claim(self, device):
        # Idle long polls must not compete for the database's write lock.
        with self.db() as db:
            self._device(db, device['device_id'], device['owner'])
            self._global(db)
            available = db.execute("""SELECT 1 FROM connector_jobs WHERE device_id=? AND
                (state='queued' OR (state IN ('leased','running') AND lease_expires_at<=?)) LIMIT 1""",
                (device['device_id'], self.clock())).fetchone()
            if not available:
                return None
        with self.db() as db:
            pg.lock(db)
            self._device(db, device["device_id"], device["owner"])
            self._global(db)
            self._expire(db)
            active = db.execute("SELECT COUNT(*) FROM connector_jobs WHERE device_id=? AND state IN ('leased','running')", (device["device_id"],)).fetchone()[0]
            if active >= 2:
                return None
            rows = db.execute(f"""SELECT * FROM connector_jobs j WHERE device_id=? AND owner=? AND state='queued' AND NOT EXISTS
                (SELECT 1 FROM connector_jobs a WHERE a.service_instance_id=j.service_instance_id AND a.state IN ('leased','running')) ORDER BY created_at,{pg.creation_order(db)}""", (device["device_id"], device["owner"])).fetchall()
            for row in rows:
                try:
                    self._authorized_service(db, row["owner"], row["service_instance_id"], revision=row["grant_revision"])
                except ConnectorError:
                    db.execute("UPDATE connector_jobs SET state='cancelled',finished_at=? WHERE job_id=?", (self.clock(), row["job_id"]))
                    continue
                lease = secrets.token_urlsafe(32)
                db.execute("UPDATE connector_jobs SET state='leased',attempt=attempt+1,lease_id=?,lease_expires_at=? WHERE job_id=?",
                           (lease, min(self.clock() + 45, row["deadline_at"]), row["job_id"]))
                fresh = db.execute("SELECT * FROM connector_jobs WHERE job_id=?", (row["job_id"],)).fetchone()
                return {**self._job_public(fresh, device=True), "protocol": "great-device/1"}
        return None

    @staticmethod
    def _job_public(row, device=False):
        value = dict(row)
        for name in ("arguments", "scope", "result"):
            value[name] = json.loads(value[name]) if value[name] is not None else None
        value["id"] = value["job_id"]
        if not device:
            value.pop("lease_id", None)
        value.pop("request_digest", None)
        return value

    def job(self, owner, identifier):
        self._account(owner)
        with self.db() as db:
            self._expire(db)
            row = db.execute("SELECT * FROM connector_jobs WHERE job_id=? AND owner=?", (identifier, owner)).fetchone()
            if not row:
                raise ConnectorError("JOB_NOT_FOUND", "任务不存在。", 404)
            self._authorized_service(db, owner, row["service_instance_id"], revision=row["grant_revision"])
            return self._job_public(row)

    def _lease(self, db, device, identifier, lease_id, attempt, *, completed=False):
        self._device(db, device["device_id"], device["owner"])
        row = db.execute("SELECT * FROM connector_jobs WHERE job_id=? AND device_id=? AND owner=?", (identifier, device["device_id"], device["owner"])).fetchone()
        if not row:
            raise ConnectorError("JOB_NOT_FOUND", "任务不存在。", 404)
        self._authorized_service(db, row["owner"], row["service_instance_id"], revision=row["grant_revision"])
        if row["lease_id"] != lease_id or row["attempt"] != attempt:
            raise ConnectorError("STALE_LEASE", "任务租约已被替换。", 409)
        if completed and row["state"] in {"succeeded", "failed"}:
            return row
        if row["state"] not in {"leased", "running"} or row["deadline_at"] <= self.clock() or row["lease_expires_at"] <= self.clock():
            raise ConnectorError("STALE_LEASE", "任务已取消、超时或租约失效。", 409)
        return row

    def renew(self, device, identifier, lease_id, attempt, *, started=False):
        with self.db() as db:
            pg.lock(db)
            row = self._lease(db, device, identifier, lease_id, attempt)
            expires = min(self.clock() + 45, row["deadline_at"])
            db.execute("UPDATE connector_jobs SET lease_expires_at=?,state=? WHERE job_id=?", (expires, "running" if started else row["state"], identifier))
            return {"accepted": True, "lease_expires_at": expires}

    def complete(self, device, identifier, lease_id, attempt, result, *, failed=False, error_code=None):
        if error_code is not None:
            if not isinstance(error_code, str) or not re.fullmatch(r"[A-Za-z0-9_]{1,80}", error_code):
                raise ConnectorError("INVALID_ERROR_CODE", "设备错误码格式无效。", 422)
            error_code = error_code.upper()
        if failed:
            result = None  # Never publish arbitrary device exception strings or local paths.
        try:
            payload = encoded({"result": result, "failed": bool(failed), "error_code": error_code if failed else None})
        except (ValueError, TypeError):
            raise ConnectorError("INVALID_RESULT", "任务结果必须是有效 JSON。", 422) from None
        if len(payload.encode()) > MAX_RESULT:
            raise ConnectorError("RESULT_TOO_LARGE", "任务结果超过限制。", 413)
        result_digest = digest(payload)
        with self.db() as db:
            pg.lock(db)
            row = self._lease(db, device, identifier, lease_id, attempt, completed=True)
            if row["state"] in {"succeeded", "failed"}:
                if row["result_digest"] != result_digest:
                    raise ConnectorError("RESULT_CONFLICT", "同一任务不能提交不同结果。", 409)
                return {"accepted": True, "duplicate": True}
            if not failed:
                self._validate_literature_result(row, result)
            def artifact_refs(value):
                if isinstance(value, dict):
                    if "artifact_id" in value:
                        yield value["artifact_id"]
                    for child in value.values():
                        yield from artifact_refs(child)
                elif isinstance(value, list):
                    for child in value:
                        yield from artifact_refs(child)
            for artifact in artifact_refs(result):
                receipt = db.execute("SELECT sha256,size_bytes FROM connector_artifacts WHERE artifact_id=? AND job_id=? AND lease_id=? AND attempt=? AND owner=?", (artifact, identifier, lease_id, attempt, device["owner"])).fetchone() if isinstance(artifact, str) else None
                if not receipt:
                    raise ConnectorError("INVALID_ARTIFACT", "结果引用了未上传或不属于当前租约的附件。", 409)
                if row["tool_name"] == "zotero_prepare_attachment" and (result["sha256"] != receipt["sha256"] or result["size_bytes"] != receipt["size_bytes"]):
                    raise ConnectorError("INVALID_ARTIFACT", "附件结果摘要或长度与上传内容不一致。", 409)
            count = db.execute("UPDATE connector_jobs SET state=?,result=?,result_digest=?,error_code=?,finished_at=? WHERE job_id=? AND lease_id=? AND attempt=? AND state IN ('leased','running')",
                               ("failed" if failed else "succeeded", encoded(result), result_digest, error_code if failed else None, self.clock(), identifier, lease_id, attempt)).rowcount
            if count != 1:
                raise ConnectorError("STALE_LEASE", "任务结果未被接受。", 409)
            return {"accepted": True, "duplicate": False}

    @staticmethod
    def _validate_literature_result(row, result):
        """The first-party capability is a typed contract, including the instance binding."""
        from .providers import Page
        invalid = ConnectorError("INVALID_LITERATURE_RESULT", "文献服务结果结构或来源标识无效。", 422)
        if not isinstance(result, dict):
            raise invalid
        tool = row["tool_name"]
        paged = {"zotero_list_collections", "zotero_list_items", "zotero_list_attachments", "zotero_list_notes"}
        if tool in paged:
            try:
                Page.model_validate(result, strict=True)
            except ValueError:
                raise invalid from None
        if tool in paged or tool in {"zotero_health", "zotero_list_libraries", "zotero_get_item", "zotero_prepare_attachment"}:
            if result.get("source_instance_id") != row["service_instance_id"]:
                raise invalid
        if tool == "zotero_health":
            if (result.get("schema_version") != "great.literature/1" or result.get("status") != "connected"
                    or result.get("read_only") is not True or not isinstance(result.get("server_id"), str)
                    or result.get("scope") != json.loads(row["scope"])):
                raise invalid
        elif tool == "zotero_prepare_attachment":
            arguments = json.loads(row["arguments"])
            filename = result.get("filename")
            if (not isinstance(result.get("sha256"), str) or not re.fullmatch(r"[a-f0-9]{64}", result["sha256"])
                    or result.get("attachment_key") != arguments["attachment_key"]
                    or not isinstance(result.get("server_id"), str) or type(result.get("attachment_version")) is not int
                    or type(result.get("size_bytes")) is not int or not 0 < result["size_bytes"] <= MAX_PDF
                    or not isinstance(filename, str) or not filename.lower().endswith('.pdf') or len(filename) > 255
                    or any(c in filename for c in '/\\:\0')
                    or arguments.get("expected_version") is not None and result["attachment_version"] != arguments["expected_version"]
                    or arguments.get("expected_server_id") is not None and result["server_id"] != arguments["expected_server_id"]):
                raise invalid
            try:
                UUID(result["artifact_id"])
            except (KeyError, TypeError, ValueError):
                raise invalid from None

    def cancel(self, owner, identifier):
        self._account(owner)
        with self.db() as db:
            pg.lock(db)
            row = db.execute("SELECT * FROM connector_jobs WHERE job_id=? AND owner=?", (identifier, owner)).fetchone()
            if not row:
                raise ConnectorError("JOB_NOT_FOUND", "任务不存在。", 404)
            if row["state"] in ACTIVE:
                db.execute("UPDATE connector_jobs SET state='cancelled',finished_at=? WHERE job_id=?", (self.clock(), identifier))
            return {"job_id": identifier, "state": "cancelled" if row["state"] in ACTIVE else row["state"]}

    def artifact_file(self, artifact_id):
        return self.files / (str(UUID(artifact_id)) + ".pdf")

    def validate_upload(self, device, identifier, lease_id, attempt):
        with self.db() as db:
            row = self._lease(db, device, identifier, lease_id, attempt)
            if row["tool_name"] != "zotero_prepare_attachment":
                raise ConnectorError("ARTIFACT_NOT_ALLOWED", "此任务不接受附件。", 403)
            return min(MAX_PDF, json.loads(row["arguments"]).get("max_bytes", MAX_PDF))

    def publish_artifact(self, device, identifier, lease_id, attempt, artifact_id, partial, sha256, size_bytes, filename):
        if not re.fullmatch(r"[a-f0-9]{64}", sha256) or not filename.lower().endswith(".pdf") or len(filename) > 255 or any(c in filename for c in "/\\:\0"):
            raise ConnectorError("INVALID_ARTIFACT", "附件元数据无效。", 422)
        target = self.artifact_file(artifact_id)
        with self.db() as db:
            pg.lock(db)
            row = self._lease(db, device, identifier, lease_id, attempt)
            if row["tool_name"] != "zotero_prepare_attachment":
                raise ConnectorError("ARTIFACT_NOT_ALLOWED", "此任务不接受附件。", 403)
            old = db.execute("SELECT * FROM connector_artifacts WHERE artifact_id=?", (artifact_id,)).fetchone()
            if old:
                if any(old[k] != v for k, v in {"job_id": identifier, "owner": device["owner"], "sha256": sha256, "size_bytes": size_bytes}.items()):
                    raise ConnectorError("ARTIFACT_CONFLICT", "附件标识已被不同内容使用。", 409)
                # The job/grant is already fenced by _lease. Content identity
                # survives delivery attempts; only the current lease may adopt
                # it. Replacing with the newly verified bytes also repairs a
                # missing or damaged staging file after an interrupted move.
                Path(partial).replace(target)
                db.execute('UPDATE connector_artifacts SET lease_id=?,attempt=? WHERE artifact_id=?', (lease_id, attempt, artifact_id))
                return {k: old[k] for k in ("artifact_id", "sha256", "size_bytes", "filename")}
            # File is inaccessible to readers until this transaction commits its metadata.
            Path(partial).replace(target)
            db.execute("INSERT INTO connector_artifacts VALUES (?,?,?,?,?,?,?,?,?)", (artifact_id, identifier, lease_id, attempt, device["owner"], sha256, size_bytes, filename, self.clock()))
            return {"artifact_id": artifact_id, "sha256": sha256, "size_bytes": size_bytes, "filename": filename}

    def artifact(self, owner, artifact_id):
        self._account(owner)
        with self.db() as db:
            row = db.execute("SELECT a.*,j.state,j.service_instance_id,j.grant_revision,j.lease_id current_lease FROM connector_artifacts a JOIN connector_jobs j ON j.job_id=a.job_id WHERE a.artifact_id=? AND a.owner=?", (artifact_id, owner)).fetchone()
            if not row or row["state"] != "succeeded" or row["lease_id"] != row["current_lease"]:
                raise ConnectorError("ARTIFACT_NOT_FOUND", "附件不存在或任务尚未完成。", 404)
            self._authorized_service(db, owner, row["service_instance_id"], revision=row["grant_revision"])
            if not self.artifact_file(artifact_id).is_file():
                raise ConnectorError("ARTIFACT_EXPIRED", "附件预览缓存已清理，请重新读取。", 410)
            return {**dict(row), "path": self.artifact_file(artifact_id)}

    def cleanup(self):
        """Run periodically, independently of device activity. Active uploads have fresh .part mtimes."""
        with self.db() as db:
            pg.lock(db)
            self._expire(db)
            stale = db.execute("SELECT artifact_id FROM connector_artifacts WHERE job_id IN (SELECT job_id FROM connector_jobs WHERE finished_at<?)", (self.clock() - 86400,)).fetchall()
            for row in stale:
                self.artifact_file(row[0]).unlink(missing_ok=True)
                db.execute("DELETE FROM connector_artifacts WHERE artifact_id=?", (row[0],))
            db.execute("DELETE FROM connector_authorization_views WHERE request_id IN (SELECT request_id FROM connector_authorizations WHERE expires<?)", (self.clock() - 86400,))
            db.execute("DELETE FROM connector_authorizations WHERE expires<?", (self.clock() - 86400,))
            db.execute("DELETE FROM connector_requests WHERE expires<?", (self.clock() - 86400,))
            db.execute('DELETE FROM connector_launch_receipts WHERE request_id NOT IN (SELECT id FROM connector_requests)')
            db.execute("DELETE FROM connector_rate_limits WHERE expires<?", (self.clock(),))
            referenced = {r[0] + ".pdf" for r in db.execute("SELECT artifact_id FROM connector_artifacts")}
        if self.files.exists():
            for path in self.files.iterdir():
                if path.is_file() and not path.is_symlink() and path.name not in referenced and path.stat().st_mtime < self.clock() - 86400:
                    path.unlink(missing_ok=True)
        return {"artifacts_removed": len(stale)}

    def migrate_legacy(self, device, legacy_token):
        """An old token proves only its original owner and Zotero scope, never a generic grant."""
        from great_agent.tools.bridge import BridgeStore
        old = BridgeStore(self.path).device(legacy_token)
        if old["owner"] != device["owner"]:
            raise ConnectorError("ACCOUNT_MISMATCH", "旧连接与新设备必须属于同一账号。", 403)
        with self.db() as db:
            previous = db.execute("SELECT instance_id FROM connector_migrations WHERE legacy_connection_id=? AND owner=?", (old["connection_id"], device["owner"])).fetchone()
        if previous:
            service = self.service(device["owner"], previous[0])
            if service["device_id"] != device["device_id"]:
                raise ConnectorError("MIGRATION_CONFLICT", "此来源已迁移到另一设备。", 409)
            return service
        service = self.create_service(device["owner"], device_id=device["device_id"], name="Zotero（迁移）",
                                      scope={k: old[k] for k in ("library_type", "library_id", "collection_key")},
                                      request_id="migration:" + old["connection_id"])
        # Preserve the existing connection ID only after local approval; until then v1 remains the executor.
        with self.db() as db:
            db.execute("INSERT INTO connector_migrations(legacy_connection_id,owner,instance_id,created_at,replacement_connection_id,state) VALUES (?,?,?,?,?,'pending_local') ON CONFLICT(legacy_connection_id) DO NOTHING", (old["connection_id"], device["owner"], service["id"], self.clock(), service["legacy_connection_id"]))
        return {**service, "migration_legacy_connection_id": old["connection_id"], "migration_status": "pending_local"}

    def commit_migration(self, device, instance_id):
        """Switch the stable legacy connection only after a successful v2 health job."""
        with self.db() as db:
            pg.lock(db)
            instance, _ = self._authorized_service(db, device["owner"], instance_id)
            if instance["device_id"] != device["device_id"]:
                raise ConnectorError("SERVICE_NOT_FOUND", "服务实例不存在。", 404)
            migration = db.execute("SELECT * FROM connector_migrations WHERE instance_id=? AND owner=?", (instance_id, device["owner"])).fetchone()
            if not migration:
                raise ConnectorError("MIGRATION_NOT_FOUND", "没有已验证的旧来源迁移。", 404)
            if migration["state"] == "committed":
                return self._service_public(db, instance)
            health = db.execute("SELECT 1 FROM connector_jobs WHERE service_instance_id=? AND tool_name='zotero_health' AND state='succeeded' AND finished_at>? AND grant_revision=(SELECT revision FROM service_grants WHERE instance_id=?)", (instance_id, self.clock() - 300, instance_id)).fetchone()
            if not health:
                raise ConnectorError("HEALTH_CHECK_REQUIRED", "迁移前请先完成新服务连接测试。", 409)
            legacy = db.execute("SELECT * FROM tool_connections WHERE id=? AND owner=?", (migration["legacy_connection_id"], device["owner"])).fetchone()
            old_device = db.execute("SELECT revoked FROM tool_bridge_devices WHERE connection_id=? AND owner=?", (migration["legacy_connection_id"], device["owner"])).fetchone()
            if not legacy or legacy["backend"] != "bridge" or not legacy["enabled"] or not old_device or old_device[0]:
                raise ConnectorError("MIGRATION_CONFLICT", "旧来源已变更，请重新检查。", 409)
            scope = json.loads(instance["scope"])
            if any(legacy[k] != scope[k] for k in ("library_type", "library_id", "collection_key")):
                raise ConnectorError("SCOPE_MISMATCH", "旧来源范围已变更。", 409)
            # Fencing old Bearer credentials and changing dispatch are one transaction.
            db.execute("UPDATE tool_bridge_devices SET revoked=1 WHERE connection_id=? AND owner=?", (legacy["id"], device["owner"]))
            db.execute("UPDATE tool_bridge_jobs SET status='cancelled',result=NULL WHERE connection_id=? AND status IN ('queued','leased')", (legacy["id"],))
            db.execute("UPDATE tool_connections SET enabled=0 WHERE id=?", (migration["replacement_connection_id"],))
            db.execute("UPDATE tool_connections SET backend='connector',enabled=1,status='connected' WHERE id=?", (legacy["id"],))
            db.execute("UPDATE service_instances SET legacy_connection_id=? WHERE id=?", (legacy["id"], instance_id))
            db.execute("UPDATE connector_migrations SET state='committed' WHERE instance_id=?", (instance_id,))
            return self._service_public(db, db.execute("SELECT * FROM service_instances WHERE id=?", (instance_id,)).fetchone())

    def rollback_migration(self, owner, instance_id):
        self._account(owner)
        with self.db() as db:
            pg.lock(db)
            row = db.execute("SELECT * FROM connector_migrations WHERE instance_id=? AND owner=?", (instance_id, owner)).fetchone()
            if not row:
                raise ConnectorError("MIGRATION_NOT_FOUND", "迁移记录不存在。", 404)
            # Never resurrect a manually revoked new device: rollback explicitly restores only the proved v1 source.
            if row["state"] == "committed":
                db.execute("UPDATE connector_jobs SET state='cancelled',finished_at=? WHERE service_instance_id=? AND state IN ('queued','leased','running')", (self.clock(), instance_id))
                db.execute("UPDATE service_instances SET legacy_connection_id=?,enabled=0 WHERE id=?", (row["replacement_connection_id"], instance_id))
                db.execute("UPDATE tool_connections SET backend='bridge',enabled=1,status='connected' WHERE id=? AND owner=?", (row["legacy_connection_id"], owner))
                db.execute("UPDATE tool_bridge_devices SET revoked=0 WHERE connection_id=? AND owner=?", (row["legacy_connection_id"], owner))
                db.execute("UPDATE connector_migrations SET state='rolled_back' WHERE instance_id=?", (instance_id,))
            return {"instance_id": instance_id, "legacy_connection_id": row["legacy_connection_id"], "state": "rolled_back"}
