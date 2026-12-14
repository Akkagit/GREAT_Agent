import json
from uuid import uuid4

from model_stream_fixtures import streaming_response
from test_knowledge_chat_engine import completion, engine
from test_knowledge_chat_repository import env
from test_knowledge_chat_service import service


async def test_followup_keeps_full_body_and_same_prefix(env):
    bodies = []
    def respond(request):
        bodies.append(json.loads(request.content))
        return streaming_response(completion(json.dumps({
            'answer': '文献解释[S1]', 'source_ids': ['S1'], 'answerable': True})))
    s = service(env, engine=engine(respond))
    cid = env[5]['id']
    await s.send_message(cid, '生成深度解析报告', str(uuid4()))
    followup = await s.send_message(cid, '请进一步解释实验设计', str(uuid4()))
    assert followup['retrieval_summary']['mode'] == 'full_document'
    assert len(bodies) == 2
    first = next(m for m in bodies[0]['messages'] if 'page_texts' in str(m))
    second = next(m for m in bodies[1]['messages'] if 'page_texts' in str(m))
    assert first == second


def test_previous_reading_mode_does_not_survive_source_changes_or_opt_out():
    from great_agent.knowledge.turn_intent import continue_full_document
    snapshot = {'document_versions': [{'document_id': 'd1', 'version_id': 'v1'}]}
    previous = {'timings': {'document_coverage': {'mode': 'full_document', 'documents': [
        {'document_id': 'd1', 'version_id': 'v1'}]}}}
    assert continue_full_document('解释一下结果', previous, snapshot)
    assert not continue_full_document('不要全文，只检索相关段落', previous, snapshot)
    assert not continue_full_document('解释一下结果', previous, {'document_versions': [
        {'document_id': 'd2', 'version_id': 'v1'}]})

