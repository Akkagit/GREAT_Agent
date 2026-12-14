"""Conversation presentation settings must survive real turn persistence."""
import json
from uuid import uuid4

import httpx
import pytest

from test_knowledge_chat_repository import env, trace  # noqa: F401
from test_knowledge_chat_service import service, Engine
from test_knowledge_chat_engine import engine, completion, call, evidence, read


def test_first_turn_names_conversation_and_depth_is_part_of_idempotency(env):
    from great_agent.db.knowledge_chat_repository import KnowledgeChatConflict
    repo, _, _, _, _, chat, _ = env
    assert chat['title'] == '新对话'
    run, _, snapshot = repo.claim_turn(chat['id'], '请解释PPP的模糊度解算', 'first', 90, analysis_depth='deep')
    assert snapshot['analysis_depth'] == 'deep' and snapshot['generate_title'] is True
    trace(repo, run, snapshot)
    result = repo.complete_turn(run.id, answer='Clocks [S1].', source_ids=['S1'], timings={},
                                conversation_title='PPP模糊度解算')
    assert result['conversation_title'] == 'PPP模糊度解算'
    assert repo.get_conversation(chat['id'])['title'] == repo.list_conversations()[0]['title'] == 'PPP模糊度解算'
    assert repo.claim_turn(chat['id'], '请解释PPP的模糊度解算', 'first', 90, analysis_depth='deep')[1] == result
    with pytest.raises(KnowledgeChatConflict):
        repo.claim_turn(chat['id'], '请解释PPP的模糊度解算', 'first', 90, analysis_depth='quick')
    later, _, snapshot = repo.claim_turn(chat['id'], '第二个问题', 'second', 90, analysis_depth='quick')
    assert snapshot['generate_title'] is False
    trace(repo, later, snapshot)
    repo.complete_turn(later.id, answer='Clocks [S1].', source_ids=['S1'], timings={}, conversation_title='不要改名')
    assert repo.get_conversation(chat['id'])['title'] == 'PPP模糊度解算'


@pytest.mark.parametrize('title,expected', [(None, '新对话'), ({'title':'坏格式'}, '新对话'),
    ('  “PPP收敛[S1]”  ', 'PPP收敛'), ('很长的标题' * 9, ('很长的标题' * 9)[:15])])
def test_optional_title_never_invalidates_a_grounded_answer(env, title, expected):
    repo, _, _, _, _, chat, _ = env
    run, _, snapshot = repo.claim_turn(chat['id'], '问题', 'first', 90)
    trace(repo, run, snapshot)
    result = repo.complete_turn(run.id, answer='Clocks [S1].', source_ids=['S1'], timings={}, conversation_title=title)
    assert result['status'] == 'completed' and result['conversation_title'] == expected


def test_explicit_title_and_failed_first_question_are_not_renamed_by_later_question(env):
    repo, _, base, first, _, chat, _ = env
    run, _, _ = repo.claim_turn(chat['id'], '首轮', 'first', 90)
    repo.fail_turn(run.id)
    later, _, snapshot = repo.claim_turn(chat['id'], '后续', 'second', 90)
    assert snapshot['generate_title'] is False
    trace(repo, later, snapshot)
    repo.complete_turn(later.id, answer='Clocks [S1].', source_ids=['S1'], timings={}, conversation_title='后续标题')
    assert repo.get_conversation(chat['id'])['title'] == '新对话'
    explicit = repo.create_conversation(base_id=base['id'], document_ids=[first['id']], title='保留旧会话标题')
    run, _, snapshot = repo.claim_turn(explicit['id'], '首轮', 'explicit', 90)
    assert snapshot['generate_title'] is False


@pytest.mark.asyncio
@pytest.mark.parametrize('depth,thinking,request_limit,tool_limit,timeout', [
    ('quick','disabled',3,4,60), ('deep','enabled',6,8,90), (None,'enabled',4,6,90)])
async def test_depth_controls_real_model_and_tool_budgets(depth, thinking, request_limit, tool_limit, timeout):
    requests, budgets = [], []
    def respond(req):
        body = json.loads(req.content); requests.append(body)
        assert body['thinking']['type'] == thinking
        if len(requests) < request_limit:
            return httpx.Response(200, json=completion(calls=[
                call('search_knowledge', {'query': 'PPP'}, f'call-{len(requests)}')
            ]))
        return httpx.Response(200, json=completion(json.dumps({'answer':'证据[S1]','source_ids':['S1'],
            'answerable':True,'conversation_title':'PPP收敛差异'})))
    async def on_request(messages, budget): budgets.append(budget)
    result = await engine(respond).reply('请解释文献中PPP收敛的差异', history=[], search_knowledge=evidence,
        read_evidence=read, on_request=on_request, analysis_depth=depth, generate_title=True)
    assert len(requests) == request_limit
    assert 'conversation_title' in str(requests[0]['messages'])
    assert requests[-1]['tool_choice'] == 'none'
    assert 'conversation_title' in requests[-1]['messages'][-1]['content']
    assert result['conversation_title'] == 'PPP收敛差异'
    assert result['metrics']['max_model_requests'] == request_limit
    assert result['metrics']['max_tool_calls'] == tool_limit
    assert result['metrics']['timeout_seconds'] == timeout


@pytest.mark.asyncio
async def test_deep_cannot_expand_configured_server_limits():
    requests = []
    def respond(req):
        body = json.loads(req.content); requests.append(body)
        if len(requests) == 1:
            return httpx.Response(200, json=completion(calls=[call('search_knowledge', {'query':'PPP'})]))
        assert body['tool_choice'] == 'none'
        return httpx.Response(200, json=completion(json.dumps({'answer':'证据[S1]','source_ids':['S1'],'answerable':True})))
    result = await engine(respond, max_model_requests=2, max_tool_calls=1, timeout_seconds=12).reply(
        'PPP', history=[], search_knowledge=evidence, read_evidence=read, analysis_depth='deep')
    assert len(requests) == 2
    assert result['metrics']['max_model_requests'] == 2
    assert result['metrics']['max_tool_calls'] == 1
    assert result['metrics']['timeout_seconds'] == 12


@pytest.mark.asyncio
async def test_service_forwards_frozen_depth_and_persists_title(env):
    class Capturing(Engine):
        async def reply(self, *args, analysis_depth=None, generate_title=False, **kwargs):
            assert analysis_depth == 'deep' and generate_title is True
            result = await super().reply(*args, **kwargs)
            return {**result, 'conversation_title':'文献时钟与模糊度'}
    s = service(env, Capturing())
    result = await s.send_message(env[5]['id'], '请分析模糊度', str(uuid4()), analysis_depth='deep')
    assert result['conversation_title'] == '文献时钟与模糊度'
    await s.close()


@pytest.mark.asyncio
async def test_api_accepts_only_supported_depth_values(env):
    from fastapi import FastAPI
    from great_agent.api.knowledge_chat import router, chat_service
    app = FastAPI(); app.include_router(router)
    app.dependency_overrides[chat_service] = lambda: service(env)
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url='http://test') as c:
        path = f"/api/v1/knowledge/conversations/{env[5]['id']}/messages"
        result = await c.post(path, json={'message':'ambiguity?', 'request_id':str(uuid4()), 'analysis_depth':'quick'})
        assert result.status_code == 200, result.text
        assert result.json()['conversation_title'] == '新对话'
        result = await c.post(path, json={'message':'ambiguity?', 'request_id':str(uuid4()), 'analysis_depth':'unbounded'})
        assert result.status_code == 422
