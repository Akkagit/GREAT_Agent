"""Regression for a full-paper request followed by a skill-status question."""
import json
from types import SimpleNamespace
from uuid import uuid4

import httpx
import pytest

from test_knowledge_chat_engine import engine, completion, evidence, read
from test_knowledge_chat_repository import env
from test_knowledge_chat_service import service
from test_shared_skill_library import SkillLibrary, install, package
from model_stream_fixtures import streaming_response
from great_agent.adapters.model_provider import ModelProposalError, ModelContextBudgetError


async def test_full_paper_and_skill_are_sent_together_and_citable_without_search():
    requests = []
    prompt = '\n'.join(f'PAGE-{n}: ' + ('Complete source paragraph. ' * 160) for n in range(1, 17))
    runtime = SimpleNamespace(prompt='技能说明' * 4000, usage={})
    context = {'prompt': prompt, 'evidence': [{'source_id': 'S1'}, {'source_id': 'S16'}],
               'coverage': {'complete': True, 'page_count': 16}}

    def respond(request):
        body = json.loads(request.content)
        requests.append(body)
        text = '\n'.join(m.get('content') or '' for m in body['messages'])
        assert prompt in text and runtime.prompt in text and 'PAGE-16:' in text
        assert body['tool_choice'] == 'none' and body['max_tokens'] == 8192
        return httpx.Response(200, json=completion(json.dumps({
            'answer': '方法见[S1]，末页核对见[S16]。', 'source_ids': ['S1', 'S16'], 'answerable': True})))

    result = await engine(respond).reply('生成深度解析报告', history=[], search_knowledge=evidence,
        read_evidence=read, analysis_depth='quick', skill_runtime=runtime, full_document_context=context)
    assert result['answerable'] and len(requests) == 1
    assert result['metrics']['document_coverage']['page_count'] == 16


async def test_full_document_does_not_authorize_previous_turn_citation():
    context = {'prompt': 'actual source[S1]', 'evidence': [{'source_id': 'S1'}], 'coverage': {}}
    def respond(request):
        return httpx.Response(200, json=completion(json.dumps({
            'answer': 'unsupported[S9]', 'source_ids': ['S9'], 'answerable': True})))
    with pytest.raises(Exception) as caught:
        await engine(respond).reply('生成深度解析报告', history=[{'role': 'assistant', 'text': 'old[S9]'}],
            search_knowledge=evidence, read_evidence=read, full_document_context=context)
    assert type(caught.value).__name__ == 'ModelAnswerValidationError'


async def test_oversized_full_document_stops_before_provider():
    requests = []
    def respond(request):
        requests.append(request)
        return httpx.Response(500)
    with pytest.raises(ModelContextBudgetError):
        await engine(respond).reply('生成深度解析报告', history=[], search_knowledge=evidence, read_evidence=read,
            full_document_context={'prompt': 'x' * 160001, 'evidence': [], 'coverage': {}})
    assert not requests


async def test_skill_status_uses_recorded_mount_and_survives_replay(env, tmp_path):
    library = SkillLibrary(tmp_path / 'skills')
    skill = install(library, package('method-v1'))
    requests = []
    def respond(request):
        requests.append(request)
        return streaming_response(completion(json.dumps({
            'answer': '当前证据不足。', 'source_ids': [], 'answerable': False})))
    s = service(env, engine=engine(respond), skill_library=library)
    cid = env[5]['id']
    await s.send_message(cid, 'what does the paper say?', str(uuid4()), skill_ids=[skill['id']])
    rid = str(uuid4())
    status = await s.send_message(cid, '是否调用了survey的技能？', rid, skill_ids=[skill['id']])
    assert len(requests) == 1, 'A factual mount-status question must not be delegated to the model'
    text = status['assistant_message']['blocks'][0]['text']
    assert 'survey' in text and '已加载' in text and 'method-v1' in text
    assert '[S' not in text and status['timings']['physical_model_requests'] == 0
    assert status['retrieval_summary']['mode'] == 'skill_status'
    assert await s.send_message(cid, '是否调用了survey的技能？', rid) == status


async def test_report_service_persists_full_sources_then_answers_status_without_model(env, tmp_path):
    library = SkillLibrary(tmp_path / 'skills')
    skill = install(library, package('report-v1'))
    requests = []
    def respond(request):
        payload = json.loads(request.content)
        requests.append(payload)
        assert 'page_texts' in str(payload['messages']) and 'report-v1' in str(payload['messages'])
        return streaming_response(completion(json.dumps({
            'answer': '核心结论：PPP利用钟差支持模糊度解算[S1]。', 'source_ids': ['S1'], 'answerable': True})))
    s = service(env, engine=engine(respond), skill_library=library)
    cid = env[5]['id']
    report = await s.send_message(cid, '生成深度解析报告', str(uuid4()), skill_ids=[skill['id']], analysis_depth='quick')
    assert report['status'] == 'completed' and report['answerable']
    summary = report['retrieval_summary']
    assert summary['mode'] == 'full_document' and summary['document_coverage']['page_count'] > 0
    assert summary['request_id'] == report['request_id']
    citation = report['assistant_message']['blocks'][1]
    assert env[0].get_citation(cid, report['assistant_message']['id'], citation['source_id'])['available']
    status = await s.send_message(cid, '是否调用了survey的技能？', str(uuid4()), skill_ids=[skill['id']])
    assert status['status'] == 'completed' and len(requests) == 1
    assert '已加载' in status['assistant_message']['blocks'][0]['text']
    assert '已读取' in status['assistant_message']['blocks'][0]['text']


@pytest.mark.parametrize('failure,category', [('citation', 'answer_validation'), ('length', 'output_truncated')])
async def test_real_engine_errors_are_classified_and_replayed(env, failure, category):
    requests = []
    def respond(request):
        requests.append(request)
        result = completion(json.dumps({'answer': 'PRIVATE[S99]', 'source_ids': ['S99'], 'answerable': True}))
        if failure == 'length':
            result['choices'][0]['finish_reason'] = 'length'
        return streaming_response(result)
    s = service(env, engine=engine(respond))
    rid = str(uuid4())
    for _ in range(2):
        with pytest.raises(ModelProposalError) as caught:
            await s.send_message(env[5]['id'], 'question', rid)
        assert caught.value.category == category
        assert 'PRIVATE' not in str(caught.value)
    assert len(requests) == 1
