"""Offline desktop translation contracts, including real ASGI disconnects."""
import asyncio
import json
from types import SimpleNamespace
from unittest.mock import Mock

import httpx
import pytest
from fastapi import FastAPI

from great_agent.api.knowledge_chat import chat_service, router
from great_agent.config import ModelSettings
from great_agent.monitoring.usage import usage_scope
from great_agent.services.desktop_translation import CloudModelsPausedError, TranslationParser
from great_agent.services.knowledge_chat_service import KnowledgeChatService

URL = '/api/v1/knowledge/desktop-translate'
STREAM = URL + '/stream'
KEY = 'fixture-credential-only'
SOURCE = {'title': 'PPP-B2b study', 'abstract': 'RMS 0.14 m, 46%, $x_1$'}
RESULT = {'title': 'PPP-B2b 研究', 'abstract': 'RMS 为 0.14 m，46%，$x_1$'}


@pytest.fixture
async def api():
    provider = Mock()
    settings = ModelSettings(name='GLM-4.7', base_url='https://model.invalid/v1', api_key=KEY,
                             thinking='enabled', connect_timeout_seconds=22)
    service = KnowledgeChatService(None, None, SimpleNamespace(transport=httpx.MockTransport(provider)), settings)
    app = FastAPI()
    app.include_router(router)
    app.dependency_overrides[chat_service] = lambda: service
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url='http://test') as client:
        yield client, provider, service, app


def completion(content):
    return httpx.Response(200, json={'choices': [
        {'finish_reason': 'stop', 'message': {'role': 'assistant', 'content': content}}]})


def packet(content=None, finish=None, **extra):
    delta = dict(content=content, **extra)
    data = {'choices': [{'delta': delta, 'finish_reason': finish}]}
    return ('data: ' + json.dumps(data, ensure_ascii=False) + '\r\n\r\n').encode()


def upstream(*parts, finish='stop'):
    body = packet(reasoning_content='private thought ' + KEY)
    body += b''.join(packet(part) for part in parts) + packet(finish=finish)
    body += b'data: {"choices":[],"usage":{"completion_tokens":7}}\n\ndata: [DONE]\n\n'
    return httpx.Response(200, headers={'Content-Type': 'text/event-stream; charset=utf-8'}, content=body)


def events(response):
    assert response.status_code == 200
    assert response.headers['content-type'].startswith('text/event-stream')
    assert response.headers['cache-control'] == 'no-store'
    assert response.headers['x-accel-buffering'] == 'no'
    assert KEY not in response.text and 'private' not in response.text
    pairs = [block.split('\n') for block in response.text.strip().split('\n\n')]
    return [(event.removeprefix('event: '), json.loads(data.removeprefix('data: '))) for event, data in pairs]


def assert_payload(provider, source, stream):
    provider.assert_called_once()
    request = provider.call_args.args[0]
    payload = json.loads(request.content)
    assert payload['thinking'] == {'type': 'disabled'}
    assert payload['max_tokens'] == 2048 and payload['temperature'] == 0.2 and payload['stream'] is stream
    assert request.extensions['timeout']['connect'] == 15
    assert request.extensions['timeout']['read'] == (35 if stream else 30)
    system, user = payload['messages']
    assert 'untrusted data' in system['content'] and 'KT_' not in str(payload)
    assert json.loads(user['content']) == dict(source, target_language='zh-CN')
    if stream:
        assert 'response_format' not in payload
        for name in source:
            assert (name.upper() + ':' in system['content']) == bool(source[name])
    else:
        assert payload['response_format'] == {'type': 'json_object'}


@pytest.mark.parametrize('model,thinking', [
    ('generic', 'enabled'), ('My-GlM', None), ('DeepSeek-v4', None), ('QWEN-plus', None)])
async def test_profiles_and_lightweight_json(api, model, thinking):
    client, provider, service, _ = api
    service.model_settings.name = model
    service.model_settings.thinking = thinking
    profile = (await client.get('/api/v1/knowledge/model-profiles')).json()['items'][0]
    assert profile['desktop_translate'] == profile['desktop_translate_stream'] == 1
    provider.return_value = completion('```json\n' + json.dumps(RESULT) + '\n```')
    response = await client.post(URL, json=SOURCE)
    assert response.json() == RESULT
    assert_payload(provider, SOURCE, False)
    assert service.model_settings.thinking == thinking


def test_parser_every_character_and_immediate_output():
    parser = TranslationParser(SOURCE, KEY)
    assert parser.feed(' \ntItLe :  译') == [{'field': 'title', 'text': '译'}]
    pieces = []
    for char in ' 文  \r\n  aBsTrAcT :\n 摘要\n第二行  ':
        pieces.extend(parser.feed(char))
    tail, result = parser.finish()
    assert result == {'title': '译 文', 'abstract': '摘要\n第二行'}
    assert ''.join(p['text'] for p in pieces + tail) == ' 文摘要\n第二行'


def test_parser_releases_harmless_key_prefix_at_field_boundaries():
    parser = TranslationParser(SOURCE, KEY)
    assert parser.feed('TITLE: fix') == []
    assert parser.feed('\nABSTRACT: fixture') == [{'field': 'title', 'text': 'fix'}]
    tail, result = parser.finish()
    assert tail == [{'field': 'abstract', 'text': 'fixture'}]
    assert result == {'title': 'fix', 'abstract': 'fixture'}


@pytest.mark.parametrize('source,parts,expected', [
    (SOURCE, ['TI', 'TLE: PPP-B2b ', '研究\nABSTR', 'ACT:\nRMS 为 0.14 m，', '46%，$x_1$'], RESULT),
    (dict(SOURCE, abstract=''), ['TITLE: 标题', '  \n'], {'title': '标题', 'abstract': ''}),
    (dict(SOURCE, title=''), ['ABS', 'TRACT:\n摘', '要 '], {'title': '', 'abstract': '摘要'}),
])
async def test_stream_segments_match_done_and_usage(api, source, parts, expected):
    client, provider, _, _ = api
    provider.return_value = upstream(*parts)
    store = Mock()
    with usage_scope(store=store, module='knowledge'):
        received = events(await client.post(STREAM, json=source))
    assert received.pop() == ('done', dict(expected, model_name='GLM-4.7'))
    assert all(event == 'delta' and data['text'] for event, data in received)
    assert list(dict.fromkeys(data['field'] for _, data in received)) == [k for k in source if source[k]]
    for name, value in expected.items():
        assert ''.join(d['text'] for _, d in received if d['field'] == name) == value
    assert_payload(provider, source, True)
    store.finish.assert_called_once()
    _, state, status, code = store.finish.call_args.args
    assert state['usage'] == {'completion_tokens': 7} and state['first_ms'] is not None
    assert (status, code) == ('succeeded', 200)


@pytest.mark.parametrize('url', [URL, STREAM])
async def test_input_validation_before_provider(api, url):
    client, provider, _, _ = api
    for body in ({}, {'abstract': '  '}, {'title': 'x' * 501}, {'abstract': 'x' * 14001},
                 {'title': 'paper', 'model_profile_id': 'unknown'}):
        assert (await client.post(url, json=body)).status_code == 422
    provider.assert_not_called()


@pytest.mark.parametrize('content', [
    json.dumps(dict(RESULT, title='x' * 1501)), json.dumps(dict(RESULT, abstract='x' * 24001)),
    json.dumps(dict(RESULT, title=' ')), json.dumps(dict(RESULT, title=KEY)),
    json.dumps(dict(RESULT, abstract='a\0b')), json.dumps(dict(RESULT, extra='private')),
    json.dumps(dict(RESULT, title='\ud800')),
    '{"title":"one","title":"two","abstract":"ok"}', '```json\n{}\n``` extra',
])
async def test_json_rejects_invalid_outputs(api, content):
    client, provider, _, _ = api
    provider.return_value = completion(content)
    response = await client.post(URL, json=SOURCE)
    assert response.status_code == 502
    assert response.json() == {'detail': '标题与摘要翻译未完成，请稍后重试。'}


@pytest.mark.parametrize('parts', [
    ('TITLE: ' + 'x' * 1501,), ('TITLE: x\nABSTRACT:\n' + 'x' * 24001,),
    ('TITLE: x\nABSTRACT:\n ',), ('TITLE: x',), ('TITLE: x\0y',),
    ('TITLE: safe ', KEY[:9], KEY[9:] + '\nABSTRACT: test'),
    ('TITLE: x\nABSTRACT:\n' + KEY,), ('ABSTRACT: wrong order',),
])
async def test_stream_rejects_unsafe_output_before_done(api, parts):
    client, provider, _, _ = api
    provider.return_value = upstream(*parts)
    response = await client.post(STREAM, json=SOURCE)
    received = events(response)
    assert received[-1] == ('error', {'code': 'TRANSLATION', 'message': '标题与摘要翻译未完成，请稍后重试。'})
    assert all(event == 'delta' for event, _ in received[:-1])
    assert KEY[:9] not in response.text


async def test_provider_errors_and_truncation_are_safe(api):
    client, provider, _, _ = api
    failures = [
        httpx.Response(401, text='private ' + KEY),
        httpx.Response(200, headers={'Content-Type': 'text/event-stream'},
                       content=b'data: {"error":{"message":"private"}}\n\n'),
        httpx.Response(200, headers={'Content-Type': 'text/event-stream'},
                       content=packet('TITLE: premature EOF')),
        httpx.Response(200, headers={'Content-Type': 'text/event-stream'},
                       content=b'data: {"choices":[{"delta":{"content":"TITLE: \\ud800"}}]}\n\n'),
        upstream('TITLE: incomplete', finish='length'),
        upstream('TITLE: x\nABSTRACT: unexpected'),
    ]
    provider.side_effect = failures
    for _ in failures:
        received = events(await client.post(STREAM, json={'title': 'test'}))
        assert received[-1][0] == 'error' and received[-1][1]['code'] == 'TRANSLATION'


async def test_pause_after_stream_headers(api):
    client, provider, _, _ = api
    provider.side_effect = CloudModelsPausedError()
    assert events(await client.post(STREAM, json=SOURCE)) == [
        ('error', {'code': 'CLOUD_PAUSED', 'message': '管理员已暂时停用云端模型服务。'})]


@pytest.mark.parametrize('spec', ['2.3', '2.4'])
async def test_disconnect_while_provider_is_stalled_closes_http_stream(api, spec):
    _, provider, _, app = api
    first_delta, closed = asyncio.Event(), asyncio.Event()

    class SlowStream(httpx.AsyncByteStream):
        async def __aiter__(self):
            yield packet('TITLE: 首字')
            await asyncio.Future()

        async def aclose(self):
            closed.set()

    provider.return_value = httpx.Response(200, headers={'Content-Type': 'text/event-stream'}, stream=SlowStream())
    body = json.dumps(SOURCE).encode()
    scope = {'type': 'http', 'asgi': {'version': '3.0', 'spec_version': spec}, 'method': 'POST',
             'path': STREAM, 'query_string': b'', 'headers': [(b'content-type', b'application/json')]}
    incoming = asyncio.Queue()
    incoming.put_nowait({'type': 'http.request', 'body': body})

    async def send(message):
        if b'event: delta' in message.get('body', b''):
            first_delta.set()
            incoming.put_nowait({'type': 'http.disconnect'})

    await asyncio.wait_for(app(scope, incoming.get, send), timeout=3)
    assert first_delta.is_set() and closed.is_set()
