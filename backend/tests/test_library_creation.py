from concurrent.futures import ThreadPoolExecutor
from uuid import uuid4

from test_knowledge_parsing import make_pdf
from fastapi.testclient import TestClient
from test_knowledge_api import knowledge_app

K = '/api/v1/knowledge'


def paper(tmp_path):
    path = tmp_path/'paper.pdf'
    make_pdf(path,[[(25,25,'GNSS fixture')]])
    return path.read_bytes()


def test_retry_remove_and_concurrent_commit(knowledge_app,tmp_path):
    with TestClient(knowledge_app) as client:
        data = {'name':' Papers ', 'request_id':str(uuid4()), 'source_type':'local_files'}
        session = client.post(K+'/creation-sessions',json=data)
        assert session.status_code == 201,session.text
        path = K+'/creation-sessions/'+session.json()['id']
        assert client.post(K+'/creation-sessions',json=data).json()['id'] == session.json()['id']
        commit = {'request_id':str(uuid4())}
        assert client.post(path+'/commit',json=commit).status_code == 409
        params = {'filename':'test.pdf','request_id':str(uuid4())}
        assert client.post(path+'/files',params=params,content=b'%PDF-invalid').status_code == 422
        assert client.get(path).json()['items'][0]['status']=='failed'
        content = paper(tmp_path)
        assert client.post(path+'/files',params=params,content=content).status_code == 200
        extra = dict(params,request_id=str(uuid4()))
        assert client.post(path+'/files',params=extra,content=content).status_code == 200
        items = client.get(path).json()['items']
        assert len(items)==2
        assert client.delete(path+'/items/'+items[-1]['id']).status_code == 200
        assert client.get(K+'/bases').json()['items']==[]
        with ThreadPoolExecutor(2) as pool:
            results = list(pool.map(lambda _:client.post(path+'/commit',json=commit), range(2)))
        assert all(r.status_code==200 for r in results),[r.text for r in results]
        assert results[0].json()==results[1].json()
        assert len(results[0].json()['items'])==1
        assert len(client.get(K+'/bases').json()['items'])==1
        assert client.delete(path).status_code == 409


def test_commit_only_explicitly_received_files(knowledge_app, tmp_path):
    with TestClient(knowledge_app) as client:
        session = client.post(K+'/creation-sessions', json={
            'name': 'Received papers', 'request_id': str(uuid4()),
        })
        assert session.status_code == 201, session.text
        identifier = session.json()['id']
        path = K+'/creation-sessions/'+identifier
        accepted = {'filename': 'received.pdf', 'request_id': str(uuid4())}
        failed = {'filename': 'failed.pdf', 'request_id': str(uuid4())}
        late = {'filename': 'late.pdf', 'request_id': str(uuid4())}
        content = paper(tmp_path)
        assert client.post(path+'/files', params=accepted, content=content).status_code == 200
        assert client.post(path+'/files', params=failed, content=b'%PDF-invalid').status_code == 422
        assert client.post(path+'/files', params=late, content=content).status_code == 200
        commit = {'request_id': str(uuid4())}

        assert client.post(path+'/commit', json=commit).status_code == 409
        for selection in ([], [failed['request_id']], [str(uuid4())]):
            invalid = {**commit, 'ready_request_ids': selection}
            assert client.post(path+'/commit', json=invalid).status_code == 409
        assert client.get(K+'/bases').json()['items'] == []
        assert client.get(path).json()['status'] == 'open'

        partial = {**commit, 'ready_request_ids': [accepted['request_id']]}
        response = client.post(path+'/commit', json=partial)
        assert response.status_code == 200, response.text
        result = response.json()
        assert [item['document']['filename'] for item in result['items']] == ['received.pdf']

        assert client.post(path+'/commit', json=partial).json() == result
        assert client.post(path+'/commit', json=commit).json() == result
        assert client.post(path+'/commit', json={'request_id': str(uuid4())}).status_code == 409
        assert [row['id'] for row in client.get(K+'/bases').json()['items']] == [result['base']['id']]


def test_draft_isolation_cancel_expire(knowledge_app):
    actor = [1]
    knowledge_app.state.settings.web_auth_enabled = True
    @knowledge_app.middleware('http')
    async def identity(request,call_next):
        request.state.web_auth_user_id=actor[0]
        return await call_next(request)
    with TestClient(knowledge_app) as client:
        path = K+'/creation-sessions'
        session = client.post(path,json={'name':'mine','request_id':str(uuid4())})
        assert session.status_code == 201
        url = path+'/'+session.json()['id']
        actor[0]=2
        for meth in (client.get,client.delete):
            assert meth(url).status_code==404
        actor[0]=1
        assert client.delete(url).status_code==200
        assert client.get(url).json()['status']=='cancelled'
        expired = client.post(path,json={'name':'expired','request_id':str(uuid4())}).json()['id']
        with knowledge_app.state.tool_store.db() as db:
            db.execute('UPDATE knowledge_creation_sessions SET expires_at=0 WHERE id=?',(expired,))
        assert client.get(path+'/'+expired).json()['status']=='expired'
        assert client.post(path+'/'+expired+'/commit',json={'request_id':str(uuid4())}).status_code==409


def test_staged_pdf_survives_restart_and_failed_commit_rolls_back(knowledge_app,tmp_path,monkeypatch):
    from great_agent.cli import build_app
    from great_agent.db.knowledge_repository import KnowledgeConflict
    path = K+'/creation-sessions'
    with TestClient(knowledge_app) as client:
        url = path+'/'+client.post(path,json={'name':'Restart','request_id':str(uuid4())}).json()['id']
        data = paper(tmp_path)
        for name in ('one.pdf','two.pdf'):
            assert client.post(url+'/files',params={'filename':name,'request_id':str(uuid4())},content=data).status_code==200
    rebuilt = build_app(knowledge_app.state.settings)
    with TestClient(rebuilt) as client:
        assert len(client.get(url).json()['items'])==2
        repo = rebuilt.state.services.knowledge_service.repository
        register = repo._register_upload
        def fail_second(*args,**kwargs):
            if kwargs['filename']=='two.pdf':
                raise KnowledgeConflict('simulated second item failure')
            return register(*args,**kwargs)
        token = {'request_id':str(uuid4())}
        with monkeypatch.context() as patch:
            patch.setattr(repo,'_register_upload',fail_second)
            assert client.post(url+'/commit',json=token).status_code==409
        assert client.get(K+'/bases').json()['items']==[]
        assert client.get(url).json()['status']=='open'
        assert client.post(url+'/commit',json=token).status_code==200
        directory = rebuilt.state.services.knowledge_service.storage.original_path('creation-staging')
        assert not list(directory.glob('*.pdf'))


def test_zotero_stage_preserves_parser_and_ignores_only_fetch_time(knowledge_app,tmp_path,monkeypatch):
    import hashlib
    from great_agent.knowledge.access import principal
    from great_agent.db.knowledge_repository import KnowledgeConflict
    import pytest

    service = knowledge_app.state.services.knowledge_service
    key = 'skill:'+'a'*32
    validated = []
    monkeypatch.setattr(service.creation,'parser_validator',validated.append)
    actor = principal.set('local')
    try:
        session = service.creation.create('Imported','private','zotero_snapshot',str(uuid4()))
        identifier, request = session['id'], str(uuid4())
        content = paper(tmp_path)
        path = tmp_path/'staged.pdf'
        from great_agent.tools.bridge import BridgeStore
        devices = BridgeStore(knowledge_app.state.settings.database_path)
        code = devices.create_pair('local','Test device','users','0','')['code']
        conn = devices.pair(code,'users','0','')['connection_id']
        source = {'owner':'local','sha256':hashlib.sha256(content).hexdigest(),
                  'attachment_key':'ABCDEFGH','connection_id':conn,'fetched_at':'first'}
        path.write_bytes(content)
        result = service.creation.stage(identifier,request,'paper.pdf',path,source=source,parser_name=key)
        assert result['items'][0]['parser_name']==key
        path.write_bytes(content)
        service.creation.stage(identifier,request,'paper.pdf',path,source={**source,'fetched_at':'retry'},parser_name=key)
        with pytest.raises(KnowledgeConflict):
            service.creation.stage(identifier,request,'paper.pdf',path,source={**source,'attachment_key':'DIFFERENT'},parser_name=key)
        assert validated == [key,key,key]
        devices.revoke(conn,'local')
        with pytest.raises(ValueError):
            service.creation.commit(identifier,str(uuid4()))
        assert service.repository.list_bases()==[]
        assert not list(service.storage.original_path('blobs').rglob('*.pdf'))
    finally:
        principal.reset(actor)
