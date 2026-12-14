"""Stream previews use real event stores and the same ownership/visibility gates."""
import hashlib
import json

import pytest
import httpx

from test_conversations import context as conversation_env
from test_knowledge_chat_repository import env as knowledge_env, trace
from test_research_repository import repo as research_repo, queued, claim
from test_research_service import research, create
from great_agent.db.conversation_repository import ConversationConflict
from great_agent.db.knowledge_chat_repository import KnowledgeChatConflict, KnowledgeChatScopeChanged
from great_agent.research.errors import ResearchError


def fragment(**extra):
    return {'call_id': 'call-1', 'format': 'text', 'reasoning': '检查证据',
            'content': '草稿', **extra}


def fingerprint(value):
    return hashlib.sha256(json.dumps(value, ensure_ascii=False, sort_keys=True,
                                    separators=(',', ':')).encode()).hexdigest()


def test_conversation_preview_has_server_identity_and_cannot_write_after_cancel(conversation_env):
    service, _, _, _ = conversation_env
    conversation = service.ensure_conversation()
    repo = service.repository
    run, _ = repo.claim(conversation['id'], 'question', 'r1', 60)
    repo.model_stream(run.id, fragment(run_id='spoof', request_id='spoof', status='completed'))
    events = repo.events(conversation['id'])
    preview = events[-1]
    assert preview['kind'] == 'model_stream'
    assert preview['data'] == fragment(run_id=run.id, request_id='r1', status='model_stream')
    with pytest.raises(ConversationConflict):
        repo.claim(conversation['id'], 'another question', 'r2', 60)
    assert [m['role'] for m in service.get_conversation(conversation['id'])['messages']] == ['user']
    service._fail(run.id, 'interrupted', None)
    with pytest.raises(ConversationConflict):
        repo.model_stream(run.id, fragment(content='late'))
    assert not any(row['data'].get('content') == 'late' for row in repo.events(conversation['id']))


def test_knowledge_preview_is_redacted_after_scope_revocation_and_cursor_survives(knowledge_env):
    repo, knowledge, _, document, _, conversation, _ = knowledge_env
    run, _, _ = repo.claim_turn(conversation['id'], 'question', 'r1', 60)
    repo.model_stream(run.id, fragment())
    before = repo.events(conversation['id'])[-1]
    assert before['data']['reasoning'] == '检查证据'
    assert repo.get_conversation(conversation['id'])['stage'] != 'model_stream'
    knowledge.set_enabled(document['id'], False)
    after = repo.events(conversation['id'], before['id'] - 1)[0]
    assert after['id'] == before['id']
    assert after['data']['redacted'] is True
    assert '草稿' not in str(after) and '检查证据' not in str(after)
    with pytest.raises(KnowledgeChatScopeChanged):
        repo.model_stream(run.id, fragment(content='late'))
    repo.fail_turn(run.id, 'interrupted', 'interrupted')
    with pytest.raises(KnowledgeChatConflict):
        repo.model_stream(run.id, fragment(content='late'))


def test_knowledge_history_fingerprint_stays_stable_after_completion_and_followup(knowledge_env):
    repo, _, _, _, _, conversation, _ = knowledge_env
    first, _, snapshot = repo.claim_turn(conversation['id'], 'first', 'r1', 60)
    trace(repo, first, snapshot)
    repo.complete_turn(first.id, answer='First [S1].', source_ids=['S1'], timings={})
    second, _, snapshot = repo.claim_turn(conversation['id'], 'second', 'r2', 60)
    history = repo.safe_history(conversation['id'], snapshot, before_run_id=second.id)
    assert len(history) == 2
    repo.model_stream(second.id, fragment(history_fingerprint=fingerprint(history)))
    trace(repo, second, snapshot)
    repo.complete_turn(second.id, answer='Second [S1].', source_ids=['S1'], timings={})
    third, _, _ = repo.claim_turn(conversation['id'], 'third', 'r3', 60)
    assert repo.safe_history(conversation['id'], snapshot, before_run_id=second.id) == history
    preview = next(row for row in repo.events(conversation['id']) if row['kind'] == 'model_stream')
    assert preview['data']['content'] == '草稿' and not preview['data'].get('redacted')
    repo.fail_turn(third.id)


def test_research_preview_is_fenced_without_changing_stage(research_repo):
    queued(research_repo)
    run, args = claim(research_repo)
    research_repo.model_stream(*args, fragment(run_id='spoof', request_id='spoof'))
    assert research_repo.get_run(run['id'])['stage'] == 'preparing'
    preview = research_repo.list_events(run['session_id'])[-1]
    assert preview['payload']['run_id'] == run['id']
    assert preview['payload']['request_id'] == run['request_id']
    with pytest.raises(ResearchError):
        research_repo.model_stream(run['id'], 'other-worker', args[2], fragment())
    research_repo.cancel(run['id'])
    with pytest.raises(ResearchError):
        research_repo.model_stream(*args, fragment(content='late'))


def test_research_stream_rechecks_authorized_history_not_unfiltered_history(research, monkeypatch):
    service, _, _, _ = research
    session = create(service)
    run = service.submit(session['id'], request_id='r1', expected_version=session['version'], message='question')
    owned = service.repository.claim_next('worker')
    args = (owned['id'], owned['owner_id'], owned['fencing_token'])
    filtered = {'messages': [], 'items': [], 'limitations': ['Already unavailable before this turn']}
    monkeypatch.setattr(service, '_authorized_context', lambda _: filtered)
    service.repository.model_stream(*args, fragment(history_fingerprint=fingerprint(filtered)))
    preview = service.stream_events(session['id'])[-1]
    assert preview['payload']['content'] == '草稿'
    monkeypatch.setattr(service, '_authorized_context', lambda _: {**filtered, 'limitations': ['New revocation']})
    hidden = service.stream_events(session['id'], after=preview['id'] - 1)[0]
    assert hidden['id'] == preview['id'] and hidden['payload']['redacted'] is True
    assert '草稿' not in str(hidden)


def test_research_stream_redacts_current_material_revocation(research, monkeypatch):
    service, _, _, _ = research
    session = create(service)
    service.submit(session['id'], request_id='r1', expected_version=session['version'], message='question')
    run = service.repository.claim_next('worker')
    service.repository.model_stream(run['id'], run['owner_id'], run['fencing_token'], fragment())
    preview = service.stream_events(session['id'])[-1]
    assert preview['payload']['content'] == '草稿'
    monkeypatch.setattr(service.materials, 'validate', lambda _: (_ for _ in ()).throw(ValueError('revoked')))
    hidden = service.stream_events(session['id'])[-1]
    assert hidden['id'] == preview['id'] and hidden['payload']['redacted'] is True


async def wire_preview():
    from great_agent.adapters.model_streaming import send_with_preview
    def respond(request):
        assert json.loads(request.content)['stream'] is True
        chunk = {'choices': [{'index': 0, 'delta': {
            'reasoning_content': '检查证据', 'content': '草稿'}, 'finish_reason': 'stop'}]}
        return httpx.Response(200, headers={'content-type': 'text/event-stream'},
            content=('data: ' + json.dumps(chunk, ensure_ascii=False) + '\n\ndata: [DONE]\n\n').encode())
    async with httpx.AsyncClient(transport=httpx.MockTransport(respond)) as client:
        response = await send_with_preview(client, client.build_request('POST',
            'https://fixture.invalid/chat/completions', json={'model': 'test', 'stream': False}))
        assert response.json()['choices'][0]['message']['content'] == '草稿'


async def test_conversation_service_publishes_preview_before_formal_answer(conversation_env):
    service, _, engine, _ = conversation_env
    conversation = service.ensure_conversation()
    async def action(_):
        await wire_preview()
        assert [m['role'] for m in service.get_conversation(conversation['id'])['messages']] == ['user']
        previews = [row for row in service.repository.events(conversation['id']) if row['kind'] == 'model_stream']
        assert ''.join(row['data']['content'] for row in previews) == '草稿'
    engine.action = action
    result = await service.send_message(conversation['id'], 'question', 'request')
    assert result['assistant_message']['blocks'] == [{'type': 'text', 'text': '解释'}]


async def test_knowledge_service_binds_json_stream_and_replay_survives_completion(knowledge_env):
    from test_knowledge_chat_service import Engine, service as knowledge_service
    class StreamingEngine(Engine):
        async def reply(self, *args, **kwargs):
            result = await super().reply(*args, **kwargs)
            await wire_preview()
            return result
    service = knowledge_service(knowledge_env, StreamingEngine())
    cid = knowledge_env[5]['id']
    result = await service.send_message(cid, 'question', 'request')
    previews = [row['data'] for row in service.repository.events(cid) if row['kind'] == 'model_stream']
    assert previews and all(row['format'] == 'json' for row in previews)
    assert ''.join(row['reasoning'] for row in previews) == '检查证据'
    assert result['status'] == 'completed'


async def test_research_service_binds_json_stream_and_final_result_remains_authoritative(research):
    service, worker, original, _ = research
    class StreamingEngine(type(original)):
        async def reply(self, *args, **kwargs):
            result = await super().reply(*args, **kwargs)
            await wire_preview()
            return result
    service.engine = StreamingEngine()
    session = create(service)
    accepted = service.submit(session['id'], request_id='request', expected_version=session['version'], message='question')
    assert await worker.run_once()
    assert service.get_run(accepted['id'])['status'] == 'completed'
    previews = [row['payload'] for row in service.stream_events(session['id']) if row['type'] == 'model_stream']
    assert previews and all(row['format'] == 'json' for row in previews)
    assert ''.join(row['content'] for row in previews) == '草稿'
    assert '静态源码观察' in service.get_session(session['id'])['messages'][-1]['text']


@pytest.mark.parametrize(('thinking', 'expected'), [(None, 'enabled'), ('enabled', 'enabled'), ('disabled', 'disabled')])
def test_research_default_model_respects_explicit_thinking(research, thinking, expected):
    from great_agent.research.service import ResearchService
    service = research[0]
    model = service.settings.model.model_copy(update={'name': 'glm-4.7', 'thinking': thinking})
    settings = service.settings.model_copy(update={'model': model,
        'research': service.settings.research.model_copy(update={'model': None})})
    selected = ResearchService(service.repository, service.materials, settings)
    assert selected.model_settings.thinking == expected
    assert selected.engine.settings.thinking == expected


def test_research_override_model_takes_precedence(research):
    from great_agent.research.service import ResearchService
    service = research[0]
    default = service.settings.model.model_copy(update={'name': 'glm-4.7', 'thinking': 'enabled'})
    override = default.model_copy(update={'thinking': 'disabled'})
    settings = service.settings.model_copy(update={'model': default,
        'research': service.settings.research.model_copy(update={'model': override})})
    selected = ResearchService(service.repository, service.materials, settings)
    assert selected.engine.settings.thinking == 'disabled'
