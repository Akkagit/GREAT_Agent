import asyncio
import json
from pathlib import Path

import httpx
import pytest

from great_agent.adapters.model_provider import ModelProviderError


def frame(delta=None, finish=None, *, usage=None):
    value = {'id': 'wire-id', 'model': 'glm-4.7', 'created': 1,
             'choices': [{'index': 0, 'delta': delta or {}, 'finish_reason': finish}]}
    if usage is not None:
        value['usage'] = usage
    return ('data: ' + json.dumps(value, ensure_ascii=False) + '\r\n\r\n').encode()


class Wire(httpx.AsyncByteStream):
    def __init__(self, data, *, tail=b'', release=None):
        self.data, self.tail, self.release = data, tail, release
        self.closed = False

    async def __aiter__(self):
        for i in range(0, len(self.data), 3):
            yield self.data[i:i + 3]
        if self.release is not None:
            await self.release.wait()
        if self.tail:
            yield self.tail

    async def aclose(self):
        self.closed = True


async def collect(wire, emit=None):
    from great_agent.adapters.model_streaming import model_preview, send_with_preview
    records = []
    async def save(value):
        records.append(value)
        if emit:
            await emit(value)
    def respond(request):
        assert json.loads(request.content)['stream'] is True
        return httpx.Response(200, headers={'content-type': 'text/event-stream'}, stream=wire)
    async with httpx.AsyncClient(transport=httpx.MockTransport(respond)) as client:
        with model_preview(save):
            response = await send_with_preview(client, client.build_request(
                'POST', 'https://fixture.invalid/chat/completions',
                json={'model': 'glm-4.7', 'stream': False}))
    return response.json(), records


async def test_preview_arrives_before_response_finishes_and_preserves_utf8():
    seen, release = asyncio.Event(), asyncio.Event()
    async def preview(value):
        if value['reasoning'] == '先分析中文':
            seen.set()
    wire = Wire(frame({'reasoning_content': '先分析中文'}), release=release,
                tail=frame({'content': '最终答案'}, 'stop', usage={'total_tokens': 12}) + b'data: [DONE]\n\n')
    task = asyncio.create_task(collect(wire, preview))
    try:
        await asyncio.wait_for(seen.wait(), 2)
        assert not task.done()
        release.set()
        result, events = await task
    finally:
        release.set()
        if not task.done():
            task.cancel()
        await asyncio.gather(task, return_exceptions=True)
    assert result['choices'][0]['message']['reasoning_content'] == '先分析中文'
    assert result['choices'][0]['message']['content'] == '最终答案'
    assert result['usage']['total_tokens'] == 12
    assert ''.join(event['content'] for event in events) == '最终答案'
    assert wire.closed


async def test_tool_fragments_are_assembled_but_never_shown_as_prose():
    wire = Wire(frame({'tool_calls': [{'index': 0, 'id': 'call1', 'type': 'function',
        'function': {'name': 'search_', 'arguments': '{"q":'}}]}) +
        frame({'tool_calls': [{'index': 0, 'function': {'name': 'knowledge', 'arguments': '"中文"}'}}]},
              'tool_calls') + b'data: [DONE]\n\n')
    result, events = await collect(wire)
    assert result['choices'][0]['message']['tool_calls'] == [{
        'id': 'call1', 'type': 'function', 'function': {'name': 'search_knowledge', 'arguments': '{"q":"中文"}'}}]
    assert len(events) == 1 and events[0]['content'] == events[0]['reasoning'] == ''
    assert result['choices'][0]['finish_reason'] == 'tool_calls'


@pytest.mark.parametrize('wire_data', [
    frame({'content': 'unfinished'}),
    frame({'content': 'unfinished'}, 'stop'),
    b'data: {"choices":\n\n',
    b'data: {"choices":[]}\n',
    b'data: {"error":{"message":"PRIVATE"}}\n\n',
    b'data: {"choices":[{"delta":{"content":"\xff"}}]}\n\n',
    frame({'tool_calls': 'invalid'}, 'stop') + b'data: [DONE]\n\n',
    frame({'content': {'not': 'text'}}, 'stop') + b'data: [DONE]\n\n',
])
async def test_malformed_or_incomplete_stream_is_never_a_success(wire_data):
    wire = Wire(wire_data)
    with pytest.raises(ModelProviderError) as error:
        await collect(wire)
    assert 'PRIVATE' not in str(error.value)
    assert wire.closed


@pytest.mark.parametrize('finish,delta', [
    ('length', {'content': 'cut off'}),
    ('content_filter', {}),
    ('stop', {'refusal': 'cannot comply'}),
])
async def test_finish_reason_and_refusal_survive_for_domain_validation(finish, delta):
    result, _ = await collect(Wire(frame(delta, finish) + b'data: [DONE]\n\n'))
    choice = result['choices'][0]
    assert choice['finish_reason'] == finish
    if 'refusal' in delta:
        assert choice['message']['refusal'] == 'cannot comply'


async def test_cancellation_closes_pending_network_read():
    started, release = asyncio.Event(), asyncio.Event()
    async def preview(value):
        if value['content']:
            started.set()
    wire = Wire(frame({'content': 'partial'}), release=release)
    task = asyncio.create_task(collect(wire, preview))
    await asyncio.wait_for(started.wait(), 2)
    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await task
    assert wire.closed


async def test_callback_failure_is_propagated_and_closes_the_provider():
    async def revoked(value):
        raise PermissionError('revoked')
    wire = Wire(frame({'content': 'not authorized'}, 'stop') + b'data: [DONE]\n\n')
    with pytest.raises(PermissionError):
        await collect(wire, revoked)
    assert wire.closed


async def test_context_isolation_and_unbound_calls_keep_non_streaming_behavior():
    from great_agent.adapters.model_streaming import send_with_preview
    results = await asyncio.gather(*[collect(Wire(frame({'content': value}, 'stop') + b'data: [DONE]\n\n'))
                                     for value in ('first', 'second')])
    assert [''.join(event['content'] for event in events) for _, events in results] == ['first', 'second']
    def respond(request):
        assert json.loads(request.content)['stream'] is False
        return httpx.Response(200, json={'unbound': True})
    async with httpx.AsyncClient(transport=httpx.MockTransport(respond)) as client:
        response = await send_with_preview(client, client.build_request(
            'POST', 'https://fixture.invalid/chat/completions', json={'stream': False}))
    assert response.json() == {'unbound': True}


async def test_real_conversation_engine_streams_and_preserves_reasoning_across_tool_call():
    from great_agent.adapters.model_streaming import model_preview
    from great_agent.config import ModelSettings
    from great_agent.runtime.conversation_agent import AgentScopeConversationEngine
    sent, previews = [], []
    def respond(request):
        body = json.loads(request.content)
        sent.append(body)
        assert body['stream'] is True
        assert body['thinking']['type'] == 'enabled'
        if len(sent) == 1:
            data = frame({'reasoning_content': '检查能力'}) + frame({'tool_calls': [{
                'index': 0, 'id': 'cap', 'type': 'function',
                'function': {'name': 'get_capabilities', 'arguments': '{}'}}]}, 'tool_calls')
        else:
            tool_message = next(m for m in body['messages'] if m.get('tool_calls'))
            assert tool_message['reasoning_content'] == '检查能力'
            data = frame({'reasoning_content': '已经确认'}) + frame({'content': '可以解释 PPP。'}, 'stop')
        return httpx.Response(200, headers={'content-type': 'text/event-stream'}, stream=Wire(data + b'data: [DONE]\n\n'))
    engine = AgentScopeConversationEngine(ModelSettings(base_url='https://fixture.invalid/v1',
        name='glm-4.7', thinking='enabled', api_key='TEST'), resource_root=Path('config/agent'),
        transport=httpx.MockTransport(respond))
    async def emit(value):
        previews.append(value)
    async def forbidden(*args):
        raise AssertionError('unexpected mutation')
    with model_preview(emit):
        result = await engine.reply('解释 PPP', history=[], context=None, state=None, propose=forbidden)
    assert result.text == '可以解释 PPP。'
    assert result.metrics['physical_model_requests'] == 2
    assert ''.join(p['reasoning'] for p in previews) == '检查能力已经确认'
    assert len({p['call_id'] for p in previews}) == 2


async def test_knowledge_engine_streams_structured_answer_and_retains_citation_validation():
    from great_agent.adapters.model_streaming import model_preview
    from test_knowledge_chat_engine import engine, evidence, read
    sent, previews = [], []
    answer = '{"answer":"按分钟评估[S1]","source_ids":["S1"],"answerable":true}'
    def respond(request):
        sent.append(json.loads(request.content))
        if len(sent) == 1:
            data = frame({'tool_calls': [{'index': 0, 'id': 'search', 'type': 'function',
                'function': {'name': 'search_knowledge', 'arguments': '{"query":"PPP"}'}}]}, 'tool_calls')
        else:
            data = frame({'reasoning_content': '依据文献回答'}) + frame({'content': answer[:30]}) + frame({'content': answer[30:]}, 'stop')
        return httpx.Response(200, headers={'content-type': 'text/event-stream'}, stream=Wire(data + b'data: [DONE]\n\n'))
    async def emit(value):
        previews.append(value)
    with model_preview(emit, format='json'):
        result = await engine(respond).reply('如何评估收敛', history=[], search_knowledge=evidence, read_evidence=read)
    assert result['text'] == '按分钟评估[S1]' and result['source_ids'] == ['S1']
    assert all(body['stream'] for body in sent)
    assert ''.join(p['content'] for p in previews) == answer
    assert all(p['format'] == 'json' for p in previews)


async def test_research_stream_without_usage_is_honest_and_saved_response_replay_makes_no_request():
    from great_agent.adapters.model_streaming import model_preview
    from test_research_engine import engine, Tools
    saved, previews, sent = [], [], []
    def respond(request):
        sent.append(json.loads(request.content))
        if len(sent) == 1:
            data = frame({'reasoning_content': '读取代码'}) + frame({'tool_calls': [{
                'index': 0, 'id': 'read', 'type': 'function',
                'function': {'name': 'read_code_excerpt', 'arguments': '{"material_id":"code"}'}}]}, 'tool_calls')
        else:
            data = frame({'content': '{"answer":"实现[C1]","source_ids":["C1"]}'}, 'stop')
        return httpx.Response(200, headers={'content-type': 'text/event-stream'}, stream=Wire(data + b'data: [DONE]\n\n'))
    async def before(messages, metrics):
        saved.append({'request': {'messages': messages}, 'response': None})
        return str(len(saved) - 1)
    async def after(call_id, response, usage):
        saved[int(call_id)]['response'] = response
        assert usage == {}
    async def emit(value):
        previews.append(value)
    with model_preview(emit, format='json'):
        result = await engine(respond).reply('检查窗口', context={}, toolset=Tools(), on_request=before, on_response=after)
    assert result['source_ids'] == ['C1']
    assert result['metrics']['token_count_mode'] == 'estimated_conservative'
    assert 'total_tokens' not in result['metrics']
    assert saved[0]['response']['choices'][0]['message']['reasoning_content'] == '读取代码'
    async def no_preview(value):
        pytest.fail('recovery must not replay model output as live generation')
    def forbidden(request):
        pytest.fail('saved physical calls must not be issued again')
    with model_preview(no_preview, format='json'):
        replayed = await engine(forbidden).reply('检查窗口', context={}, toolset=Tools(), replay_calls=saved)
    assert replayed['text'] == result['text'] if 'text' in result else replayed['answer'] == result['answer']
    assert replayed['metrics']['replayed_model_requests'] == 2


@pytest.mark.parametrize('finish,delta', [('length', {'content': 'partial'}), ('stop', {'refusal': 'no'})])
async def test_stream_preview_never_bypasses_conversation_finish_validation(finish, delta):
    from great_agent.adapters.model_streaming import model_preview
    from test_conversation_agent import engine, forbidden
    seen = []
    async def emit(value):
        seen.append(value)
    def respond(request):
        return httpx.Response(200, headers={'content-type': 'text/event-stream'},
            stream=Wire(frame(delta, finish) + b'data: [DONE]\n\n'))
    with model_preview(emit), pytest.raises(ModelProviderError):
        await engine(respond).reply('q', history=[], context=None, state=None, propose=forbidden)
    assert seen  # A preview does not imply the run succeeded.
