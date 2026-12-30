"""Knowledge-library ACL. Legacy libraries are shared; new private libraries are immutable in visibility.

The request identity is installed inside authenticated middleware and propagated
to threadpool tasks. None denotes trusted internal workers, never HTTP callers.
"""
from great_agent.pg import runtime as pg
from contextvars import ContextVar
import sqlite3
from sqlalchemy import text

principal=ContextVar('knowledge_principal',default=None)
CONVERSATION_SCHEMA='''CREATE TABLE IF NOT EXISTS knowledge_conversation_access (
    conversation_id TEXT PRIMARY KEY, owner TEXT NOT NULL, visibility TEXT NOT NULL
    CHECK(visibility IN ('shared','private')))'''


revalidate = ContextVar('knowledge_revalidate', default=None)
admin_role = ContextVar('knowledge_admin', default=False)


class KnowledgeForbidden(Exception):
    pass


BASE_SCHEMA = """CREATE TABLE IF NOT EXISTS knowledge_base_access (
    base_id TEXT PRIMARY KEY, owner TEXT NOT NULL, visibility TEXT NOT NULL
    CHECK(visibility IN ('shared','private')), source_type TEXT NOT NULL DEFAULT 'local_files',
    publication_status TEXT NOT NULL DEFAULT 'published')"""


# One presentation title per account and document.
DOCUMENT_TITLE_SCHEMA = """CREATE TABLE IF NOT EXISTS knowledge_document_titles (
    document_id TEXT NOT NULL REFERENCES knowledge_documents(id) ON DELETE CASCADE,
    owner TEXT NOT NULL,
    custom_title TEXT NOT NULL,
    PRIMARY KEY (document_id, owner)
)"""


def initialize(path):
    from great_agent.db.file_display_titles import SCHEMA as FILE_DISPLAY_TITLE_SCHEMA

    if pg.postgres(path):
        return
    with sqlite3.connect(path) as db:
        pg.lock(db)
        db.execute(CONVERSATION_SCHEMA)
        db.execute(BASE_SCHEMA)
        db.execute(DOCUMENT_TITLE_SCHEMA)
        db.execute(FILE_DISPLAY_TITLE_SCHEMA)
        columns = {r[1] for r in db.execute('PRAGMA table_info(knowledge_base_access)')}
        if 'source_type' not in columns:
            db.execute("ALTER TABLE knowledge_base_access ADD COLUMN source_type TEXT NOT NULL DEFAULT 'local_files'")
        if 'publication_status' not in columns:
            db.execute("ALTER TABLE knowledge_base_access ADD COLUMN publication_status TEXT NOT NULL DEFAULT 'published'")
            db.execute("UPDATE knowledge_base_access SET publication_status='draft' WHERE visibility='private'")


def policy(session, base_id):
    if (pg.postgres(session) or session.execute(text("SELECT 1 FROM sqlite_master WHERE name='knowledge_base_access'")).first()):
        row = session.execute(text("SELECT * FROM knowledge_base_access WHERE base_id=:id"),
                              {'id':str(base_id)}).mappings().first()
        if row:
            return dict(row)
    if pg.postgres(session):
        raise KnowledgeForbidden('缺少文献库访问规则。')
    return {'owner':'','visibility':'shared','source_type':'local_files','publication_status':'published'}


def require_current_account():
    check = revalidate.get()
    if check is not None:
        user = check()
        if not user or principal.get() != 'account:'+str(user['id']):
            raise KnowledgeForbidden('账号或会话已失效。')
        admin_role.set(user['role'] == 'admin')


def can_create_shared():
    return principal.get() is None or admin_role.get()


def is_published(value):
    return value['visibility']=='shared' and value['publication_status']=='published'


def can_manage(value):
    actor = principal.get()
    if actor is None:
        return True
    if actor == 'anonymous':
        return False
    if value['visibility'] == 'shared':
        return admin_role.get()
    return value['owner'] == actor


def allowed(session, base_id):
    value = policy(session,base_id)
    return can_manage(value) or (principal.get() != 'anonymous' and is_published(value))


def require_base(session, base_id):
    if not allowed(session,base_id):
        from great_agent.db.knowledge_repository import KnowledgeNotFound
        raise KnowledgeNotFound('knowledge source unavailable')


def require_manage(session, base_id):
    require_current_account()
    require_base(session,base_id)
    if not can_manage(policy(session,base_id)):
        raise KnowledgeForbidden('需要文献库管理权限。')


def document_visible(session, base_id, enabled):
    # A failed document excluded during partial publication is management-only.
    return bool(enabled or can_manage(policy(session,base_id)))


def require_document(session, document_id):
    row=session.execute(text('SELECT base_id,enabled FROM knowledge_documents WHERE id=:id'),{'id':str(document_id)}).first()
    if row is None or not document_visible(session,*row):
        from great_agent.db.knowledge_repository import KnowledgeNotFound
        raise KnowledgeNotFound('knowledge source unavailable')
    require_base(session,row[0])


def conversation_policy(session, conversation_id):
    """Explicit conversation privacy wins; legacy conversations inherit the library."""
    owner_rule=None
    if (pg.postgres(session) or session.execute(text("SELECT 1 FROM sqlite_master WHERE type='table' AND name='knowledge_conversation_access'")).first()):
        owner_rule=session.execute(text('SELECT owner,visibility FROM knowledge_conversation_access WHERE conversation_id=:id'),{'id':str(conversation_id)}).mappings().first()
        if owner_rule and owner_rule['visibility']=='private':
            return dict(owner_rule)
    if (pg.postgres(session) or session.execute(text("SELECT 1 FROM sqlite_master WHERE type='table' AND name='knowledge_conversation_bindings'")).first()):
        binding=session.execute(text('SELECT base_id FROM knowledge_conversation_bindings WHERE conversation_id=:id'),{'id':str(conversation_id)}).first()
        if binding and binding[0] is None:
            # No library can grant access to a general chat, even if an ACL needs repair.
            return {'visibility':'private','owner':owner_rule['owner'] if owner_rule else ''}
        if binding and not owner_rule:
            return policy(session,binding[0])
    return dict(owner_rule) if owner_rule else {'visibility':'shared','owner':''}


def conversation_allowed(session,conversation_id):
    value=conversation_policy(session,conversation_id)
    return value['visibility']=='shared' or principal.get() is None or value['owner']==principal.get()


def require_conversation(session,conversation_id):
    if not conversation_allowed(session,conversation_id):
        from great_agent.db.knowledge_repository import KnowledgeNotFound
        raise KnowledgeNotFound('knowledge conversation unavailable')
    if (pg.postgres(session) or session.execute(text("SELECT 1 FROM sqlite_master WHERE type='table' AND name='knowledge_conversation_bindings'")).first()):
        binding=session.execute(text('SELECT base_id FROM knowledge_conversation_bindings WHERE conversation_id=:id'),{'id':str(conversation_id)}).first()
        if binding and binding[0] is not None:require_base(session,binding[0])


def require_row(session,row):
    table=row.__tablename__
    # Binding rows also carry base_id, and citations carry source IDs. Always
    # validate the owning conversation first, before their resource lineage.
    if table=='conversations':require_conversation(session,row.id)
    elif hasattr(row,'conversation_id'):require_conversation(session,row.conversation_id)
    elif hasattr(row,'run_id') and (pg.postgres(session) or session.execute(text("SELECT 1 FROM sqlite_master WHERE name='conversation_runs'")).first()):
        run=session.execute(text('SELECT conversation_id FROM conversation_runs WHERE id=:id'),{'id':str(row.run_id)}).first()
        if run:require_conversation(session,run[0])
    if table=='knowledge_bases':require_base(session,row.id)
    elif table=='knowledge_documents':require_document(session,row.id)
    elif getattr(row,'base_id',None) is not None:require_base(session,row.base_id)
    elif hasattr(row,'document_id'):require_document(session,row.document_id)
    elif hasattr(row,'version_id'):
        version=session.execute(text('SELECT document_id FROM knowledge_versions WHERE id=:id'),{'id':str(row.version_id)}).first()
        if version:require_document(session,version[0])



class AccessMiddleware:
    def __init__(self,app,settings):self.app,self.settings=app,settings
    async def __call__(self,scope,receive,send):
        if scope['type']!='http':return await self.app(scope,receive,send)
        state=scope.get('state',{})
        actor=('account:'+str(state['web_auth_user_id'])) if state.get('web_auth_user_id') is not None else ('anonymous' if self.settings.web_auth_enabled else 'local')
        token=principal.set(actor)
        # Auth-disabled installations deliberately use the local single-user administrator.
        refresh = revalidate.set(state.get("web_auth_revalidate"))
        role = admin_role.set(not self.settings.web_auth_enabled or
                              (actor != 'anonymous' and state.get('web_auth_role') == 'admin'))
        try:
            await self.app(scope,receive,send)
        finally:
            revalidate.reset(refresh)
            admin_role.reset(role)
            principal.reset(token)
