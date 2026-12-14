import json
from uuid import uuid4
from fastapi.testclient import TestClient
from test_knowledge_api import knowledge_app
from test_zotero_routes import install_mock


def test_sync_change_plan_is_owner_bound_and_only_applies_confirmed_attachment(knowledge_app,tmp_path):
    body=install_mock(knowledge_app,tmp_path)
    root='/api/v1/tool-services/zotero/connections'
    with TestClient(knowledge_app) as client:
        conn=client.post(root,json=body).json()['id']
        base=client.post('/api/v1/knowledge/bases',json={'name':'Team'}).json()['id']
        first=client.post(f'{root}/{conn}/imports',json={'base_id':base,'attachment_key':'PDF12345','publish_to_shared_library':True}).json()
        original=knowledge_app.state.zotero_factory
        def factory(connection,**kwargs):
            api=original(connection,**kwargs);item=api.item
            api.item=lambda key:{**item(key),'version':2}
            return api
        knowledge_app.state.zotero_factory=factory
        url=f'/api/v1/tool-services/sync/{conn}'
        response=client.post(url+'/check',json={'base_id':base})
        assert response.status_code==200,response.text
        change=response.json()['items'][0]
        assert change['status']=='changed'
        assert client.post(url+'/apply',json={'plan_id':change['plan_id']}).status_code==422
        result=client.post(url+'/apply',json={'plan_id':change['plan_id'],'confirmed':True})
        assert result.status_code==202,result.text
        assert result.json()['document']['id']==first['document']['id']
        repeat=client.post(url+'/check',json={'base_id':base}).json()
        assert repeat['items'][0]['status']=='unchanged'
        from great_agent.api.skills import identity,Account
        knowledge_app.dependency_overrides[identity]=lambda:Account('other','other',False)
        assert client.post(url+'/check',json={'base_id':base}).status_code==404
        assert client.post(url+'/apply',json={'plan_id':change['plan_id'],'confirmed':True}).status_code==404


def test_sync_rejects_repeated_remote_change_before_publication(knowledge_app,tmp_path):
    body=install_mock(knowledge_app,tmp_path)
    root='/api/v1/tool-services/zotero/connections'
    with TestClient(knowledge_app) as client:
        conn=client.post(root,json=body).json()['id']
        base=client.post('/api/v1/knowledge/bases',json={'name':'Team'}).json()['id']
        client.post(f'{root}/{conn}/imports',json={'base_id':base,'attachment_key':'PDF12345','publish_to_shared_library':True})
        original=knowledge_app.state.zotero_factory;version=[2]
        def factory(connection,**kwargs):
            api=original(connection,**kwargs);item=api.item
            api.item=lambda key:{**item(key),'version':version[0]}
            return api
        knowledge_app.state.zotero_factory=factory
        url=f'/api/v1/tool-services/sync/{conn}'
        plan=client.post(url+'/check',json={'base_id':base}).json()['items'][0]['plan_id']
        version[0]=3
        assert client.post(url+'/apply',json={'plan_id':plan,'confirmed':True}).status_code==409
        assert len(client.get(f'/api/v1/knowledge/bases/{base}/documents').json()['items'])==1


def test_session_revoked_during_remote_sync_cannot_write_plan_or_watermark(knowledge_app,tmp_path,monkeypatch):
    import sqlite3
    from great_agent.api import tool_sync
    body = install_mock(knowledge_app,tmp_path)
    actor = {'id':1,'role':'admin'}
    valid = [True]
    knowledge_app.state.settings.web_auth_enabled = True
    with sqlite3.connect(knowledge_app.state.settings.database_path.with_name('web_auth.db')) as db:
        db.execute('CREATE TABLE account(id INTEGER PRIMARY KEY,enabled INTEGER,role TEXT)')
        db.execute("INSERT INTO account VALUES (1,1,'admin')")

    @knowledge_app.middleware('http')
    async def session(request,call_next):
        request.state.web_auth_user_id = actor['id']
        request.state.web_auth_role = actor['role']
        request.state.web_auth_username = 'admin'
        request.state.web_auth_revalidate = lambda:actor if valid[0] else None
        return await call_next(request)

    with TestClient(knowledge_app) as client:
        root = '/api/v1/tool-services/zotero/connections'
        conn = client.post(root,json=body).json()['id']
        base = client.post('/api/v1/knowledge/bases',json={'name':'My documents'}).json()['id']
        assert client.post(f'{root}/{conn}/imports',json={'base_id':base,'attachment_key':'PDF12345',
                                                          'publish_to_shared_library':True}).status_code==202
        url = '/api/v1/tool-services/sync/'+conn
        original = knowledge_app.state.zotero_factory
        revoke_on_read = [True]
        def factory(connection,**kwargs):
            api = original(connection,**kwargs)
            read = api.item
            def item(key):
                value = read(key)
                if revoke_on_read[0]:
                    valid[0] = False
                return {**value,'version':2}
            api.item = item
            return api
        knowledge_app.state.zotero_factory = factory
        assert client.post(url+'/check',json={'base_id':base}).status_code==403
        store = knowledge_app.state.tool_store
        with store.db() as db:
            assert db.execute('SELECT count(*) FROM tool_sync_plans').fetchone()[0]==0
            assert db.execute('SELECT count(*) FROM tool_sync_state').fetchone()[0]==0
        valid[0] = True
        revoke_on_read[0] = False
        plan = client.post(url+'/check',json={'base_id':base}).json()['items'][0]['plan_id']
        def completed_import(*args):
            valid[0] = False
            return {'source':{'attachment_version':2}}
        monkeypatch.setattr(tool_sync,'import_pdf',completed_import)
        assert client.post(url+'/apply',json={'plan_id':plan,'confirmed':True}).status_code==403
        with store.db() as db:
            assert db.execute('SELECT count(*) FROM tool_sync_state').fetchone()[0]==0
            assert db.execute('SELECT status FROM tool_sync_plans WHERE id=?',(plan,)).fetchone()[0]=='pending'
