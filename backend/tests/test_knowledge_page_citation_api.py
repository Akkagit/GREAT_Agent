"""Real page citations pass the existing original-page and translation APIs."""
from types import SimpleNamespace
from uuid import uuid4

from fastapi import FastAPI
import httpx
import pytest

from test_knowledge_translation import env, service  # noqa: F401
from great_agent.knowledge.full_document_context import build_full_document_context


@pytest.mark.asyncio
async def test_page_citation_source_page_and_translation_do_not_require_a_chunk(env, monkeypatch):
    from great_agent.api.knowledge_chat import router, chat_service, ingestion_service
    from great_agent.api.knowledge_translation import router as translation_router, translation_service

    run, _, snapshot = env.chat.claim_turn(env.cid, 'Read the full paper.', str(uuid4()), 60)
    monkeypatch.setattr(env.chat, '_chunk', lambda *args: pytest.fail('page citation used a chunk'))
    context = build_full_document_context(env.chat, snapshot)
    env.chat.save_trace(run.id, queries=[], candidates=[], evidence=context['evidence'],
        outbound_messages=[], budget={}, timings={}, mode='full_document')
    completed = env.chat.complete_turn(run.id, answer='Page source[S1]', source_ids=['S1'], timings={})
    message_id = completed['assistant_message']['id']
    app = FastAPI()
    app.include_router(router)
    app.include_router(translation_router)
    translator = service(env)
    app.dependency_overrides[chat_service] = lambda: SimpleNamespace(repository=env.chat)
    app.dependency_overrides[ingestion_service] = lambda: SimpleNamespace(repository=env.knowledge,
        original=lambda document_id: (env.original, env.knowledge.get_document(document_id)))
    app.dependency_overrides[translation_service] = lambda: translator
    path = f'/api/v1/knowledge/conversations/{env.cid}/messages/{message_id}/citations/S1'
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url='http://test') as client:
        response = await client.get(path)
        assert response.status_code == 200
        citation = response.json()
        assert citation['available'] and citation['source_kind'] == 'page'
        assert citation['page_id'] and citation['chunk_id'] is None
        assert citation['source_spans'][0]['offset_unit'] == 'unicode_codepoint'
        page = await client.get(f"/api/v1/knowledge/documents/{citation['document_id']}"
            f"/versions/{citation['version_id']}/pages/{citation['locations'][0]['page_index']}")
        assert page.status_code == 200 and page.json()['raw_text'] == env.body
        translated = await client.post(path + '/translation', json={'target_language': 'zh-CN'})
        assert translated.status_code == 200, translated.text
        assert translated.json()['original_text'] == env.body
        env.knowledge.set_enabled(env.document['id'], False)
        assert (await client.get(path)).json()['available'] is False
        assert (await client.post(path + '/translation', json={'target_language': 'zh-CN'})).status_code == 422
