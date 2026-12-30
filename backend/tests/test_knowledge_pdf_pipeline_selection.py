"""Exercise both PDF pipelines in one process and protect existing cache identities."""
import pytest

from great_agent.db.knowledge_artifacts import processing_keys, rechunk
from great_agent.knowledge.parser_adapters import parser_cache_descriptor
from great_agent.knowledge.parsers import normalize_docling_document, parse_document
from great_agent.knowledge.pdf_layout import PDF_LAYOUT_VERSION
from great_agent.knowledge.structured_chunks import STRUCTURED_CHUNKER_VERSION
from great_agent.knowledge.types import ParsedDocument
from test_knowledge_parsing import make_pdf


PROFILE = "GREAT_AGENT_RETRIEVAL_PROFILE"
V2_PDF = {
    "chunker_version": "paragraph-1",
    "target_estimated_tokens": 700,
    "overlap_estimated_tokens": 100,
    "bbox_coordinates": "pdf_points_top_left",
    "publisher_terms_filter_version": "last-page-title-publisher-1",
}


def _docling():
    return normalize_docling_document({
        "pages": {"1": {"page_no": 1, "size": {"width": 600, "height": 800}}},
        "texts": [
            {"label": label, "text": text, "prov": [{"page_no": 1,
             "bbox": {"l": 10, "t": top, "r": 400, "b": top + 12}}]}
            for label, text, top in [
                ("text", "A paragraph of unrelated observations. More details follow.", 30),
                ("formula", "E = m c", 50),
                ("text", "A separate paragraph after the equation.", 70),
            ]
        ],
    })


def _descriptor(name):
    return parser_cache_descriptor(name, "application/pdf", max_pages=1)


def test_pdfplumber_keeps_original_parse_by_default_and_after_opt_out(tmp_path, monkeypatch):
    source = make_pdf(tmp_path / "order.pdf", [[
        (32, 750, "2 Results"), (32, 710, "A paragraph describing the result."),
        (32, 685, "E = m c"), (55, 645, "Site"), (160, 645, "Interval"),
    ]], grid=True)
    monkeypatch.delenv(PROFILE, raising=False)
    original = parse_document(source, "application/pdf", max_pages=1)
    old_key = _descriptor("pdfplumber")
    expected = {**V2_PDF, "max_pages": 1, "page_coordinate_version": "pdfplumber-media-3",
                "equation_region_version": "numbered-formula-region-1"}
    assert original.parser.config == expected
    assert old_key["config"] == {**expected, "media_type": "application/pdf"}
    assert original.elements[0].structure["bbox_kind"] == "word_union"
    assert "table extraction" in original.warnings[-2]
    assert "formula transcription" in original.warnings[-1]

    monkeypatch.setenv(PROFILE, "v3")
    current = parse_document(source, "application/pdf", max_pages=1)
    new_key = _descriptor("pdfplumber")
    assert current.parser.config == {**expected, "chunker_version": STRUCTURED_CHUNKER_VERSION,
                                     "layout_version": PDF_LAYOUT_VERSION}
    assert new_key["config"] == {**current.parser.config, "media_type": "application/pdf"}
    assert any((e.structure or {}).get("line_boxes") for e in current.elements)
    assert any((e.structure or {}).get("chunk_spans") for e in current.elements)
    assert processing_keys("blob", old_key)[0] != processing_keys("blob", new_key)[0]

    monkeypatch.setenv(PROFILE, "v2")
    assert parse_document(source, "application/pdf", max_pages=1) == original
    assert _descriptor("pdfplumber") == old_key


def test_docling_uses_distinct_elements_and_chunking(monkeypatch):
    monkeypatch.setenv(PROFILE, "v2")
    original = _docling()
    old_key = _descriptor("docling")
    assert original.parser.config == V2_PDF
    assert old_key["config"]["chunker_version"] == "paragraph-1"
    assert "docling_element_version" not in old_key["config"]
    assert "unrelated" in next(c.text for c in original.chunks if c.kind == "formula")

    monkeypatch.setenv(PROFILE, "v3")
    current = _docling()
    new_key = _descriptor("docling")
    assert current.parser.config == {**V2_PDF, "chunker_version": STRUCTURED_CHUNKER_VERSION,
                                     "docling_element_version": "chunk-spans-1"}
    assert new_key["config"] == {**old_key["config"], **current.parser.config}
    assert "layout_version" not in new_key["config"]
    assert next(c.text for c in current.chunks if c.kind == "formula") == "E = m c"
    assert current.elements[0].structure["chunk_spans"]
    assert processing_keys("blob", old_key)[0] != processing_keys("blob", new_key)[0]
    for doc, other in [(original, new_key), (current, old_key)]:
        with pytest.raises(ValueError, match="fresh extraction"):
            rechunk(doc.model_dump(mode="json"), other["config"])


@pytest.mark.parametrize("profile", ["v2", "v3"])
def test_rechunk_uses_stored_version_and_keeps_span_ownership(monkeypatch, profile):
    monkeypatch.setenv(PROFILE, profile)
    parsed = _docling().model_dump(mode="json")
    key = _descriptor("docling")
    smaller = {**key, "config": {**key["config"], "target_estimated_tokens": 6,
                                  "overlap_estimated_tokens": 0}}
    same_extraction = processing_keys("blob", key)[0] == processing_keys("blob", smaller)[0]
    assert same_extraction == (profile == "v2")
    monkeypatch.setenv(PROFILE, "v2" if profile == "v3" else "v3")
    result = ParsedDocument.model_validate(rechunk(parsed, smaller["config"]))
    assert len(result.chunks) > len(parsed["chunks"])
    if profile == "v3":
        spans = result.elements[0].structure["chunk_spans"]
        assert len(spans) > 1
        for span in spans:
            chunk = result.chunks[span["ordinal"]]
            assert chunk.text[span["start"]:span["end"]] == (
                result.elements[0].text[span["source_start"]:span["source_end"]])
        assert len(parsed["elements"][0]["structure"]["chunk_spans"]) == 1
    else:
        assert result.elements[0].structure is None


@pytest.mark.parametrize("media_type", ["text/markdown", "text/plain"])
def test_text_pipeline_does_not_depend_on_profile(monkeypatch, tmp_path, media_type):
    source = tmp_path / "text.txt"
    source.write_text("A simple document.\n\nA second paragraph.", encoding="utf8")
    monkeypatch.setenv(PROFILE, "v2")
    original = parse_document(source, media_type)
    old_key = parser_cache_descriptor("docling", media_type, max_pages=1)
    monkeypatch.setenv(PROFILE, "v3")
    assert parse_document(source, media_type) == original
    assert parser_cache_descriptor("docling", media_type, max_pages=1) == old_key
