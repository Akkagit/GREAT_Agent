"""Authenticated tool gateway, with explicit confirmed note writes only."""
from great_agent.pg import runtime as pg
from contextlib import contextmanager
from datetime import datetime, timezone
from pathlib import Path
from threading import Lock
import time
from typing import Literal
from uuid import UUID, uuid4
import html
import json
import secrets
import hashlib

from fastapi import APIRouter, Depends, Request, Response
from pydantic import BaseModel, ConfigDict, Field, SecretStr

from great_agent.api.knowledge import service as knowledge_service, parser_registry
from great_agent.api.dependencies import get_services
from great_agent.api.skills import identity
from great_agent.tools.zotero import ZoteroAPI, ToolError, attachment_snapshot, verified_download, key

router = APIRouter(prefix='/api/v1/tool-services', tags=['tool-services'])


class Input(BaseModel):
    model_config = ConfigDict(extra='forbid')


class Connection(Input):
    name: str = Field(min_length=1, max_length=100)
    backend: Literal['local', 'web']
    library_type: Literal['users', 'groups'] = 'users'
    library_id: str = Field(pattern=r'^\d{1,20}$')
    collection_key: str = Field(default='', pattern=r'^([A-Z0-9]{8})?$')
    api_key: SecretStr = Field(default=SecretStr(''), max_length=256)
    roots: list[str] = Field(default_factory=list, max_length=10)


class State(Input):
    enabled: bool


class Attachment(Input):
    attachment_key: str = Field(pattern=r'^[A-Z0-9]{8}$')
    parser: str = Field(default='pdfplumber', pattern=r'^(pdfplumber|docling|skill:[a-f0-9]{32})$')
    expected_version: int | None = Field(default=None,ge=0)
    expected_server_id: str | None = Field(default=None,max_length=200)


class Import(Attachment):
    base_id: UUID
    publish_to_shared_library: Literal[True]
    expected_sha256: str | None = Field(default=None,pattern=r'^[a-f0-9]{64}$')


class StageAttachment(Attachment):
    request_id: UUID


class PublishNotes(Input):
    document_id: UUID
    publish_to_shared_library: Literal[True]
    start: int = Field(default=0, ge=0, le=1000000)
    include_attachment_key: str = Field(default='', pattern=r'^([A-Z0-9]{8})?$')
    preview_sha256: str = Field(pattern=r'^[a-f0-9]{64}$')


class NotePreview(Input):
    text: str = Field(min_length=1,max_length=60000)


class ConfirmNote(Input):
    confirmed: Literal[True]


def store(request: Request, response: Response):
    response.headers['Cache-Control'] = 'no-store'
    return request.app.state.tool_store


@router.patch('/zotero/connections/{connection_id}/write-access')
def write_access(connection_id: UUID, body: State, s=Depends(store), account=Depends(identity)):
    s.set_write(str(connection_id), account.key, body.enabled)
    return {'write_enabled': body.enabled}


@router.get('/zotero/connections/{connection_id}/items/{item_key}/notes')
def notes(connection_id: UUID, item_key: str, request: Request, start: int=0,
          s=Depends(store),account=Depends(identity)):
    if not 0<=start<=1000000: raise ToolError('分页参数无效。')
    with connect(request,s,account,connection_id) as (api,_): payload=api.notes(item_key,start)
    return {**payload,'preview_sha256':note_digest(payload)}


def note_digest(payload):
    return hashlib.sha256(json.dumps(payload,ensure_ascii=False,sort_keys=True).encode()).hexdigest()


@router.get('/zotero/connections/{connection_id}/items/{item_key}/export')
def export(connection_id: UUID,item_key: str,request: Request,format: Literal['bibtex','ris']='bibtex',
           s=Depends(store),account=Depends(identity)):
    with connect(request,s,account,connection_id) as (api,_): value=api.export(item_key,format)
    return Response(value,media_type='text/plain; charset=utf-8',headers={'Cache-Control':'no-store',
        'Content-Disposition':f'attachment; filename="zotero-{item_key}.{format}"'})


@router.post('/zotero/connections/{connection_id}/items/{item_key}/publish-notes')
def publish_notes(connection_id: UUID,item_key: str,body: PublishNotes,request: Request,
                  s=Depends(store),account=Depends(identity),knowledge=Depends(knowledge_service)):
    from great_agent.db.knowledge_repository import KnowledgeNotFound
    try:
        document = knowledge.repository.get_document(str(body.document_id))
        knowledge.repository.get_base(document['base_id'],manage=True)
    except KnowledgeNotFound: raise ToolError('目标文献不存在。',404) from None
    with s.db() as db:
        source=db.execute('SELECT provenance FROM tool_imports WHERE connection_id=? AND owner=? AND document_id=?',
            (str(connection_id),account.key,str(body.document_id))).fetchall()
    if not any(json.loads(row[0]).get('item_key')==item_key for row in source):
        raise ToolError('请先将此条目的 PDF 导入目标共享文献。',409)
    with connect(request,s,account,connection_id) as (api,_):
        payload=api.notes(item_key,body.start)
        if body.include_attachment_key:
            attachment=api.item(body.include_attachment_key)
            if attachment['data'].get('parentItem')!=item_key: raise ToolError('附件不属于当前条目。',403)
            payload=api.notes(body.include_attachment_key,body.start)
        if note_digest(payload)!=body.preview_sha256:
            raise ToolError('笔记内容已变化，请重新查看后再确认共享。',409)
    payload.update(document_id=str(body.document_id),item_key=item_key,
                   notes_target=body.include_attachment_key or item_key,
                   published_at=datetime.now(timezone.utc).isoformat(),source_kind='zotero_personal_notes')
    s.get(str(connection_id),account.key,secret=True)
    from great_agent.api.tool_sync import sync_write
    with sync_write(s,knowledge,document['base_id'],connection_id,account.key) as db:
        db.execute('INSERT INTO tool_note_snapshots VALUES (?,?,?,?,?,?)',
            (str(uuid4()),str(body.document_id),account.key,str(connection_id),json.dumps(payload,ensure_ascii=False),payload['published_at']))
    return {'published':True,'count':len(payload['items'])}


@router.post('/zotero/connections/{connection_id}/items/{item_key}/note-previews')
def note_preview(connection_id: UUID,item_key: str,body: NotePreview,request: Request,
                 s=Depends(store),account=Depends(identity)):
    if not s.write_enabled(str(connection_id)): raise ToolError('请先在工具服务中启用此连接的报告写回。',403)
    with connect(request,s,account,connection_id) as (api,conn):
        if conn['backend']!='web': raise ToolError('报告写回请使用云端连接。')
        row=api.item(item_key)
        if row['data'].get('itemType') in ('note','annotation','attachment'): raise ToolError('请选择书目条目作为目标。')
    preview_id=str(uuid4()); note_key=''.join(secrets.choice('23456789ABCDEFGHIJKLMNPQRSTUVWXYZ') for _ in range(8))
    content='<h1>GREAT Assistant 分析报告</h1><p>由用户确认保存；内容由 AI 辅助生成，请对照论文核验。</p><pre>'+html.escape(body.text)+'</pre>'
    title=str(row['data'].get('title','未命名条目'))[:500]
    with s.db() as db:
        db.execute('INSERT INTO tool_note_previews VALUES (?,?,?,?,?,?,?,?,?,?,?)',
            (preview_id,str(connection_id),account.key,item_key,row['version'],note_key,content,title,time.time(),'pending',secrets.token_hex(16)))
    return {'id':preview_id,'title':title,'text':body.text,'library_type':conn['library_type'],'library_id':conn['library_id'],'expires_in':900}


@router.post('/zotero/note-previews/{preview_id}/confirm')
def confirm_note(preview_id: UUID,body: ConfirmNote,request: Request,s=Depends(store),account=Depends(identity)):
    with s.db() as db:
        row=db.execute('SELECT * FROM tool_note_previews WHERE id=? AND owner=?',(str(preview_id),account.key)).fetchone()
    if not row: raise ToolError('预览不存在。',404)
    if not s.write_enabled(row['connection_id']): raise ToolError('此连接的写回权限已关闭。',403)
    with connect(request,s,account,row['connection_id']) as (api,_):
        if row['status']=='saved': return {'key':row['note_key'],'duplicate':True}
        if time.time()-row['created_at']>900: raise ToolError('预览已过期，请重新预览。',409)
        result=api.save_note(row['parent_key'],row['parent_version'],row['note_key'],row['html'],row['write_token'])
    with s.db() as db: db.execute("UPDATE tool_note_previews SET status='saved' WHERE id=?",(str(preview_id),))
    return result


def require_admin(account):
    if not account.can_manage: raise ToolError('需要管理员权限。', 403)


@contextmanager
def connect(request, s, account, connection_id):
    from great_agent.tools.source_gateway import SourceGateway
    from great_agent.api.connectors import repository
    gateway = SourceGateway(s, account.key, allow_local=account.can_manage,
        factory=getattr(request.app.state, 'zotero_factory', None), connector_repository=repository(request))
    with gateway.open(connection_id) as value:
        yield value


@router.get('')
def catalog(s=Depends(store), account=Depends(identity)):
    return {'items': [{'id': 'zotero', 'name': 'Zotero', 'version': '2.0', 'transport': 'official-api',
                       'installed': True, 'enabled': s.service_enabled(), 'read_only': True, 'optional_report_write': True,
                       'capabilities': ['文献检索', '分类浏览', 'PDF 附件导入','笔记与批注','BibTeX/RIS 导出','确认后报告写回']}], 'can_manage': account.can_manage}


@router.patch('/zotero')
def service_state(body: State, s=Depends(store), account=Depends(identity)):
    require_admin(account); s.set_service(body.enabled)
    return {'enabled': body.enabled}


@router.get('/zotero/connections')
def connections(s=Depends(store), account=Depends(identity)):
    return {'items': s.list(account.key), 'can_manage_local': account.can_manage}


@router.post('/zotero/connections', status_code=201)
def create(body: Connection, s=Depends(store), account=Depends(identity)):
    data = body.model_dump(); data['api_key'] = body.api_key.get_secret_value()
    return s.create(account.key, account.can_manage, data)


@router.patch('/zotero/connections/{connection_id}')
def set_enabled(connection_id: UUID, body: State, s=Depends(store), account=Depends(identity)):
    return s.set_enabled(str(connection_id), account.key, body.enabled)


@router.delete('/zotero/connections/{connection_id}')
def remove(connection_id: UUID, s=Depends(store), account=Depends(identity)):
    s.delete(str(connection_id), account.key)
    return {'deleted': True}


@router.post('/zotero/connections/{connection_id}/test')
def test(connection_id: UUID, request: Request, s=Depends(store), account=Depends(identity)):
    # Check ownership before persisting health, including on failed connections.
    s.get(str(connection_id), account.key)
    try:
        with connect(request, s, account, connection_id) as (api, _): result = api.test()
    except ToolError:
        s.checked(str(connection_id), 'unavailable'); raise
    s.checked(str(connection_id), 'connected')
    return result


@router.get('/zotero/connections/{connection_id}/collections')
def collections(connection_id: UUID, request: Request, start: int = 0, s=Depends(store), account=Depends(identity)):
    if start < 0 or start > 1000000: raise ToolError('分页参数无效。')
    with connect(request, s, account, connection_id) as (api, _): return api.collections(start)


@router.get('/zotero/connections/{connection_id}/items')
def items(connection_id: UUID, request: Request, q: str = '', tag: str = '', collection: str = '', start: int = 0,
          s=Depends(store), account=Depends(identity)):
    if start < 0 or start > 1000000 or len(q) > 300 or len(tag) > 200: raise ToolError('搜索参数无效。')
    with connect(request, s, account, connection_id) as (api, _):
        return api.items(query=q, tag=tag, collection=collection, start=start)


@router.get('/zotero/connections/{connection_id}/items/{item_key}/attachments')
def attachments(connection_id: UUID, item_key: str, request: Request, start: int = 0,
                s=Depends(store), account=Depends(identity)):
    if start < 0 or start > 1000000: raise ToolError('分页参数无效。')
    with connect(request, s, account, connection_id) as (api, _): return api.attachments(item_key, start)


@router.get('/zotero/connections/{connection_id}/collection-items')
def collection_items(connection_id:UUID, collection:str, request:Request, include_children:bool=False,
                     collection_index:int=0,start:int=0,expected_server_id:str|None=None,
                     expected_collection_key:str|None=None,base_id:UUID|None=None,q:str='',
                     s=Depends(store),account=Depends(identity),knowledge=Depends(knowledge_service)):
    """One metadata page per refresh, within the selected classification."""
    root = key(collection)
    if len(q) > 300:
        raise ToolError('搜索文本超过限制。')
    if not 0<=collection_index<=100 or not 0<=start<=1000000:
        raise ToolError('分页参数无效。')
    if base_id:
        from great_agent.api.tool_sync import require_base
        require_base(knowledge,base_id)
    scope = [root]
    limited = False
    with connect(request,s,account,connection_id) as (api,connection):
        server = expected_server_id
        if include_children:
            if connection['collection_key']:
                raise ToolError('该连接仅授权单个分类。',403)
            children = {}
            offset = 0
            for _ in range(4):
                page = api.collections(start=offset)
                if server is not None and api.server_id!=server:
                    raise ToolError('Zotero 实例已变化，请从首页刷新。',409)
                server = api.server_id
                rows = page['items'][:25]
                for row in rows:
                    children.setdefault(row['parent'],set()).add(key(row['key']))
                offset += len(rows)
                if not rows or (page.get('total_known') and offset>=page['total']):
                    break
            else:
                limited = True
            for parent in scope:
                scope.extend(child for child in sorted(children.get(parent,())) if child not in scope)
        if collection_index>=len(scope) or (expected_collection_key and scope[collection_index]!=expected_collection_key):
            raise ToolError('分类结构已变化，请从首页刷新。',409)
        chosen = scope[collection_index]
        search = {'query': q} if q else {}
        page = api.items(collection=chosen, start=start, **search)
        if server is not None and api.server_id!=server:
            raise ToolError('Zotero 实例已变化，请从首页刷新。',409)
        server = api.server_id
    items = page['items'][:25]
    if base_id and items:
        from great_agent.api.tool_sync import sync_write
        with sync_write(s,knowledge,base_id,connection_id,account.key) as db:
            keys = [key(item['key']) for item in items]
            slots = ','.join('?' for _ in keys)
            parent_expr = "provenance::jsonb->>'item_key'" if pg.postgres(db) else "json_extract(provenance,'$.item_key')"
            imported = db.execute(f"""SELECT {parent_expr} AS parent,attachment_key
                FROM tool_imports WHERE connection_id=? AND owner=? AND base_id=?
                AND {parent_expr} IN ({slots}) GROUP BY parent,attachment_key""",
                (str(connection_id),account.key,str(base_id),*keys)).fetchall()
            for item in items:
                item['imported_attachment_keys']=[row['attachment_key'] for row in imported if row['parent']==item['key']]
    next_start = page.get('next_start')
    total = page.get('total',start+len(items))
    if 'next_start' not in page and items and (not page.get('total_known') or start+len(items)<total):
        # Older devices estimate total from this page when Zotero omits Total-Results.
        next_start = start+len(items)
    next_index = collection_index if next_start is not None else collection_index+1
    cursor = None
    if next_index<len(scope):
        cursor = dict(collection_index=next_index,start=next_start or 0,
                      expected_collection_key=scope[next_index],expected_server_id=server)
    return {'items':items,'collection_key':chosen,'server_id':server,'next_cursor':cursor,
            'total':total,'total_known':bool(page.get('total_known')),'start':start,
            'source_version':page.get('source_version',''),
            'coverage':{'collection_count':len(scope),'collection_index':collection_index,
                        'hierarchy_truncated':limited,'returned':len(items)}}


@contextmanager
def download_attachment(connection_id, body, request, s, account, knowledge):
    staging = knowledge.storage.original_path('staging')
    staging.mkdir(parents=True, exist_ok=True)
    target = staging / ('zotero-' + str(uuid4()) + '.part')
    try:
        with connect(request,s,account,connection_id) as (api,connection):
            snapshot = attachment_snapshot(api,body.attachment_key)
            if body.expected_version is not None and snapshot['attachment_version']!=body.expected_version:
                raise ToolError('附件再次更新，请重新检查。',409)
            if body.expected_server_id is not None and body.expected_server_id!=snapshot['server_id']:
                raise ToolError('Zotero 实例已变化，请重新检查。',409)
            source = verified_download(api,snapshot,target,knowledge.storage.max_upload_bytes)
            source.update(connection_id=str(connection_id),owner=account.key,backend=connection['backend'],parser_name=body.parser,
                          library_type=connection['library_type'],library_id=connection['library_id'],
                          fetched_at=datetime.now(timezone.utc).isoformat())
        s.get(str(connection_id),account.key,secret=True)
        yield source,target
    finally:
        target.unlink(missing_ok=True)


@router.post('/zotero/connections/{connection_id}/creation-sessions/{session_id}/attachments')
def stage_attachment(connection_id: UUID, session_id:UUID, body:StageAttachment,request:Request,
                     s=Depends(store),account=Depends(identity),knowledge=Depends(knowledge_service),
                     services=Depends(get_services)):
    from great_agent.db.knowledge_repository import KnowledgeConflict,KnowledgeNotFound
    creation = knowledge.creation
    identifier, request_id = str(session_id),str(body.request_id)
    try:
        creation.check_upload(identifier,zotero=True)
        conn = s.get(str(connection_id),account.key,secret=True)
        if conn['backend'] not in ('local','bridge','connector'):
            raise ToolError('建库请选择本机或已配对设备。')
        parser_registry(knowledge,services).validate_selection(body.parser)
        selection = {**body.model_dump(mode='json',exclude={'request_id'}),'connection_id':str(connection_id)}
        reserved_item,replay = creation.selected_attachment(identifier,request_id,selection)
        if replay:
            return replay
        try:
            with download_attachment(connection_id,body,request,s,account,knowledge) as (source,target):
                source['selection'] = selection
                return creation.stage(identifier,request_id,source['filename'],target,source=source,
                                      parser_name=body.parser,reserved_item=reserved_item)
        except ToolError as error:
            creation.failure(identifier,request_id,body.attachment_key+'.pdf',error.message,
                             source={'connection_id':str(connection_id),'owner':account.key},reserved_item=reserved_item)
            raise
    except KnowledgeNotFound as error:
        raise ToolError(str(error),404) from None
    except KnowledgeConflict as error:
        raise ToolError(str(error),409) from None
    except ValueError as error:
        raise ToolError(str(error)) from None


@router.post('/zotero/connections/{connection_id}/imports', status_code=202)
def import_pdf(connection_id: UUID, body: Import, request: Request, s=Depends(store), account=Depends(identity),
               knowledge=Depends(knowledge_service), services=Depends(get_services)):
    from great_agent.db.knowledge_repository import KnowledgeNotFound, KnowledgeValidationError
    try:
        knowledge.repository.get_base(str(body.base_id),manage=True)
        parser_registry(knowledge, services).validate_selection(body.parser)
        with download_attachment(connection_id,body,request,s,account,knowledge) as (source,target):
            if source.get('backend') == 'connector':
                source['connector_publish_to_shared_library'] = body.publish_to_shared_library
            if body.expected_sha256 and source['sha256']!=body.expected_sha256:
                raise ToolError('附件内容再次变化，请重新检查。',409)
            result = knowledge.register_staged_upload(str(body.base_id),source['filename'],target,body.parser,source=source)
            result['source'] = {k:v for k,v in source.items() if k not in ('owner','connection_id','selection')}
            return result
    except KnowledgeNotFound:
        raise ToolError('目标知识库不存在。', 404) from None
    except (KnowledgeValidationError, ValueError) as error:
        raise ToolError(str(error)) from None
