from great_agent.pg import runtime as pg
from contextlib import contextmanager
import json
import time
from uuid import UUID,uuid4
from fastapi import APIRouter,Depends,Request
from pydantic import Field
from great_agent.api.skills import identity
from great_agent.api.dependencies import get_services
from great_agent.api.knowledge import service as knowledge_service
from great_agent.api.tool_services import Input,store,connect,import_pdf,Import
from great_agent.tools.zotero import ToolError, attachment_snapshot, verified_download

router=APIRouter(prefix='/api/v1/tool-services/sync',tags=['zotero-sync'])


def require_base(knowledge,base_id):
    from great_agent.db.knowledge_repository import KnowledgeNotFound
    try: return knowledge.repository.get_base(str(base_id),manage=True)
    except KnowledgeNotFound: raise ToolError('目标知识库不存在。',404) from None


@contextmanager
def sync_write(store,knowledge,base_id,connection_id,owner):
    with store.db() as db:
        pg.lock(db)
        # Reserve the write before rechecking the actor and connection. Remote
        # reads and attachment imports can outlive a login or permission grant.
        require_base(knowledge,base_id)
        connection=db.execute("""SELECT c.backend FROM tool_connections c, tool_services s
                WHERE c.id=? AND c.owner=? AND c.enabled=1 AND s.id='zotero' AND s.enabled=1""",
                (str(connection_id),owner)).fetchone()
        if not connection:
            raise ToolError('连接已撤销或停用。',409)
        from great_agent.knowledge.access import can_create_shared
        if connection['backend']=='local' and (pg.postgres(db) or not can_create_shared()):
            raise ToolError('服务器本机连接需要管理员权限。',403)
        yield db


class Check(Input):
    base_id:UUID
    start:int=Field(default=0,ge=0,le=100000)


class Apply(Input):
    plan_id:UUID
    confirmed:bool


@router.post('/{connection_id}/check')
def check(connection_id:UUID,body:Check,request:Request,s=Depends(store),account=Depends(identity),knowledge=Depends(knowledge_service)):
    require_base(knowledge,body.base_id)
    s.get(str(connection_id),account.key,secret=True)
    with s.db() as db:
        scope=(str(connection_id),account.key,str(body.base_id))
        total=db.execute("""SELECT count(DISTINCT attachment_key) FROM tool_imports
            WHERE connection_id=? AND owner=? AND base_id=?""",scope).fetchone()[0]
        rows=db.execute("""SELECT id,attachment_key,provenance FROM (
            SELECT id,attachment_key,provenance,row_number() OVER
            (PARTITION BY attachment_key ORDER BY created_at DESC,id DESC) AS position
            FROM tool_imports WHERE connection_id=? AND owner=? AND base_id=?)
            WHERE position=1 ORDER BY attachment_key LIMIT 10 OFFSET ?""",(*scope,body.start)).fetchall()
    items=[]
    with connect(request,s,account,connection_id) as (api,connection):
        for record in rows:
            attachment=record['attachment_key']
            source=json.loads(record['provenance'])
            try:
                snapshot=attachment_snapshot(api,attachment)
                version=snapshot['attachment_version']
                server=snapshot['server_id']
                previous=source.get('attachment_version',0)
                version_changed=(version!=previous or server!=source.get('server_id',''))
                verify_hash=(version_changed or not version or (not server and connection['backend']!='web'))
                digest=source['sha256']
                if verify_hash:
                    staging=knowledge.storage.original_path('staging')
                    staging.mkdir(parents=True,exist_ok=True)
                    target=staging/('sync-'+str(uuid4())+'.part')
                    try:
                        digest=verified_download(api,snapshot,target,knowledge.storage.max_upload_bytes)['sha256']
                    finally:
                        target.unlink(missing_ok=True)
            except ToolError as error:
                if error.status in (409,429,504) or (error.status==502 and '不存在' not in error.message):
                    raise
                items.append({'attachment_key':attachment,'title':source.get('filename',attachment),
                              'status':'unavailable','message':error.message})
                continue
            changed=version_changed or digest!=source['sha256']
            metadata_changed=(any(source.get(k)!=snapshot[k] for k in
                                  ('parent_item_key','parent_item_version','metadata_hash'))
                              or set(source.get('collection_keys',[]))!=set(snapshot['collection_keys']))
            item={'attachment_key':attachment,'title':snapshot['title'],'old_version':previous,'remote_version':version,
                  'content_changed':digest!=source['sha256'],'metadata_changed':metadata_changed,
                  'status':'changed' if changed else ('metadata_updated' if metadata_changed else 'unchanged')}
            binding=(str(connection_id),str(body.base_id),attachment)
            with sync_write(s,knowledge,body.base_id,connection_id,account.key) as db:
                current=db.execute("""SELECT id,provenance FROM tool_imports WHERE connection_id=? AND base_id=?
                    AND attachment_key=? ORDER BY created_at DESC,id DESC LIMIT 1""",binding).fetchone()
                if not current or current['id']!=record['id'] or current['provenance']!=record['provenance']:
                    raise ToolError('来源已更新，请重新检查。',409)
                if changed:
                    plan=str(uuid4())
                    db.execute("""INSERT INTO tool_sync_plans
                        (id,owner,connection_id,base_id,attachment_key,remote_version,server_id,created_at,status)
                        VALUES (?,?,?,?,?,?,?,?,?)""",
                        (plan,account.key,*binding,version,server,time.time(),'pending'))
                    db.execute('INSERT INTO tool_sync_plan_content VALUES (?,?,?)',
                               (plan,digest,source.get('parser_name','pdfplumber')))
                    item['plan_id']=plan
                else:
                    if metadata_changed:
                        source.update(snapshot,item_key=snapshot['parent_item_key'] or attachment)
                        db.execute('UPDATE tool_imports SET provenance=? WHERE id=?',
                                   (json.dumps(source,ensure_ascii=False),record['id']))
                    db.execute('INSERT INTO tool_sync_state(connection_id,base_id,attachment_key,remote_version,server_id,checked_at) VALUES (?,?,?,?,?,?) ON CONFLICT(connection_id,base_id,attachment_key) DO UPDATE SET remote_version=excluded.remote_version,server_id=excluded.server_id,checked_at=excluded.checked_at',
                               (*binding,version,server,time.time()))
            items.append(item)
    return {'items':items,'total':total,'start':body.start,'limit':10,
        'notice':'仅检查此连接已导入的附件；缺失或删除不会删除历史材料。笔记推送仍需报告预览确认。'}


@router.post('/{connection_id}/apply',status_code=202)
def apply(connection_id:UUID,body:Apply,request:Request,s=Depends(store),account=Depends(identity),
          knowledge=Depends(knowledge_service),services=Depends(get_services)):
    if body.confirmed is not True: raise ToolError('请明确确认应用更新。')
    with s.db() as db: row=db.execute('''SELECT p.*,c.sha256,c.parser_name FROM tool_sync_plans p
        LEFT JOIN tool_sync_plan_content c ON c.plan_id=p.id WHERE p.id=? AND p.owner=? AND p.connection_id=?''',
        (str(body.plan_id),account.key,str(connection_id))).fetchone()
    if not row: raise ToolError('同步计划不存在。',404)
    require_base(knowledge,row['base_id'])
    if not row['sha256'] or time.time()-row['created_at']>900: raise ToolError('更新检查已过期，请重新检查。',409)
    result=import_pdf(connection_id,Import(base_id=row['base_id'],attachment_key=row['attachment_key'],
        publish_to_shared_library=True,parser=row['parser_name'],expected_version=row['remote_version'],
        expected_server_id=row['server_id'],expected_sha256=row['sha256']),request,s,account,knowledge,services)
    source=result['source']
    if source['attachment_version']!=row['remote_version']:
        # Registration retains its own verified immutable source; never advance
        # the reviewed watermark over an additional unreviewed remote version.
        raise ToolError('下载时附件版本变化，请重新检查更新。',409)
    with sync_write(s,knowledge,row['base_id'],connection_id,account.key) as db:
        latest=db.execute("""SELECT provenance FROM tool_imports WHERE connection_id=? AND base_id=?
            AND attachment_key=? ORDER BY created_at DESC,id DESC LIMIT 1""",
            (str(connection_id),row['base_id'],row['attachment_key'])).fetchone()
        registered=json.loads(latest[0]) if latest else {}
        if any(registered.get(k)!=source.get(k) for k in ('sha256','server_id','attachment_version','metadata_hash')):
            raise ToolError('来源已再次更新，请重新检查。',409)
        db.execute('INSERT INTO tool_sync_state(connection_id,base_id,attachment_key,remote_version,server_id,checked_at) VALUES (?,?,?,?,?,?) ON CONFLICT(connection_id,base_id,attachment_key) DO UPDATE SET remote_version=excluded.remote_version,server_id=excluded.server_id,checked_at=excluded.checked_at',
            (str(connection_id),row['base_id'],row['attachment_key'],row['remote_version'],row['server_id'],time.time()))
        db.execute("UPDATE tool_sync_plans SET status='applied' WHERE id=?",(str(body.plan_id),))
    return result

