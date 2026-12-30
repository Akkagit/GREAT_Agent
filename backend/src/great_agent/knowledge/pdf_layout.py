"""Geometry-first PDF line ordering, without a learned layout dependency."""

from __future__ import annotations

import re
from collections import Counter
from statistics import median

PDF_LAYOUT_VERSION = "glyph-bands-1"
_CAPTION = re.compile(r"^(?:table|fig(?:ure)?\.?|[表图])\s*(?:\d+|[IVX]+\b)", re.I)
_TABLE = re.compile(r"^(?:table|表)\s*(?:\d+|[IVX]+\b)", re.I)
_NUMBER = re.compile(r"^\d{1,2}(?:\.\d{1,2}){0,4}[.)]?\s+\D")
_SUP = str.maketrans("0123456789+-−", "⁰¹²³⁴⁵⁶⁷⁸⁹⁺⁻⁻")
# Adobe Symbol glyphs in older embedded fonts. Do not rewrite other symbol fonts.
_SYMBOL = str.maketrans("\uf0b4\uf02d\uf057\uf03d\uf06d\uf061", "×−Ω=μα")
_WIDTH = {v: v - 0xfee0 for v in range(0xff01, 0xff5f)}
_WIDTH.update({0xe5e5: " ", 0xe5d2: "", 0xe5cf: ""})


def _bounds(chars):
    return (min(c["x0"] for c in chars), min(c["top"] for c in chars),
            max(c["x1"] for c in chars), max(c["bottom"] for c in chars))


def _lines(chars, em):
    """Group by vertical centres (including short OCR punctuation), then strictly x."""
    lines = []
    for c in sorted(chars, key=lambda c: c["top"] + c["bottom"]):
        centre = (c["top"] + c["bottom"]) / 2
        if not lines or centre - start > .62 * em:
            start = centre
            lines.append([])
        lines[-1].append(c)
    for line in lines:
        line.sort(key=lambda c: c["x0"])
    return lines


def _text(line, em):
    result = []
    base = None
    prev = None
    for c in line:
        s = c["text"].translate(_WIDTH)
        if not s:
            continue
        if "Symbol" in c.get("fontname", ""):
            s = s.translate(_SYMBOL)
        if prev:
            gap = c["x0"] - prev["x1"]
            if gap > max(.65, .135 * em):
                # Variable character boxes in OCR often leave a small gap inside decimals.
                pair = result[-1][-1] + s[0]
                if not (gap < .38 * em and (re.fullmatch(r"[\d.][\d.%]", pair)
                                             or (ord(pair[0]) > 0x3000 and ord(pair[1]) > 0x3000))):
                    result.append(" ")
        if (base and prev and prev["text"].strip() and gap < .24 * em
                and (base["text"].isdigit() or base["text"] in {"m", "s", "x", "y"})
                and c["size"] < .86 * base["size"] and
                base["bottom"] - c["bottom"] > .30 * base["size"]
                and re.fullmatch(r"[\d+\-−]+", s)):
            s = s.translate(_SUP)
        elif c["size"] >= em * .75:
            base = c
        result.append(s)
        prev = c
    return "".join(result).strip()


def _in_box(c, box):
    return (box[0] <= (c["x0"] + c["x1"]) / 2 < box[2] and
            box[1] <= (c["top"] + c["bottom"]) / 2 < box[3])


def _table(rows, box, source):
    return ("table", "\n".join(" | ".join(row) for row in rows), box,
            {"rows": rows, "source": source})


def _grid(table):
    """Retain native cells. Recover raised digits before flattening the baseline."""
    rows = [[cell or "" for cell in row] for row in table.extract()]
    glyphs = [c for c in table.page.chars if c["text"].strip() and _in_box(c, table.bbox)]
    for row, native in zip(rows, table.rows):
        if not any(re.search(r"\d", x) for x in row):
            continue
        band = [g for g in glyphs if _in_box(g, native.bbox)]
        for i, box in enumerate(native.cells):
            if box is None or not re.search(r"\d", row[i]):
                continue
            cell = [g for g in band if _in_box(g, box)]
            if len(cell) < 2:
                continue
            size = max(g["size"] for g in cell)
            if not any(g["size"] < size * .86 or "Symbol" in g["fontname"] for g in cell):
                continue
            lines = _lines(cell, size)
            revised = "\n".join(_text(line, size) for line in lines)
            if any(ch in revised for ch in "⁰¹²³⁴⁵⁶⁷⁸⁹×Ωα"):
                row[i] = revised
    return _table(rows, table.bbox, "pdfplumber.find_tables")


def _starts(line, em):
    return [line[0]["x0"], *(b["x0"] for a, b in zip(line, line[1:])
                              if b["x0"] - a["x1"] >= .50 * em)]


def _aligned_tables(lines, em):
    """Recover borderless grids only under an explicit caption with repeated stops."""
    result = []
    for index, caption in enumerate(lines):
        if not caption or not _TABLE.match(_text(caption[:14], em)):
            continue
        band = []
        last = caption[0]["top"]
        for line in lines[index + 1:index + 70]:
            if not line or line[0]["top"] - last > 2.95 * em:
                break
            last = line[0]["top"]
            band.append(line)
        starts = [_starts(line, em) for line in band]
        counts = Counter(round(x / 3) for xs in starts if len(xs) >= 3 for x in xs)
        stops = sorted(x * 3 for x, count in counts.items() if count >= 3)
        if not 3 <= len(stops) <= 14 or min(b-a for a, b in zip(stops, stops[1:])) < em * 2:
            continue
        # Support a caption to the left of the table (often wrapped to two lines).
        if not any(sum(any(abs(x-stop) < 2 for x in xs) for stop in stops) >= 3
                   for xs in starts[:2]):
            continue
        rows, used = [], []
        for line, xs in zip(band, starts):
            if ((len(line) > 35 and len(xs) < 2 and line[0]["x0"] < stops[0] + em)
                    or (len(used) >= 3 and line[0]["top"]-used[-1][0]["top"] > 2.8 * em)):
                break
            cells = [[] for _ in stops]
            j = -1
            for glyph in line:
                if glyph["x0"] in xs:
                    j = sum(x <= glyph["x0"] + 2 for x in stops) - 1
                if j >= 0:
                    cells[j].append(glyph)
            if not any(cells) or (used and len(cells[0]) > 40):
                continue
            row = [_text(cell, em) for cell in cells]
            if rows and not row[0] and not all(row[1:]):
                rows[-1] = [(a + "\n" + b).strip() for a, b in zip(rows[-1], row)]
            else:
                rows.append(row)
            used.append(line)
        if len(rows) < 3 or sum(sum(bool(v) for v in r) >= 3 for r in rows) < 3:
            continue
        chars = [c for line in used for c in line if c["x0"] >= stops[0]-2]
        for line in used:
            line[:] = [c for c in line if c["x0"] < stops[0]-2]
        result.append(_table(rows, _bounds(chars), "aligned_columns"))
    return result


def _gutter(lines, mid, width, em):
    # A persistent gap between runs of prose is stronger than any one large gap.
    votes = Counter()
    for line in lines:
        if len(line) < 16 or len(_starts(line, em)) > 3:
            continue
        for i, (a, b) in enumerate(zip(line, line[1:])):
            if i < 6 or len(line)-i < 8 or b["x0"] - a["x1"] < max(6, .83 * em):
                continue
            left, right = a["x1"], b["x0"]
            if left < mid + width * .15 and right > mid - width * .15:
                x = min(right-3, max(left+3, mid))
                votes[round(x / 4)] += 1
    if not votes:
        return None
    x, count = votes.most_common(1)[0]
    return x * 4 if count >= 3 else None


def _zones(lines, tables, page, em):
    """Flush both columns at spanning lines and tables, in physical page order."""
    split = _gutter(lines, page.bbox[0]+page.width/2, page.width, em)
    entries = [(line[0]["top"], line, None) for line in lines]
    entries += [(t[2][1], None, t) for t in tables]
    entries.sort(key=lambda x: x[0])
    result, band = [], []

    def flush():
        if not band:
            return
        if sum(bool(a and b) for a, b in band) >= 3:
            for col in (0, 1):
                result.append([row[col] for row in band if row[col]])
        else:
            result.append([a+b for a, b in band])
        band.clear()

    for top, line, table in entries:
        if table:
            flush()
            result.append(table)
            continue
        margin = min(top-page.bbox[1], page.bbox[3]-top)
        edge = (margin < page.height * .065 and line[0]["size"] < .94 * em
                or margin < page.height * .12 and len(line) < 8)
        if split is not None and not edge:
            left = [g for g in line if g["x0"] < split]
            right = line[len(left):]
            if not left or not right or right[0]["x0"]-left[-1]["x1"] >= .65 * em:
                band.append((left, right))
                continue
        # Lines crossing the gutter delimit a column run. Keep consecutive
        # full-width lines in the same flow for paragraph recovery.
        end_of_band = bool(band)
        flush()
        if not result or isinstance(result[-1], tuple) or end_of_band:
            result.append([])
        result[-1].append(line)
    flush()
    return result, split


def _kind(line, text, em, formula):
    if _CAPTION.match(text) and not re.match(r"^(?:Table|Figure)\s*\d+\s+[a-z]", text):
        return "caption"
    if formula(text) or (re.search(r"\(\d{1,3}\)$", text) and
                         re.search(r"[\u2200-\u22ffα-ω]|cid:\d+", text)):
        return "formula"
    if len(_starts(line, em)) >= 3:
        return "paragraph"
    bold = all("bold" in c["fontname"].lower() for c in line)
    prominent = median(c["size"] for c in line) > em * 1.10
    if (0 < len(text) < 110 and not text.endswith((".", "。", ",", "，", ";", "；"))
            and (bold or (prominent and _NUMBER.match(text))
                 or re.match(r"^\d{1,2}(?:\.\d{1,2})+\.?\s+[A-Z\u3400-\u9fff]", text))):
        return "heading"
    return "paragraph"


def _duplicate_layer(page):
    """Some PDFs print a second text layer through a CID form over the final text."""
    cid = [g for g in page.chars if g["fontname"].startswith("CIDFont+")]
    if len(cid) < 100 or len(page.chars) - len(cid) < 100:
        return False
    def samples(glyphs):
        text = "".join(g["text"] for g in glyphs if g["text"].isalnum())
        return {text[i:i+16] for i in range(0, len(text)-15)}
    form = samples(cid)
    other = samples(g for g in page.chars if not g["fontname"].startswith("CIDFont+"))
    if len(form) < 80 or len(form & other) < .5 * len(form):
        return False
    # Avoid suppressing parallel copies in spatially distinct parts of a page.
    area = _bounds(cid)
    in_form = sum(_in_box(c, area) for c in page.chars if not c["fontname"].startswith("CIDFont+"))
    return in_form > .4 * len(cid)


def layout_page(page, formula, clip):
    """Emit one version of each passage, with per-line source boxes in page points."""
    tables = page.find_tables()
    words = page.extract_words(x_tolerance=1.5, return_chars=True, expand_ligatures=False)
    if len(words) > 100000:
        raise ValueError("page word count exceeds extraction size limit")
    duplicate = _duplicate_layer(page)
    glyphs = [c for word in words for c in word["chars"]
              if not (duplicate and c["fontname"].startswith("CIDFont+"))
              and not any(_in_box(c, t.bbox) for t in tables)]
    em = max(4., median(c["size"] for c in glyphs)) if glyphs else 10.
    lines = _lines(glyphs, em)
    grids = [_grid(t) for t in tables]
    grids.extend(_aligned_tables(lines, em))
    lines = [line for line in lines if line]
    zones, split = _zones(lines, grids, page, em)
    blocks = []
    for zone in zones:
        if isinstance(zone, tuple):
            blocks.append(zone)
            continue
        prev = None
        for line in zone:
            text = _text(line, em)
            if not text:
                continue
            box = _bounds(line)
            kind = _kind(line, text, em, formula)
            line_box = clip(box, page)
            if not line_box:
                continue
            line_box = list(line_box)
            if (prev and kind == "paragraph" and blocks[-1][0] == kind
                    and box[1] - prev[3] <= max(8, em * 1.05) and len(blocks[-1][1]) < 3200):
                _, old, b, structure = blocks[-1]
                structure["line_boxes"].append(line_box)
                bounds = (min(box[0], b[0]), min(box[1], b[1]), max(box[2], b[2]), max(box[3], b[3]))
                blocks[-1] = (kind, old+"\n"+text, bounds, structure)
            else:
                blocks.append((kind, text, box, {"bbox_source": "pdfplumber.extract_words",
                    "bbox_kind": "word_union", "line_boxes": [line_box]}))
            prev = box
    return blocks, split, duplicate
