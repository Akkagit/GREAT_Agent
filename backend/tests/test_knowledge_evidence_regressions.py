"""Exercise both evidence profiles through the actual conversation and citation registry."""

import json
from types import SimpleNamespace

import pytest

from great_agent.db.knowledge_chat_models import KnowledgeRetrievalTraceModel
from great_agent.services.knowledge_chat_service import (
    KnowledgeChatService, _comparison_followup, _numeric_companion,
)
from great_agent.services.knowledge_evidence import plan_question
from test_knowledge_chat_evidence import CallbackEngine, republish
import test_knowledge_chat_repository as chat_fixtures
from test_knowledge_chat_service import service

PROFILE = 'GREAT_AGENT_RETRIEVAL_PROFILE'
env = chat_fixtures.env


class Sink:
    async def reply(self, question, *, initial_evidence, **kwargs):
        self.evidence = initial_evidence
        return {'text': 'Evidence [S1].', 'source_ids': ['S1'], 'answerable': True,
                'metrics': {}, 'outbound_messages': []}


def test_independent_tail_keeps_all_requests_and_specific_units():
    assert _comparison_followup('两厂时钟有何差异，其精度差异有多大？') is None
    q = '两厂时钟有何差异。单频解的平均收敛精度是多少？采样率是多少？'
    tail = _comparison_followup(q)
    assert '单频' in tail and '采样率' in tail and '两厂' not in tail
    assert 'sampling rate' in tail and 'accuracy' in tail and 'convergence time' not in tail
    needs = plan_question(q)
    assert len(needs) == 3 and 'convergence time' not in needs[1].query()
    assert 'convergence time' in _comparison_followup('两者有何差异。单频解的平均收敛时间是多少？')
    assert _comparison_followup('在城市峡谷中，' + q) == tail


@pytest.mark.parametrize('profile', ['v2', 'v3'])
@pytest.mark.parametrize('depth,length,second', [
    ('deep', 680, 'empty'), ('deep', 1499, 'duplicate'),
    ('quick', 2460, 'overflow'), ('quick', 2460, 'answer'),
])
async def test_comparison_prefetch_does_not_discard_usable_primary(env, monkeypatch, profile, depth, length, second):
    monkeypatch.setenv(PROFILE, profile)
    first = 'Clock difference ' + 'a' * (length - 17)
    other = 'Another row ' + 'b' * (length - 12)
    statement = 'Single-frequency convergence time is 7 min.'
    overflow = 'c' * 5800
    republish(env, env[3], first + '\n\n' + overflow, chunks=[first, overflow])
    republish(env, env[4], other + '\n\n' + statement, chunks=[other, statement])
    conv = env[0].create_conversation(base_id=env[2]['id'], document_ids=[env[3]['id'], env[4]['id']])
    calls, sink = [], Sink()

    async def ranked(snapshot, keyword, semantic, limit):
        by_text = {row['text']: row for row in env[0].list_snapshot_chunks(snapshot)}
        calls.append((keyword, semantic))
        texts = [first, other] if len(calls) == 1 else {
            'empty': [], 'duplicate': [first], 'overflow': [overflow], 'answer': [statement],
        }[second]
        return {'mode': 'lexical', 'items': [by_text[t] for t in texts]}

    chat = service(env, sink)
    chat.retriever.search_with_queries = ranked
    message = '两厂时钟有何差异。单频解的平均收敛时间是多少？'
    answer = await chat.send_message(conv['id'], message, 'two-answers', analysis_depth=depth)
    assert len(calls) == 2 and calls[0] == (message, message)
    assert calls[1][0] == calls[1][1] and calls[1][0] != message
    texts = [e['evidence_text'] for e in sink.evidence]
    assert first in texts
    if second == 'answer':
        assert statement in texts
    elif depth == 'deep':
        assert other in texts
    assert len(texts) == len(set(texts))
    assert len(json.dumps(sink.evidence, ensure_ascii=False, separators=(',', ':'))) <= 5200
    with env[-1]() as session:
        trace = session.get(KnowledgeRetrievalTraceModel, answer['run_id'])
        assert [row['evidence_text'] for row in json.loads(trace.evidence_json)] == texts
        assert len(json.loads(trace.timings_json)['retrieval_passes']) == 2


@pytest.mark.parametrize('profile', ['v2', 'v3'])
async def test_quick_empty_first_pass_retries_identifiers_in_remaining_round(env, monkeypatch, profile):
    monkeypatch.setenv(PROFILE, profile)
    conv = env[0].create_conversation(base_id=env[2]['id'], document_ids=[env[3]['id'], env[4]['id']])
    sink, calls = Sink(), []
    chat = service(env, sink)

    async def ranked(snapshot, query, limit):
        calls.append(query)
        return {'mode': 'lexical', 'items': env[0].list_snapshot_chunks(snapshot)[:1] if len(calls) == 2 else []}

    chat.retriever.search = ranked
    question = 'GNSS 两种时钟有何差异，单频解的平均收敛时间是多少？'
    result = await chat.send_message(conv['id'], question, 'retry-gap', analysis_depth='quick')
    assert len(calls) == 2 and 'gnss' in calls[1].casefold()
    assert [p['purpose'] for p in result['timings']['retrieval_passes']] == ['initial', 'automatic_retry']
    assert sink.evidence[0]['source_id'] == 'S1'


@pytest.mark.parametrize('query,correct', [
    ('一条短消息最多能覆盖多少颗卫星？', 'A message covers 9 satellites at most.'),
    ('一条消息不超过多少颗卫星？', 'The maximum number of broadcast satellites per message is 9.'),
    ('Up to how many satellites per message?', 'Up to 9 satellites.'),
    ('短消息最大能覆盖几颗卫星？', '每条消息不超过9颗卫星。'),
    ('至少能覆盖多少颗卫星？', 'At least 8 satellites.'),
])
def test_numeric_support_checks_direction_entity_and_sentence(query, correct):
    texts = ['Protocol', 'At most 14 pages covering 2 satellites. Another system covers 2 satellites.',
             'At most 3 minutes to process the satellites.',
             'At most 5 satellites.' if '至少' in query else 'At least 7 satellites.', correct]
    items = [dict(document_id='d', version_id='v', text=t, chunk_id=str(i)) for i, t in enumerate(texts)]
    assert _numeric_companion(query, items) is items[-1]
    assert _numeric_companion(query, items[:-1]) is None


@pytest.mark.parametrize('profile', ['v2', 'v3'])
@pytest.mark.parametrize('extra', ['at most 3 pages. ' * 160, 'at most 9 satellites ' + 'x' * 6100])
async def test_unusable_or_unrelated_numeric_source_cannot_evict_primary(env, monkeypatch, profile, extra):
    monkeypatch.setenv(PROFILE, profile)
    first = 'Nine satellites for a single message ' + 'x' * 2641
    republish(env, env[3], first + '\n\n' + extra, chunks=[first, extra])

    async def ranked(snapshot, query, limit):
        return {'mode': 'lexical', 'items': env[0].list_snapshot_chunks(snapshot)}

    async def inspect(search, read):
        items = (await search('一条短消息最多能覆盖多少颗卫星？'))['items']
        assert items[0]['source_id'] == 'S1' and items[0]['evidence_text'] == first

    chat = service(env, CallbackEngine(inspect))
    chat.retriever.search = ranked
    await chat.send_message(env[5]['id'], 'question', 'numeric-primary')


def row(i, text, page=0, kind='text'):
    return dict(id=str(i), chunk_id=str(i), ordinal=i, document_id='d', version_id='v',
                kind=kind, text=text, locations=[dict(page_index=page)])


@pytest.mark.parametrize('profile', ['v2', 'v3'])
@pytest.mark.parametrize('page', [0, 1])
async def test_multiple_split_tables_require_consistent_columns(monkeypatch, profile, page):
    monkeypatch.setenv(PROFILE, profile)
    anchors = [row(0, 'Notes'), row(1, 'Results\nTable 1 Accuracy\nSystem | Error (mm)'),
               row(3, '表2 延迟\n系统 | 时间 (s)')]
    neighbors = {'1': row(2, 'BDS | 4.2\nGPS | 4.5', page, 'table'),
                 '3': row(4, 'BDS | 9\nGPS | 10', page, 'table')}
    chat = SimpleNamespace(repository=SimpleNamespace(following_snapshot_chunks=lambda *_: neighbors))
    items, links = await KnowledgeChatService._table_context(chat, {}, '对比 Table 1 和表2', anchors)
    assert [it['ordinal'] for it in items] == [0, 1, 2, 3, 4]
    assert [link['table_number'] for link in links] == ['1', '2']
    for bad in [row(2, '6. Discussion\nResults for unrelated measurements.'),
                row(2, '6. Analysis\nSystem | Accuracy\nBDS | 5'),
                {**neighbors['1'], 'section': 'References'},
                row(2, 'A | B | C\n1 | 2 | 3', page, 'table'),
                row(2, 'Table 3\nBDS | 9', page, 'table'),
                row(2, 'GPS | 9', 2, 'table'),
                {**neighbors['1'], 'version_id': 'other'}]:
        neighbors['1'] = bad
        items, links = await KnowledgeChatService._table_context(chat, {}, 'Table 1', anchors[1:2])
        assert items == anchors[1:2] and not links
