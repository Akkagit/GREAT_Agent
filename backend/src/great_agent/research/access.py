"""Research ownership is independent of the worker lease and display names."""
from great_agent.pg import runtime as pg
from contextlib import closing
import sqlite3
from sqlalchemy import text

from great_agent.knowledge.access import principal, admin_role, require_current_account
from great_agent.research.errors import ResearchError


# Side table also upgrades existing SQLite installations without rewriting snapshots.
def initialize(factory):
    if pg.postgres(factory.kw["bind"]):
        return
    with factory.begin() as db:
        db.execute(text("""CREATE TABLE IF NOT EXISTS research_session_access(
            session_id TEXT PRIMARY KEY, actor TEXT NOT NULL, creation_key TEXT,
            creation_hash TEXT, UNIQUE(actor,creation_key))"""))


def actor():
    user = principal.get()
    if user == 'anonymous':
        raise ResearchError('authentication_required', '请登录后访问科研分析。', 403)
    if user is not None:
        require_current_account()
    return user


def owner(db, session_id):
    value = db.scalar(text("SELECT actor FROM research_session_access WHERE session_id=:id"),
                      {"id":session_id})
    if not value and pg.postgres(db):
        raise ResearchError("not_found", "科研会话的归属不可用。", 404)
    return value or "local"


def check(db, session_id):
    user = actor()
    if user is not None and owner(db, session_id) != user:
        raise ResearchError('not_found', '找不到该科研会话。', 404)


def scope(settings, kind, key):
    if principal.get() == 'anonymous':
        return False
    if principal.get() in (None, 'local') or admin_role.get():
        return True
    attr = 'shared_experiments' if kind == 'experiment' else 'shared_code_roots'
    return key in getattr(settings.research, attr, ())


def worker_role(settings, user):
    if not getattr(settings, 'web_auth_enabled', False):
        if user != 'local':
            raise ResearchError('owner_unavailable', '科研服务身份配置已改变。', 403)
        return True
    if not user.startswith('account:'):
        raise ResearchError('owner_unavailable', '旧科研会话尚未确认归属。', 403)
    with pg.account_reader(getattr(settings, 'store', settings.database_path)) as db:
        row = db.execute('SELECT role FROM account WHERE enabled=1 AND id=?', (int(user[8:]),)).fetchone()
    if not row:
        raise ResearchError('owner_unavailable', '科研账号已停用。', 403)
    return row[0] == 'admin'
