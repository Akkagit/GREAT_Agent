"""Durable per-account staging. Only commit creates library/document/job rows."""
from great_agent.pg import runtime as pg
import hashlib
import json
import os
import sqlite3
import time
from uuid import uuid4

from sqlalchemy import text
from pdfminer.pdfpage import PDFPage

from great_agent.db.knowledge_repository import KnowledgeConflict, KnowledgeNotFound, KnowledgeValidationError
from great_agent.knowledge.access import principal, require_current_account, require_manage, KnowledgeForbidden


def initialize(path):
    if pg.postgres(path):
        return
    with sqlite3.connect(path) as db:
        db.executescript("""
            CREATE TABLE IF NOT EXISTS knowledge_creation_sessions (
                id TEXT PRIMARY KEY, owner TEXT NOT NULL, request_id TEXT NOT NULL,
                name TEXT NOT NULL, visibility TEXT NOT NULL, source_type TEXT NOT NULL,
                status TEXT NOT NULL, expires_at REAL NOT NULL, base_id TEXT,
                commit_request TEXT, result_json TEXT, UNIQUE(owner,request_id));
            CREATE TABLE IF NOT EXISTS knowledge_creation_items (
                id TEXT PRIMARY KEY, session_id TEXT NOT NULL REFERENCES knowledge_creation_sessions(id),
                request_id TEXT NOT NULL, filename TEXT NOT NULL, status TEXT NOT NULL,
                error TEXT, sha256 TEXT, source_json TEXT, parser_name TEXT NOT NULL DEFAULT 'pdfplumber', UNIQUE(session_id,request_id));
            CREATE INDEX IF NOT EXISTS ix_creation_expiry ON knowledge_creation_sessions(status,expires_at);
        """)
        pg.lock(db)
        if 'parser_name' not in {r[1] for r in db.execute('PRAGMA table_info(knowledge_creation_items)')}:
            db.execute("ALTER TABLE knowledge_creation_items ADD COLUMN parser_name TEXT NOT NULL DEFAULT 'pdfplumber'")


def _run(db, sql, **values):
    return db.execute(text(sql),values)


class CreationSessions:
    ttl = 24 * 3600

    def __init__(self, service, parser_validator=None):
        self.parser_validator = parser_validator
        self.repository = service.repository
        self.storage = service.storage

    def _path(self,item_id):
        return self.storage.original_path(f'creation-staging/{item_id}.pdf')

    @staticmethod
    def _owner():
        require_current_account()
        actor = principal.get()
        if actor in (None,'anonymous'):
            raise KnowledgeForbidden('创建会话需要登录。')
        return actor

    def _row(self,db,identifier,*,open_only=False):
        row = _run(db,'SELECT * FROM knowledge_creation_sessions WHERE id=:id AND owner=:owner',
                   id=identifier,owner=self._owner()).mappings().first()
        if not row:
            raise KnowledgeNotFound('创建会话不存在。')
        if open_only and (row['status']!='open' or row['expires_at']<=time.time()):
            raise KnowledgeConflict('创建会话已关闭。')
        return row

    def _detail(self,db,identifier):
        row = self._row(db,identifier)
        items = _run(db,f"""SELECT id,request_id,filename,status,error,parser_name FROM knowledge_creation_items
                           WHERE session_id=:id ORDER BY {pg.creation_order(db)}""",id=identifier).mappings()
        return {**{k:row[k] for k in ('id','name','visibility','source_type','status','expires_at','base_id')},
                'items':[dict(item) for item in items]}

    def cleanup(self):
        # Writers hold the same reservation while promoting a file or committing.
        # A crash between filesystem and SQL operations is repaired on the next sweep.
        with self.repository.sessions.begin() as db:
            self.repository._begin(db)
            _run(db,"UPDATE knowledge_creation_sessions SET status='expired' WHERE status='open' AND expires_at<=:now",now=time.time())
            directory = self.storage.original_path('creation-staging')
            if directory.is_dir():
                live = {r[0] for r in _run(db,"""SELECT i.id FROM knowledge_creation_items i
                    JOIN knowledge_creation_sessions s ON s.id=i.session_id WHERE s.status='open' AND i.status='ready'""")}
                for path in directory.glob('*.pdf'):
                    if path.stem not in live:
                        path.unlink(missing_ok=True)

        # Interrupted HTTP streams have no item row yet. Their session cannot
        # accept the stream once the maximum session lifetime has elapsed.
        receiving = self.storage.original_path('creation-receiving')
        for path in receiving.glob('upload-*.part'):
            try:
                if path.stat().st_mtime < time.time()-self.ttl:
                    path.unlink(missing_ok=True)
            except (FileNotFoundError,PermissionError):
                continue

    def create(self,name,visibility,source_type,request_id):
        name = self.repository.validate_base(name,visibility,source_type)
        with self.repository.sessions.begin() as db:
            self.repository._begin(db)
            owner = self._owner()
            found = _run(db,"SELECT * FROM knowledge_creation_sessions WHERE owner=:owner AND request_id=:request",
                         owner=owner,request=request_id).mappings().first()
            if found:
                if (found['name'],found['visibility'],found['source_type'])!=(name,visibility,source_type):
                    raise KnowledgeConflict('请求标识已用于其他创建参数。')
                return self._detail(db,found['id'])
            identifier = str(uuid4())
            _run(db,"""INSERT INTO knowledge_creation_sessions
                  (id,owner,request_id,name,visibility,source_type,status,expires_at)
                  VALUES (:id,:owner,:request,:name,:visibility,:source,'open',:expires)""",
                 id=identifier,owner=owner,request=request_id,name=name,visibility=visibility,
                 source=source_type,expires=time.time()+self.ttl)
            return self._detail(db,identifier)

    def get(self,identifier):
        with self.repository.sessions() as db:
            row = self._row(db,identifier)
            if row['status']!='open' or row['expires_at']>time.time():
                return self._detail(db,identifier)
        self.cleanup()
        with self.repository.sessions() as db:
            return self._detail(db,identifier)

    def check_upload(self,identifier, *, zotero=False):
        with self.repository.sessions() as db:
            row = self._row(db,identifier,open_only=True)
            if (row['source_type']=='zotero_snapshot') != zotero:
                raise KnowledgeValidationError('文件来源与创建会话不符。')
            self.repository.validate_base(row['name'],row['visibility'],row['source_type'])

    def _item(self,db,identifier,request_id,filename,*,remote=False,reserved_item=None):
        row = _run(db,"SELECT * FROM knowledge_creation_items WHERE session_id=:id AND request_id=:request",
                   id=identifier,request=request_id).mappings().first()
        if reserved_item and (not row or row['id']!=reserved_item):
            raise KnowledgeConflict('已移除该附件，请重新选择。')
        if row:
            if row['filename']!=filename and not remote:
                raise KnowledgeConflict('文件请求标识已用于其他文件名。')
            return row
        item_id = str(uuid4())
        _run(db,"""INSERT INTO knowledge_creation_items(id,session_id,request_id,filename,status)
                 VALUES (:item,:id,:request,:filename,'failed')""",
             item=item_id,id=identifier,request=request_id,filename=filename)
        return {'id':item_id,'status':'failed'}

    def failure(self,identifier,request_id,filename,message,*,source=None,reserved_item=None):
        with self.repository.sessions.begin() as db:
            self.repository._begin(db)
            row = self._row(db,identifier,open_only=True)
            self.repository.validate_base(row['name'],row['visibility'],row['source_type'])
            if source:
                from great_agent.db.knowledge_repository import require_source_connection
                require_source_connection(db,source)
            item = self._item(db,identifier,request_id,filename,remote=source is not None,reserved_item=reserved_item)
            if item['status']!='ready':
                _run(db,"UPDATE knowledge_creation_items SET error=:message WHERE id=:id",
                     id=item['id'],message=message)

    def selected_attachment(self,identifier,request_id,selection):
        """Bind the retry key before contacting a device; replay a staged selection offline."""
        from great_agent.db.knowledge_repository import require_source_connection
        with self.repository.sessions.begin() as db:
            self.repository._begin(db)
            row = self._row(db,identifier,open_only=True)
            self.repository.validate_base(row['name'],row['visibility'],row['source_type'])
            require_source_connection(db,{**selection,'owner':self._owner()})
            name = selection['attachment_key']+'.pdf'
            item = self._item(db,identifier,request_id,name,remote=True)
            saved = json.loads(item.get('source_json') or '{}')
            previous = saved.get('selection')
            if previous and previous.get('expected_server_id')=='' and saved.get('server_id'):
                # Older receipts serialized an omitted precondition as ''. Such a receipt
                # could only capture a named instance when the request was unpinned.
                previous['expected_server_id'] = None
            if previous and previous!=selection:
                raise KnowledgeConflict('文件请求标识已用于其他附件。')
            if item['status']=='ready':
                return item['id'],self._detail(db,identifier)
            _run(db,"UPDATE knowledge_creation_items SET source_json=:source WHERE id=:id",
                 source=json.dumps({'selection':selection}),id=item['id'])
            return item['id'],None

    def stage(self,identifier,request_id,filename,path,*,source=None,parser_name='pdfplumber',reserved_item=None):
        self.check_upload(identifier,zotero=source is not None)
        try:
            if self.parser_validator:
                self.parser_validator(parser_name)
            elif parser_name != 'pdfplumber':
                raise ValueError('解析器不可用。')
            extension,_ = self.storage._filename_type(filename)
            if extension!='.pdf' or not 0 < path.stat().st_size <= self.storage.max_upload_bytes:
                raise ValueError('请选择大小符合限制的 PDF 文件。')
            with path.open('rb') as stream:
                if not stream.read(1024).lstrip().startswith(b'%PDF-'):
                    raise ValueError('PDF 文件头无效。')
                stream.seek(0)
                try:
                    if next(PDFPage.get_pages(stream,maxpages=1),None) is None:
                        raise ValueError()
                except Exception as error:
                    raise ValueError('无法读取 PDF 页面。') from error
                stream.seek(0)
                digest = hashlib.file_digest(stream,'sha256').hexdigest()
            if source and (source.get('sha256')!=digest or source.get('owner')!=self._owner()):
                raise ValueError('来源校验失败。')
        except ValueError as error:
            self.failure(identifier,request_id,filename,str(error),source=source,reserved_item=reserved_item)
            raise
        with self.repository.sessions.begin() as db:
            self.repository._begin(db)
            row = self._row(db,identifier,open_only=True)
            self.repository.validate_base(row['name'],row['visibility'],row['source_type'])
            if source:
                from great_agent.db.knowledge_repository import require_source_connection
                require_source_connection(db,source)
            item = self._item(db,identifier,request_id,filename,remote=source is not None,reserved_item=reserved_item)
            source_json = json.dumps(source,sort_keys=True) if source else None
            if item['status']=='ready':
                previous = json.loads(item['source_json'] or '{}')
                current = dict(source or {})
                for provenance in (previous,current):
                    provenance.pop('fetched_at',None)
                if item['sha256']!=digest or item['parser_name']!=parser_name or previous!=current:
                    raise KnowledgeConflict('文件请求标识已用于其他内容。')
                return self._detail(db,identifier)
            target = self._path(item['id'])
            target.parent.mkdir(parents=True,exist_ok=True)
            # Both paths are server-owned, on the same storage volume.
            os.replace(path,target)
            _run(db,"""UPDATE knowledge_creation_items SET status='ready',filename=:filename,error=NULL,sha256=:sha,source_json=:source,parser_name=:parser
                       WHERE id=:id""",id=item['id'],filename=filename,sha=digest,source=source_json,parser=parser_name)
            return self._detail(db,identifier)

    def remove(self,identifier,item_id=None):
        with self.repository.sessions.begin() as db:
            self.repository._begin(db)
            row = self._row(db,identifier)
            if item_id is None and row['status']=='cancelled':
                return self._detail(db,identifier)
            self._row(db,identifier,open_only=True)
            if item_id:
                changed = _run(db,'DELETE FROM knowledge_creation_items WHERE session_id=:id AND id=:item',
                               id=identifier,item=item_id)
                if not changed.rowcount:
                    raise KnowledgeNotFound('文件不存在。')
            else:
                _run(db,"UPDATE knowledge_creation_sessions SET status='cancelled' WHERE id=:id",id=identifier)
            result = self._detail(db,identifier)
        self.cleanup()
        return result

    def commit(self, identifier, request_id, *, ready_request_ids=None):
        with self.repository.sessions.begin() as db:
            self.repository._begin(db)
            row = self._row(db,identifier)
            if row['status']=='committed':
                if row['commit_request'] != request_id:
                    raise KnowledgeConflict('该会话已通过其他请求提交。')
                require_manage(db,row['base_id'])
                return json.loads(row['result_json'])
            self._row(db,identifier,open_only=True)
            items = list(_run(db,f"SELECT * FROM knowledge_creation_items WHERE session_id=:id ORDER BY {pg.creation_order(db)}",
                              id=identifier).mappings())
            # 只提交用户明确选中的已接收文件，仍在同一事务中验证。
            if ready_request_ids is not None:
                selected = set(ready_request_ids)
                items = [item for item in items if item['request_id'] in selected]
                if len(items) != len(selected):
                    raise KnowledgeConflict('所选暂存文件已变化，请重新打开创建表单。')
            if not items or any(item['status'] != 'ready' for item in items):
                raise KnowledgeConflict('请至少上传一份有效 PDF，并重试或移除失败的文件。')
            base = self.repository._create_base(db,row['name'],row['visibility'],row['source_type'])
            accepted = []
            for item in items:
                if self.parser_validator:
                    self.parser_validator(item['parser_name'])
                staged = self._path(item['id'])
                if not staged.is_file():
                    raise KnowledgeConflict('暂存文件不可用。')
                sha = item['sha256']
                blob = dict(sha256=sha, size_bytes=staged.stat().st_size, media_type='application/pdf',
                            original_relpath=self.storage.blob_relpath(sha,'.pdf'))
                source = json.loads(item['source_json']) if item['source_json'] else None
                if source and source.get('backend') == 'connector':
                    # This session's visibility was explicitly chosen when it
                    # was created. Carry that choice into the same commit fence.
                    source['connector_publish_to_shared_library'] = row['visibility'] == 'shared'
                accepted.append(self.repository._register_upload(db,base['id'],filename=item['filename'],
                                parser_name=item['parser_name'],source=source,**blob))
            # Check all connection/permission/registration constraints before publishing originals.
            for item in items:
                stored = self.storage.store_file(self._path(item['id']),item['filename'])
                if stored['sha256']!=item['sha256']:
                    raise KnowledgeConflict('暂存文件内容发生变化。')
            require_manage(db,base['id'])
            result = {'base':base,'items':accepted}
            _run(db,"""UPDATE knowledge_creation_sessions SET status='committed',base_id=:base,
                    commit_request=:request,result_json=:result WHERE id=:id""",
                 id=identifier,base=base['id'],request=request_id,result=json.dumps(result,ensure_ascii=False))
        self.cleanup()
        return result
