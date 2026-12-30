"""Reading order and numeric layout, independent of the evaluation corpus."""
import pytest

from great_agent.knowledge.parser_adapters import parser_cache_descriptor
from great_agent.knowledge.parsers import _parse_pdf
from great_agent.knowledge.pdf_layout import _lines, _text
from test_knowledge_parsing import make_pdf


@pytest.fixture(autouse=True)
def v3_layout(monkeypatch):
    monkeypatch.setenv("GREAT_AGENT_RETRIEVAL_PROFILE", "v3")


def test_spanning_text_around_narrow_columns(tmp_path):
    rows = [(190, 760, "An extended introductory line spanning two columns.")]
    for i in range(5):
        rows.extend([(75, 700 - 16*i, f"{i} GPS observations across the entire network"),
                     (307, 700 - 16*i, f"Right side observation sequence {i}.")])
    rows.append((190, 510, "A final statement spanning the column boundary."))
    doc = _parse_pdf(make_pdf(tmp_path / "columns.pdf", [rows]), 1)
    text = "\n".join(item.text for item in doc.elements)
    assert text.index("introductory") < text.index("4 GPS") < text.index("Right side")
    assert text.index("Right side") < text.index("final statement")
    assert all(item.kind != "heading" for item in doc.elements)
    assert all(item.structure["line_boxes"] for item in doc.elements)
    assert "4 GPS" in "\n".join(c.text for c in doc.chunks)


def test_borderless_table_keeps_ids_with_their_values(tmp_path):
    rows = [(35, 735, "Table 8. Regional receiver deployment list")]
    for i, row in enumerate([("Name", "Site", "Interval"), ("P21", "North", "12.3"),
                             ("P23", "West", "34.5"), ("P27", "South", "56.7")]):
        rows.extend((x, 714 - 16*i, text) for x, text in zip((48, 270, 405), row))
    doc = _parse_pdf(make_pdf(tmp_path / "rows.pdf", [rows]), 1)
    table, = [e for e in doc.elements if e.kind == "table"]
    assert table.structure["rows"][2] == ["P23", "West", "34.5"]
    assert not any("P23" in e.text for e in doc.elements if e.kind != "table")


def test_glyph_alignment_keeps_decimal_and_exponent_distinct():
    def glyph(text, x, top, size):
        return dict(text=text, size=size, fontname="Test", x0=x, x1=x+5, top=top, bottom=top+size)

    marks = [glyph("4", 0, 40, 9), glyph(".", 6, 47, 1), glyph("3", 11, 40, 9)]
    line, = _lines(marks, 9)
    assert _text(line, 9) == "4.3"
    raised = [glyph("-", 0, 40, 10), glyph("2", 5, 40, 10),
              glyph("-", 10, 38, 6), glyph("4", 15, 38, 6)]
    line, = _lines(raised, 10)
    assert _text(line, 10) == "-2⁻⁴"


def test_layout_revision_is_part_of_the_pdf_extraction_key(tmp_path):
    path = make_pdf(tmp_path / "cache.pdf", [[(32, 712, "The result is fully described in this paragraph.")]])
    pdf = parser_cache_descriptor("pdfplumber", "application/pdf", max_pages=1)
    assert pdf["config"]["layout_version"] == _parse_pdf(path, 1).parser.config["layout_version"]
    for name, typ in [("docling", "application/pdf"), ("pdfplumber", "text/plain")]:
        assert "layout_version" not in parser_cache_descriptor(name, typ, max_pages=1)["config"]
