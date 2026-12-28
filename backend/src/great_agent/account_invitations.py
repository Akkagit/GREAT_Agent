"""Invitation state in the same SQLite transaction as the authentication records."""
import hmac
import secrets
import time

from fastapi import HTTPException

from .registration_sms import SmsError, has_sms

INVITE_TTL = 48 * 3600
ACTIVATION_TTL = 15 * 60


def install_tables(db):
    # Additive migration, including existing v2 installations and backups.
    db.executescript("""
    BEGIN IMMEDIATE;
    CREATE TABLE IF NOT EXISTS account_invitation(
      account_id INTEGER PRIMARY KEY REFERENCES account(id) ON DELETE CASCADE,
      phone BLOB NOT NULL UNIQUE, tail TEXT NOT NULL, expires REAL NOT NULL,
      ticket TEXT UNIQUE, ticket_until REAL, sms_id TEXT);
    CREATE TABLE IF NOT EXISTS account_phone_tail(
      account_id INTEGER PRIMARY KEY REFERENCES account(id) ON DELETE CASCADE, tail TEXT NOT NULL);
    CREATE TABLE IF NOT EXISTS account_handover(
      account_id INTEGER PRIMARY KEY REFERENCES account(id) ON DELETE CASCADE,
      notified REAL, archived TEXT);
    CREATE TABLE IF NOT EXISTS account_audit(
      id INTEGER PRIMARY KEY, actor INTEGER NOT NULL, target INTEGER NOT NULL,
      action TEXT NOT NULL, at REAL NOT NULL, recipient INTEGER);
    CREATE TABLE IF NOT EXISTS retired_username(username TEXT PRIMARY KEY);
    COMMIT;
    """)


def audit(db, actor, target, action, recipient=None):
    db.execute("INSERT INTO account_audit(actor,target,action,at,recipient) VALUES(?,?,?,?,?)",
               (actor, target, action, time.time(), recipient))


def check_name(db, name):
    if db.execute("SELECT 1 FROM retired_username WHERE username=?", (name,)).fetchone():
        raise HTTPException(409, "该用户名已被保留，请换一个。")


def invalidate(db, digest):
    if digest is not None and has_sms(db):
        db.execute("UPDATE registration_send SET state='closed' WHERE phone=? AND state!='closed'", (digest,))


def remove_pending(db, row):
    invalidate(db, row["phone"])
    db.execute("DELETE FROM session WHERE account_id=?", (row["account_id"],))
    if db.execute("DELETE FROM account WHERE id=? AND enabled=0 AND role='member'",
                  (row["account_id"],)).rowcount != 1:
        raise HTTPException(409, "账户状态已变化，请刷新。")


def expire(db):
    for row in db.execute("SELECT * FROM account_invitation WHERE expires<=?", (time.time(),)).fetchall():
        remove_pending(db, row)


def require_sms(sms):
    if sms is None:
        raise SmsError(503, "SMS_UNAVAILABLE", "短信验证暂不可用，无法创建或激活账户。")


def available(db, sms, phone):
    require_sms(sms)
    sms._ensure_key(db)
    digest = sms.phone_digest(phone)
    if db.execute("""SELECT 1 FROM registration_phone WHERE phone=?
                  UNION ALL SELECT 1 FROM account_invitation WHERE phone=?""", (digest, digest)).fetchone():
        raise SmsError(409, "PHONE_BOUND", "该手机号已绑定或已预留，请核对号码。")
    return digest


def invite(store, token, sms, username, password, phone, current_password):
    from .web_auth import _validate_credentials, password_hash
    _validate_credentials(username, password)
    store.require_admin(token, current_password=current_password)
    salt = secrets.token_bytes(32)
    password_value = password_hash(password, salt)
    with store.connect() as db:
        db.execute("BEGIN IMMEDIATE")
        actor = store.require_admin(token, db)
        expire(db)
        digest = available(db, sms, phone)
        user_id = store._insert_member(db, username, salt, password_value, enabled=False)
        invalidate(db, digest)
        db.execute("INSERT INTO account_invitation(account_id,phone,tail,expires) VALUES(?,?,?,?)",
                   (user_id, digest, phone[-4:], time.time() + INVITE_TTL))
        audit(db, actor["id"], user_id, "invite")
        return user_id


def issue_ticket(db, row):
    """An initial password can only obtain this limited, single-use grant."""
    from .web_auth import token_hash
    invitation = db.execute("SELECT * FROM account_invitation WHERE account_id=? AND expires>?",
                            (row["id"], time.time())).fetchone()
    if not invitation:
        raise HTTPException(401, "账号或密码不正确。")
    invalidate(db, invitation["phone"])
    ticket = secrets.token_urlsafe(32)
    db.execute("UPDATE account_invitation SET ticket=?,ticket_until=?,sms_id=NULL WHERE account_id=?",
               (token_hash(ticket), time.time() + ACTIVATION_TTL, row["id"]))
    return {"activation_required": True, "activation_key": ticket, "phone_tail": invitation["tail"]}


def invitation_for(db, ticket, digest, sms_id=None):
    from .web_auth import token_hash
    now = time.time()
    row = db.execute("""SELECT i.*, a.username, a.salt, a.password, a.version
        FROM account_invitation i JOIN account a ON i.account_id=a.id
        WHERE i.ticket=? AND i.expires>? AND i.ticket_until>? AND a.role='member' AND a.enabled=0""",
                     (token_hash(ticket), now, now)).fetchone()
    if not row or (sms_id is not None and row["sms_id"] != sms_id):
        raise SmsError(409, "ACTIVATION_EXPIRED", "激活已失效，请使用初始密码重新登录。")
    if not hmac.compare_digest(digest, row["phone"]):
        raise SmsError(400, "PHONE_MISMATCH", "请输入管理员预留的完整手机号。")
    return row


def activate(store, sms, activation_key, phone, code, sms_id, password, desktop):
    from .web_auth import _validate_credentials, password_hash
    require_sms(sms)
    digest = sms.phone_digest(phone)
    with store.connect() as db:
        row = invitation_for(db, activation_key, digest, sms_id)
    _validate_credentials(row["username"], password)
    if hmac.compare_digest(password_hash(password, row["salt"]), row["password"]):
        raise HTTPException(400, "个人密码不能与初始密码相同。")
    salt = secrets.token_bytes(32)
    value = password_hash(password, salt)
    sms._check(phone, sms_id, code, purpose="activate")
    with store.connect() as db:
        db.execute("BEGIN IMMEDIATE")
        live = invitation_for(db, activation_key, digest, sms_id)
        now = sms._consume(db, sms_id, digest, "activate")
        user_id = live["account_id"]
        db.execute("DELETE FROM account_invitation WHERE account_id=?", (user_id,))
        sms.bind_verified(db, digest, phone, user_id, now)
        db.execute("UPDATE account SET enabled=1,salt=?,password=?,version=version+1 WHERE id=?",
                   (salt, value, user_id))
        audit(db, user_id, user_id, "activate")
        return store._issue_session(db, user_id, live["version"] + 1, desktop)


def rotate_admin(store, username, current, replacement, *, expected_id=None):
    """Local maintenance entry only. Do not expose via HTTP or IPC."""
    from .web_auth import _validate_credentials, password_hash
    _validate_credentials(username, replacement)
    if current == replacement:
        raise HTTPException(400, "新密码不能与原密码相同。")
    with store.connect() as db:
        db.execute("BEGIN IMMEDIATE")
        row = db.execute("SELECT * FROM account WHERE role='admin' AND username=? AND enabled=1",
                         (username,)).fetchone()
        if (not row or (expected_id is not None and row["id"] != expected_id)
                or not hmac.compare_digest(password_hash(current, row["salt"]), row["password"])):
            raise HTTPException(403, "管理员身份验证失败。")
        salt = secrets.token_bytes(32)
        db.execute("UPDATE account SET salt=?,password=?,version=version+1 WHERE id=?",
                   (salt, password_hash(replacement, salt), row["id"]))
        db.execute("DELETE FROM session WHERE account_id=?", (row["id"],))
        audit(db, row["id"], row["id"], "local_rotation")
