"""Authenticated HTTP roles, publication, and immutable conversation ownership."""
from uuid import uuid4
import time
from fastapi.testclient import TestClient
from test_knowledge_api import knowledge_app, wait_job

K = '/api/v1/knowledge'
T = '/api/v1/tool-services'


def test_library_management_roles(knowledge_app,monkeypatch):
    actor = [1, 'member']
    knowledge_app.state.settings.web_auth_enabled = True

    @knowledge_app.middleware('http')
    async def identity(request, call_next):
        request.state.web_auth_user_id, request.state.web_auth_role = actor
        request.state.web_auth_username = str(actor[0])
        return await call_next(request)

    with TestClient(knowledge_app) as client:
        private = client.post(K+'/bases', json={'name':'mine'}).json()
        assert private['visibility'] == 'private'
        assert private['source_type'] == 'local_files' and private['can_manage']
        assert not client.get(K+'/bases').json()['can_create_shared']
        shared = {'name':'Team', 'visibility':'shared'}
        assert client.post(K+'/bases', json=shared).status_code == 403
        actor[:] = [2,'admin']
        assert client.get(K+'/bases/'+private['id']+'/documents').status_code == 404
        draft = client.post(K+'/bases',json=shared).json()
        assert draft['publication_status'] == 'draft'
        path = K+'/bases/'+draft['id']
        assert client.post(path+'/publish',json={}).status_code == 409
        upload = client.post(path+'/documents?filename=a.txt',content=b'hello library').json()
        wait_job(client, upload['job']['id'])
        service = knowledge_app.state.services.knowledge_service
        from great_agent.services.knowledge_service import ParserFailure
        async def transient_failure(job):
            raise ParserFailure('test_failure','temporary parser failure')
        with monkeypatch.context() as patch:
            patch.setattr(service,'_parse',transient_failure)
            invalid = client.post(path+'/documents?filename=excluded.txt',content=b'excluded paper').json()
            assert wait_job(client,invalid['job']['id'])['status']=='failed'
        actor[:] = [1,'member']
        assert client.get(path+'/documents').status_code == 404
        assert client.patch(K+'/documents/'+upload['document']['id']+'/title',
                            json={'title':'无权读取的草稿'}).status_code == 404
        actor[:] = [2,'admin']
        assert client.post(path+'/publish',json={}).status_code == 409
        assert client.post(path+'/publish',json={'allow_partial':True}).json()['publication_status'] == 'published'
        excluded = K+'/documents/'+invalid['document']['id']
        reparse = client.post(excluded+'/reparse',json={'request_id':str(uuid4())}).json()
        assert wait_job(client,reparse['job']['id'])['status']=='completed'
        current = client.get(excluded).json()
        assert current['active_version_id'] and not current['enabled']
        actor[:] = [1,'member']
        assert not next(b for b in client.get(K+'/bases').json()['items'] if b['id']==draft['id'])['can_manage']
        assert client.get(K+'/documents/'+invalid['document']['id']).status_code == 404
        assert [d['id'] for d in client.get(path+'/documents').json()['items']]==[upload['document']['id']]
        doc = upload['document']['id']
        url = K+'/documents/'+doc
        original = client.get(url).json()
        renamed = client.patch(url+'/title', json={'title':'我的论文标题'})
        assert renamed.json() == {'id':doc, 'custom_title':'我的论文标题'}
        assert client.get(url).json() == {**original, 'custom_title':'我的论文标题'}
        assert client.get(path+'/documents').json()['items'][0]['custom_title'] == '我的论文标题'
        assert client.patch(url+'/title', json={'title':'  '}).status_code == 422
        assert client.post(path+'/documents?filename=b.txt',content=b'forbidden').status_code == 403
        assert client.patch(K+'/documents/'+doc,json={'enabled':False}).status_code == 403
        assert client.post(K+'/documents/'+doc+'/reparse',json={'request_id':str(uuid4())}).status_code == 403
        assert client.post(path+'/publish',json={}).status_code == 403
        connection = str(uuid4())
        tool = T+'/zotero/connections/'+connection
        assert client.post(tool+'/imports',json={'base_id':draft['id'],'attachment_key':'AAAAAAAA','publish_to_shared_library':True}).status_code == 403
        assert client.post(tool+'/items/BBBBBBBB/publish-notes',json={'document_id':doc,'publish_to_shared_library':True,'preview_sha256':'0'*64}).status_code == 403
        sync = T+'/sync/'+connection
        plan = str(uuid4())
        with knowledge_app.state.tool_store.db() as db:
            db.execute('INSERT INTO tool_sync_plans VALUES (?,?,?,?,?,?,?,?,?)',
                       (plan,'account:1',connection,draft['id'],'AAAAAAAA',1,'fixture',time.time(),'pending'))
        assert client.post(sync+'/apply',json={'plan_id':plan,'confirmed':True}).status_code == 403
        chat = client.post(K+'/conversations',json={'base_id':draft['id'],'document_ids':[doc]}).json()
        assert chat['visibility'] == 'private'
        actor[:] = [2,'admin']
        assert client.get(url).json() == original
        assert 'custom_title' not in next(
            row for row in client.get(path+'/documents').json()['items'] if row['id'] == doc
        )
        assert client.get(K+'/conversations/'+chat['id']).status_code == 404
