"""Canonical page text is sent once and page citations remain immutable sources."""
import copy
import hashlib
import json

import pytest

from test_knowledge_chat_repository import env  # noqa: F401
from test_knowledge_full_document_context import replace_document, build
from test_knowledge_repository import parsed, publish
from great_agent.db.knowledge_chat_repository import KnowledgeChatValidationError


def save(repo, run, evidence):
    repo.save_trace(run.id, queries=[], candidates=[], evidence=evidence, outbound_messages=[],
                   budget={}, timings={}, mode='full_document')


def test_canonical_pages_are_sent_once_and_unchunked_last_page_has_real_citation(env):
    pages = [f'UNIQUE_PAGE_{index:02d} + exact scientific value 6.01 mm.' for index in range(16)]
    run, _, snapshot = replace_document(env, pages)
    result = build(env[0], snapshot)
    assert all(result['prompt'].count(text) == 1 for text in pages)
    assert 'FIRST_PAGE_CITABLE passage.' not in result['prompt']
    assert len(result['evidence']) == 16
    last = result['evidence'][-1]
    assert last['source_kind'] == 'page' and last['chunk_id'] is None and last['page_id']
    assert last['source_spans'] == [{'page_id': last['page_id'], 'start': 0,
        'end': len(pages[-1]), 'offset_unit': 'unicode_codepoint'}]
    assert last['evidence_text'] == pages[-1]
    save(env[0], run, result['evidence'])
    completed = env[0].complete_turn(run.id, answer='末页原文为6.01 mm[S16]。', source_ids=['S16'], timings={})
    citation = env[0].get_citation(env[5]['id'], completed['assistant_message']['id'], 'S16')
    assert citation['available'] and citation['chunk_id'] is None
    assert citation['page_id'] == last['page_id'] and citation['source_kind'] == 'page'
    assert citation['locations'] == [{'page_index': 15, 'page_label': '16'}]


@pytest.mark.parametrize('damage', ['page_id', 'version', 'document', 'source_hash', 'text_hash',
                                   'offset', 'bool_offset', 'body', 'foreign_span', 'location', 'mixed_kind',
                                   'malformed_span'])
def test_page_evidence_rejects_forged_identity_and_spans(env, damage):
    run, _, snapshot = replace_document(env, ['Original 🚀 text.', 'Last page.'])
    evidence = copy.deepcopy(build(env[0], snapshot)['evidence'])
    item = evidence[0]
    if damage == 'page_id': item['page_id'] = 'missing'
    elif damage == 'version': item['version_id'] = env[4]['active_version_id']
    elif damage == 'document': item['document_id'] = env[4]['id']
    elif damage == 'source_hash': item['source_sha256'] = '0' * 64
    elif damage == 'text_hash': item['evidence_text_sha256'] = '0' * 64
    elif damage == 'offset': item['source_spans'][0]['end'] += 1
    elif damage == 'bool_offset': item['source_spans'][0]['start'] = False
    elif damage == 'body':
        item['evidence_text'] = 'Forged text.'
        item['evidence_text_sha256'] = hashlib.sha256(item['evidence_text'].encode()).hexdigest()
    elif damage == 'foreign_span': item['source_spans'][0]['page_id'] = evidence[1]['page_id']
    elif damage == 'location': item['locations'][0]['page_index'] = 99
    elif damage == 'mixed_kind': item['chunk_id'] = env[0].list_snapshot_chunks(snapshot)[0]['id']
    elif damage == 'malformed_span': item['source_spans'][0] = 'not a source span'
    with pytest.raises(KnowledgeChatValidationError):
        save(env[0], run, evidence)


def test_page_unicode_offsets_reparse_and_scope_revocation(env):
    run, _, snapshot = replace_document(env, ['北斗🚀 uses PPP.', 'Last page.'])
    evidence = build(env[0], snapshot)['evidence']
    item = evidence[0]
    item.update(evidence_text='🚀', evidence_text_sha256=hashlib.sha256('🚀'.encode()).hexdigest())
    item['source_spans'][0].update(start=2, end=3)
    save(env[0], run, [item])
    result = env[0].complete_turn(run.id, answer='Unicode[S1]', source_ids=['S1'], timings={})
    job = env[1].queue_reparse(env[3]['id'], 'baseline', 'newer-page-version')
    publish(env[1], {'document': env[3], 'job': job}, payload=parsed('Replacement text.'))
    source = env[0].get_citation(env[5]['id'], result['assistant_message']['id'], 'S1')
    assert source['available'] and source['evidence_text'] == '🚀'
    assert source['version_id'] == snapshot['document_versions'][0]['version_id']
    env[1].set_enabled(env[3]['id'], False)
    assert not env[0].get_citation(env[5]['id'], result['assistant_message']['id'], 'S1')['available']


def test_page_citation_rechecks_storage_on_history_and_completion(env):
    from great_agent.db.knowledge_models import KnowledgePageModel
    run, _, snapshot = replace_document(env, ['Original page.'])
    evidence = build(env[0], snapshot)['evidence']
    save(env[0], run, evidence)
    with env[-1].begin() as session:
        session.get(KnowledgePageModel, evidence[0]['page_id']).raw_text = 'Changed after preload.'
    with pytest.raises(KnowledgeChatValidationError):
        env[0].complete_turn(run.id, answer='Must not publish[S1]', source_ids=['S1'], timings={})
