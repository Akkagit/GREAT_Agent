"""Single-use SMS challenges and shared send quotas for registration and login."""
from great_agent.pg import runtime as pg
from datetime import datetime, timedelta, timezone
import hmac
import logging
import re
import secrets
import time

from fastapi import HTTPException

from .sms_provider import Pnvs, load_credentials

LOG = logging.getLogger("uvicorn.error.great_agent.sms")
CST = timezone(timedelta(hours=8))
UNAVAILABLE = "短信验证暂时不可用，请稍后再试。"


class SmsError(HTTPException):
    """Only public messages and stable client actions belong in these errors."""
    def __init__(self, status, code, message, *, retry_after=None):
        super().__init__(status, message)
        self.code = code
        self.retry_after = retry_after


def has_sms(db):
    if pg.postgres(db):
        return db.execute("SELECT 1 FROM registration_sms WHERE id=1").fetchone() is not None
    return db.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='registration_sms'").fetchone() is not None


def open_sms(store, root, settings):
    """A missing key can close registration, but must never lock existing members out."""
    try:
        credentials = load_credentials(root)
        return RegistrationSms(store, settings, bytes.fromhex(credentials["phone_key"]), Pnvs(credentials))
    except Exception:
        # Never log SDK exceptions, request URLs, keys or phone numbers.
        LOG.error("短信验证暂停，请检查本机短信凭据、SDK、账号库及号码查重密钥。")
        return None


def _phone(value):
    if not re.fullmatch(r"1[3-9][0-9]{9}", value):
        raise HTTPException(400, "请输入 11 位中国大陆手机号。")
    return value


def _expired():
    raise SmsError(422, "SMS_EXPIRED", "验证码已失效，请重新获取。")


class RegistrationSms:
    def __init__(self, store, settings, key, provider):
        self.store, self.settings = store, settings
        self.key, self.provider = key, provider
        with store.connect() as db:
            pg.lock(db)
            if pg.postgres(db):
                self._ensure_key(db)
                return
            if not has_sms(db):
                db.execute("""CREATE TABLE registration_sms(
                    id INTEGER PRIMARY KEY CHECK(id=1), key_id BLOB NOT NULL)""")
                db.execute("INSERT INTO registration_sms VALUES(1,?)", (self._digest("key", "v1"),))
                db.execute("""CREATE TABLE registration_phone(
                    phone BLOB PRIMARY KEY NOT NULL, account_id INTEGER UNIQUE NOT NULL REFERENCES account(id),
                    verified_at INTEGER NOT NULL)""")
                db.execute("""CREATE TABLE registration_send(
                    id TEXT PRIMARY KEY NOT NULL, phone BLOB NOT NULL, source BLOB NOT NULL,
                    sent_at INTEGER NOT NULL, attempts INTEGER NOT NULL DEFAULT 0, state TEXT NOT NULL,
                    purpose TEXT NOT NULL DEFAULT 'register')""")
            self._ensure_key(db)
            db.execute("SELECT phone, account_id, verified_at FROM registration_phone LIMIT 0")
            if not any(row["name"] == "purpose" for row in db.execute("PRAGMA table_info(registration_send)")):
                db.execute("ALTER TABLE registration_send ADD COLUMN purpose TEXT NOT NULL DEFAULT 'register'")
            db.execute("SELECT id, phone, source, sent_at, attempts, state, purpose FROM registration_send LIMIT 0")

    def _digest(self, domain, value):
        return hmac.digest(self.key, (domain + ":" + value).encode(), "sha256")

    def phone_digest(self, phone):
        return self._digest("phone", "+86" + _phone(phone))

    def _ensure_key(self, db):
        row = db.execute("SELECT key_id FROM registration_sms WHERE id=1").fetchone()
        if not row or not hmac.compare_digest(row[0], self._digest("key", "v1")):
            raise SmsError(503, "SMS_UNAVAILABLE", UNAVAILABLE)

    @staticmethod
    def _login_account(db, digest):
        row = db.execute("""SELECT a.id, a.enabled, a.version FROM registration_phone p
                            JOIN account a ON a.id=p.account_id WHERE p.phone=?""", (digest,)).fetchone()
        if not row:
            raise SmsError(404, "PHONE_NOT_BOUND", "该手机号未绑定账号，请先注册或使用账号密码登录。")
        if not row["enabled"]:
            raise SmsError(403, "ACCOUNT_DISABLED", "该手机号绑定的账号已停用，请联系管理员。")
        return row

    def _reserve(self, phone, source, *, purpose="register", ticket=None):
        # Count attempts before contacting PNVS. A timeout may still have sent a billable message.
        with self.store.connect() as db:
            pg.lock(db, gate="sms")
            self._ensure_key(db)
            if pg.postgres(db) and db.execute(
                    "SELECT 1 FROM registration_send WHERE phone=? AND state IN ('unknown','sending')", (phone,)).fetchone():
                raise SmsError(503, "SMS_UNCONFIRMED", UNAVAILABLE)
            if purpose == "login":
                self._login_account(db, phone)
            if purpose in {"register", "activate"}:
                from .account_invitations import expire, invitation_for
                expire(db)
                if purpose == "activate":
                    invitation = invitation_for(db, ticket, phone)
                elif db.execute("SELECT 1 FROM account_invitation WHERE phone=?", (phone,)).fetchone():
                    raise SmsError(409, "PHONE_RESERVED", "该号码已预留，请使用初始密码登录并激活。")
            now = int(time.time())
            day = datetime.fromtimestamp(now, CST).replace(hour=0, minute=0, second=0, microsecond=0)
            month = int(day.replace(day=1).timestamp())
            db.execute("DELETE FROM registration_send WHERE sent_at < ?", (now - 32 * 86400,))
            count, = db.execute("SELECT count(*) FROM registration_send WHERE sent_at>=?", (month,)).fetchone()
            if count >= self.settings.monthly_limit:
                raise SmsError(429, "SMS_MONTHLY_LIMIT", "本月短信验证额度已用完，请联系管理员。")
            last, daily = db.execute("SELECT max(sent_at),count(*) FILTER (WHERE sent_at>=?) FROM registration_send WHERE phone=?",
                                     (int(day.timestamp()), phone)).fetchone()
            if daily and daily >= self.settings.daily_per_phone:
                raise SmsError(429, "SMS_DAILY_LIMIT", "该手机号今天的短信次数已用完，请明天再试。")
            if last is not None and last + 60 > now:
                raise SmsError(429, "SMS_COOLDOWN", "验证码刚刚发送，请稍后再试。",
                               retry_after=min(60, last + 60 - now))
            hourly, = db.execute("SELECT count(*) FROM registration_send WHERE source=? AND sent_at>?",
                                 (source, now - 3600)).fetchone()
            if hourly >= self.settings.hourly_per_ip:
                raise SmsError(429, "SMS_NETWORK_LIMIT", "当前网络的短信请求过于频繁，请稍后再试。")
            reference = secrets.token_hex(16)
            db.execute("UPDATE registration_send SET state='closed' WHERE phone=? AND state!='closed'", (phone,))
            db.execute("""INSERT INTO registration_send(id,phone,source,sent_at,state,purpose)
                          VALUES(?,?,?,?,'sending',?)""", (reference, phone, source, now, purpose))
            if purpose == "activate":
                db.execute("UPDATE account_invitation SET sms_id=? WHERE account_id=?",
                           (reference, invitation["account_id"]))
        if count + 1 == (self.settings.monthly_limit * 4 + 4) // 5:
            LOG.warning("GREAT 本月短信发送请求已达到 %s / %s。", count + 1, self.settings.monthly_limit)
        return reference

    def _transition(self, reference, before, after):
        with self.store.connect() as db:
            return db.execute("UPDATE registration_send SET state=? WHERE id=? AND state=?",
                              (after, reference, before)).rowcount == 1

    def send(self, phone, source):
        digest = self._digest("phone", "+86" + _phone(phone))
        reference = self._reserve(digest, self._digest("source", source))
        return self._send(phone, reference)

    def send_activation(self, phone, source, activation_key):
        reference = self._reserve(self.phone_digest(phone), self._digest("source", source),
                                  purpose="activate", ticket=activation_key)
        return self._send(phone, reference)

    def send_login(self, phone, source):
        digest = self._digest("phone", "+86" + _phone(phone))
        # Check the binding under the same lock as the reservation, before counting or spending quota.
        reference = self._reserve(digest, self._digest("source", source), purpose="login")
        return self._send(phone, reference)

    def _send(self, phone, reference):
        try:
            self.provider.send(phone, reference)
        except Exception:
            self._transition(reference, "sending", "unknown" if pg.postgres(self.store.path) else "closed")
            raise SmsError(503, "SMS_UNAVAILABLE", UNAVAILABLE) from None
        if not self._transition(reference, "sending", "ready"):
            _expired()
        return reference

    def _check(self, phone, sms_id, code, *, purpose, username=None):
        try:
            digest = self._digest("phone", "+86" + _phone(phone))
        except HTTPException:
            if purpose == "login":
                _expired()
            raise
        if not re.fullmatch("[0-9a-f]{32}", sms_id) or not re.fullmatch("[0-9]{6}", code):
            _expired()
        with self.store.connect() as db:
            pg.lock(db, gate="sms")
            self._ensure_key(db)
            if purpose == "login":
                try:
                    self._login_account(db, digest)
                except SmsError:
                    db.execute("""UPDATE registration_send SET state='closed'
                                  WHERE id=? AND phone=? AND purpose='login' AND state!='closed'""",
                               (sms_id, digest))
                    db.commit()  # Persist revocation even though the request fails.
                    raise
            match = db.execute("""UPDATE registration_send SET attempts=attempts+1,state='checking'
                WHERE id=? AND phone=? AND purpose=? AND state='ready' AND sent_at>? AND attempts<5
                RETURNING attempts""", (sms_id, digest, purpose, int(time.time()) - 300)).fetchone()
            if not match:
                _expired()
            if purpose == "register":
                from .account_invitations import expire, check_name
                expire(db)
                check_name(db, username)
            if purpose == "register" and db.execute(
                    "SELECT 1 FROM account WHERE username=?", (username,)).fetchone():
                raise HTTPException(409, "该账号不可用，请换一个账号。")

        # External calls never hold a write lock on the shared login database.
        try:
            valid = self.provider.check(phone, code, sms_id)
        except Exception:
            self._transition(sms_id, "checking", "closed" if match[0] >= 5 else "ready")
            raise SmsError(503, "SMS_UNAVAILABLE", UNAVAILABLE) from None
        if valid is not True:
            if match[0] >= 5:
                self._transition(sms_id, "checking", "closed")
                _expired()
            if not self._transition(sms_id, "checking", "ready"):
                _expired()
            raise SmsError(422, "SMS_INVALID", "验证码不正确，请核对后重新输入。")

        return digest

    def _consume(self, db, sms_id, digest, purpose):
        # A resend invalidates an in-flight check before its session can be issued.
        self._ensure_key(db)
        now = int(time.time())
        if not db.execute("""UPDATE registration_send SET state='closed'
                WHERE id=? AND phone=? AND purpose=? AND state='checking' AND sent_at>?""",
                (sms_id, digest, purpose, now - 300)).rowcount:
            _expired()
        return now

    def verify_login(self, phone, sms_id, code):
        digest = self._check(phone, sms_id, code, purpose="login")

        def complete(db):
            self._consume(db, sms_id, digest, "login")
            row = self._login_account(db, digest)
            db.execute("INSERT INTO account_phone_tail(account_id,tail) VALUES (?,?) ON CONFLICT(account_id) DO UPDATE SET tail=excluded.tail", (row["id"], phone[-4:]))
            return row["id"], row["version"]

        return complete

    def verify(self, username, phone, sms_id, code):
        digest = self._check(phone, sms_id, code, purpose="register", username=username)

        def bind(db, account_id):
            now = self._consume(db, sms_id, digest, "register")
            self.bind_verified(db, digest, phone, account_id, now)

        return bind

    @staticmethod
    def bind_verified(db, digest, phone, account_id, now):
        if db.execute("SELECT 1 FROM account_invitation WHERE phone=?", (digest,)).fetchone():
            raise SmsError(409, "PHONE_RESERVED", "该号码已预留，请使用初始密码登录并激活。")
        try:
            db.execute("INSERT INTO registration_phone VALUES (?,?,?)", (digest, account_id, now))
        except pg.INTEGRITY_ERRORS as exc:
            if pg.unique_violation(exc, "registration_phone_pkey", "registration_phone.phone"):
                raise SmsError(409, "PHONE_BOUND", "该手机号已绑定账号，请使用原账号登录。") from None
            if pg.unique_violation(exc, "uq_registration_phone_2", "registration_phone.account_id"):
                raise SmsError(409, "ACCOUNT_PHONE_BOUND", "该账号已绑定手机号，请勿重复绑定。") from None
            raise
        db.execute("INSERT INTO account_phone_tail(account_id,tail) VALUES (?,?) ON CONFLICT(account_id) DO UPDATE SET tail=excluded.tail", (account_id, phone[-4:]))
