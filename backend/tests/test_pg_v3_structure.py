"""Provenance and analyzer compatibility on synthetic, independent examples."""

from great_agent.knowledge.structured_chunks import chunk_pdf_elements, evidence_spans
from great_agent.knowledge.types import Element, Location
from great_agent.pg.lexical_terms import analyze, analyze_v2


def element(k, text, kind="paragraph", page=0, **kwargs):
    return Element(
        id=f"e{k}",
        kind=kind,
        text=text,
        locations=[Location(page_index=page, page_label=str(page + 1))],
        **kwargs,
    )


def test_continued_definition_retains_offsets_and_pages():
    source = [
        element(0, "An earlier complete sentence. The limit for"),
        element(1, "wind speed is 1.25 m/s. Next.", page=1),
    ]
    chunks = chunk_pdf_elements(source, target=13, overlap_limit=0)
    assert len(chunks) == 2
    passage = chunks[1]
    assert "limit for\n\nwind speed" in passage.text
    assert passage.element_ids == ["e0", "e1"]
    assert [x.page_index for x in passage.locations] == [0, 1]
    for e in source:
        for span in e.structure["chunk_spans"]:
            raw = e.text[span["source_start"] : span["source_end"]]
            assert chunks[span["ordinal"]].text[span["start"] : span["end"]] == raw
    segments = evidence_spans(passage.text)
    assert passage.text[segments[0]["start"] : segments[0]["end"]].endswith("1.25 m/s.")
    assert chunks == chunk_pdf_elements(source, target=13, overlap_limit=0)


def test_long_grid_header_and_row_ranges_without_repeating_caption_hits():
    rows = [["Species", "Weight\n(kg)"]] + [[f"fish{i}", str(i)] for i in range(11)]
    caption = element(0, "Table 17. Results", "caption")
    grid = element(1, "native grid", "table", structure={"rows": rows})
    chunks = chunk_pdf_elements([caption, grid], target=19)
    assert len(chunks) > 1
    consumed = []
    for c, span in zip(chunks, grid.structure["chunk_spans"], strict=True):
        assert c.kind == "table" and c.element_ids == ["e0", "e1"]
        assert c.text.count("Table 17.") == c.text.count("Species | Weight (kg)") == 1
        spans = evidence_spans(c.text, c.kind)
        assert [s["kind"] for s in spans[:2]] == ["caption", "table_header"]
        assert all(s["kind"] == "table_row" for s in spans[2:])
        consumed.extend(range(span["row_start"], span["row_end"]))
    assert consumed == list(range(1, 12))


def test_docling_table_uses_cell_address_and_preserves_native_data():
    data = {
        "num_rows": 2,
        "num_cols": 2,
        "table_cells": [
            {"start_row_offset_idx": row, "start_col_offset_idx": column, "text": text}
            for row, column, text in [
                (1, 1, "88"),
                (0, 0, "Age"),
                (0, 1, "Mass"),
                (1, 0, "3"),
            ]
        ],
    }
    e = element(0, "88\nAge\nMass\n3", "table", structure=data)
    (c,) = chunk_pdf_elements([e])
    assert c.text == "Age | Mass\n3 | 88"
    assert e.structure == data and e.text == "88\nAge\nMass\n3"


def test_equation_local_definition_and_boundary():
    source = [
        element(0, "The relation is expressed as:"),
        element(1, "a = b × c (8)", "formula", quality_flags=["formula_unverified"]),
        element(2, "where b is the multiplier.", page=1),
        element(3, "New section", "heading", page=1),
        element(4, "Other text.", page=1, section="New section"),
    ]
    a, b = chunk_pdf_elements(source)
    assert a.kind == "formula" and a.element_ids == ["e0", "e1", "e2"]
    assert a.quality_flags == ["formula_unverified"]
    assert [s["kind"] for s in evidence_spans(a.text, a.kind)] == [
        "caption",
        "formula",
        "definition",
    ]
    assert b.text == "Other text."


def test_lexical_aliases_do_not_mutate_offsets_or_v2_counts():
    text = "New Sys, New Clk, thermo-\nmeter, fromABCtoXYZ, orbitH45andmore."
    length, old = analyze_v2(text, "")
    length3, terms = analyze(text, "")
    assert length3 == length
    assert "newclk" not in old and terms["newclk"] == 1
    assert terms["thermometer"] == terms["abc"] == terms["xyz"] == terms["h45"] == 1
    assert "newsy" not in terms
    assert "gps" not in analyze("AGPSSignal", "")[1]
    assert "thermometer" not in analyze("thermo-\n\nmeter", "")[1]
    assert "abc" not in analyze("xabcx", "")[1]


def test_text_spans_keep_numbers_and_figure_reference():
    body = "Fig. 9 reports 0.03.断句。还有下一条。"
    spans = evidence_spans(body)
    assert all(0 <= s["start"] < s["end"] <= len(body) for s in spans)
    assert "Fig. 9 reports 0.03" in body[spans[0]["start"] : spans[0]["end"]]
    assert evidence_spans("") == []
