"""Reordering is allowed only when stored elements cover exact page spans once."""
import hashlib
import json

import pytest

from test_knowledge_chat_repository import env  # noqa: F401
from test_knowledge_repository import parsed, publish


def page(raw, texts):
    return {'id': 'page-1', 'page_index': 0, 'raw_text': raw, 'elements': [
        {'source_id': f'e{index}', 'text': text, 'locations': [{'page_index': 0}]}
        for index, text in enumerate(texts)]}


def ordered(value):
    from great_agent.knowledge.page_reading_order import canonical_page_text
    return canonical_page_text(value)


def assert_exact_spans(value, result):
    raw = value['raw_text']
    assert result['text'] in (''.join(raw[s['start']:s['end']] for s in result['spans']),
                             '\n'.join(raw[s['start']:s['end']] for s in result['spans']))
    covered = [i for s in result['spans'] for i in range(s['start'], s['end']) if not raw[i].isspace()]
    assert sorted(covered) == [i for i, char in enumerate(raw) if not char.isspace()]


def test_two_columns_reorder_real_raw_spans_in_numeric_element_order():
    value = page('L0 value   R0 value\nL1 value   R1 value', ['L0 value\nL1 value', 'R0 value\nR1 value'])
    # Database UUID order and lexical e10/e2 order must not decide reading order.
    value['elements'][0]['source_id'] = 'e2'
    value['elements'][1]['source_id'] = 'e10'
    value['elements'].reverse()
    result = ordered(value)
    assert result['text'] == 'L0 value\nL1 value\nR0 value\nR1 value'
    assert result['reading_order'] == 'stored_elements_exact'
    assert_exact_spans(value, result)


def test_long_unique_line_resolves_a_repeated_substring_before_short_line_matching():
    value = page('Left contains tag exactly   Right first\ntag   Right second',
                 ['Left contains tag exactly\ntag', 'Right first\nRight second'])
    result = ordered(value)
    assert result['text'] == 'Left contains tag exactly\ntag\nRight first\nRight second'
    assert result['reading_order'] == 'stored_elements_exact'
    assert_exact_spans(value, result)


@pytest.mark.parametrize('raw,texts', [
    ('x x\ny z', ['x\ny', 'x\nz']),  # Repeated short lines are ambiguous.
    ('Formula x = y + 2\nA 3 B 4', ['Formula x = y + 2', '| A | 3 | B | 4 |']),
    ('LEFT RIGHT\nTAIL', ['LEFT', 'RIGHT']),  # Unmapped footer cannot disappear.
    ('AA BB', ['AA', 'AA']),  # Duplicated element cannot replace missing text.
])
def test_ambiguous_or_incomplete_maps_preserve_all_raw_text(raw, texts):
    value = page(raw, texts)
    result = ordered(value)
    assert result['text'] == raw and result['reading_order'] == 'raw_unverified'
    assert 'reading_order_unverified' in result['quality_flags']
    assert_exact_spans(value, result)


def test_formula_and_table_lines_reorder_only_as_exact_unmodified_spans():
    value = page('x = α + 2   A 3\ny = β + 4   B 5', ['x = α + 2\ny = β + 4', 'A 3\nB 5'])
    result = ordered(value)
    assert result['text'] == 'x = α + 2\ny = β + 4\nA 3\nB 5'
    assert_exact_spans(value, result)


def test_unknown_element_order_or_multiple_pages_falls_back_without_guessing():
    value = page('left right', ['left', 'right'])
    value['elements'][0]['source_id'] = '#/texts/0'
    assert ordered(value)['reading_order'] == 'raw_unverified'
    value['elements'][0]['source_id'] = 'e0'
    value['elements'][0]['locations'].append({'page_index': 1})
    assert ordered(value)['text'] == value['raw_text']


def test_canonical_prompt_uses_ordered_text_once_and_citations_verify_raw_offsets(env):
    raw = 'Left first   Right first\nLeft second   Right second'
    payload = parsed(raw)
    template = payload['elements'][0]
    payload['elements'] = [{**template, 'id': f'e{i}', 'text': text}
        for i, text in enumerate(['Left first\nLeft second', 'Right first\nRight second'])]
    payload['chunks'][0]['element_ids'] = ['e0', 'e1']
    job = env[1].queue_reparse(env[3]['id'], 'baseline', 'column-order')
    publish(env[1], {'document': env[3], 'job': job}, payload=payload)
    run, _, snapshot = env[0].claim_turn(env[5]['id'], '全文报告', 'column-order', 90)
    from great_agent.knowledge.full_document_context import build_full_document_context
    context = build_full_document_context(env[0], snapshot)
    expected = 'Left first\nLeft second\nRight first\nRight second'
    evidence = context['evidence'][0]
    assert evidence['evidence_text'] == expected
    assert evidence['evidence_text_sha256'] == hashlib.sha256(expected.encode()).hexdigest()
    assert len(evidence['source_spans']) == 4
    content = json.loads(context['prompt'].split('\n')[-1])
    assert content['page_texts'][0]['text'] == expected
    assert 'raw_text' not in content['page_texts'][0]
    assert context['prompt'].count('Left first') == 1
    assert context['coverage']['reading_order_unverified_pages'] == []
    env[0].save_trace(run.id, queries=[], candidates=[], evidence=context['evidence'],
        outbound_messages=[], budget={}, timings={}, mode='full_document')
    completed = env[0].complete_turn(run.id, answer='Full paper[S1]', source_ids=['S1'], timings={})
    citation = env[0].get_citation(env[5]['id'], completed['assistant_message']['id'], 'S1')
    assert citation['available'] and citation['evidence_text'] == expected


def test_persisted_pdfplumber_two_columns_recover_order_without_reopening_pdf(env, tmp_path, monkeypatch):
    from test_knowledge_parsing import make_pdf
    from great_agent.knowledge import parsers
    from great_agent.knowledge.full_document_context import build_full_document_context

    source = make_pdf(tmp_path / 'columns.pdf', [[
        *[(40, 750 - 20 * i, f'Left column statement {i}.') for i in range(5)],
        *[(330, 750 - 20 * i, f'Right column explanation {i}.') for i in range(5)],
    ]])
    payload = parsers.parse_document(source, 'application/pdf').model_dump(mode='json')
    raw = payload['pages'][0]['raw_text']
    assert raw.index('Right column explanation 0') < raw.index('Left column statement 4')
    job = env[1].queue_reparse(env[3]['id'], 'baseline', 'pdf-column-order')
    publish(env[1], {'document': env[3], 'job': job}, payload=payload)
    monkeypatch.setattr(parsers, 'parse_document', lambda *args: pytest.fail('reparsed a stored document'))
    _, _, snapshot = env[0].claim_turn(env[5]['id'], '全文报告', 'pdf-column-order', 90)
    context = build_full_document_context(env[0], snapshot)
    body = context['evidence'][0]['evidence_text']
    assert body.index('Left column statement 4') < body.index('Right column explanation 0')
    assert context['coverage']['reading_order_unverified_pages'] == []
    for side in ('Left column statement', 'Right column explanation'):
        for index in range(5):
            assert body.count(f'{side} {index}.') == 1
