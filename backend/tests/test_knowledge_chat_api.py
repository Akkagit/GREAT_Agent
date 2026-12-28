from uuid import uuid4
import hashlib
import sqlite3
from types import SimpleNamespace
from unittest.mock import AsyncMock

import httpx
import pytest
from fastapi import FastAPI
from sqlalchemy.exc import OperationalError

from test_knowledge_chat_repository import env  # noqa: F401
from test_knowledge_chat_service import service


@pytest.fixture
def api(env):
    from great_agent.api.knowledge_chat import router, chat_service
    app=FastAPI(); app.include_router(router)
    s=service(env)
    app.dependency_overrides[chat_service]=lambda:s
    return app,s


async def test_approved_desktop_evidence_has_no_server_conversation(api, env, tmp_path):
    import json
    from test_shared_skill_library import SkillLibrary, install, package
    from test_knowledge_chat_engine import engine, completion
    from great_agent.knowledge.academic_search import SearchBatch
    app, s = api
    s.skill_library = SkillLibrary(tmp_path / 'skills')
    skill = install(s.skill_library, package("approved-method"))
    requests = []

    def respond(request):
        data = json.loads(request.content)
        requests.append(data)
        answer = {'answer': '仅有摘要 [S1]', 'source_ids': ['S1'], 'answerable': True}
        return httpx.Response(200, json=completion(json.dumps(answer)))

    s.engine = engine(respond)
    s.model_settings.alternatives = {"secondary": "alternate-knowledge"}
    s.external_sources = AsyncMock(return_value=SearchBatch((), ['无匹配'], {'search_queries': {}}))
    body = dict(message='PPP' * 31, analysis_depth='deep', model_profile_id='secondary', skill_ids=[skill['id']],
                passages=[dict(title='A', location='Zotero 题录与摘要', text='selected-fragment')],
                history=[dict(role='user', text='prior-question')], web_search=True, academic_search=True)
    url = '/api/v1/knowledge/desktop-answer'
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url='http://test') as c:
        assert (await c.post(url, json=dict(body, model_profile_id='invalid'))).status_code == 422
        assert (await c.post(url, json=dict(body, paths=['x']))).status_code == 422
        r = await c.post(url, json=body)
        assert r.status_code == 200 and r.json()['answer'] == '仅有摘要 [S1]', r.text
        assert len(requests) == 1 and not requests[0].get('tools')
        assert requests[0]['model'] == 'alternate-knowledge'
        assert s.engine.settings.name == 'glm-4.7'
        assert all(mark in str(requests[0]['messages']) for mark in ('prior-question','approved-method','selected-fragment'))
        s.external_sources.assert_awaited_once_with(body['message'][:70], True, True)
        assert len(env[0].list_conversations(env[2]['id'])) == 1


async def test_busy_writer_preserves_reads_and_allows_a_single_retry(env, api):
    repo, _, base, first, _, chat, sessions = env
    app, service = api
    root = '/api/v1/knowledge/conversations'
    path = f"{root}/{chat['id']}"
    binding = {'base_id': base['id'], 'document_ids': [first['id']]}
    message = {'message': 'ambiguity?', 'request_id': str(uuid4())}
    engine = sessions.kw['bind']
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url='http://test') as client:
        with engine.connect() as writer:
            writer.exec_driver_sql('BEGIN IMMEDIATE')
            # Use a separate connection so the API experiences real SQLite contention.
            with engine.connect() as waiter:
                waiter.exec_driver_sql('PRAGMA busy_timeout=10')
            for target, payload in [(root, binding), (path + '/messages', message)]:
                response = await client.post(target, json=payload)
                assert response.status_code == 503
                assert response.headers['retry-after'] == '2'
                assert response.json() == {'detail': {
                    'code': 'knowledge_db_busy', 'message': '文献数据库正忙，请稍后重新发送。'}}
            assert (await client.get(path)).json()['messages'] == []
            assert repo.events(chat['id']) == []
            assert service.engine.calls == 0
            assert len(repo.list_conversations(base['id'])) == 1

        created = await client.post(root, json=binding)
        assert created.status_code == 201
        assert len(repo.list_conversations(base['id'])) == 2
        for _ in range(2):
            assert (await client.post(path + '/messages', json=message)).status_code == 200
        assert service.engine.calls == 1
        assert len(repo.get_conversation(chat['id'])['messages']) == 2


def test_public_error_only_maps_sqlite_busy():
    from great_agent.api.knowledge_chat import public_error

    busy = sqlite3.OperationalError('private diagnostic')
    busy.sqlite_errorcode = sqlite3.SQLITE_BUSY_SNAPSHOT
    assert public_error(busy).status_code == 503
    assert public_error(OperationalError('statement', {}, busy)).status_code == 503
    unrelated = sqlite3.OperationalError('database is locked')
    unrelated.sqlite_errorcode = sqlite3.SQLITE_IOERR
    assert public_error(OperationalError('statement', {}, unrelated)) is None
    assert public_error(sqlite3.OperationalError('database is locked')) is None


async def test_event_stream_resumes_at_same_cursor_after_busy(env, api):
    from great_agent.api import knowledge_chat
    from great_agent.db.conversation_models import ConversationRunModel

    repo, _, _, _, _, chat, sessions = env
    engine = sessions.kw['bind']
    run, _, _ = repo.claim_turn(chat['id'], 'question', 'stream-test', 60)
    request = SimpleNamespace(is_disconnected=AsyncMock(return_value=False))
    response = await knowledge_chat.events(chat['id'], request, None, api[1])
    stream = response.body_iterator
    try:
        with engine.connect() as writer:
            writer.exec_driver_sql('BEGIN IMMEDIATE')
            assert repo.get_conversation(chat['id'])['active_run_id'] == run.id
            assert 'event: started' in await anext(stream)

        # An expired turn needs recovery, which can contend with another writer.
        with sessions.begin() as session:
            session.get(ConversationRunModel, run.id).lease_until = 0
        with engine.connect() as writer:
            writer.exec_driver_sql('BEGIN IMMEDIATE')
            with engine.connect() as waiter:
                waiter.exec_driver_sql('PRAGMA busy_timeout=10')
            assert await anext(stream) == ': keepalive\n\n'

        assert 'event: interrupted' in await anext(stream)
        assert [row['kind'] for row in repo.events(chat['id'])] == ['started', 'interrupted']
    finally:
        await stream.aclose()


@pytest.mark.asyncio
async def test_api_create_bind_send_and_profile_allowlist(env,api):
    app,s=api
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app),base_url='http://test') as c:
        profiles=(await c.get('/api/v1/knowledge/model-profiles')).json()['items']
        assert profiles[0]['id']=='default' and profiles[0]['configured']
        payload={'base_id':env[2]['id'],'scope_mode':'selected','document_ids':[env[3]['id']],
                 'model_profile_id':'hacker','api_key':'browser-secret'}
        assert (await c.post('/api/v1/knowledge/conversations',json=payload)).status_code==422
        payload.pop('api_key')
        assert (await c.post('/api/v1/knowledge/conversations',json=payload)).status_code==422
        payload['model_profile_id']='default'
        detail=(await c.post('/api/v1/knowledge/conversations',json=payload)).json()
        cid=detail['id']; body={'message':'ambiguity?','request_id':str(uuid4())}
        response=await c.post(f'/api/v1/knowledge/conversations/{cid}/messages',json=body)
        assert response.status_code==200, response.text
        assert response.json()['assistant_message']['blocks'][1]['source_id']=='S1'
        patch={'expected_revision':1,'scope_mode':'selected','document_ids':[env[4]['id']],
               'model_profile_id':'default'}
        assert (await c.patch(f'/api/v1/knowledge/conversations/{cid}/binding',json=patch)).status_code==200
        assert (await c.patch(f'/api/v1/knowledge/conversations/{cid}/binding',json=patch)).status_code==409
        replay=(await c.post(f'/api/v1/knowledge/conversations/{cid}/messages',json=body)).json()
        assert {k:v for k,v in replay.items() if k!='retrieval_summary'}=={
            k:v for k,v in response.json().items() if k!='retrieval_summary'}
        assert replay['retrieval_summary']['available'] is False
        assert replay['retrieval_summary']['queries']==[] and replay['retrieval_summary']['documents']==[]
        assert replay['retrieval_summary']['hit_count']==0 and replay['retrieval_summary']['evidence_count']==0
        assert s.engine.calls==1


@pytest.mark.asyncio
async def test_api_page_identity_cannot_cross_document(env,api):
    app,_=api
    from great_agent.api.dependencies import get_services
    app.dependency_overrides[get_services]=lambda:SimpleNamespace(knowledge_service=SimpleNamespace(repository=env[1]))
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app),base_url='http://test') as c:
        path=f"/api/v1/knowledge/documents/{env[3]['id']}/versions/{env[4]['active_version_id']}/pages/0"
        assert (await c.get(path)).status_code==404


async def test_rename_literature_conversation_and_completed_result(env, api):
    app, _ = api
    root = '/api/v1/knowledge/conversations'
    url = f"{root}/{env[5]['id']}"
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url='http://test') as client:
        assert (await client.patch(url + '/title', json={'title': '文献对读'})).json()['custom_title'] == '文献对读'
        turn = await client.post(url + '/messages', json={'message': 'ambiguity?', 'request_id': str(uuid4())})
        assert turn.status_code == 200, turn.text
        user, answer = turn.json()['user_message'], turn.json()['assistant_message']
        other = (await client.post(root, json={})).json()['id']
        for base, message in [(url, user), (f'{root}/{other}', answer)]:
            assert (await client.patch(f"{base}/messages/{message['id']}/title", json={'title': '无效'})).status_code == 404
        result = await client.patch(f"{url}/messages/{answer['id']}/title", json={'title': '论文对照结论'})
        assert result.json() == {'id': answer['id'], 'custom_title': '论文对照结论'}
        detail = (await client.get(url)).json()
        assert detail['custom_title'] == '文献对读'
        assert detail['messages'][-1]['custom_title'] == '论文对照结论'
        assert detail['messages'][-1]['blocks'][0] == answer['blocks'][0]
        history = (await client.get(root, params={'base_id': env[2]['id']})).json()['items']
        assert history[0]['custom_title'] == '文献对读'


@pytest.mark.asyncio
async def test_api_original_corruption_and_disabled_source_are_unavailable(env,api,tmp_path):
    from great_agent.api.dependencies import get_services
    from great_agent.db.knowledge_models import KnowledgeBlobModel,KnowledgeDocumentModel
    app,s=api
    original=tmp_path/'paper.pdf'; original.write_bytes(b'%PDF-test-original')
    with env[-1].begin() as session:
        doc=session.get(KnowledgeDocumentModel,env[3]['id'])
        session.get(KnowledgeBlobModel,doc.blob_id).sha256=hashlib.sha256(original.read_bytes()).hexdigest()
    app.dependency_overrides[get_services]=lambda:SimpleNamespace(knowledge_service=SimpleNamespace(
        repository=env[1],original=lambda did:(original,env[1].get_document(did))))
    turn=await s.send_message(env[5]['id'],'ambiguity?',str(uuid4()))
    path=f"/api/v1/knowledge/conversations/{env[5]['id']}/messages/{turn['assistant_message']['id']}/citations/S1"
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app),base_url='http://test') as c:
        source=(await c.get(path)).json()
        assert source['available']
        page=await c.get(f"/api/v1/knowledge/documents/{source['document_id']}/versions/{source['version_id']}/pages/0")
        assert page.status_code==200 and page.json()['raw_text']
        original.write_bytes(b'%PDF-corrupt')
        unavailable=(await c.get(path)).json()
        assert not unavailable['available'] and unavailable['unavailable_reason']=='original_missing_or_corrupt'
        env[1].set_enabled(env[3]['id'],False)
        assert not (await c.get(path)).json()['available']
        assert (await c.get(f"/api/v1/knowledge/documents/{source['document_id']}/versions/{source['version_id']}/pages/0")).status_code==404


async def test_real_context_rejection_is_classified_in_http_and_replay(env, valid_config):
    """Exercise transport -> service -> persistence -> public HTTP translation."""
    from test_knowledge_chat_engine import engine, completion, call
    from great_agent.api.knowledge_chat import chat_service
    from great_agent.app import create_app
    from great_agent.config import AppSettings
    from great_agent.db.conversation_models import ConversationRunModel
    from model_stream_fixtures import streaming_response

    requests = []
    def respond(request):
        requests.append(request)
        return streaming_response(completion("PRIVATE_MODEL_TEXT" * 2000,
            calls=[call("search_knowledge", {"query": "ambiguity"})]))

    s = service(env, engine=engine(respond))
    app = create_app(AppSettings.load(valid_config, {}), services=SimpleNamespace())
    app.dependency_overrides[chat_service] = lambda: s
    request_id = str(uuid4())
    payload = {"message": "question", "request_id": request_id}
    path = f"/api/v1/knowledge/conversations/{env[5]['id']}/messages"
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test") as client:
        initial = await client.post(path, json=payload)
        replay = await client.post(path, json=payload)
    assert initial.status_code == replay.status_code == 502
    error = initial.json()["error"]
    assert error["category"] == "context_budget"
    assert "上下文" in error["message"] and "技能" in error["message"]
    assert error["request_id"] == request_id
    assert "PRIVATE_MODEL_TEXT" not in initial.text
    assert replay.json() == initial.json() and len(requests) == 1
    with env[-1]() as session:
        from sqlalchemy import select
        run = session.scalar(select(ConversationRunModel).where(ConversationRunModel.request_id == request_id))
        assert run.error_category == "context_budget"


async def test_desktop_structured_limits_and_legacy(api):
    import json
    from test_knowledge_chat_engine import completion, engine
    app, s = api
    requests = []

    def respond(request):
        requests.append(json.loads(request.content))
        answer = {'answer': '结果 [S1]', 'source_ids': ['S1'], 'answerable': True}
        return httpx.Response(200, json=completion(json.dumps(answer)))

    s.engine = engine(respond)
    url = '/api/v1/knowledge/desktop-answer'
    body = dict(message='概括', analysis_depth='deep', model_profile_id='default')
    part = dict(title='A', location='p.1', text='a' * 850)
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url='http://test') as c:
        profiles = (await c.get('/api/v1/knowledge/model-profiles')).json()['items']
        assert profiles and all(p['desktop_answer'] == 1 and p['desktop_answer_version'] == 2 for p in profiles)
        assert (await c.post(url, json=dict(body, passages=[part] * 10))).status_code == 200
        assert (await c.post(url, json=dict(body, passages=[part] * 15))).status_code == 422
        # 24 passages, including a 2500-char passage, sum exactly to 32000.
        passages = [dict(part, section='结论', source_kind='local_fulltext', text='a' * length)
                    for length in [2500] + [1250] * 22 + [2000]]
        body.update(passages=passages, reading_mode='single_paper_structured')
        result = await c.post(url, json=body)
        assert result.status_code == 200, result.text
        assert 'S24' in str(requests[-1]) and 'local_fulltext' in str(requests[-1])
        passages[-1]['text'] += 'b'
        assert (await c.post(url, json=body)).status_code == 422
        for invalid in ([part] * 25, [dict(part, text='a' * 2501)], [passages[0]] * 24):
            assert (await c.post(url, json=dict(body, passages=invalid))).status_code == 422
        assert len(requests) == 2


async def test_exact_doi_lookup(api):
    from great_agent.knowledge.academic_search import OpenAlexSearch
    app, s = api
    requests = []

    def respond(request):
        assert request.method == 'GET' and request.url.host == 'api.openalex.org'
        assert request.url.path.startswith('/works/https://doi.org/10.1234/')
        assert 'select' in request.url.params
        requests.append(request)
        if request.url.path.endswith('missing'):
            return httpx.Response(404)
        if request.url.path.endswith('timeout'):
            raise httpx.ReadTimeout('timeout')
        return httpx.Response(200, json={'doi': 'https://doi.org/10.1234/ABC', 'title': 'Title',
            'abstract_inverted_index': {'time': [1], 'Convergence': [0]},
            'open_access': {'is_oa': True, 'oa_url': 'https://example.org/paper'}})

    s.academic_search = OpenAlexSearch(transport=httpx.MockTransport(respond))
    url = '/api/v1/knowledge/doi-lookup'
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url='http://test') as c:
        result = await c.post(url, json={'doi': '10.1234/abc'})
        assert result.json() == dict(doi='10.1234/abc', title='Title', source='openalex',
                                    abstract='Convergence time', is_oa=True, oa_url='https://example.org/paper')
        for value in ['1.2', '10.1234/a b', '10.1234/a?key', '10.1234/a#1', '10.1234/a\\b']:
            assert (await c.post(url, json={'doi': value})).status_code == 422
        assert (await c.post(url, json={'doi': '10.1234/abc', 'text': 'private'})).status_code == 422
        for suffix in ['missing', 'timeout']:
            assert (await c.post(url, json={'doi': '10.1234/' + suffix})).json() == {'found': False}
        assert len(requests) == 3


async def test_desktop_translate_stateless_strict_and_bounded(api, env, monkeypatch):
    import json
    from great_agent.monitoring import usage
    app, s = api
    calls = []
    s.model_settings.alternatives = {'second': 'other-model'}

    async def post(client, url, **args):
        payload = args['json']
        calls.append(payload)
        source = json.loads(payload['messages'][1]['content'])
        if len(calls) == 2:
            raise httpx.ReadTimeout('private failure')
        content = json.dumps({'title': source['title'].replace('study', '研究'),
                              'abstract': source['abstract'].replace('results', '结果')})
        if len(calls) == 3:
            content = '{"title":"x","title":"y","abstract":""}'
        choice = dict(finish_reason='stop', message=dict(role='assistant', content=content))
        return httpx.Response(200, json={'choices': [choice]}, request=httpx.Request('POST', url))

    monkeypatch.setattr(usage, 'monitored_post', post)
    url = '/api/v1/knowledge/desktop-translate'
    body = dict(title='GNSS study', abstract='PPP-B2b results', model_profile_id='second')
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url='http://test') as c:
        profiles = (await c.get('/api/v1/knowledge/model-profiles')).json()['items']
        assert all(p['desktop_answer'] == 1 and p['desktop_answer_version'] == 2
                   and p['desktop_translate'] == 1 for p in profiles)
        for invalid in [{}, {'title': '  '}, {'title': 'x'*501}, {'abstract': 'x'*14001},
                        dict(body, target_language='fr'), dict(body, model_profile_id='missing')]:
            assert (await c.post(url, json=invalid)).status_code == 422
        result = await c.post(url, json=body)
        assert result.json() == dict(title='GNSS 研究', abstract='PPP-B2b 结果')
        assert len(calls) == 1 and calls[0]['model'] == 'other-model'
        for _ in range(2):
            failed = await c.post(url, json=body)
            assert failed.status_code == 502 and 'private' not in failed.text
        assert len(calls) == 3 and len(env[0].list_conversations(env[2]['id'])) == 1


async def test_desktop_approved_queries_and_isolated_timeout(api):
    import json
    from pydantic import SecretStr
    from great_agent.knowledge.academic_search import OpenAlexSearch
    from great_agent.knowledge.web_search import WebSearch
    app, s = api
    web, academic = [], []

    def search(request):
        web.append(json.loads(request.content)['search_query'])
        return httpx.Response(200, json={'search_result': []})

    def timeout(request):
        academic.append(request.url.params['search'])
        raise httpx.ReadTimeout('timeout')

    s.web_search = WebSearch(SecretStr('mock'), transport=httpx.MockTransport(search))
    s.academic_search = OpenAlexSearch(transport=httpx.MockTransport(timeout))
    s.engine.reply = AsyncMock(return_value={'text': '本地回答 [S1]'})
    body = dict(message='问'*150, web_search=True, academic_search=True,
                web_query='w'*120, academic_query='a'*150)
    url = '/api/v1/knowledge/search'
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url='http://test') as c:
        for field in ['message', 'web_query', 'academic_query']:
            assert (await c.post(url, json={**body, field: body[field]+'x'})).status_code == 422
        result = (await c.post(url, json=body)).json()
        assert result['queries'] == {'web': body['web_query'], 'academic': body['academic_query']}
        body.update(model_profile_id='default', analysis_depth='quick',
                    passages=[dict(title='paper', location='1', text='local-only')])
        answer = (await c.post('/api/v1/knowledge/desktop-answer', json=body)).json()
        for response in [result, answer]:
            errors = {e['channel']: e for e in response['channel_errors']}
            assert errors['academic']['code'] == 'TIMEOUT' and errors['academic']['retryable']
            assert errors['academic']['query'] == body['academic_query']
            assert errors['web']['code'] == 'EMPTY' and response['notices']
        assert answer['answer'] == '本地回答 [S1]' and s.engine.reply.await_count == 1
        assert web == [body['web_query']]*2 and academic == [body['academic_query']]*2


async def test_desktop_translation_disconnect_cancels_upstream(api, monkeypatch):
    import asyncio
    from fastapi import HTTPException
    from great_agent.api.knowledge_chat import desktop_translate, DesktopTranslateInput
    _, service = api
    started, stopped = asyncio.Event(), asyncio.Event()

    async def pending(request):
        started.set()
        try:
            await asyncio.Future()
        finally:
            stopped.set()

    async def receive():
        await started.wait()
        return {'type': 'http.disconnect'}

    # Use an in-memory transport so certificate loading cannot delay the disconnect event.
    client = httpx.AsyncClient
    monkeypatch.setattr(httpx, 'AsyncClient', lambda **kw: client(transport=httpx.MockTransport(pending), **kw))
    with pytest.raises(HTTPException) as caught:
        await asyncio.wait_for(desktop_translate(DesktopTranslateInput(title='Paper'),
                                                 SimpleNamespace(receive=receive), service), timeout=3)
    assert caught.value.status_code == 499 and stopped.is_set()
