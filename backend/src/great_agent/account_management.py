"""Authorized account management, with server-side preconditions for each transition."""
from great_agent.pg import runtime as pg
from contextlib import nullcontext
import sqlite3
import time

from fastapi import HTTPException, Request
from starlette.concurrency import run_in_threadpool

from . import account_invitations as invites
from .account_handover import Workspace, fingerprint, handle, revoke
from .registration_sms import SmsError, has_sms
from .web_auth import _user_summary, error_response, fail, read_json, sms_error_response, COOKIE


def describe(db, workspace, user):
    uid = user["id"]
    invitation = db.execute("SELECT * FROM account_invitation WHERE account_id=?", (uid,)).fetchone()
    phone = None
    if has_sms(db):
        phone = db.execute("""SELECT t.tail FROM registration_phone p LEFT JOIN account_phone_tail t
                            ON p.account_id=t.account_id WHERE p.account_id=?""", (uid,)).fetchone()
    handover = db.execute("SELECT * FROM account_handover WHERE account_id=?", (uid,)).fetchone()
    tasks, details, revision = {}, {}, None
    if not invitation and user["role"] == "member":
        tasks, details, revision = workspace.inspect(db, uid, handover and handover["archived"])
    public = dict(_user_summary(user), version=user['version'], phone_verified=bool(phone), pending=bool(invitation),
                  phone_tail=invitation["tail"] if invitation else phone and phone["tail"],
                  expires_at=invitation and invitation["expires"], tasks=tasks,
                  notified=bool(tasks and handover and handover["notified"]))
    public["revision"] = fingerprint([uid, user["version"], details, public["notified"], public["phone_tail"]])
    return public, revision


def list_accounts(app, store, token, *, self_only=False):
    workspace = Workspace(app)
    with store.connect() as db:
        if self_only:
            user = store.session(token, db)
            if not user or not db.execute("SELECT 1 FROM account_handover WHERE account_id=? AND notified IS NOT NULL",
                                          (user["id"],)).fetchone():
                return {}
        else:
            store.require_admin(token, db)
            if db.execute("SELECT 1 FROM account_invitation WHERE expires<=?", (time.time(),)).fetchone():
                pg.lock(db)
                invites.expire(db)
                if not pg.postgres(db):
                    db.commit()
        workspace.attach(db)
        db.execute("BEGIN")
        if self_only:
            user = store.session(token, db)
            if not user:
                fail(401, "请重新登录。")
            tasks = describe(db, workspace, user)[0]["tasks"]
            if not tasks:
                db.execute("UPDATE account_handover SET notified=NULL WHERE account_id=?", (user["id"],))
            return tasks
        store.require_admin(token, db)
        return [describe(db, workspace, user)[0] for user in db.execute("SELECT * FROM account ORDER BY id")]


def process(app, store, token, sms, user_id, action, current_password, revision, username, **data):
    if not 0 < user_id < 2**63:
        fail(400, "无效的账户编号。")
    admin = store.require_admin(token, current_password=current_password)
    workspace = Workspace(app)
    configurations = getattr(app.state, "solver_configuration_store", None)
    with getattr(configurations, "lock", nullcontext()), store.connect() as db:
        workspace.attach(db)
        pg.lock(db)
        store.require_admin(token, db)
        invites.expire(db)
        user = db.execute("SELECT * FROM account WHERE id=?", (user_id,)).fetchone()
        if not user:
            fail(404, "此账户已不存在或邀请已过期。")
        if user["role"] != "member" or user_id == admin["id"]:
            fail(403, "不能操作管理员账户。")
        summary, config_revision = describe(db, workspace, user)
        if username != user["username"] or summary["revision"] != revision:
            fail(409, "账户或关联资料已变化，请刷新并重新确认。")
        recipient = None
        if summary["pending"]:
            row = db.execute("SELECT * FROM account_invitation WHERE account_id=?", (user_id,)).fetchone()
            if action == "cancel":
                invites.remove_pending(db, row)
            elif action == "correct":
                digest = invites.available(db, sms, data["phone"])
                invites.invalidate(db, row["phone"])
                invites.invalidate(db, digest)
                db.execute("""UPDATE account_invitation SET phone=?,tail=?,ticket=NULL,ticket_until=NULL,sms_id=NULL
                           WHERE account_id=?""", (digest, data["phone"][-4:], user_id))
                db.execute("UPDATE account SET version=version+1 WHERE id=?", (user_id,))
            else:
                fail(409, "待激活账户仅允许更正手机号或取消创建。")
        elif action == "delete":
            if user["enabled"] or summary["tasks"]:
                fail(409, "请先停用账户并完成全部交接。")
            if not workspace.tables:
                fail(503, "无法检查关联资料，不能删除账户。")
            revoke(db, f"account:{user_id}")
            db.execute("DELETE FROM session WHERE account_id=?", (user_id,))
            if has_sms(db):
                phone = db.execute("SELECT phone FROM registration_phone WHERE account_id=?", (user_id,)).fetchone()
                if phone:
                    invites.invalidate(db, phone[0])
                    db.execute("DELETE FROM registration_phone WHERE account_id=?", (user_id,))
            db.execute("INSERT INTO retired_username VALUES(?)", (username,))
            db.execute("DELETE FROM account WHERE id=?", (user_id,))
        elif action in {"notify", "transfer", "archive", "revoke"}:
            if action == "transfer":
                target = data["recipient"]
                if not target.isascii() or not target.isdigit() or not 0 < int(target) < 2**63:
                    fail(400, "请选择接收成员。")
                recipient = int(target)
            handle(db, action, user, summary["tasks"], config_revision, recipient, data.get("authorized"))
            if summary["notified"] and not describe(db, workspace, user)[0]["tasks"]:
                db.execute("UPDATE account_handover SET notified=NULL WHERE account_id=?", (user_id,))
        else:
            fail(409, "此操作不适用于当前账户。")
        invites.audit(db, admin["id"], user_id, action, recipient)
        return {"ok": True}


def install_actions(app, store, sms, session_response):
    @app.post("/api/v1/auth/activate/sms", include_in_schema=False)
    async def send_activation(request: Request):
        try:
            if request.state.web_auth_user_id is not None:
                fail(403, "请先退出当前账户。")
            invites.require_sms(sms)
            data = await read_json(request, {"activation_key": 43, "phone": 11, "consent": bool})
            await run_in_threadpool(store.rate_limit, "activation-sms:" + data["activation_key"])
            if not data["consent"]:
                fail(400, "请先确认手机号码用途。")
            source = request.client.host if request.client else "unknown"
            ref = await run_in_threadpool(sms.send_activation, data["phone"], source, data["activation_key"])
            return {"ok": True, "sms_id": ref}
        except SmsError as exc:
            return sms_error_response(exc)
        except HTTPException as exc:
            return error_response(exc.status_code, exc.detail)
        except sqlite3.Error:
            return error_response(503, "短信服务暂不可用。")

    @app.post("/api/v1/auth/activate", include_in_schema=False)
    async def activate(request: Request):
        try:
            if request.state.web_auth_user_id is not None:
                fail(403, "请先退出当前账户。")
            data = await read_json(request, {"activation_key": 43, "phone": 11, "sms_id": 32,
                                             "code": 6, "password": 128})
            await run_in_threadpool(store.rate_limit, "activation:" + data["activation_key"])
            desktop = request.headers.getlist("x-great-client") == ["desktop"]
            token = await run_in_threadpool(invites.activate, store, sms, **data, desktop=desktop)
            return session_response(request, token)
        except SmsError as exc:
            return sms_error_response(exc)
        except HTTPException as exc:
            return error_response(exc.status_code, exc.detail)
        except sqlite3.Error:
            return error_response(503, "无法激活账户，请重新登录核对。")

    @app.post("/api/v1/auth/users/{user_id}/{action}", include_in_schema=False)
    async def manage(user_id: int, action: str, request: Request):
        try:
            token = request.cookies.get(COOKIE, "")
            await run_in_threadpool(store.require_admin, token)
            await run_in_threadpool(store.rate_limit, f"mutation:{request.state.web_auth_user_id}", limit=30)
            extra = {"correct": {"phone": 11}, "cancel": {}, "notify": {}, "archive": {}, "revoke": {},
                     "transfer": {"recipient": 19, "authorized": bool}, "delete": {}}
            if action not in extra:
                fail(404, "未知的管理操作。")
            fields = {"current_password": 128, "username": 64, "revision": 64, **extra[action]}
            data = await read_json(request, fields)
            return await run_in_threadpool(process, app, store, token, sms, user_id, action, **data)
        except SmsError as exc:
            return sms_error_response(exc)
        except HTTPException as exc:
            return error_response(exc.status_code, exc.detail)
        except (OSError, sqlite3.Error):
            return error_response(503, "无法检查交接信息，操作已中止，请稍后重试。")
