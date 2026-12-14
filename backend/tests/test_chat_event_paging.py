"""Historical SSE pages drain immediately; only caught-up streams poll slowly."""
import importlib
from types import SimpleNamespace
from uuid import uuid4

import pytest


@pytest.mark.parametrize(('kind', 'batch', 'delay'), [
    ('conversations', 500, .25), ('knowledge_chat', 500, .5), ('research', 100, .5),
])
async def test_full_event_page_drains_before_poll_delay(kind, batch, delay, monkeypatch):
    module = importlib.import_module('great_agent.api.' + kind)
    reads, pauses = [], []
    rows = [{'id': i, 'kind': 'model_stream', 'type': 'model_stream',
             'data': {'content': str(i)}, 'payload': {'content': str(i)}}
            for i in range(1, batch + 2)]

    def read_events(identifier, after=0):
        reads.append(after)
        return [row for row in rows if row['id'] > after][:batch]

    async def pause(seconds):
        pauses.append(seconds)

    async def connected():
        return False

    monkeypatch.setattr(module.asyncio, 'sleep', pause)
    repository = SimpleNamespace(events=read_events, get_conversation=lambda _: {})
    service = SimpleNamespace(repository=repository, get_conversation=lambda _: {},
                              get_session=lambda _: {}, stream_events=read_events)
    request = SimpleNamespace(is_disconnected=connected)
    if kind == 'research':
        response = await module.events(uuid4(), request, '0', False, service)
    else:
        response = await module.events(uuid4(), request, '0', service)
    iterator = response.body_iterator
    try:
        frames = [await anext(iterator) for _ in range(batch + 1)]
        assert f'id: {batch + 1}\n' in frames[-1]
        assert reads == [0, batch]
        assert pauses == []  # No latency accumulates across historical pages.
        assert await anext(iterator) == ': keepalive\n\n'
        assert reads == [0, batch, batch + 1]
        assert pauses == [delay]  # A short page still uses the normal polling delay.
    finally:
        await iterator.aclose()


async def test_research_once_still_returns_one_page_without_polling(monkeypatch):
    from great_agent.api import research
    reads = []

    def read_events(identifier, after=0):
        reads.append(after)
        return [{'id': i, 'type': 'model_stream', 'payload': {}} for i in range(1, 101)]

    async def unexpected_pause(_):
        raise AssertionError('one-shot event requests must not wait')

    async def connected():
        return False

    monkeypatch.setattr(research.asyncio, 'sleep', unexpected_pause)
    service = SimpleNamespace(get_session=lambda _: {}, stream_events=read_events)
    response = await research.events(uuid4(), SimpleNamespace(is_disconnected=connected), '0', True, service)
    frames = [frame async for frame in response.body_iterator]
    assert len(frames) == 100 and reads == [0]
