"""Outbound-only, account-scoped Zotero device queue. No arbitrary RPC methods."""
from great_agent.pg import runtime as pg
from contextlib import contextmanager
from datetime import datetime, timezone
import hashlib
import json
from pathlib import Path
import secrets
import sqlite3
import time
from uuid import uuid4

from .zotero import ToolError, key

OPERATIONS={'test','collections','items','item','attachments','notes','export','download'}
MAX_RESULT=4*1024*1024
MAX_PDF=50*1024*1024


def digest(value): return hashlib.sha256(value.encode()).hexdigest()


def initialize_bridge(path):
    if pg.postgres(path):
        return
    with sqlite3.connect(path) as db:
        db.executescript('''
        CREATE TABLE IF NOT EXISTS tool_bridge_pairs(code_hash TEXT PRIMARY KEY,owner TEXT NOT NULL,name TEXT NOT NULL,
            library_type TEXT NOT NULL,library_id TEXT NOT NULL,collection_key TEXT NOT NULL,expires REAL NOT NULL);
        CREATE TABLE IF NOT EXISTS tool_bridge_devices(connection_id TEXT PRIMARY KEY,owner TEXT NOT NULL,
            token_hash TEXT UNIQUE NOT NULL,revoked INTEGER NOT NULL DEFAULT 0,last_seen REAL NOT NULL DEFAULT 0);
        CREATE TABLE IF NOT EXISTS tool_bridge_pair_status(pairing_id TEXT PRIMARY KEY,code_hash TEXT UNIQUE NOT NULL,
            owner TEXT NOT NULL,expires REAL NOT NULL,connection_id TEXT);
        CREATE TABLE IF NOT EXISTS tool_bridge_jobs(id TEXT PRIMARY KEY,connection_id TEXT NOT NULL,
            operation TEXT NOT NULL,arguments TEXT NOT NULL,status TEXT NOT NULL,result TEXT,expires REAL NOT NULL);
        CREATE INDEX IF NOT EXISTS tool_bridge_job_queue ON tool_bridge_jobs(connection_id,status,expires);
        ''')


class BridgeStore:
    def __init__(self,path):
        self.path=(path if pg.postgres(path) else Path(path)); initialize_bridge(path)
        self.files=self.path.parent/'tool_bridge_staging'

    @contextmanager
    def db(self):
        if pg.postgres(self.path):
            with self.path.store() as db:
                yield db
            return
        db=sqlite3.connect(self.path,timeout=15);db.row_factory=sqlite3.Row
        try:
            with db: yield db
        finally: db.close()

    def create_pair(self,owner,name,library_type,library_id,collection_key):
        if library_type not in ('users','groups') or not str(library_id).isdigit() or len(str(library_id))>20:
            raise ToolError('文献库配置无效。')
        if collection_key:key(collection_key)
        if not name.strip() or len(name)>100:raise ToolError('设备名称无效。')
        code=secrets.token_urlsafe(24);pairing_id=str(uuid4());expires=time.time()+300
        with self.db() as db:
            pg.lock(db)
            db.execute('DELETE FROM tool_bridge_pairs WHERE expires<?',(time.time(),))
            # Keep a consumed/expired attempt long enough for the originating
            # browser tab to resolve its exact result without guessing by name.
            db.execute('DELETE FROM tool_bridge_pair_status WHERE expires<?',(time.time()-86400,))
            db.execute('INSERT INTO tool_bridge_pairs VALUES (?,?,?,?,?,?,?)',
                (digest(code),owner,name,library_type,str(library_id),collection_key,expires))
            db.execute('INSERT INTO tool_bridge_pair_status VALUES (?,?,?,?,NULL)',
                (pairing_id,digest(code),owner,expires))
        return {'code':code,'expires_in':300,'expires_at':expires,'pairing_id':pairing_id}

    def pairing_status(self,pairing_id,owner):
        """Return an owner-scoped attempt result; never return pairing/device secrets."""
        with self.db() as db:
            row=db.execute('SELECT expires,connection_id FROM tool_bridge_pair_status WHERE pairing_id=? AND owner=?',
                (pairing_id,owner)).fetchone()
            if not row:raise ToolError('配对记录不存在或已清理，请重新生成配对码。',404)
            result={'status':'expired' if time.time()>=row['expires'] else 'pending','expires_at':row['expires']}
            if row['connection_id']:
                device=db.execute('''SELECT d.connection_id,d.revoked,d.last_seen,c.enabled FROM tool_bridge_devices d
                    JOIN tool_connections c ON c.id=d.connection_id WHERE d.connection_id=? AND d.owner=? AND c.owner=?''',
                    (row['connection_id'],owner,owner)).fetchone()
                if not device:return {**result,'status':'expired'}
                return {**result,'status':'paired','connection_id':device['connection_id'],
                    'online':not device['revoked'] and time.time()-device['last_seen']<30,
                    'revoked':bool(device['revoked']),'enabled':bool(device['enabled'])}
        return result

    def desktop_bootstrap(self,pairing_id,code,owner):
        """Resolve a pending attempt for its owner without consuming its one-use code."""
        with self.db() as db:
            row=db.execute('''SELECT t.code_hash,t.expires,t.connection_id,
                    p.library_type,p.library_id,p.collection_key,p.owner AS pair_owner
                FROM tool_bridge_pair_status t LEFT JOIN tool_bridge_pairs p ON p.code_hash=t.code_hash
                WHERE t.pairing_id=? AND t.owner=?''',(pairing_id,owner)).fetchone()
            if not row:raise ToolError('配对记录不存在或已清理，请重新连接。',404)
            if not secrets.compare_digest(row['code_hash'],digest(code)):
                raise ToolError('配对授权无效，请重新下载连接包。',403)
            if row['connection_id']:raise ToolError('这次配对已完成，请直接启动已连接的助手。',409)
            if time.time()>=row['expires'] or row['pair_owner']!=owner:
                raise ToolError('连接包已过期，请重新下载。',410)
            return {'version':1,'pairing_id':pairing_id,'code':code,'expires_at':row['expires'],
                'library_type':row['library_type'],'library_id':row['library_id'],'collection_key':row['collection_key']}

    def pair(self,code,library_type,library_id,collection_key):
        token=secrets.token_urlsafe(48);identifier=str(uuid4())
        with self.db() as db:
            pg.lock(db)
            pair=db.execute('SELECT * FROM tool_bridge_pairs WHERE code_hash=? AND expires>?',(digest(code),time.time())).fetchone()
            if not pair:raise ToolError('配对码无效或已过期。',401)
            if (library_type,str(library_id),collection_key)!=(pair['library_type'],pair['library_id'],pair['collection_key']):
                raise ToolError('网站选择的文献库/分类与设备批准范围不一致。',403)
            db.execute('DELETE FROM tool_bridge_pairs WHERE code_hash=?',(digest(code),))
            db.execute('INSERT INTO tool_connections VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?)',
                (identifier,pair['owner'],pair['name'],'bridge',library_type,str(library_id),collection_key,'[]','',1,'connected',None,datetime.now(timezone.utc).isoformat()))
            db.execute('INSERT INTO tool_bridge_devices VALUES (?,?,?,0,?)',(identifier,pair['owner'],digest(token),time.time()))
            # Consuming the one-use code and recording its resulting connection
            # commit together. Already-issued legacy codes have no status row.
            db.execute('UPDATE tool_bridge_pair_status SET connection_id=? WHERE code_hash=? AND owner=?',
                (identifier,digest(code),pair['owner']))
        return {'connection_id':identifier,'token':token,'library_type':library_type,'library_id':str(library_id),'collection_key':collection_key}

    def list(self,owner):
        with self.db() as db:
            rows=[dict(r) for r in db.execute('''SELECT d.connection_id,c.name,d.last_seen,d.revoked FROM tool_bridge_devices d
                JOIN tool_connections c ON c.id=d.connection_id WHERE d.owner=?''',(owner,))]
        for row in rows:row['online']=not row['revoked'] and time.time()-row['last_seen']<30
        return rows

    def revoke(self,identifier,owner):
        with self.db() as db:
            pg.lock(db)
            if not db.execute('SELECT 1 FROM tool_bridge_devices WHERE connection_id=? AND owner=?',(identifier,owner)).fetchone():
                raise ToolError('设备不存在。',404)
            db.execute('UPDATE tool_bridge_devices SET revoked=1 WHERE connection_id=?',(identifier,))
            db.execute('UPDATE tool_connections SET enabled=0 WHERE id=?',(identifier,))
            db.execute("UPDATE tool_bridge_jobs SET status='cancelled',result=NULL WHERE connection_id=? AND status IN ('queued','leased')",(identifier,))

    def device(self,token):
        if not token or len(token)>256:raise ToolError('设备认证失败。',401)
        with self.db() as db:
            row=db.execute('''SELECT d.*,c.library_type,c.library_id,c.collection_key FROM tool_bridge_devices d
                JOIN tool_connections c ON c.id=d.connection_id JOIN tool_services s ON s.id='zotero'
                WHERE d.token_hash=? AND d.revoked=0 AND c.enabled=1 AND s.enabled=1''',(digest(token),)).fetchone()
            if not row:raise ToolError('设备已停用或认证失败。',401)
            db.execute('UPDATE tool_bridge_devices SET last_seen=? WHERE connection_id=?',(time.time(),row['connection_id']))
        return dict(row)

    def enqueue(self,connection_id,operation,arguments):
        if operation not in OPERATIONS:raise ToolError('不允许的桥接操作。',403)
        identifier=str(uuid4())
        with self.db() as db:
            active=db.execute('''SELECT 1 FROM tool_bridge_devices d JOIN tool_connections c ON c.id=d.connection_id
                JOIN tool_services s ON s.id='zotero' WHERE d.connection_id=? AND d.revoked=0 AND c.enabled=1
                AND s.enabled=1''',(connection_id,)).fetchone()
            if not active:raise ToolError('设备不可用。',409)
            pending=db.execute("SELECT COUNT(*) FROM tool_bridge_jobs WHERE connection_id=? AND status IN ('queued','leased') AND expires>?",(connection_id,time.time())).fetchone()[0]
            if pending>=8:raise ToolError('设备请求繁忙，请稍后重试。',429)
            db.execute('INSERT INTO tool_bridge_jobs VALUES (?,?,?,?,?,?,?)',
                (identifier,connection_id,operation,json.dumps(arguments), 'queued',None,time.time()+100))
        return identifier

    def claim(self,device):
        with self.db() as db:
            pg.lock(db)
            stale=[r[0] for r in db.execute('SELECT id FROM tool_bridge_jobs WHERE expires<? LIMIT 100',(time.time()-600,))]
            for identifier in stale:
                self.file(identifier).unlink(missing_ok=True)
                db.execute('DELETE FROM tool_bridge_jobs WHERE id=?',(identifier,))
            db.execute("UPDATE tool_bridge_jobs SET status='expired',result=NULL WHERE expires<? AND status IN ('queued','leased')",(time.time(),))
            row=db.execute(f"SELECT * FROM tool_bridge_jobs WHERE connection_id=? AND status='queued' AND expires>? ORDER BY {pg.creation_order(db)} LIMIT 1",(device['connection_id'],time.time())).fetchone()
            if not row:return None
            db.execute("UPDATE tool_bridge_jobs SET status='leased' WHERE id=?",(row['id'],))
            return {'id':row['id'],'operation':row['operation'],'arguments':json.loads(row['arguments']),
                'library_type':device['library_type'],'library_id':device['library_id'],'collection_key':device['collection_key']}

    def job(self,identifier,connection_id):
        with self.db() as db:row=db.execute('SELECT * FROM tool_bridge_jobs WHERE id=? AND connection_id=?',(identifier,connection_id)).fetchone()
        if not row:raise ToolError('设备任务不存在。',404)
        return dict(row)

    def leased(self,identifier,device):
        row=self.job(identifier,device['connection_id'])
        if row['status']!='leased' or row['expires']<time.time():raise ToolError('设备任务已失效。',409)
        return row

    def complete(self,identifier,device,result,error=False):
        self.leased(identifier,device)
        encoded=json.dumps(result,ensure_ascii=False)
        if len(encoded.encode())>MAX_RESULT:raise ToolError('设备结果超过大小限制。',413)
        with self.db() as db:
            db.execute("UPDATE tool_bridge_jobs SET status=?,result=? WHERE id=? AND connection_id=? AND status='leased' AND expires>?",
                ('failed' if error else 'completed',encoded,identifier,device['connection_id'],time.time()))

    def file(self,identifier):
        from uuid import UUID
        return self.files/(str(UUID(identifier))+'.pdf')


class BridgeAPI:
    def __init__(self,connection,*,store,cooldown=None,timeout=90):
        self.connection=connection;self.store=store;self.timeout=timeout;self.server_id=''
    def __enter__(self):return self
    def __exit__(self,*args):pass
    def _call(self,operation,**arguments):
        identifier=self.store.enqueue(self.connection['id'],operation,arguments)
        deadline=time.monotonic()+self.timeout
        while time.monotonic()<deadline:
            row=self.store.job(identifier,self.connection['id'])
            if row['status']=='completed':
                result=json.loads(row['result'])
                if isinstance(result,dict):self.server_id=result.get('server_id','')
                return result
            if row['status'] in ('failed','cancelled','expired'):raise ToolError('远程 Zotero 操作失败、失效或已取消，请检查设备客户端。',502)
            time.sleep(.2)
        with self.store.db() as db:db.execute("UPDATE tool_bridge_jobs SET status='expired',result=NULL WHERE id=? AND status IN ('queued','leased')",(identifier,))
        self.store.file(identifier).unlink(missing_ok=True)
        raise ToolError('远程设备未响应，请启动配对客户端后重试。',504)
    def test(self):return self._call('test')
    def collections(self,start=0):return self._call('collections',start=start)
    def items(self,*,query='',tag='',collection='',start=0,qmode=None):
        arguments={'query':query,'tag':tag,'collection':collection,'start':start}
        # Omit the new parameter for existing callers/legacy device clients.
        if qmode is not None:arguments['qmode']=qmode
        return self._call('items',**arguments)
    def item(self,item_key):return self._call('item',item_key=key(item_key))
    def attachments(self,item_key,start=0):return self._call('attachments',item_key=key(item_key),start=start)
    def notes(self,item_key,start=0):return self._call('notes',item_key=key(item_key),start=start)
    def export(self,item_key,format):
        if format not in ('bibtex','ris'):raise ToolError('导出格式无效。')
        return self._call('export',item_key=key(item_key),format=format)
    def download(self,attachment_key,target,max_bytes):
        result=self._call('download',attachment_key=key(attachment_key),max_bytes=min(max_bytes,MAX_PDF))
        path=self.store.file(result.pop('file_job'))
        try:
            data=path.read_bytes()
            if len(data)>max_bytes or hashlib.sha256(data).hexdigest()!=result.get('sha256') or not data[:1024].lstrip().startswith(b'%PDF-'):
                raise ToolError('远程附件校验失败。',502)
            Path(target).write_bytes(data)
            return result
        finally:path.unlink(missing_ok=True)
