"""Versioned additive tool tables in the backed-up primary database."""
from great_agent.pg import runtime as pg
from contextlib import contextmanager
from datetime import datetime, timezone
import json
from pathlib import Path
import re
import sqlite3
from uuid import uuid4

from . import credentials
from .zotero import ToolError, key


SCHEMA = [
    '''CREATE TABLE IF NOT EXISTS tool_write_grants (connection_id TEXT PRIMARY KEY, enabled INTEGER NOT NULL)''',
    '''CREATE TABLE IF NOT EXISTS tool_note_previews (id TEXT PRIMARY KEY, connection_id TEXT NOT NULL, owner TEXT NOT NULL,
    parent_key TEXT NOT NULL, parent_version INTEGER NOT NULL, note_key TEXT NOT NULL, html TEXT NOT NULL,
    title TEXT NOT NULL, created_at REAL NOT NULL, status TEXT NOT NULL, write_token TEXT NOT NULL)''',
    '''CREATE TABLE IF NOT EXISTS tool_note_snapshots (id TEXT PRIMARY KEY, document_id TEXT NOT NULL, owner TEXT NOT NULL,
    connection_id TEXT NOT NULL, payload TEXT NOT NULL, created_at TEXT NOT NULL)''',
    'CREATE TABLE IF NOT EXISTS tool_schema (version INTEGER PRIMARY KEY)',
    'CREATE TABLE IF NOT EXISTS tool_services (id TEXT PRIMARY KEY, enabled INTEGER NOT NULL)',
    '''CREATE TABLE IF NOT EXISTS tool_connections (
    id TEXT PRIMARY KEY, owner TEXT NOT NULL, name TEXT NOT NULL, backend TEXT NOT NULL,
    library_type TEXT NOT NULL, library_id TEXT NOT NULL, collection_key TEXT NOT NULL,
    roots TEXT NOT NULL, credential TEXT NOT NULL, enabled INTEGER NOT NULL,
    status TEXT NOT NULL, checked_at TEXT, created_at TEXT NOT NULL)''',
    'CREATE INDEX IF NOT EXISTS tool_connections_owner ON tool_connections(owner)',
    '''CREATE TABLE IF NOT EXISTS tool_imports (
    id TEXT PRIMARY KEY, connection_id TEXT NOT NULL, owner TEXT NOT NULL,
    base_id TEXT NOT NULL, document_id TEXT NOT NULL, sha256 TEXT NOT NULL,
    attachment_key TEXT NOT NULL, provenance TEXT NOT NULL, created_at TEXT NOT NULL,
    UNIQUE(connection_id, base_id, attachment_key, sha256))''',
    'CREATE INDEX IF NOT EXISTS tool_imports_document ON tool_imports(document_id,created_at DESC,id DESC)',
]


class ToolStore:
    def __init__(self, path, *, protect=None, unprotect=None):
        self.path = (path if pg.postgres(path) else Path(path))
        self.protect = protect or credentials.protect
        self.unprotect = unprotect or credentials.unprotect
        if pg.postgres(path):
            self.protect = protect or path.credentials.protect
            self.unprotect = unprotect or path.credentials.unprotect
            return
        with self.db() as db:
            pg.lock(db)
            for sql in SCHEMA: db.execute(sql)
            versions = [r[0] for r in db.execute('SELECT version FROM tool_schema')]
            if versions and versions not in ([1],[2],[3]): raise RuntimeError('Unsupported tool schema')
            db.execute('DELETE FROM tool_schema')
            db.execute('INSERT INTO tool_schema VALUES (3)')
            db.execute("INSERT OR IGNORE INTO tool_services VALUES ('zotero', 1)")
        from .mcp_service import initialize_mcp
        from .sync import initialize_sync
        initialize_mcp(self.path)
        initialize_sync(self.path)
        from .bridge import initialize_bridge
        initialize_bridge(self.path)

    @contextmanager
    def db(self):
        if pg.postgres(self.path):
            with self.path.store() as db:
                yield db
            return
        db = sqlite3.connect(self.path, timeout=15)
        db.row_factory = sqlite3.Row
        try:
            with db: yield db
        finally: db.close()

    def service_enabled(self):
        with self.db() as db: return bool(db.execute("SELECT enabled FROM tool_services WHERE id='zotero'").fetchone()[0])

    def set_service(self, enabled):
        with self.db() as db: db.execute("UPDATE tool_services SET enabled=? WHERE id='zotero'", (int(enabled),))

    @staticmethod
    def public(row):
        value = dict(row)
        value['has_key'] = bool(value.pop('credential'))
        value.pop('owner', None)
        value['roots'] = json.loads(value['roots'])
        value['enabled'] = bool(value['enabled'])
        return value

    def list(self, owner):
        with self.db() as db:
            values=[self.public(r) for r in db.execute('SELECT * FROM tool_connections WHERE owner=? ORDER BY created_at', (owner,))]
            if any(value['backend'] == 'connector' for value in values):
                sources = dict(db.execute('SELECT legacy_connection_id,source_id FROM service_instances WHERE owner=?', (owner,)))
                for value in values:
                    if value['backend'] == 'connector':
                        value['source_id'] = sources.get(value['id'])
        for value in values: value['write_enabled']=self.write_enabled(value['id'])
        return values

    def get(self, connection_id, owner, *, secret=False):
        with self.db() as db:
            row = db.execute('SELECT * FROM tool_connections WHERE id=? AND owner=?', (connection_id, owner)).fetchone()
        if row is None: raise ToolError('连接不存在。', 404)
        value = self.public(row)
        value['write_enabled']=self.write_enabled(connection_id)
        if secret:
            if not self.service_enabled() or not row['enabled']: raise ToolError('Zotero 服务或连接已停用。', 409)
            value['api_key'] = self.unprotect(row['credential']) if row['credential'] else ''
        return value

    def write_enabled(self, connection_id):
        with self.db() as db:
            row=db.execute('SELECT enabled FROM tool_write_grants WHERE connection_id=?',(connection_id,)).fetchone()
            return bool(row and row[0])

    def set_write(self, connection_id, owner, enabled):
        conn=self.get(connection_id,owner)
        if conn['backend']!='web': raise ToolError('报告写回请使用云端连接。')
        with self.db() as db:
            db.execute('INSERT INTO tool_write_grants(connection_id,enabled) VALUES (?,?) ON CONFLICT(connection_id) DO UPDATE SET enabled=excluded.enabled',(connection_id,int(enabled)))

    def shared_notes(self, document_ids):
        if not document_ids or not self.service_enabled(): return []
        ids=list(dict.fromkeys(document_ids))[:100]
        placeholders=','.join('?' for _ in ids)
        with self.db() as db:
            rows=db.execute(f"""SELECT n.document_id,n.payload FROM tool_note_snapshots n
                JOIN knowledge_documents d ON d.id=n.document_id
                WHERE d.enabled=1 AND d.id IN ({placeholders}) ORDER BY n.created_at DESC,n.id DESC""",ids).fetchall()
            imports=db.execute(f"""SELECT i.document_id,i.provenance FROM tool_imports i
                JOIN knowledge_documents d ON d.id=i.document_id WHERE d.enabled=1 AND d.id IN ({placeholders})
                ORDER BY i.created_at DESC""",ids).fetchall()
        found={}; seen=set()
        for row in rows:
            payload=json.loads(row['payload']); doc=row['document_id']
            page=(doc,payload.get('notes_target',payload.get('item_key')),payload.get('start',0))
            if page in seen: continue
            seen.add(page)
            if doc not in found:
                found[doc]={**payload,'items':[]}
            found[doc]['items'].extend(payload['items'])
        for row in imports:
            if row['document_id'] not in found:
                source=json.loads(row['provenance'])
                found[row['document_id']]={'document_id':row['document_id'],
                    'item':{'title':source.get('title','文献'),'key':source['item_key']},'items':[],
                    'notice':'仅已导入书目元信息，尚未发布笔记。'}
        # Bounded tool payload with explicit coverage. Preserve metadata and
        # useful excerpts for every selected source instead of dropping documents.
        for doc in found.values():
            original=doc['items']; kept=[]; budget=2400
            for note in original[:8]:
                if budget<=0: break
                copy=dict(note)
                for field in ('text','comment'):
                    value=str(copy.get(field,'')); copy[field]=value[:budget]; budget-=len(copy[field])
                    if len(copy[field])<len(value): copy['excerpt']=True
                kept.append(copy)
            doc['items']=kept
            doc['item']={'title':str(doc['item'].get('title','文献'))[:300],
                         'key':str(doc['item'].get('key',doc.get('item_key','')))[:8]}
            doc['coverage']={'published_count':len(original),'returned_count':len(kept),
                'complete':len(kept)==len(original) and not any(n.get('excerpt') for n in kept)}
            doc['notice']='个人笔记/批注，非论文原文。coverage.complete=false时只返回部分摘要，请在Zotero查看完整笔记。'
        return [found[d] for d in ids if d in found][:3]

    def create(self, owner, admin, body):
        backend = body.get('backend')
        if backend not in ('local', 'web') or body.get('library_type') not in ('users', 'groups'):
            raise ToolError('连接类型无效。')
        if backend == 'local' and (pg.postgres(self.path) or not admin): raise ToolError('本机 Zotero 仅管理员可配置和使用。', 403)
        library_id = str(body.get('library_id', ''))
        if not re.fullmatch(r'\d{1,20}', library_id) or (backend == 'web' and int(library_id) == 0):
            raise ToolError('请填写有效文献库 ID。')
        scope = body.get('collection_key', '')
        if scope: key(scope)
        name = str(body.get('name', '')).strip()
        if not name or len(name) > 100: raise ToolError('请填写连接名称。')
        roots = []
        for root in body.get('roots', []):
            p = Path(root)
            if backend != 'local' or not p.is_absolute() or not p.is_dir() or p.resolve() == Path(p.anchor):
                raise ToolError('附件目录必须是服务器上存在的具体目录。')
            roots.append(str(p.resolve()))
        raw_key = body.get('api_key', '')
        if backend == 'web' and not raw_key: raise ToolError('云端连接需要只读 API 密钥。')
        if backend == 'local' and raw_key: raise ToolError('本机只读连接无需密钥。')
        encrypted = self.protect(raw_key) if raw_key else ''
        connection_id = str(uuid4())
        with self.db() as db:
            db.execute('INSERT INTO tool_connections VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?)',
                (connection_id, owner, name, backend, body['library_type'], library_id, scope,
                 json.dumps(roots), encrypted, 1, 'unchecked', None, datetime.now(timezone.utc).isoformat()))
        return self.get(connection_id, owner)

    def set_enabled(self, connection_id, owner, enabled):
        self.get(connection_id, owner)
        with self.db() as db: db.execute('UPDATE tool_connections SET enabled=? WHERE id=? AND owner=?', (int(enabled), connection_id, owner))
        return self.get(connection_id, owner)

    def delete(self, connection_id, owner):
        self.get(connection_id, owner)
        with self.db() as db: db.execute('DELETE FROM tool_connections WHERE id=? AND owner=?', (connection_id, owner))

    def checked(self, connection_id, status):
        with self.db() as db:
            db.execute('UPDATE tool_connections SET status=?, checked_at=? WHERE id=?',
                       (status, datetime.now(timezone.utc).isoformat(), connection_id))
