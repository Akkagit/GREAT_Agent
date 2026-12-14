import pytest
from fastapi.testclient import TestClient
from test_knowledge_api import knowledge_app, wait_job


def test_private_library_direct_sources_and_conversations_are_isolated(knowledge_app):
    actor=[1]
    knowledge_app.state.settings.web_auth_enabled=True
    @knowledge_app.middleware('http')
    async def mock_identity(request,call_next):
        request.state.web_auth_user_id=actor[0]
        return await call_next(request)
    from great_agent.knowledge.access import principal
    with TestClient(knowledge_app) as client:
        token=principal.set('account:1')
        try:
            private=client.post('/api/v1/knowledge/bases',json={'name':'Secret','visibility':'private'})
            assert private.status_code==201,private.text
            base=private.json()['id']
            upload=client.post(f'/api/v1/knowledge/bases/{base}/documents?filename=private.txt',content=b'private clock evidence').json()
            doc=upload['document']['id']
            assert wait_job(client,upload['job']['id'])['status']=='completed'
            chunk_row=client.get(f'/api/v1/knowledge/documents/{doc}/chunks').json()['items'][0]
            chunk=chunk_row['id']
            chat=client.post('/api/v1/knowledge/conversations',json={'base_id':base,'document_ids':[doc]}).json()['id']
            import hashlib
            from uuid import uuid4
            chat_repo=knowledge_app.state.services.knowledge_chat_service.repository
            run,_,snapshot=chat_repo.claim_turn(chat,'clock',str(uuid4()),60)
            body=chunk_row['text']
            evidence={'source_id':'S1','document_id':doc,'version_id':chunk_row['version_id'],'chunk_id':chunk,
                'title':'Private paper','filename':'private.txt','source_sha256':upload['document']['blob']['sha256'],
                'evidence_text':body,'evidence_text_sha256':hashlib.sha256(body.encode()).hexdigest(),
                'source_spans':[{'chunk_id':chunk,'start':0,'end':len(body),'offset_unit':'unicode_codepoint'}],
                'locations':chunk_row['locations'],'quality_flags':[]}
            chat_repo.save_trace(run.id,queries=['clock'],candidates=[],evidence=[evidence],outbound_messages=[],budget={},timings={},mode='lexical')
            result=chat_repo.complete_turn(run.id,answer='Private answer[S1]',source_ids=['S1'],timings={})
            message=result['assistant_message']['id']
        finally:principal.reset(token)
        actor[0]=2
        token=principal.set('account:2')
        try:
            assert all(b['id']!=base for b in client.get('/api/v1/knowledge/bases').json()['items'])
            for path in [f'/bases/{base}/documents',f'/documents/{doc}',f'/documents/{doc}/original',f'/chunks/{chunk}',f'/jobs/{upload["job"]["id"]}',f'/conversations/{chat}',f'/conversations/{chat}/events',f'/documents/{doc}/versions/{chunk_row["version_id"]}/pages/0']:
                response=client.get('/api/v1/knowledge'+path)
                assert response.status_code==404,(path,response.text)
            assert client.patch(f'/api/v1/knowledge/documents/{doc}',json={'enabled':False}).status_code==404
            assert client.post('/api/v1/knowledge/conversations',json={'base_id':base,'document_ids':[doc]}).status_code==404
            citation=f'/api/v1/knowledge/conversations/{chat}/messages/{message}/citations/S1'
            assert client.get(citation).status_code==404
            assert client.post(citation+'/translation',json={'target_language':'zh-CN'}).status_code==404
        finally:principal.reset(token)


def test_shared_libraries_remain_visible_and_private_cannot_enter_shared_research(knowledge_app):
    from great_agent.knowledge.access import principal
    from great_agent.research.materials import ResearchMaterials, MaterialError
    repo=knowledge_app.state.services.knowledge_service.repository
    shared=repo.create_base('Team')  # Existing shared library, created by trusted internal fixture.
    actor=principal.set('account:1')
    try:
        private=repo.create_base('Only me','private')
        registered=repo.register_upload(private['id'],'a'*64,1,'text/plain','blobs/'+'a'*64+'.txt','private.txt','pdfplumber')
        doc=registered['document']['id']
        # A private source cannot be selected into the separate shared research workspace,
        # including by its owner. It stays usable in its private literature conversation.
        materials=ResearchMaterials(repo.sessions,knowledge_app.state.settings)
        assert all(row['id']!=doc for row in materials.catalog()['documents'])
    finally:principal.reset(actor)

    actor=principal.set('account:2')
    try:
        assert [row['id'] for row in repo.list_bases()]==[shared['id']]
        with pytest.raises(Exception):repo.get_base(private['id'])
    finally:principal.reset(actor)


def test_real_login_identity_controls_private_library_without_header_override(knowledge_app,tmp_path):
    import json
    from great_agent.web_auth import initialize_web_auth,install_web_auth,AuthStore,COOKIE
    password='private-library-fixture-password!'
    path=tmp_path/'deploy/local/gateway-owner-credentials.json'
    path.parent.mkdir(parents=True,exist_ok=True)
    path.write_text(json.dumps({'username':'owner','password':password}))
    initialize_web_auth(tmp_path)
    auth=AuthStore(tmp_path)
    admin=auth.login('owner',password)
    auth.create_user(admin,'member','member-private-fixture-password!',password)
    member=auth.login('member','member-private-fixture-password!')
    knowledge_app.state.settings.web_auth_enabled=True
    install_web_auth(knowledge_app,tmp_path)
    origin='http://127.0.0.1:8765'
    with TestClient(knowledge_app,base_url=origin) as client:
        client.cookies.set(COOKIE,admin)
        response=client.post('/api/v1/knowledge/bases',json={'name':'Private','visibility':'private'},headers={'Origin':origin})
        assert response.status_code==201,response.text
        private=response.json()['id']
        assert any(row['id']==private for row in client.get('/api/v1/knowledge/bases').json()['items'])
        client.cookies.set(COOKIE,member)
        assert all(row['id']!=private for row in client.get('/api/v1/knowledge/bases',headers={'X-Username':'owner','X-Role':'admin'}).json()['items'])
        assert client.get(f'/api/v1/knowledge/bases/{private}/documents').status_code==404
