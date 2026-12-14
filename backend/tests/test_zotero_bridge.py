import json
from pathlib import Path
import pytest


@pytest.fixture
def paired(tmp_path):
    from great_agent.tools.store import ToolStore
    from great_agent.tools.bridge import BridgeStore
    ToolStore(tmp_path/'app.db')
    store=BridgeStore(tmp_path/'app.db')
    code=store.create_pair('alice','Laptop','users','0','')['code']
    pair=store.pair(code,'users','0','')
    return store,pair


def test_pairing_is_one_time_and_device_token_not_stored_plaintext(tmp_path):
    from great_agent.tools.bridge import BridgeStore
    from great_agent.tools.zotero import ToolError
    store=BridgeStore(tmp_path/'app.db')
    with store.db() as db:
        db.execute('CREATE TABLE tool_connections (id TEXT PRIMARY KEY,owner TEXT,name TEXT,backend TEXT,library_type TEXT,library_id TEXT,collection_key TEXT,roots TEXT,credential TEXT,enabled INTEGER,status TEXT,checked_at TEXT,created_at TEXT)')
        db.execute('CREATE TABLE tool_services (id TEXT PRIMARY KEY,enabled INTEGER)');db.execute("INSERT INTO tool_services VALUES ('zotero',1)")
    pairing=store.create_pair('alice','Laptop','users','0','')
    paired=store.pair(pairing['code'],'users','0','')
    assert store.device(paired['token'])['owner']=='alice'
    assert paired['token'].encode() not in (tmp_path/'app.db').read_bytes()
    with pytest.raises(ToolError): store.pair(pairing['code'],'users','0','')
    assert store.list('bob')==[]
    store.revoke(paired['connection_id'],'alice')
    with pytest.raises(ToolError): store.device(paired['token'])


def test_device_queue_is_scoped_and_forbids_unmapped_commands(tmp_path):
    from great_agent.tools.bridge import BridgeStore
    from great_agent.tools.zotero import ToolError
    store=BridgeStore(tmp_path/'app.db')
    with pytest.raises(ToolError): store.enqueue('unknown','execute',{'command':'bad'})


def test_remote_worker_never_accepts_arbitrary_paths_or_methods(tmp_path):
    from great_agent.tools.bridge_client import execute
    with pytest.raises(ValueError): execute({'operation':'shell','arguments':{}},{},tmp_path)


def test_device_item_preserves_local_server_namespace(tmp_path,monkeypatch):
    import great_agent.tools.zotero as module
    from great_agent.tools.bridge_client import execute
    class Local:
        server_id='desktop-instance-2'
        def __init__(self,*args):pass
        def __enter__(self):return self
        def __exit__(self,*args):pass
        def item(self,item_key):return {'key':item_key,'version':1,'data':{}}
    monkeypatch.setattr(module,'ZoteroAPI',Local)
    config={'library_type':'users','library_id':'0','collection_key':''}
    result,_=execute({**config,'operation':'item','arguments':{'item_key':'ITEM1234'}},config,tmp_path)
    assert result['server_id']=='desktop-instance-2'


def test_device_cannot_claim_or_complete_other_devices_jobs(paired):
    from great_agent.tools.zotero import ToolError
    store,pair=paired;alice=store.device(pair['token'])
    other=store.pair(store.create_pair('bob','Other','users','0','')['code'],'users','0','')
    bob=store.device(other['token'])
    job=store.enqueue(pair['connection_id'],'items',{'query':'clock'})
    assert store.claim(bob) is None
    assert store.claim(alice)['id']==job
    with pytest.raises(ToolError):store.complete(job,bob,{'items':[]})
    store.complete(job,alice,{'items':[{'title':'Clock'}]})
    assert json.loads(store.job(job,pair['connection_id'])['result'])['items'][0]['title']=='Clock'


def test_bridge_api_delivers_result_and_revocation_stops_queued_reads(paired):
    from concurrent.futures import ThreadPoolExecutor
    from great_agent.tools.bridge import BridgeAPI
    from great_agent.tools.zotero import ToolError
    import time
    store,pair=paired;device=store.device(pair['token'])
    with ThreadPoolExecutor() as executor:
        with BridgeAPI({'id':pair['connection_id']},store=store,timeout=2) as api:
            future=executor.submit(api.items,query='clock')
            for _ in range(50):
                job=store.claim(device)
                if job:break
                time.sleep(.01)
            assert job['operation']=='items' and job['arguments']['query']=='clock'
            store.complete(job['id'],device,{'items':[],'total':0,'start':0,'server_id':'instance-2'})
            assert future.result()['items']==[]
            assert api.server_id=='instance-2'
            store.revoke(pair['connection_id'],'alice')
            with pytest.raises(ToolError):api.test()


def test_bridge_timeout_expires_job(paired):
    from great_agent.tools.bridge import BridgeAPI
    from great_agent.tools.zotero import ToolError
    store,pair=paired
    with BridgeAPI({'id':pair['connection_id']},store=store,timeout=.05) as api:
        with pytest.raises(ToolError,match='未响应'):api.test()
    with store.db() as db:assert db.execute('SELECT status FROM tool_bridge_jobs').fetchone()[0]=='expired'


def test_device_routes_require_bearer_and_attachments_are_streamed(paired,tmp_path):
    from fastapi import FastAPI
    from fastapi.responses import JSONResponse
    from fastapi.testclient import TestClient
    from types import SimpleNamespace
    from great_agent.api.tool_bridge import router
    from great_agent.tools.zotero import ToolError
    import hashlib
    store,pair=paired
    app=FastAPI();app.state.settings=SimpleNamespace(database_path=store.path,web_auth_enabled=False);app.include_router(router)
    @app.exception_handler(ToolError)
    async def failure(request,error):return JSONResponse({'error':error.message},status_code=error.status)
    headers={'Authorization':'Bearer '+pair['token']}
    with TestClient(app) as client:
        assert client.post('/api/v1/tool-bridge/device/claim').status_code==401
        job=store.enqueue(pair['connection_id'],'download',{'attachment_key':'PDF12345','max_bytes':100})
        assert client.post('/api/v1/tool-bridge/device/claim',headers=headers).json()['job']['id']==job
        url='/api/v1/tool-bridge/device/jobs/'+job
        assert client.post(url+'/file',headers=headers,content=b'not pdf').status_code==422
        data=b'%PDF-1.7\nfixture'
        assert client.post(url+'/file',headers=headers,content=data).status_code==200
        result={'filename':'paper.pdf','sha256':hashlib.sha256(data).hexdigest(),'attachment_key':'PDF12345','attachment_version':1,'file_job':'forged'}
        assert client.post(url+'/result',headers=headers,json={'result':result}).status_code==200
        saved=json.loads(store.job(job,pair['connection_id'])['result'])
        assert saved['file_job']==job and store.file(job).read_bytes()==data


def test_client_rejects_server_scope_change_before_local_access(tmp_path):
    from great_agent.tools.bridge_client import execute,server_url
    with pytest.raises(ValueError):server_url('http://evil.example')
    with pytest.raises(ValueError):server_url('https://user:secret@example.com')
    with pytest.raises(ValueError):execute({'operation':'test','library_id':'99','library_type':'users','collection_key':''},
        {'library_id':'0','library_type':'users','collection_key':''},tmp_path)
