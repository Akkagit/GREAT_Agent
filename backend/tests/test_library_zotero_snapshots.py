from uuid import uuid4
import httpx
from fastapi.testclient import TestClient

from test_knowledge_api import knowledge_app, wait_job
from test_knowledge_parsing import make_pdf
from test_zotero_routes import install_mock
from great_agent.tools.zotero import ZoteroAPI

K = '/api/v1/knowledge'
C = '/api/v1/tool-services/zotero/connections'
PDF, PARENT = 'PDF12345', 'BOOK1234'


def fixture(app, tmp_path, *, legacy=False):
    body = install_mock(app,tmp_path)
    pdf = make_pdf(tmp_path/'paper.pdf',[[(32,700,'Shared GNSS content for tests.')]])
    state = dict(title='Bibliographic title', version=1, server='' if legacy else 'instance-a', reads=0)
    def handle(req):
        headers = {'Zotero-Server-ID':state['server']}
        path = req.url.path
        if path.endswith('/file'):
            state['reads'] += 1
            if state.get('restart'):
                state['server'] = 'instance-b'
            return httpx.Response(302,headers={**headers,'location':pdf.as_uri()})
        if path.endswith(PARENT):
            data = {'itemType':'journalArticle','title':state['title'],'tags':[{'tag':'GNSS'}],
                    'collections':state.get('collections',[])}
            row = {'key':PARENT,'version':state['version'],'data':data}
        else:
            data = {'itemType':'attachment','parentItem':PARENT,'contentType':'application/pdf','filename':'paper.pdf'}
            row = {'key':PDF,'version':state.get('attachment_version',0 if legacy else 1),'data':data}
        return httpx.Response(200,json=row,headers=headers)
    app.state.zotero_factory = lambda c,**kw:ZoteroAPI(c,transport=httpx.MockTransport(handle),**kw)
    return body,state,pdf


def test_stage_commit_and_metadata_only_update(knowledge_app,tmp_path):
    body,state,pdf = fixture(knowledge_app,tmp_path)
    with TestClient(knowledge_app) as client:
        conn = client.post(C,json=body).json()['id']
        draft = client.post(K+'/creation-sessions',json={'name':'Papers','source_type':'zotero_snapshot',
                                                        'request_id':str(uuid4())}).json()['id']
        url = f'{C}/{conn}/creation-sessions/{draft}/attachments'
        payload = {'attachment_key':PDF,'request_id':str(uuid4()),'expected_version':1,'expected_server_id':'instance-a'}
        response = client.post(url,json=payload)
        assert response.status_code==200,response.text
        assert len(client.post(url,json=payload).json()['items'])==1
        receipt = client.post(f'{K}/creation-sessions/{draft}/commit',json={'request_id':str(uuid4())}).json()
        item = receipt['items'][0]
        wait_job(client,item['job']['id'])
        doc_url = K+'/documents/'+item['document']['id']
        before = client.get(doc_url).json()
        assert before['display_metadata']['title']==state['title']
        state.update(title='Updated citation',version=2)
        reads = state['reads']
        change = client.post(f'/api/v1/tool-services/sync/{conn}/check',json={'base_id':receipt['base']['id']}).json()['items'][0]
        assert change['status']=='metadata_updated' and state['reads']==reads
        after = client.get(doc_url).json()
        assert after['title']==state['title']
        hits=client.post(f"{K}/bases/{receipt['base']['id']}/search",json={'query':'GNSS'}).json()['items']
        assert hits and all(hit['title']==state['title'] for hit in hits)
        assert after['display_metadata']['tags']==['GNSS']
        assert after['versions']==before['versions'] and after['jobs']==before['jobs']
        state.update(title='Reviewed duplicate snapshot',version=3,attachment_version=2)
        url = f'/api/v1/tool-services/sync/{conn}'
        change = client.post(url+'/check',json={'base_id':receipt['base']['id']}).json()['items'][0]
        assert change['status']=='changed' and not change['content_changed'] and change['metadata_changed']
        applied = client.post(url+'/apply',json={'plan_id':change['plan_id'],'confirmed':True})
        assert applied.status_code==202 and applied.json()['duplicate']
        assert applied.json()['document']['id']==item['document']['id']
        refreshed = client.get(doc_url).json()
        assert refreshed['display_metadata']['title']==state['title']
        assert refreshed['versions']==before['versions'] and refreshed['jobs']==before['jobs']
        check = client.post(url+'/check',json={'base_id':receipt['base']['id']}).json()['items'][0]
        assert check['status']=='unchanged' and check['old_version']==2


def test_legacy_changed_bytes_require_hash_bound_confirmation(knowledge_app,tmp_path):
    body,state,pdf = fixture(knowledge_app,tmp_path,legacy=True)
    with TestClient(knowledge_app) as client:
        conn = client.post(C,json=body).json()['id']
        base = client.post(K+'/bases',json={'name':'Legacy'}).json()['id']
        first = client.post(f'{C}/{conn}/imports',json={'attachment_key':PDF,'base_id':base,'publish_to_shared_library':True}).json()
        url = f'/api/v1/tool-services/sync/{conn}'
        make_pdf(pdf,[[(32,700,'Changed source version two')]])
        change = client.post(url+'/check',json={'base_id':base}).json()['items'][0]
        assert change['status']=='changed'
        make_pdf(pdf,[[(32,700,'Unreviewed source version three')]])
        assert client.post(url+'/apply',json={'plan_id':change['plan_id'],'confirmed':True}).status_code==409
        assert [d['id'] for d in client.get(f'{K}/bases/{base}/documents').json()['items']]==[first['document']['id']]


def test_restart_during_download_rejected(knowledge_app,tmp_path):
    body,state,_ = fixture(knowledge_app,tmp_path)
    state['restart']=True
    with TestClient(knowledge_app) as client:
        conn = client.post(C,json=body).json()['id']
        base = client.post(K+'/bases',json={'name':'Restart'}).json()['id']
        response = client.post(f'{C}/{conn}/imports',json={'attachment_key':PDF,'base_id':base,'publish_to_shared_library':True})
        assert response.status_code==409

def test_collection_discovery_is_bounded_explicit_and_does_not_import(knowledge_app,tmp_path):
    body=install_mock(knowledge_app,tmp_path)
    seen=[]
    def handle(req):
        path=req.url.path
        seen.append(path)
        if path.endswith('/collections'):
            rows=[{'key':'ROOT1234','data':{'name':'Root'}},
                  {'key':'SUB12345','data':{'name':'Sub','parentCollection':'ROOT1234'}}]
        else:
            rows=[{'key':PARENT,'version':1,'data':{'itemType':'book','title':'Candidate'}}]
        return httpx.Response(200,json=rows,headers={'Total-Results':str(len(rows)),'Zotero-Server-ID':'local-one'})
    knowledge_app.state.zotero_factory=lambda c,**kw:ZoteroAPI(c,transport=httpx.MockTransport(handle),**kw)
    with TestClient(knowledge_app) as client:
        conn=client.post(C,json=body).json()['id']
        url=f'{C}/{conn}/collection-items'
        direct=client.get(url,params={'collection':'ROOT1234'})
        assert direct.status_code==200
        assert direct.json()['next_cursor'] is None and len(seen)==1
        args={'collection':'ROOT1234','include_children':True}
        first=client.get(url,params=args).json()
        assert first['coverage']['collection_count']==2
        second=client.get(url,params={**args,**first['next_cursor']}).json()
        assert second['collection_key']=='SUB12345' and second['next_cursor'] is None
        assert client.get(url,params={**args,**first['next_cursor'],'expected_server_id':'new'}).status_code==409
        assert client.get(K+'/bases').json()['items']==[]
        assert all('/file' not in p for p in seen)

def test_bridge_staging_scope_retry_and_offline_snapshot(knowledge_app,tmp_path,monkeypatch):
    import hashlib
    import sqlite3
    from great_agent.tools.bridge import BridgeAPI, BridgeStore
    actor=[1]
    knowledge_app.state.settings.web_auth_enabled=True
    # The source gateway revalidates the account, independently of the HTTP
    # identity shim below. Give both simulated users a real enabled record.
    with sqlite3.connect(knowledge_app.state.settings.database_path.with_name('web_auth.db')) as db:
        db.execute('CREATE TABLE account(id INTEGER PRIMARY KEY,enabled INTEGER,role TEXT)')
        db.executemany('INSERT INTO account VALUES (?,1,?)', [(1, 'user'), (2, 'user')])

    @knowledge_app.middleware('http')
    async def auth(request,call_next):
        request.state.web_auth_user_id=actor[0]
        request.state.web_auth_username='reader'
        request.state.web_auth_role='user'
        return await call_next(request)

    store=BridgeStore(knowledge_app.state.settings.database_path)
    code=store.create_pair('account:1','Laptop','users','0','')['code']
    conn=store.pair(code,'users','0','')['connection_id']
    content=make_pdf(tmp_path/'snapshot.pdf',[[(40,600,'Known snapshot bytes from the paired device.')]]).read_bytes()
    calls=[]
    def remote(self,operation,**args):
        calls.append(operation)
        self.server_id='device'
        if operation=='item':
            selected=args['item_key']
            data=({'itemType':'attachment','filename':'paper.pdf','contentType':'application/pdf','parentItem':PARENT}
                  if selected==PDF else {'itemType':'book','title':'Private device title'})
            return {'key':selected,'version':2,'data':data}
        assert operation=='download' and args['attachment_key']==PDF
        job=str(uuid4())
        self.store.files.mkdir(parents=True,exist_ok=True)
        self.store.file(job).write_bytes(content)
        return {'file_job':job,'filename':'paper.pdf','attachment_key':PDF,'item_key':PARENT,
                'attachment_version':2,'server_id':'device','sha256':hashlib.sha256(content).hexdigest()}
    monkeypatch.setattr(BridgeAPI,'_call',remote)
    with TestClient(knowledge_app) as client:
        def session():
            return client.post(K+'/creation-sessions',json={'name':'Device','source_type':'zotero_snapshot',
                                                           'request_id':str(uuid4())}).json()['id']
        sid=session()
        url=f'{C}/{conn}/creation-sessions/{sid}/attachments'
        payload={'attachment_key':PDF,'request_id':str(uuid4()),'expected_version':2}
        actor[0]=2
        assert client.post(url,json=payload).status_code==404
        assert client.post(url.replace(sid,session()),json=payload).status_code==404
        assert calls==[]
        actor[0]=1
        assert client.post(url,json={**payload,'path':str(tmp_path/'snapshot.pdf')}).status_code==422
        assert client.post(url,json=payload).status_code==200
        assert calls==['item','item','download']
        assert client.post(url,json=payload).status_code==200
        assert client.post(url,json={**payload,'expected_server_id':''}).status_code==409
        assert client.post(url,json={**payload,'attachment_key':'OTHER123'}).status_code==409
        assert len(calls)==3
        accepted=client.post(f'{K}/creation-sessions/{sid}/commit',json={'request_id':str(uuid4())}).json()
        item=accepted['items'][0]
        wait_job(client,item['job']['id'])
        store.revoke(conn,'account:1')
        doc=f"{K}/documents/{item['document']['id']}"
        assert client.get(doc+'/original').content==content
        assert client.get(doc).json()['title']=='Private device title'
        other=client.post(K+'/bases',json={'name':'Other'}).json()['id']
        upload=client.post(f'{K}/bases/{other}/documents?filename=other.pdf',content=content).json()
        wait_job(client,upload['job']['id'])
        other_doc=client.get(K+'/documents/'+upload['document']['id']).json()
        assert other_doc['display_metadata']=={}
        assert other_doc['title']!='Private device title'
        hits=client.post(f'{K}/bases/{other}/search',json={'query':'snapshot'}).json()['items']
        assert hits and all(hit['title']==other_doc['title'] for hit in hits)
        actor[0]=2
        assert client.get(doc+'/original').status_code==404

def test_failed_stage_retries_and_revoked_selection_cannot_return(knowledge_app,tmp_path):
    body,state,pdf=fixture(knowledge_app,tmp_path)
    valid_pdf=pdf.read_bytes()
    with TestClient(knowledge_app) as client:
        conn=client.post(C,json=body).json()['id']
        sid=client.post(K+'/creation-sessions',json={'name':'Draft','source_type':'zotero_snapshot',
                                                     'request_id':str(uuid4())}).json()['id']
        url=f'{C}/{conn}/creation-sessions/{sid}/attachments'
        path=K+'/creation-sessions/'+sid
        args={'attachment_key':PDF,'request_id':str(uuid4())}
        pdf.write_bytes(b'%PDF-invalid')
        assert client.post(url,json=args).status_code==422
        assert client.get(path).json()['items'][0]['status']=='failed'
        assert client.post(path+'/commit',json={'request_id':str(uuid4())}).status_code==409
        pdf.write_bytes(valid_pdf)
        assert client.post(url,json=args).json()['items'][0]['status']=='ready'
        assert client.delete(path+'/items/'+client.get(path).json()['items'][0]['id']).status_code==200
        factory=knowledge_app.state.zotero_factory
        def remove_selection(*params,**kwargs):
            api=factory(*params,**kwargs)
            download=api.download
            def interrupted(*parameters):
                data=download(*parameters)
                entry=client.get(path).json()['items'][0]
                assert client.delete(path+'/items/'+entry['id']).status_code==200
                return data
            api.download=interrupted
            return api
        knowledge_app.state.zotero_factory=remove_selection
        assert client.post(url,json=args).status_code==409
        assert client.get(path).json()['items']==[]


def test_web_connection_cannot_seed_local_draft(knowledge_app,tmp_path):
    cloud=knowledge_app.state.tool_store
    cloud.protect=lambda value:value
    cloud.unprotect=lambda value:value
    with TestClient(knowledge_app) as client:
        conn=client.post(C,json={'name':'Cloud','backend':'web','library_id':'1','api_key':'mock'}).json()['id']
        sid=client.post(K+'/creation-sessions',json={'name':'Draft','source_type':'zotero_snapshot',
                                                     'request_id':str(uuid4())}).json()['id']
        response=client.post(f'{C}/{conn}/creation-sessions/{sid}/attachments',
                             json={'request_id':str(uuid4()),'attachment_key':PDF})
        assert response.status_code==422
        assert client.get(K+'/creation-sessions/'+sid).json()['items']==[]

def test_unversioned_collection_membership_is_compared_as_a_set(knowledge_app,tmp_path):
    import json
    body,state,_=fixture(knowledge_app,tmp_path,legacy=True)
    state.update(version=0,collections=['AAAA0001','BBBB0002'])
    with TestClient(knowledge_app) as client:
        conn=client.post(C,json=body).json()['id']
        base=client.post(K+'/bases',json={'name':'Legacy library'}).json()['id']
        result=client.post(f'{C}/{conn}/imports',json={'attachment_key':PDF,'base_id':base,
                                                      'publish_to_shared_library':True}).json()
        wait_job(client,result['job']['id'])
        doc_url=K+'/documents/'+result['document']['id']
        before=client.get(doc_url).json()
        check=f'/api/v1/tool-services/sync/{conn}/check'
        state['collections'].reverse()
        assert client.post(check,json={'base_id':base}).json()['items'][0]['status']=='unchanged'
        state['collections']=['CCCC0003']
        change=client.post(check,json={'base_id':base}).json()['items'][0]
        assert change['status']=='metadata_updated' and not change['content_changed']
        with knowledge_app.state.tool_store.db() as db:
            saved=db.execute('SELECT provenance FROM tool_imports WHERE base_id=?',(base,)).fetchone()
        assert json.loads(saved[0])['collection_keys']==state['collections']
        after=client.get(doc_url).json()
        assert before['jobs']==after['jobs'] and before['versions']==after['versions']


def test_old_bridge_unknown_total_probes_until_empty(knowledge_app,monkeypatch):
    from great_agent.tools.bridge import BridgeAPI,BridgeStore
    store=BridgeStore(knowledge_app.state.settings.database_path)
    code=store.create_pair('local','test device','users','0','')['code']
    conn=store.pair(code,'users','0','')['connection_id']
    starts=[]
    def short_page(self,collection,start):
        starts.append(start)
        keys=['BOOK1234','BOOK1235']
        rows=[{'key':value} for value in keys[start:start+1]]
        # Legacy clients echo start+count when the device omits Total-Results.
        return {'items':rows,'start':start,'total':start+len(rows)}
    monkeypatch.setattr(BridgeAPI,'items',short_page)
    with TestClient(knowledge_app) as client:
        url=f'{C}/{conn}/collection-items'
        args={'collection':'ROOT1234'}
        for expected in ['BOOK1234','BOOK1235']:
            page=client.get(url,params=args).json()
            assert page['items']==[{'key':expected}] and not page['total_known']
            args.update(page['next_cursor'])
        assert client.get(url,params=args).json()['next_cursor'] is None
        assert starts==[0,1,2]
