"""PDF evidence windows. Offsets always index the stored parent in Unicode code points."""

from __future__ import annotations

import re
from bisect import bisect_right
from collections.abc import Iterator

from .types import Chunk, Element

STRUCTURED_CHUNKER_VERSION = "pdf-evidence-3"

_CAPTION = re.compile(
    r"^(?:表格?|附表|续表|table|tab\.|图|fig(?:ure)?\.?)\s*(?:[A-Z]?\d|[IVXLCDM]+\b)",
    re.I,
)
_TABLE = re.compile(
    r"^(?:表格?|附表|续表|table|tab\.)\s*(?:[A-Z]?\d|[IVXLCDM]+\b)", re.I
)
_DEFINITION = re.compile(
    r"^(?:式中|其中|上式中|这里|注[：:]|(?:where|here|note|with|let|denoting)\b)", re.I
)
_END = re.compile(r"[。！？!?]+[”’」】）]*|[.][\"’”)]*(?=\s|$)")
_ABBREVIATION = re.compile(
    r"(?:\b(?:figs?|eqs?|tab|dr|mr|vs|al|no|approx)|\be\.g|\bi\.e)\.$", re.I
)
_FORMULA_LEAD = re.compile(
    r"(?:[：:=]|如下[。.]?|为|可表示为|计算公式|as follows[.]?|given by|expressed as|defined as)$",
    re.I,
)


def _sentences(text: str) -> Iterator[tuple[int, int]]:
    """Keep decimals, figure numbers and wrapped lines together."""
    start = 0
    for match in _END.finditer(text):
        end = match.end()
        if match[0] == "." and _ABBREVIATION.search(text[max(start, end - 12) : end]):
            continue
        yield start, end
        start = end
    if start < len(text):
        yield start, len(text)


def evidence_spans(text: str, kind: str = "text") -> list[dict]:
    """Compute short views on demand, with no new postings or duplicate vectors."""
    result = []

    def add(start, end, role):
        while start < end and text[start].isspace():
            start += 1
        while start < end and text[end - 1].isspace():
            end -= 1
        if start < end:
            result.append({"start": start, "end": end, "kind": role})

    if kind == "table":
        header = True
        for line in re.finditer(r"[^\r\n]+", text):
            body = line[0].strip()
            if not body:
                continue
            if "|" not in body and _TABLE.match(body):
                role = "caption"
            elif "|" not in body and _DEFINITION.match(body):
                role = "definition"
            else:
                role = "table_header" if header else "table_row"
                header = False
            add(*line.span(), role)
    elif kind == "formula":
        for block in re.finditer(r"[^\n]+(?:\n[^\n]+)*", text):
            body = block[0].strip()
            role = "definition" if _DEFINITION.match(body) else "formula"
            if _FORMULA_LEAD.search(body) and not re.search(r"[=∑√∫]", body):
                role = "caption"
            add(*block.span(), role)
    elif kind == "code":
        add(0, len(text), "code")
    else:
        for start, end in _sentences(text):
            body = text[start:end].lstrip()
            role = (
                "caption"
                if _CAPTION.match(body)
                else "definition"
                if _DEFINITION.match(body)
                else "sentence"
            )
            add(start, end, role)
    return result


def _rows(element: Element) -> list[str]:
    """Respect native cell addresses. Never infer a grid from arbitrary spaces."""
    data = element.structure or {}
    rows = data.get("rows")
    if not isinstance(rows, list) or not rows:
        cells = data.get("table_cells")
        h, w = data.get("num_rows"), data.get("num_cols")
        if not (
            isinstance(cells, list)
            and cells
            and type(h) is int
            and type(w) is int
            and h > 0
            and w > 0
            and h * w <= 100_000
        ):
            return []
        rows = [[None] * w for _ in range(h)]
        for cell in cells:
            if not isinstance(cell, dict):
                return []
            i, j = cell.get("start_row_offset_idx"), cell.get("start_col_offset_idx")
            if not (type(i) is int and type(j) is int and 0 <= i < h and 0 <= j < w):
                return []
            if rows[i][j] is not None:
                return []
            rows[i][j] = cell.get("text", "")
    if not all(isinstance(row, list) and row for row in rows):
        return []
    # A continued line inside one cell must not be interpreted as another row.
    return [
        " | ".join(" ".join(str(v).split()) if v is not None else "" for v in row)
        for row in rows
    ]


def _budget(text: str) -> int:
    return sum(4 if "\u2e80" <= char <= "\u9fff" else 1 for char in text)


def _units(text: str, limit: int) -> Iterator[tuple[int, int, int]]:
    """Split only oversized sentences at word boundaries, then at code points."""
    for start, end in _sentences(text):
        cost = _budget(text[start:end])
        if cost <= limit:
            yield start, end, cost
            continue
        i = start
        while i < end:
            j, space, used = i, i, 0
            while j < end and used < limit:
                weight = 4 if "\u2e80" <= text[j] <= "\u9fff" else 1
                if used + weight > limit:
                    break
                used += weight
                if text[j].isspace():
                    space = j + 1
                j += 1
            if j < end and space > i + (j - i) // 2:
                j = space
                used = _budget(text[i:j])
            yield i, j, used
            i = j


def _windows(text: str, limit: int, overlap: int) -> Iterator[tuple[int, int]]:
    start = used = 0
    previous = None
    for a, b, cost in _units(text, limit):
        if used and used + cost > limit:
            yield start, a
            start, used = a, 0
            if previous and previous[2] <= min(overlap, limit - cost):
                start, used = previous[0], previous[2]
        previous = a, b, cost
        used += cost
    if used:
        yield start, len(text)


def _adjacent(a: Element, b: Element) -> bool:
    return (
        a.section == b.section
        and 0 <= b.locations[0].page_index - a.locations[-1].page_index <= 1
    )


def _bind(elements: list[Element], index: int, context: int) -> tuple[int, int]:
    """Only pair explicit captions/definitions with immediate neighbours."""
    element = elements[index]
    lo = hi = index
    if index:
        prev = elements[index - 1]
        v = prev.text.strip()
        if _adjacent(prev, element) and _budget(v) <= context:
            if (
                element.kind == "table"
                and prev.kind in ("caption", "paragraph", "heading")
                and _TABLE.match(v)
            ):
                lo -= 1
            elif (
                element.kind == "formula"
                and prev.kind in ("paragraph", "caption")
                and _FORMULA_LEAD.search(v)
            ):
                lo -= 1
    if index + 1 < len(elements):
        nxt = elements[index + 1]
        v = nxt.text.strip()
        if _adjacent(element, nxt) and _budget(v) <= context:
            if (
                element.kind == "formula"
                and nxt.kind in ("caption", "paragraph")
                and (
                    _DEFINITION.match(v)
                    or re.fullmatch(r"[（(]\d+(?:[.-]\d+)*[)）]", v)
                )
            ):
                hi += 1
            elif element.kind == "table" and (
                nxt.kind == "footnote"
                or (nxt.kind == "caption" and lo == index and _TABLE.match(v))
                or (
                    nxt.kind == "paragraph"
                    and re.match(r"^(?:注[：:]|notes?\s*[:.])", v, re.I)
                )
            ):
                hi += 1
    return lo, hi


def chunk_pdf_elements(
    elements: list[Element], target=700, overlap_limit=100
) -> list[Chunk]:
    """Produce a single indexed parent per window plus source maps on its elements.

    An element may span more than one parent. Its chunk_spans are local to this
    parsed version, before publication assigns database IDs. Grid views refer
    to source row numbers, not to offsets into a flattened Docling string.
    """
    if target < 1 or overlap_limit < 0:
        raise ValueError("invalid PDF chunk budget")
    limit, overlap = 4 * target, 4 * overlap_limit
    chunks = []
    for element in elements:
        if element.structure and "table_cells" not in element.structure:
            element.structure.pop("chunk_spans", None)

    def emit(kind, pieces):
        owners, segments, seen, locations, size = {}, [], set(), [], 0
        for owner, value, source in pieces:
            if not value.strip():
                continue
            if segments:
                size += 2
            segments.append(value)
            owners[owner.id] = owner
            if owner.structure is None:
                owner.structure = {}
            # Native Docling structures are preserved byte-for-byte. Their
            # cells already carry row/column indexes and element provenance.
            if "table_cells" not in owner.structure:
                owner.structure.setdefault("chunk_spans", []).append(
                    {
                        "ordinal": len(chunks),
                        "start": size,
                        "end": size + len(value),
                        **source,
                    }
                )
            size += len(value)
            for loc in owner.locations:
                key = (loc.page_index, loc.page_label, loc.bbox)
                if key not in seen:
                    seen.add(key)
                    locations.append(loc)
        if not segments:
            return
        body = "\n\n".join(segments)
        flags = {f for e in owners.values() for f in e.quality_flags}
        if kind != "text" and _budget(body) > limit:
            flags.add("oversized_atomic_block")
        chunks.append(
            Chunk(
                ordinal=len(chunks),
                kind=kind,
                text=body,
                section=next(iter(owners.values())).section,
                locations=locations,
                element_ids=list(owners),
                quality_flags=sorted(flags),
            )
        )

    def literal(e, a=0, b=None):
        body = e.text[a:b]
        start = a + len(body) - len(body.lstrip())
        body = body.strip()
        return e, body, {"source_start": start, "source_end": start + len(body)}

    pending = []

    def flush():
        if not pending:
            return
        # A sentence can continue across a page boundary. Locate sentence ends
        # after joining contiguous paragraphs, before applying the size budget.
        text = "\n\n".join(e.text for e in pending)
        starts, ends, offset = [], [], 0
        for e in pending:
            starts.append(offset)
            ends.append(offset + len(e.text))
            offset = ends[-1] + 2
        for a, b in _windows(text, limit, overlap):
            pieces = []
            for j in range(bisect_right(ends, a), len(pending)):
                if starts[j] >= b:
                    break
                pieces.append(literal(pending[j], max(0, a - starts[j]), b - starts[j]))
            emit("text", pieces)
        pending.clear()

    def atomic(index, lo, hi):
        e = elements[index]
        before = [literal(elements[lo])] if lo < index else []
        after = [literal(elements[hi])] if hi > index else []
        rows = _rows(e) if e.kind == "table" else []
        if not rows:
            emit(e.kind, before + [literal(e)] + after)
            return
        # Keep all header levels together when the native parser declares them.
        data = e.structure or {}
        header = data.get("header_rows", 1)
        if type(header) is not int:
            header = 1
        for cell in data.get("table_cells") or []:
            if isinstance(cell, dict) and cell.get("column_header") is True:
                last = cell.get("end_row_offset_idx")
                if type(last) is int:
                    header = max(last, header)
        header = min(max(0, header), len(rows))
        fixed = _budget("\n".join(rows[:header])) + sum(
            _budget(p[1]) + 2 for p in before + after
        )
        a = header
        while True:
            b, size = a, fixed
            while b < len(rows):
                cost = _budget(rows[b]) + 1
                if b > a and size + cost > limit:
                    break
                size += cost
                b += 1
            body = "\n".join(rows[:header] + rows[a:b])
            mapping = {"header_rows": header, "row_start": a, "row_end": b}
            emit("table", before + [(e, body, mapping)] + after)
            if b == len(rows):
                break
            a = b

    # Reserve linked context first so it cannot become a duplicate text hit.
    links, claimed = {}, set()
    for index, e in enumerate(elements):
        if e.kind in {"table", "formula", "code"}:
            lo, hi = _bind(elements, index, max(4 * 160, overlap))
            if lo in claimed:
                lo = index
            if hi in claimed:
                hi = index
            links[index] = (lo, hi)
            claimed.update(range(lo, hi + 1))
    for index, e in enumerate(elements):
        if index in links:
            flush()
            atomic(index, *links[index])
        elif index in claimed or e.kind == "picture" or not e.text.strip():
            continue
        elif e.kind == "heading":
            flush()
        else:
            if pending and not _adjacent(pending[-1], e):
                flush()
            pending.append(e)
    flush()
    return chunks
