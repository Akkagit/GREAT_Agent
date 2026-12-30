"""Real page frames, rendered source checks and versioned reuse of PDF extraction."""

import hashlib

import pypdfium2 as pdfium
import pytest
from pdfplumber.page import Page
from sqlalchemy import text

from great_agent.db.knowledge_artifacts import processing_keys
from great_agent.db.knowledge_chat_repository import KnowledgeChatRepository
from great_agent.knowledge.parser_adapters import parser_cache_descriptor
from great_agent.knowledge.parsers import _parse_pdf
import test_knowledge_parse_cache as cache_fixtures
from test_knowledge_chat_repository import trace
from test_knowledge_parsing import make_pdf

PROFILE = 'GREAT_AGENT_RETRIEVAL_PROFILE'
repository = cache_fixtures.repository


def framed(tmp_path, lines, *, offset=0, crop=None, rotation=0):
    target = tmp_path / f'frame-{offset}-{rotation}.pdf'
    source = make_pdf(tmp_path / 'source.pdf', [lines])
    with pdfium.PdfDocument(source) as pdf:
        page = pdf[0]
        page.set_mediabox(offset, 0, offset + 600, 800)
        if crop:
            page.set_cropbox(*crop)
        page.set_rotation(rotation)
        pdf.save(target)
    return target


@pytest.mark.parametrize('profile', ['v2', 'v3'])
def test_parallel_columns_keep_their_order_after_translation(tmp_path, monkeypatch, profile):
    monkeypatch.setenv(PROFILE, profile)
    def read(offset):
        lines = [(x + offset, y, label + str(y)) for y in (710, 680, 650, 620, 590, 560)
                 for x, label in [(95, 'left observation instrument '), (398, 'right satellite observation ')]]
        parsed = _parse_pdf(framed(tmp_path, lines, offset=offset), 1)
        return [element.text for element in parsed.elements]
    canonical = read(0)
    assert canonical == read(250) == read(-250)
    body = '\n'.join(canonical)
    assert body.index('left observation instrument 560') < body.index('right satellite observation 710')


@pytest.mark.parametrize('profile', ['v2', 'v3'])
@pytest.mark.parametrize('rotation', [0, 90, 180, 270])
def test_cropbox_render_matches_extracted_source_frame(tmp_path, monkeypatch, profile, rotation):
    monkeypatch.setenv(PROFILE, profile)
    source = framed(tmp_path, [(160, 750, 'Hidden 17 satellites'),
                               (160, 410, 'Visible 9 satellites with error -3.8 mm'),
                               (160, 350, 'x = -2.35e-4 m')],
                    offset=100, crop=(130, 100, 650, 500), rotation=rotation)
    parsed = _parse_pdf(source, 1)
    with pdfium.PdfDocument(source) as pdf:
        image = pdf[0].render().to_pil().convert('L')
        assert image.size == ((400, 520) if rotation in (90, 270) else (520, 400))
        assert image.getextrema()[0] < 200
    # Citations remain in the rotated MediaBox frame, irrespective of CropBox.
    assert '17' not in parsed.pages[0].raw_text and 'Hidden' not in parsed.model_dump_json()
    assert parsed.pages[0].width == (800 if rotation in (90, 270) else 600)
    crop_origin = {0: (30, 300), 90: (100, 30), 180: (50, 100), 270: (300, 50)}[rotation]
    boxes = [e.locations[0].bbox for e in parsed.elements]
    x, y = crop_origin
    assert all(x <= b[0] < b[2] <= x + image.width and y <= b[1] < b[3] <= y + image.height for b in boxes)
    assert any(image.crop((int(a-x), int(b-y), int(c-x)+1, int(d-y)+1)).getextrema()[0] < 200
               for a, b, c, d in boxes)
    if rotation == 0:
        assert '-3.8 mm' in parsed.pages[0].raw_text
        assert any('-2.35e-4 m' in e.text and e.kind == 'formula' for e in parsed.elements)


@pytest.mark.parametrize('profile', ['v2', 'v3'])
def test_zero_width_accent_is_preserved_while_invalid_geometry_is_skipped(tmp_path, monkeypatch, profile):
    monkeypatch.setenv(PROFILE, profile)
    source = make_pdf(tmp_path/'hat.pdf', [[(40, 420, 'x is the estimated receiver position.')]])
    load = Page.parse_objects

    def objects(page):
        data = load(page)
        x = data['char'][0]
        accent = {**x, 'x0': x['x1'], 'text': '\u0302', 'width': 0}
        malformed = {k: v for k, v in x.items() if k != 'fontname'}
        data['char'][1:1] = [accent, {**accent, 'text': 'Z'}, {'object_type': 'char', 'text': 'bad'}, malformed]
        return data

    monkeypatch.setattr(Page, 'parse_objects', objects)
    parsed = _parse_pdf(source, 1)
    assert 'x\u0302' in parsed.pages[0].raw_text and 'Z' not in parsed.pages[0].raw_text
    assert '\u0302' in parsed.chunks[0].text
    assert any('malformed' in warning for warning in parsed.warnings)


@pytest.mark.parametrize('profile', ['v2', 'v3'])
def test_edge_clipping_marks_risky_quantities(tmp_path, monkeypatch, profile):
    monkeypatch.setenv(PROFILE, profile)
    source = make_pdf(tmp_path/'bias.pdf', [[(-4, 420, '-3.8 mm systematic bias for the clock correction.')]])
    parsed = _parse_pdf(source, 1)
    assert '3.8 mm' in parsed.chunks[0].text
    assert 'clipped_quantity_unverified' in parsed.chunks[0].quality_flags


@pytest.mark.parametrize('profile', ['v2', 'v3'])
def test_old_pdf_remains_readable_and_new_extraction_is_shared(repository, tmp_path, monkeypatch, profile):
    monkeypatch.setenv(PROFILE, profile)
    pdf = make_pdf(tmp_path/'reuse.pdf', [[(40, 575, 'Shared PDF observations for ambiguity fixing.')]])
    data = pdf.read_bytes()
    sha = hashlib.sha256(data).hexdigest()
    current = parser_cache_descriptor('pdfplumber', 'application/pdf', max_pages=1)
    old = {**current, 'config': {**current['config'], 'page_coordinate_version': 'pdfplumber-media-2'}}
    assert all(a != b for a, b in zip(processing_keys(sha, current), processing_keys(sha, old)))
    first = None
    for label, desc, expected in [('old', old, False), ('new', current, False), ('shared', current, True)]:
        base = repository.create_base(label)
        upload = repository.register_upload(base['id'], sha, len(data), 'application/pdf',
                                            f'blobs/{sha}.pdf', f'{label}.pdf', 'pdfplumber')
        job = repository.claim_job('worker')
        reused = repository.reuse_parsed_job(job['id'], 'worker', desc)
        assert bool(reused) is expected
        if not reused:
            parsed = _parse_pdf(pdf, 1).model_dump(mode='json')
            parsed['parser']['config']['page_coordinate_version'] = desc['config']['page_coordinate_version']
            assert repository.publish_job(job['id'], 'worker', parsed, cache_descriptor=desc)
        doc = upload['document']['id']
        if first is None:
            first = (doc, repository.list_chunks(doc)['items'][0])
        assert repository.list_chunks(first[0])['items'][0] == first[1]
    with repository.sessions() as session:
        assert session.scalar(text("SELECT count(*) FROM knowledge_chunks WHERE text != ''")) == 2
    # The same document can upgrade its active parser without moving old citations.
    doc_id, old_chunk = first
    chat = KnowledgeChatRepository(repository.sessions)
    base_id = repository.get_document(doc_id)['base_id']
    cid = chat.create_conversation(base_id=base_id, document_ids=[doc_id])['id']
    run, _, snapshot = chat.claim_turn(cid, 'ambiguity?', 'before-upgrade', 60)
    trace(chat, run, snapshot)
    result = chat.complete_turn(run.id, answer='Evidence [S1].', source_ids=['S1'], timings={})
    repository.queue_reparse(doc_id, 'pdfplumber', 'upgrade')
    job = repository.claim_job('worker')
    assert repository.publish_job(job['id'], 'worker', _parse_pdf(pdf, 1).model_dump(mode='json'),
                                  cache_descriptor=current)
    assert repository.list_chunks(doc_id)['items'][0]['id'] != old_chunk['id']
    citation = chat.get_citation(cid, result['assistant_message']['id'], 'S1')
    assert citation['available'] and citation['chunk_id'] == old_chunk['id']
    assert citation['evidence_text'] == old_chunk['text']
