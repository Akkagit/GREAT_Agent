from uuid import uuid4

import pytest

from test_knowledge_chat_repository import env
from great_agent.knowledge.access import principal
from great_agent.db.knowledge_chat_repository import KnowledgeChatNotFound, KnowledgeChatScopeChanged
from great_agent.errors import ExperimentNotFoundError
from test_knowledge_api import knowledge_app


def test_empty_selected_conversation_is_private_and_can_claim_snapshot(env):
    repo=env[0];base=env[2]
    owner=principal.set('account:1')
    try:
        chat=repo.create_conversation(base_id=base['id'],document_ids=[])
        assert chat['visibility']=='private'
        run,replay,snapshot=repo.claim_turn(chat['id'],'查看Zotero目录',str(uuid4()),60)
        assert replay is None
        assert snapshot['document_versions']==[]
        assert snapshot['visibility']=='private' and snapshot['owner']=='account:1'
        repo.complete_turn(run.id,answer='工具结果',source_ids=[],timings={},answerable=False)
    finally:principal.reset(owner)
    other=principal.set('account:2')
    try:
        assert chat['id'] not in {c['id'] for c in repo.list_conversations(base['id'])}
        with pytest.raises(KnowledgeChatNotFound):repo.get_conversation(chat['id'])
        with pytest.raises(KnowledgeChatNotFound):repo.events(chat['id'])
        with repo.sessions() as session:
            with pytest.raises(ExperimentNotFoundError):repo.conversations.require(session,chat['id'])
    finally:principal.reset(other)


def test_empty_chat_remains_private_after_selecting_shared_paper(env):
    repo=env[0];base=env[2];doc=env[3]
    owner=principal.set('account:1')
    try:
        chat=repo.create_conversation(base_id=base['id'],document_ids=[])
        updated=repo.update_binding(chat['id'],expected_revision=1,scope_mode='selected',document_ids=[doc['id']],model_profile_id='default')
        assert updated['visibility']=='private'
        run,_,snapshot=repo.claim_turn(chat['id'],'read paper',str(uuid4()),60)
        assert snapshot['document_versions'] and snapshot['owner']=='account:1'
    finally:principal.reset(owner)
    other=principal.set('account:2')
    try:
        with pytest.raises(KnowledgeChatNotFound):repo.get_conversation(chat['id'])
        with pytest.raises(KnowledgeChatScopeChanged):repo.revalidate_snapshot(snapshot)
    finally:principal.reset(other)


def test_existing_shared_conversation_stays_shared(env):
    repo=env[0];chat=env[5]
    other=principal.set('account:2')
    try:
        assert repo.get_conversation(chat['id'])['visibility']=='shared'
        assert chat['id'] in {c['id'] for c in repo.list_conversations()}
    finally:principal.reset(other)


def test_general_answer_without_document_evidence_is_allowed_but_forged_citation_is_not(env):
    from great_agent.db.knowledge_chat_repository import KnowledgeChatValidationError
    repo=env[0]
    chat=repo.create_conversation(base_id=env[2]['id'],document_ids=[])
    run,_,_=repo.claim_turn(chat['id'],'你好',str(uuid4()),60)
    result=repo.complete_turn(run.id,answer='你好，可以直接咨询或查询Zotero。',source_ids=[],timings={},answerable=True)
    assert result['assistant_message']['blocks'][0]['text'].startswith('你好')
    run,_,_=repo.claim_turn(chat['id'],'fake',str(uuid4()),60)
    with pytest.raises(KnowledgeChatValidationError):
        repo.complete_turn(run.id,answer='Invented[S99]',source_ids=[],timings={},answerable=True)


@pytest.mark.parametrize('timings,allowed', [({},False),({'response_kind':'tool_result','zotero_tool_calls':[]},False),
    ({'response_kind':'tool_result','zotero_tool_calls':[{'name':'list_zotero_collections'}]},True)])
def test_paper_turn_still_requires_evidence_except_server_recorded_tool_result(env,timings,allowed):
    from great_agent.db.knowledge_chat_repository import KnowledgeChatValidationError
    repo=env[0]
    run,_,_=repo.claim_turn(env[5]['id'],'query',str(uuid4()),60)
    if allowed:
        assert repo.complete_turn(run.id,answer='工具目录结果',source_ids=[],timings=timings,answerable=True)['status']=='completed'
    else:
        with pytest.raises(KnowledgeChatValidationError):
            repo.complete_turn(run.id,answer='Unsupported scientific answer',source_ids=[],timings=timings,answerable=True)


def test_http_empty_chat_uses_authenticated_actor_and_hides_history(knowledge_app):
    from fastapi.testclient import TestClient
    actor=[1]
    knowledge_app.state.settings.web_auth_enabled=True
    @knowledge_app.middleware('http')
    async def identity(request,call_next):
        request.state.web_auth_user_id=actor[0]
        return await call_next(request)
    with TestClient(knowledge_app) as client:
        base=client.post('/api/v1/knowledge/bases',json={'name':'Shared'}).json()['id']
        response=client.post('/api/v1/knowledge/conversations',json={'base_id':base,'document_ids':[]})
        assert response.status_code==201,response.text
        chat=response.json()
        assert chat['visibility']=='private'
        actor[0]=2
        assert client.get('/api/v1/knowledge/conversations/'+chat['id']).status_code==404
        assert client.get('/api/v1/knowledge/conversations/'+chat['id']+'/events').status_code==404
        assert all(c['id']!=chat['id'] for c in client.get('/api/v1/knowledge/conversations?base_id='+base).json()['items'])
