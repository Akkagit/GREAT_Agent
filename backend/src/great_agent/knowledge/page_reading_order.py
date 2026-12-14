"""Recover stored element order only through a complete exact page-span map."""
from __future__ import annotations

import re


def canonical_page_text(page):
    """Return one text representation and offsets into the unchanged raw page.

    Whitespace is ignored only for matching. Output always consists of original
    slices, separated by newlines. Ambiguity, missing text, structural table
    markup, or unknown element ordering leaves the entire raw text untouched.
    This proves source coverage, not the semantic accuracy of the parser's order.
    """
    raw = page['raw_text']
    fallback = {'text': raw, 'spans': [{'start': 0, 'end': len(raw)}] if raw else [],
                'reading_order': 'raw_unverified', 'quality_flags': ['reading_order_unverified']}
    elements = page.get('elements')
    if not raw.strip() or not isinstance(elements, list) or not elements:
        return fallback
    ordered = []
    for element in elements:
        identifier = element.get('source_id', '')
        # eN is the baseline parser's preserved sequence. UUIDs, lexical e10/e2
        # order and provider-specific identifiers are not an order contract.
        if not isinstance(identifier, str) or re.fullmatch(r'e[0-9]+', identifier) is None:
            return fallback
        locations = element.get('locations')
        if (not isinstance(locations, list) or not locations
                or any(not isinstance(location, dict) or location.get('page_index') != page['page_index']
                       for location in locations)):
            return fallback
        ordered.append((int(identifier[1:]), element['text']))
    if len({ordinal for ordinal, _ in ordered}) != len(ordered):
        return fallback
    lines = [''.join(char for char in line if not char.isspace())
             for _, body in sorted(ordered) for line in body.splitlines() if line.strip()]
    positions = [index for index, char in enumerate(raw) if not char.isspace()]
    normalized = ''.join(raw[index] for index in positions)
    if sum(map(len, lines)) != len(normalized):
        return fallback
    covered = bytearray(len(normalized))
    mapped = {}
    pending = sorted(range(len(lines)), key=lambda index: -len(lines[index]))
    while pending:
        unresolved = []
        for index in pending:
            line = lines[index]
            matches = []
            start = normalized.find(line)
            while start >= 0:
                end = start + len(line)
                if covered.find(b'\x01', start, end) < 0:
                    matches.append((start, end))
                    if len(matches) == 2:
                        break
                start = normalized.find(line, start + 1)
            if not matches:
                return fallback
            if len(matches) > 1:
                unresolved.append(index)
                continue
            # A short line may also occur inside a uniquely located long line.
            # Occupied ranges rule out that substring without fuzzy matching or
            # guessing between genuinely indistinguishable repeated short rows.
            start, end = matches[0]
            covered[start:end] = b'\x01' * len(line)
            mapped[index] = {'start': positions[start], 'end': positions[end - 1] + 1}
        if len(unresolved) == len(pending):
            return fallback
        pending = unresolved
    if not covered or not all(covered):
        return fallback
    spans = [mapped[index] for index in range(len(lines))]
    # Keep the byte-for-byte original whenever the mapped order is unchanged.
    if spans == sorted(spans, key=lambda span: span['start']):
        spans = [{'start': 0, 'end': len(raw)}]
        body = raw
    else:
        body = '\n'.join(raw[span['start']:span['end']] for span in spans)
    return {'text': body, 'spans': spans, 'reading_order': 'stored_elements_exact',
            'quality_flags': ['reading_order_heuristic']}
