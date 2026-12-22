import asyncio
import json
from uuid import uuid4

import httpx
import pytest
from fastapi.testclient import TestClient
from pydantic import SecretStr

from great_agent.knowledge.web_search import WebSearch, SEARCH_URL, sources_from, public_host, cited_web_blocks
from test_knowledge_api import knowledge_app
from test_knowledge_chat_engine import engine
from test_model_streaming import Wire, frame


CHATS = '/api/v1/knowledge/conversations'
RESULT = {'title': 'IGS 公告', 'link': 'https://igs.org/news', 'content': '产品说明测试',
          'publish_date': '2026-10-13'}


def payload(**kwargs):
    return {'message': '查询 IGS 公告', 'request_id': str(uuid4()), 'web_search': True, **kwargs}


def test_private_search_attribution_replay_and_history(knowledge_app):
    service = knowledge_app.state.services.knowledge_chat_service
    service.model_settings.api_key = SecretStr('model-only')
    searches, models = [], []

    def search(request):
        searches.append(request)
        return httpx.Response(200, json={'search_result': [
            RESULT, {**RESULT, 'link': RESULT['link'] + '#copy'},
            {**RESULT, 'link': 'file:///bad'}, {**RESULT, 'link': 'https://example.org/page'}]})

    def answer(request):
        body = json.loads(request.content)
        models.append(body)
        web = '产品说明测试' in json.dumps(body, ensure_ascii=False)
        response = json.dumps({
            'answer': '产品信息[W2][W1]' if web else '普通回答',
            'answerable': True, 'source_ids': ['W1', 'W2'] if web else []})
        return httpx.Response(200, headers={'content-type': 'text/event-stream'},
                              stream=Wire(frame({'content':response}, 'stop') + b'data: [DONE]\n\n'))

    service.web_search = WebSearch(SecretStr('search-only'), transport=httpx.MockTransport(search))
    service.engine = engine(answer)
    with TestClient(knowledge_app) as client:
        chat = client.post(CHATS, json={}).json()
        route = CHATS + '/' + chat['id']
        off = payload(message='私有历史不应发给搜索服务')
        off.pop('web_search')
        assert client.post(route+'/messages', json=off).status_code == 200
        assert not searches
        data = payload(analysis_depth='quick')
        sent = client.post(route+'/messages', json=data)
        assert sent.status_code == 200, sent.text
        result = sent.json()
        assert result['timings']['web_search_calls'] == 1
        assert result['timings']['web_result_count'] == 2
        assert result['retrieval_summary']['mode'] == 'web_search'
        blocks = result['assistant_message']['blocks']
        assert [b['source_id'] for b in blocks[1:]] == ['W2', 'W1']
        assert blocks[-1]['type'] == 'web_citation'
        assert blocks[-1]['url'] == RESULT['link'] and blocks[-1]['snippet'] == RESULT['content']
        assert blocks[-1]['published_at'] == RESULT['publish_date'] and blocks[-1]['retrieved_at']
        assert 'search-only' not in sent.text
        assert client.get(route).json()['messages'][-1]['blocks'] == blocks
        assert client.post(route+'/messages', json=data).json() == result
        assert client.post(route+'/messages', json={**data, 'web_search':False}).status_code == 409
        assert len(models) == 2 and len(searches) == 1
        request = searches[0]
        assert str(request.url) == SEARCH_URL and request.headers['authorization'] == 'Bearer search-only'
        assert json.loads(request.content) == {'search_engine':'search_std', 'search_intent':False,
                                               'count':8, 'search_query':data['message']}
        assert RESULT['link'] not in str(models[-1]) and not models[-1].get('tools')
        assert 'search-only' not in str(models[-1])
        events = service.repository.events(chat['id'])
        assert any(e['data'].get('retrieval', {}).get('action') == 'web_search' for e in events)


def test_malformed_search_flags_in_bound_chats(knowledge_app):
    with TestClient(knowledge_app) as client:
        base = client.post('/api/v1/knowledge/bases', json={'name':'Private'}).json()
        chat = client.post(CHATS, json={'base_id':base['id']}).json()
        route = CHATS + '/' + chat['id']
        for value in ('true', 1, None):
            assert client.post(route+'/messages', json=payload(web_search=value)).status_code == 422
        assert client.get(route).json()['messages'] == []


def test_invalid_model_link_falls_back_to_actual_results_and_is_not_retried(knowledge_app):
    service = knowledge_app.state.services.knowledge_chat_service
    service.model_settings.api_key = SecretStr('model')
    searches, models = [], []
    def respond(request):
        searches.append(request)
        return httpx.Response(200, json={'search_result':[RESULT]})
    def forge(request):
        models.append(request)
        response = json.dumps({'answer':'伪造[W99] https://forged.test', 'answerable':True, 'source_ids':['W99']})
        return httpx.Response(200, headers={'content-type':'text/event-stream'},
                              stream=Wire(frame({'content':response}, 'stop') + b'data: [DONE]\n\n'))
    service.web_search = WebSearch(SecretStr('secret'), transport=httpx.MockTransport(respond))
    service.engine = engine(forge)
    with TestClient(knowledge_app) as client:
        route = CHATS + '/' + client.post(CHATS, json={}).json()['id']
        result = client.post(route+'/messages', json=payload()).json()
        assert not result['answerable'] and result['timings']['web_answer_status'] == 'invalid_citations'
        blocks = result['assistant_message']['blocks']
        assert blocks[1]['url'] == RESULT['link'] and blocks[1]['source_id'] == 'W1'
        assert '未通过引用校验' in blocks[0]['text'] and 'forged' not in str(blocks)
        assert len(searches) == len(models) == 1
        assert 'forged' not in client.get(route).text


def test_web_sources_stay_private_after_account_change(knowledge_app):
    actor = [1]
    knowledge_app.state.settings.web_auth_enabled = True
    @knowledge_app.middleware('http')
    async def identity(request, call_next):
        request.state.web_auth_user_id = actor[0]
        request.state.web_auth_role = 'user'
        return await call_next(request)
    service = knowledge_app.state.services.knowledge_chat_service
    service.model_settings.api_key = SecretStr('model')
    calls = []
    def search(request):
        calls.append(request)
        return httpx.Response(200, json={'search_result':[RESULT]})
    service.web_search = WebSearch(SecretStr('secret'), transport=httpx.MockTransport(search))
    async def answer(*args, **kwargs):
        return {'answerable':True, 'text':'公告[W1]', 'source_ids':['W1']}
    service.engine.reply = answer
    with TestClient(knowledge_app) as client:
        route = CHATS + '/' + client.post(CHATS, json={}).json()['id']
        data = payload()
        assert client.post(route+'/messages', json=data).status_code == 200
        assert RESULT['link'] in client.get(route).text
        actor[0] = 2
        assert client.get(route).status_code == 404
        assert client.post(route+'/messages', json=data).status_code == 404
        assert client.get(CHATS).json()['items'] == []
        assert len(calls) == 1


@pytest.mark.parametrize('status, expected', [(0, '尚未配置'), (401, '授权失败'), (429, '额度不足'),
                                              (307, '暂时无法'), (200, '未找到'), (504, '暂时无法')])
def test_search_failure_without_ungrounded_generation(knowledge_app, status, expected):
    service = knowledge_app.state.services.knowledge_chat_service
    service.model_settings.api_key = SecretStr('model')
    calls = []
    def search(request):
        calls.append(request)
        return httpx.Response(status, json={'search_result':[], 'extra':'DO-NOT-SHARE'},
                              headers={'location':'https://bad.example/path'})
    if status:
        service.web_search = WebSearch(SecretStr('secret'), transport=httpx.MockTransport(search))
    with TestClient(knowledge_app) as client:
        route = CHATS + '/' + client.post(CHATS, json={}).json()['id'] + '/messages'
        data = payload()
        result = client.post(route, json=data).json()
        assert not result['answerable'] and result['timings']['physical_model_requests'] == 0
        assert expected in result['assistant_message']['blocks'][0]['text']
        assert 'DO-NOT-SHARE' not in str(result)
        assert client.post(route, json=data).json() == result
        assert len(calls) == int(bool(status))


@pytest.mark.parametrize('answer, ids', [('未引用', []), ('伪造[W3]', ['W3']), ('[S1]', ['S1']),
                                         ('[W1]', []), ('链接[W1](https://forged.test)', ['W1'])])
def test_reject_forged_web_citations(answer, ids):
    with pytest.raises(ValueError):
        cited_web_blocks(answer, ids, True, sources_from([RESULT]))


@pytest.mark.parametrize('url', ['file:///c:/', 'https://user@site.com', 'https://127.0.0.1', 'http://localhost',
                                'https://0x7f.1', 'javascript:alert()', 'http://home.local', 'https://bad.test\\foo'])
def test_link_safety(url):
    assert public_host(url) is None


async def test_query_bound_and_search_cancellation():
    started = asyncio.Event()
    async def slow(request):
        assert json.loads(request.content)['search_query'] == '星' * 70
        started.set()
        await asyncio.sleep(60)
    tool = WebSearch(SecretStr('token'), transport=httpx.MockTransport(slow))
    task = asyncio.create_task(tool.search('星' * 1000))
    await asyncio.wait_for(started.wait(), 1)
    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await task


def test_only_reuse_official_provider_key(knowledge_app):
    settings = knowledge_app.state.settings
    settings.model.api_key = SecretStr('private')
    assert not WebSearch.from_settings(settings).configured
    from pydantic import AnyHttpUrl
    settings.model.base_url = AnyHttpUrl('https://open.bigmodel.cn/api/paas/v4')
    assert WebSearch.from_settings(settings).configured
