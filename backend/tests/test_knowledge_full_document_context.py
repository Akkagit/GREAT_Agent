"""Full-document preloads include every stored page and retain real citations."""
import copy
import hashlib

import pytest

from test_knowledge_chat_repository import env  # noqa: F401
from test_knowledge_repository import parsed, publish, upload
from great_agent.adapters.model_provider import ModelContextBudgetError
from great_agent.db.knowledge_chat_repository import KnowledgeChatScopeChanged


def replace_document(env, pages, *, chunk_count=1):
    payload = parsed('FIRST_PAGE_CITABLE passage.')
    template = payload['pages'][0]
    payload['pages'] = [{**template, 'page_index': i, 'page_label': str(i + 1), 'raw_text': text}
                        for i, text in enumerate(pages)]
    payload['elements'][0]['locations'][0]['page_label'] = '1'
    payload['chunks'][0]['locations'][0]['page_label'] = '1'
    payload['chunks'] = [{**payload['chunks'][0], 'ordinal': i} for i in range(chunk_count)]
    job = env[1].queue_reparse(env[3]['id'], 'baseline', 'full-document')
    publish(env[1], {'document': env[3], 'job': job}, payload=payload)
    return env[0].claim_turn(env[5]['id'], '全文报告', 'full-document', 90)


def build(repo, snapshot):
    from great_agent.knowledge.full_document_context import build_full_document_context
    return build_full_document_context(repo, snapshot)


def test_all_pages_including_unchunked_last_page_reach_prompt_and_citations_validate(env):
    pages = [f'PAGE_{index:02d}_COMPLETE_TEXT' for index in range(16)]
    run, _, snapshot = replace_document(env, pages)
    result = build(env[0], snapshot)
    assert all(text in result['prompt'] for text in pages)
    assert '[S1]' in result['prompt'] and 'FIRST_PAGE_CITABLE passage.' not in result['prompt']
    coverage = result['coverage']
    assert coverage['complete'] and coverage['page_count'] == 16
    assert coverage['chunk_count'] == 0 and coverage['source_count'] == 16 and coverage['document_count'] == 1
    assert coverage['images_read'] is False and coverage['missing_text_pages'] == []
    assert len(coverage['reading_order_unverified_pages']) == 16
    assert 'reading_order_unverified' in result['evidence'][0]['quality_flags']
    assert 'raw_unverified' in result['prompt']
    assert result['evidence'][-1]['locations'] == [{'page_index': 15, 'page_label': '16'}]
    assert '未进行图表图像的视觉读取' in result['prompt']
    source = result['evidence'][0]
    assert source['source_spans'][0] == {
        'page_id': source['page_id'], 'start': 0, 'end': len(source['evidence_text']),
        'offset_unit': 'unicode_codepoint'}
    assert source['evidence_text_sha256'] == hashlib.sha256(source['evidence_text'].encode()).hexdigest()
    env[0].save_trace(run.id, queries=[], candidates=[], evidence=result['evidence'],
        outbound_messages=[], budget={}, timings={}, mode='lexical')
    answer = env[0].complete_turn(run.id, answer='已读取全文，段落证据[S1]。', source_ids=['S1'], timings={})
    citation = env[0].get_citation(env[5]['id'], answer['assistant_message']['id'], 'S1')
    assert citation['available'] and citation['evidence_text'] == source['evidence_text']


def test_empty_page_is_reported_as_missing_text_without_claiming_full_coverage(env):
    _, _, snapshot = replace_document(env, ['First page.', '   ', 'Final page.'])
    result = build(env[0], snapshot)
    assert result['coverage']['complete'] is False
    assert result['coverage']['missing_text_pages'] == [{'document_id': env[3]['id'], 'page_index': 1}]
    assert result['coverage']['documents'][0]['read_page_indexes'] == [0, 1, 2]
    assert 'Final page.' in result['prompt']


def test_missing_page_index_is_not_reported_as_complete(env):
    from great_agent.db.knowledge_models import KnowledgePageModel
    from sqlalchemy import delete
    _, _, snapshot = replace_document(env, ['First page.', 'Middle page.', 'Final page.'])
    with env[-1].begin() as session:
        session.execute(delete(KnowledgePageModel).where(
            KnowledgePageModel.version_id == snapshot['document_versions'][0]['version_id'],
            KnowledgePageModel.page_index == 1))
    result = build(env[0], snapshot)
    assert result['coverage']['complete'] is False
    assert result['coverage']['documents'][0]['missing_page_indexes'] == [1]


@pytest.mark.parametrize('limit', ['pages', 'serialized_characters'])
def test_full_document_caps_reject_instead_of_silently_truncating(env, limit):
    pages = ['body'] * (121 if limit == 'pages' else 1)
    if limit == 'serialized_characters':
        # JSON escaping, not just len(raw_text), determines the wire budget.
        pages = ['\\' * 81000]
    _, _, snapshot = replace_document(env, pages)
    with pytest.raises(ModelContextBudgetError) as caught:
        build(env[0], snapshot)
    assert '上限' in str(caught.value)
    assert '\\' * 50 not in str(caught.value)


def test_canonical_text_does_not_load_or_limit_local_retrieval_chunks(env, monkeypatch):
    _, _, snapshot = replace_document(env, ['Full page text.'], chunk_count=257)
    def unexpected(*args, **kwargs):
        raise AssertionError('canonical page context must not read duplicate retrieval chunks')
    monkeypatch.setattr(env[0], 'list_snapshot_chunks', unexpected)
    assert build(env[0], snapshot)['evidence'][0]['evidence_text'] == 'Full page text.'


def test_more_than_three_selected_documents_is_rejected(env):
    extra = [publish(env[1], upload(env[1], env[2]['id'], digest=digest * 64))
             for digest in ('c', 'd')]
    env[0].update_binding(env[5]['id'], expected_revision=1, scope_mode='selected',
        document_ids=[env[3]['id'], env[4]['id'], *(d['id'] for d in extra)], model_profile_id='default')
    _, _, snapshot = env[0].claim_turn(env[5]['id'], '全文报告', 'too-many-docs', 90)
    with pytest.raises(ModelContextBudgetError):
        build(env[0], snapshot)


def test_snapshot_pages_keep_frozen_version_after_reparse(env):
    _, _, snapshot = replace_document(env, ['ORIGINAL_FIRST', 'ORIGINAL_LAST'])
    job = env[1].queue_reparse(env[3]['id'], 'baseline', 'new-version')
    publish(env[1], {'document': env[3], 'job': job}, payload=parsed('NEW_VERSION_PRIVATE_TEXT'))
    pages = env[0].read_snapshot_pages(snapshot)
    assert [page['raw_text'] for page in pages] == ['ORIGINAL_FIRST', 'ORIGINAL_LAST']
    result = build(env[0], snapshot)
    assert 'ORIGINAL_LAST' in result['prompt'] and 'NEW_VERSION_PRIVATE_TEXT' not in result['prompt']


@pytest.mark.parametrize('revocation', ['disabled', 'binding', 'version'])
def test_snapshot_page_reader_and_builder_reject_revoked_sources(env, revocation):
    from great_agent.db.knowledge_models import KnowledgeVersionModel
    _, _, snapshot = replace_document(env, ['PRIVATE_SELECTED_TEXT'])
    if revocation == 'disabled':
        env[1].set_enabled(env[3]['id'], False)
    elif revocation == 'binding':
        env[0].update_binding(env[5]['id'], expected_revision=1, scope_mode='selected',
            document_ids=[env[4]['id']], model_profile_id='default')
    else:
        with env[-1].begin() as session:
            session.get(KnowledgeVersionModel, snapshot['document_versions'][0]['version_id']).status = 'failed'
    with pytest.raises(KnowledgeChatScopeChanged):
        env[0].read_snapshot_pages(snapshot)
    with pytest.raises(KnowledgeChatScopeChanged):
        build(env[0], snapshot)


def test_page_reader_rejects_cross_document_version_injection(env):
    _, _, snapshot = replace_document(env, ['PRIVATE_SELECTED_TEXT'])
    forged = copy.deepcopy(snapshot)
    forged['document_versions'][0]['version_id'] = env[4]['active_version_id']
    with pytest.raises(KnowledgeChatScopeChanged):
        env[0].read_snapshot_pages(forged)


@pytest.mark.parametrize('mode', ['full_document', 'skill_status'])
def test_failed_latest_turn_summary_has_its_own_identity_and_never_uses_old_trace(env, mode):
    from test_knowledge_chat_repository import trace
    repo = env[0]
    first, _, snapshot = repo.claim_turn(env[5]['id'], 'first', 'first-summary', 90)
    trace(repo, first, snapshot)
    repo.complete_turn(first.id, answer='Old evidence[S1].', source_ids=['S1'], timings={})
    second, _, _ = repo.claim_turn(env[5]['id'], 'second', 'second-summary', 90)
    repo.save_trace(second.id, queries=[], candidates=[], evidence=[], outbound_messages=[],
        budget={}, timings={}, mode=mode)
    repo.fail_turn(second.id, category='provider')
    summary = repo.get_conversation(env[5]['id'])['retrieval_summary']
    assert summary['run_id'] == second.id and summary['request_id'] == 'second-summary'
    assert summary['mode'] == mode and summary['queries'] == []
    assert summary['hit_count'] == summary['evidence_count'] == 0


def test_summary_returns_own_document_coverage_only_while_scope_is_available(env):
    run, _, snapshot = replace_document(env, ['FIRST', 'FINAL'])
    context = build(env[0], snapshot)
    env[0].save_trace(run.id, queries=[], candidates=[], evidence=context['evidence'],
        outbound_messages=[], budget={}, timings={'document_coverage': context['coverage']}, mode='full_document')
    summary = env[0].get_retrieval_summary(run.id)
    assert summary['run_id'] == run.id
    assert summary['document_coverage'] == context['coverage']
    env[1].set_enabled(env[3]['id'], False)
    revoked = env[0].get_retrieval_summary(run.id)
    assert revoked['available'] is False and 'document_coverage' not in revoked


@pytest.mark.parametrize('revoke', ['binding', 'disabled', 'version'])
def test_latest_visible_model_response_does_not_disclose_revoked_report(env, revoke):
    from test_knowledge_chat_repository import trace
    from great_agent.db.knowledge_models import KnowledgeVersionModel
    repo = env[0]
    run, _, snapshot = repo.claim_turn(env[5]['id'], 'paper', 'first-model', 90)
    trace(repo, run, snapshot)
    repo.complete_turn(run.id, answer='PRIVATE_REPORT[S1]', source_ids=['S1'],
        timings={'skill_usage': {'selected': [{'id': 'private-skill'}]}, 'document_coverage': {'page_count': 99}})
    repo.update_binding(env[5]['id'], expected_revision=1, scope_mode='selected',
        document_ids=[env[4]['id']], model_profile_id='default')
    if revoke == 'disabled':
        env[1].set_enabled(env[3]['id'], False)
    elif revoke == 'version':
        with env[-1].begin() as session:
            session.get(KnowledgeVersionModel, snapshot['document_versions'][0]['version_id']).status = 'failed'
    _, _, current = repo.claim_turn(env[5]['id'], 'skill status', 'status-read', 90)
    assert repo.latest_visible_model_response(env[5]['id'], current) is None


def test_latest_visible_model_response_skips_status_and_invalid_evidence(env):
    from test_knowledge_chat_repository import trace
    from great_agent.db.knowledge_chat_models import KnowledgeRetrievalTraceModel
    repo = env[0]
    run, _, snapshot = repo.claim_turn(env[5]['id'], 'paper', 'first-model', 90)
    trace(repo, run, snapshot)
    expected = repo.complete_turn(run.id, answer='Visible report[S1]', source_ids=['S1'], timings={})
    status, _, current = repo.claim_turn(env[5]['id'], 'status', 'status-answer', 90)
    repo.complete_turn(status.id, answer='Status only.', source_ids=[], answerable=False,
        timings={'question_kind': 'skill_status'})
    assert repo.latest_visible_model_response(env[5]['id'], current) == expected
    with env[-1].begin() as session:
        stored = session.get(KnowledgeRetrievalTraceModel, run.id)
        import json
        evidence = json.loads(stored.evidence_json)
        evidence[0]['evidence_text_sha256'] = '0' * 64
        stored.evidence_json = json.dumps(evidence)
    assert repo.latest_visible_model_response(env[5]['id'], current) is None


def test_document_coverage_events_include_identity_and_redact_after_revocation(env):
    repo = env[0]
    run, _, snapshot = replace_document(env, ['FIRST', 'FINAL'])
    context = build(repo, snapshot)
    repo.save_trace(run.id, queries=[], candidates=[], evidence=context['evidence'],
        outbound_messages=[], budget={}, timings={'document_coverage': context['coverage']}, mode='full_document')
    repo.stage(run.id, 'generating', {'retrieval': repo.get_retrieval_summary(run.id)})
    summary = [event['data']['retrieval'] for event in repo.events(env[5]['id'])
               if 'retrieval' in event['data']][-1]
    assert summary['run_id'] == run.id and summary['request_id'] == 'full-document'
    assert summary['document_coverage'] == context['coverage']
    env[1].set_enabled(env[3]['id'], False)
    revoked = [event['data']['retrieval'] for event in repo.events(env[5]['id'])
               if 'retrieval' in event['data']][-1]
    assert revoked['available'] is False and 'document_coverage' not in revoked


@pytest.mark.parametrize('metadata', [{'page_count': 3}, {'page_geometry': {'0': {}, '1': {}, '2': {}}}])
def test_known_page_count_detects_missing_trailing_page(env, metadata):
    import json
    from sqlalchemy import delete
    from great_agent.db.knowledge_models import KnowledgePageModel, KnowledgeVersionModel
    _, _, snapshot = replace_document(env, ['FIRST', 'MIDDLE', 'FINAL'])
    version = snapshot['document_versions'][0]['version_id']
    with env[-1].begin() as session:
        session.get(KnowledgeVersionModel, version).metadata_json = json.dumps(metadata)
        session.execute(delete(KnowledgePageModel).where(
            KnowledgePageModel.version_id == version, KnowledgePageModel.page_index == 2))
    result = build(env[0], snapshot)
    assert result['coverage']['complete'] is False
    document = result['coverage']['documents'][0]
    assert document['expected_page_count'] == 3 and document['missing_page_indexes'] == [2]
