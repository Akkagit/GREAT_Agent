"""Account-scoped display names for files outside the literature catalog."""
from great_agent.pg import runtime as pg

from sqlalchemy import bindparam, text


SCHEMA = """CREATE TABLE IF NOT EXISTS file_display_titles (
    kind TEXT NOT NULL,
    file_id TEXT NOT NULL,
    owner TEXT NOT NULL,
    custom_title TEXT NOT NULL,
    PRIMARY KEY (kind, file_id, owner)
)"""


def read_titles(session, kind, ids):
    from great_agent.knowledge.access import principal

    owner = principal.get()
    if owner in (None, 'anonymous') or not ids:
        return {}
    if not (pg.postgres(session) or session.scalar(text(
        "SELECT 1 FROM sqlite_master WHERE type='table' AND name='file_display_titles'"
    ))):
        return {}
    query = text("""
        SELECT file_id, custom_title FROM file_display_titles
        WHERE kind = :kind AND owner = :owner AND file_id IN :ids
    """).bindparams(bindparam('ids', expanding=True))
    rows = session.execute(query, {'kind': kind, 'owner': owner, 'ids': [str(value) for value in ids]})
    return {row.file_id: row.custom_title for row in rows}


def write_title(session, kind, file_id, title):
    from great_agent.knowledge.access import KnowledgeForbidden, principal, require_current_account

    require_current_account()
    owner = principal.get()
    if owner in (None, 'anonymous'):
        raise KnowledgeForbidden('修改文件显示标题需要登录。')
    session.execute(text("""
        INSERT INTO file_display_titles (kind, file_id, owner, custom_title)
        VALUES (:kind, :file_id, :owner, :title)
        ON CONFLICT (kind, file_id, owner) DO UPDATE SET custom_title = excluded.custom_title
    """), {'kind': kind, 'file_id': str(file_id), 'owner': owner, 'title': title})
