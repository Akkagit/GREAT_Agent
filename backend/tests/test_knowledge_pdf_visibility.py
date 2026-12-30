"""Regression cases for the visible PDF extraction and cache boundary."""

from types import SimpleNamespace

import pytest
from pdfplumber.page import Page

from great_agent.db.knowledge_artifacts import processing_keys
from great_agent.knowledge.parser_adapters import parser_cache_descriptor
from great_agent.knowledge.parsers import _box, _parse_pdf
from test_knowledge_parsing import make_pdf


@pytest.mark.parametrize(
    ("box", "expected"),
    [
        ((25, -45, 245, 65), (0, 0, 200, 100)),
        ((31, -42, 51, -32), (1, 0, 21, 8)),
        ((226, 53, 254, 71), (196, 93, 200, 100)),
        ((0, 0, 30, 10), None),
        ((230, 0, 300, 10), None),
        ((60, -80, 90, -42), None),
        ((60, 61, 90, 80), None),
        ((60, 20, 59, 40), None),
        ((60, 20, 90, 19), None),
        ((60, 20, 60, 40), None),
        ((60, 20, 90, 20), None),
        ((float("nan"), 20, 90, 40), None),
        ((60, 20, 90, float("inf")), None),
    ],
)
def test_box_intersection_in_shifted_page_coordinates(box, expected):
    page = SimpleNamespace(bbox=(30, -40, 230, 60))
    assert _box(box, page) == expected


def test_page_filters_before_excerpt_formula_and_table_extraction(tmp_path):
    source = make_pdf(tmp_path / "visible.pdf", [[
        (40, 830, "1 OffPageHeading"),
        (-190, 750, "OffPageLeft"),
        (40, 750, "Visible satellite observation on this page."),
        (610, 750, "OffPageRight"),
        (45, 645, "Signal"), (155, 645, "Value"),
        (45, 625, "GPS"), (155, 625, "12"),
        (45, 605, "BDS"), (155, 605, "15"),
        (330, 500, "x = y + z"), (575, 500, "(7)"),
        (40, -20, "OffPageBottom"), (575, -20, "(8)"),
    ]], grid=True)
    doc = _parse_pdf(source, max_pages=1)
    assert "OffPage" not in doc.model_dump_json()
    assert "Visible satellite" in doc.pages[0].raw_text
    assert "(8)" not in doc.pages[0].raw_text
    assert [r["equation_number"] for r in doc.metadata["equation_regions"]] == ["7"]
    assert all(item.section is None for item in doc.elements)
    assert [e.structure["rows"] for e in doc.elements if e.kind == "table"] == [
        [["Signal", "Value"], ["GPS", "12"], ["BDS", "15"]]
    ]
    assert any(c.kind == "formula" for c in doc.chunks)


def test_excludes_off_page_grid_and_preserves_partially_visible_word(tmp_path):
    source = make_pdf(tmp_path / "outside-grid.pdf", [[
        (-5, 350, "Western satellite observations remain on the page."),
        (50, 625, "Hidden table row"),
    ]], grid=True)
    # Move the entire grid (y=600..660) above the page without shifting xref offsets.
    source.write_bytes(source.read_bytes().replace(
        b"/MediaBox [0 0 600 800]", b"/MediaBox [0 0 600 500]"
    ))
    doc = _parse_pdf(source, max_pages=1)
    assert doc.pages[0].raw_text.startswith("Western")
    assert "Hidden table row" not in doc.model_dump_json()
    assert [e.kind for e in doc.elements] == ["paragraph"]
    assert doc.elements[0].locations[0].bbox[0] == 0
    assert not any("table extraction" in warning for warning in doc.warnings)


def test_image_clipping_and_empty_page_roles(monkeypatch, tmp_path):
    source = make_pdf(tmp_path / "images.pdf", [
        [(40, 750, "A complete page of original source material.")],
        [(40, 820, "Hidden title")],
        [],
    ])
    original = Page.parse_objects

    def objects_with_images(page):
        objects = original(page)
        if page.page_number == 2:
            boxes = [(40, -30, 200, -10), (1, 0, 1, 50), (18, 20, 50, 20),
                     (9, 3, 4, 50), (3, 5, float("inf"), 100)]
        else:
            boxes = [(580, 760, 660, 850)]
        objects["image"] = [
            dict(object_type="image", x0=x0, top=y0, x1=x1, bottom=y1)
            for x0, y0, x1, y1 in boxes
        ]
        return objects

    monkeypatch.setattr(Page, "parse_objects", objects_with_images)
    doc = _parse_pdf(source, max_pages=3)
    assert [page.role for page in doc.pages] == ["content", "empty", "image_only"]
    assert not doc.pages[1].raw_text
    assert [(e.locations[0].page_index, e.locations[0].bbox) for e in doc.elements
            if e.kind == "picture"] == [(0, (580, 760, 600, 800)), (2, (580, 760, 600, 800))]


def test_pdf_visibility_invalidates_only_the_pdfplumber_cache(tmp_path):
    source = make_pdf(tmp_path / "cache.pdf", [[(40, 750, "A scientific paper with visible text.")]])
    current = parser_cache_descriptor("pdfplumber", "application/pdf", max_pages=1)
    config = current["config"]
    assert config["page_coordinate_version"] == _parse_pdf(source, 1).parser.config["page_coordinate_version"]
    old = {**current, "config": {**config, "page_coordinate_version": "pdfplumber-media-1"}}
    assert processing_keys("same-blob", old)[0] != processing_keys("same-blob", current)[0]
    for name, kind in [("docling", "application/pdf"), ("pdfplumber", "text/plain")]:
        descriptor = parser_cache_descriptor(name, kind, max_pages=1)
        assert "page_coordinate_version" not in descriptor["config"]
