"""Query-local selection of complementary, verbatim evidence for compound questions."""
from __future__ import annotations

from dataclasses import dataclass
import re
import unicodedata
from collections import defaultdict

from great_agent.pg.lexical_terms import _compound_terms, concepts, normalize

# A translation is eligible only when its Chinese concept occurs in the question.
_TRANSLATIONS = {
    '单频': 'single-frequency', '双频': 'dual-frequency', '多频': 'multi-frequency',
    '收敛': 'convergence', '精度': 'accuracy', '稳定性': 'stability',
    '可用率': 'availability', '延迟': 'latency', '采样率': 'sampling rate',
}
# Dotted leaders followed by page numbers identify navigation entries.
_CONTENTS = re.compile(r'(?<![·.…．•])[·.…．•]{5,}[ \t]*\d+(?=\s|$)')
_ASK = re.compile(r'何|哪|多少|多快|多久|几[个种次秒分天家]|什么|怎[么样]|为啥|为何|'
                  r'差异|区别|对比|比较|还是|分别|各自|'
                  r'\b(?:compare|what|when|why|where|which|how|difference)\b', re.I)
_IDENTIFIER = re.compile(r'(?<![a-zA-Z0-9])[a-zA-Z][a-zA-Z0-9]*(?:[-‑–][a-zA-Z0-9]+)*')
_QUANTITY = re.compile(r'(?<![a-z\d])[-−+]?\d+(?:\.\d+)?(?:\s*/\s*\d+(?:\.\d+)?)*\s*'
                       r'(?:%|[munck]?m\b|m?s\b|min(?:utes?)?\b|h(?:ours?)?\b|hz\b|db\w*|秒|分|天|周|米|颗|个)', re.I)
_REASON = re.compile(r'原因|由于|因为|因此|无需|从而|必须|应当|不可|直到|不能|'
                     r'because|due to|essential|without|therefore|required|instead of', re.I)
_RULE = re.compile(r'定义|表示|代表|对应|一致|匹配|是指|规定|循环|选择|分别|'
                   r'\b(?:means|defined|represents|respectively|whereas|corresponds)\b', re.I)
_NUMBER = re.compile(r'(?<![A-Za-z])\d+(?:[.]\d+)?')
_UPPER = re.compile(r'最多|至多|上限|最大|不超过|不得超过|不高于|'
                    r'\b(?:at\s*most|up\s+to|upper\s*(?:bound|limit)|maximum|no more than|not exceed)', re.I)
_LOWER = re.compile(r'最少|至少|下限|最小|不低于|不少于|'
                    r'\b(?:at\s*least|lower\s*(?:bound|limit)|minimum|no less than)', re.I)
_BOUND = re.compile(_UPPER.pattern + '|' + _LOWER.pattern, re.I)
# Match a measured quantity before considering a wider sentence-level mention.
# "3 minutes to process the satellites" is not a satellite count.
_UNITS = (
    (r'几颗|多少颗|卫星数|卫星|satellites?', r'颗(?:卫星)?|卫星|satellites?'),
    (r'页|pages?', r'页|pages?'),
    (r'字节|bytes?', r'字节|[kmg]?bytes?'),
    (r'比特|位数|\bbits?', r'比特|位|bits?'),
    (r'时间|多久|秒|分钟|小时|\b(?:seconds?|minutes?|hours?|time)\b',
     r'毫秒|秒|分钟|小时|ms\b|s\b|seconds?|min(?:utes?)?|hours?'),
    (r'距离|长度|米|\b(?:distance|length|meters?|mm)\b', r'毫米|厘米|千米|米|[cmk]?m\b|meters?'),
    (r'消息|messages?', r'条(?:消息)?|messages?'),
)
_QUANTITY_TYPES = tuple((re.compile(label, re.I), re.compile(unit, re.I)) for label, unit in _UNITS)
_MEASURE = re.compile(r'\d+(?:\.\d+)?[\s\-‐‑]*')
_SENTENCE_END = re.compile(r'\n+|\.(?=\s|$)|[。；;！？!?]')
_STAT = re.compile(r'\b(?:std|rms|rmse|average|mean|median|percentile|residuals?|bias|'
                   r'standard deviation)\b|均方|均值|中位|分位|残差|偏差|标准差', re.I)


def _compact(text):
    return re.sub(r'[\s‐‑–-]', '', unicodedata.normalize('NFKC', text).casefold())


def _codes(text):
    labels = set(re.findall(r'[（(]([a-z]+)[)）]', text.lower()))
    return tuple(dict.fromkeys(_compact(t) for t in _IDENTIFIER.findall(text)
                 if len(t) >= 2 and (any(ch.isdigit() for ch in t) or sum(ch.isupper() for ch in t) >= 2
                                     or t.casefold() in labels)))[:12]


def _topics(text):
    return frozenset(concepts(normalize(text)))


def bound_sentence(query, text):
    """Return one whole, verbatim sentence with a compatible bound and quantity."""
    upper, lower = bool(_UPPER.search(query)), bool(_LOWER.search(query))
    if upper == lower:
        return None
    want, other = (_UPPER, _LOWER) if upper else (_LOWER, _UPPER)
    ask = re.search(r'(?:多少|几|how\s+many)\s*', query, re.I)
    unit = next((typ for _, typ in _QUANTITY_TYPES if ask and typ.match(query, ask.end())), None)
    if unit is None:
        unit = next((typ for label, typ in _QUANTITY_TYPES if label.search(query)), None)
    start = 0
    for match in _SENTENCE_END.finditer(text + '\n'):
        end = min(len(text), match.end())
        sentence = text[start:end]
        offset, start = start, end
        marker = want.search(sentence)
        if not marker or other.search(sentence):
            continue
        number = min(_MEASURE.finditer(sentence), default=None,
                     key=lambda n: max(0, n.start() - marker.end(), marker.start() - n.end()))
        if not number:
            continue
        measured = {typ for _, typ in _QUANTITY_TYPES if typ.match(sentence, number.end())}
        if unit is not None:
            if (measured and unit not in measured) or (not measured and not unit.search(sentence)):
                continue
        else:
            # Unknown units require an actual topic match, not just any number.
            terms = re.findall(r'[a-z]{3,}|[\u3400-\u9fff]{2,}', _BOUND.sub('', query).casefold())
            if not any(t in sentence.casefold() for t in terms
                       if t not in {'the', 'how', 'many', 'what', 'number', '多少', '是多少'}):
                continue
        return offset + len(sentence) - len(sentence.lstrip()), offset + len(sentence.rstrip())
    return None


def _translation(key, text):
    if key == '收敛' and re.search(r'收敛(?:时间|时长|耗时|速度)|多久|多快', text):
        return 'convergence time'
    return _TRANSLATIONS[key]


def _clauses(query):
    # A comma in a list or a leading time/experimental condition is not a question.
    pending, parts = '', []
    for s in re.split(r'[，；。？?;]|,(?!\d)|\b(?:and|also)\s+(?=how\b|what\b|why\b)', query, flags=re.I):
        s = s.strip()
        if not s:
            continue
        if (pending and _ASK.search(pending) and _ASK.search(s)
                and not re.match(r'^(?:其|这[种项些]?|该).{0,8}(?:差异|区别|不同)(?:有)?多大$', s)):
            parts.append(pending)
            pending = s
        else:
            pending = (pending + '，' + s).lstrip('，')
    if pending:
        parts.append(pending)
    if len(parts) == 1:
        pair = re.split(r'以及|并且', parts[0], maxsplit=1)
        if len(pair) == 2 and all(_codes(p) for p in pair) and _ASK.search(query):
            parts = pair
    return parts[:5]


@dataclass(frozen=True)
class Requirement:
    text: str
    codes: tuple
    concepts: tuple
    topics: frozenset
    grams: frozenset
    reason: bool
    quantity: bool
    bound: bool
    fields: tuple
    identifiers: tuple

    @classmethod
    def parse(cls, text):
        grams = frozenset(t for word in re.findall(r'[\u3400-\u9fff]{2,}', text)
                          for t in (word[j:j+2] for j in range(len(word)-1))
                          if t not in ('如何', '怎么', '多少', '什么', '以及', '分别', '的是'))
        terms = tuple((k, _compact(_translation(k, text))) for k in _TRANSLATIONS if k in text)
        fields = ()
        if '、' in text:
            # A list of labels can refer to distinct short definitions. Use
            # overlapping character pairs so surrounding grammar is optional.
            labels = (re.split(r'分别|各自|为多少|是多少|如何|怎么|是什么', part)[0].rsplit('的', 1)[-1]
                      for part in text.split('、')[:16])
            fields = tuple(frozenset(w[i:i+2] for i in range(len(w)-1))
                           for part in labels for w in re.findall(r'[\u3400-\u9fff]{2,}', part))
        identifiers = tuple(re.findall(r'(?<![A-Za-z0-9.])\d{2,}(?![A-Za-z0-9.])', text))
        return cls(text, _codes(text), terms, _topics(text), grams, bool(re.search(r'为什么|原因|为何|\bwhy\b', text, re.I)),
                   bool(re.search(r'多少|多快|多久|各自|几[个种秒分天]|精度|时间|范围|比率|'
                                  r'\b(?:how (?:much|many|long)|time|accuracy)\b', text, re.I)),
                   bool(_BOUND.search(text)), fields, identifiers)

    def query(self):
        aliases = dict.fromkeys(_translation(k, self.text) for k, _ in self.concepts)
        return ' '.join((self.text, *aliases))[:2000]


def plan_question(message):
    clauses = _clauses(message)
    if len(clauses) < 2:
        # Parallel fields can be answered together by a table. They still
        # need checking individually before committing the available space.
        if not (_ASK.search(message) and (len(_codes(message)) >= 2 or message.count('、') >= 2)
                and re.search(r'、|以及|分别|各[自个]|对比|比较|如何处理|差异|及与|'
                             r'\b(?:compare|respectively|versus)\b', message, re.I)):
            return ()
    return tuple(Requirement.parse(part) for part in clauses)


def _windows(item):
    """Only score continuous ranges. A formula or table is one structural unit."""
    from great_agent.knowledge.structured_chunks import evidence_spans

    text = item['text']
    kind = item.get('kind', 'text')
    if len(text) <= 760 or kind in ('table', 'formula', 'equation'):
        return [(0, len(text))]
    spans = evidence_spans(text, kind)
    if not spans:
        return [(0, len(text))]
    windows = []
    for pos, span in enumerate(spans):
        start, end = span['start'], span['end']
        for nxt in spans[pos+1:pos+8]:
            if nxt['end'] - start > 880:
                break
            end = nxt['end']
        if not windows or end != windows[-1][1]:
            windows.append((start, end))
    return windows


def _features(text, item, needs):
    if _CONTENTS.search(text):
        return {}
    compact = _compact(text)
    tokens = set(_compact(s) for s in _IDENTIFIER.findall(text))
    tokens.update(_compound_terms(text))
    topics = _topics(text)
    numbers = len(_NUMBER.findall(text))
    units = len(_QUANTITY.findall(text))
    rule = len(_RULE.findall(text))
    table = item.get('kind') == 'table' or text.count('|') >= 4
    proof = 0.32*min(3, units) + 0.08*min(4, numbers) + 0.25*min(4, rule) + 0.3*table
    stats = bool(_STAT.search(text) and numbers)
    values = {}
    for index, need in enumerate(needs):
        codes = [c for c in need.codes if c in tokens]
        matches = {k for k, v in need.concepts if k in compact or v in compact}
        matches.update(need.topics & topics)
        grams = len([t for t in need.grams if t in compact])
        overlap = min(1.0, grams / max(3, len(need.grams)*0.45))
        ids = [n for n in need.identifiers if n in tokens]
        labels = [(j, sum(g in compact for g in field)/len(field)) for j, field in enumerate(need.fields[:16])]
        if not (codes or matches or grams >= 2 or (ids and grams) or any(ratio >= 0.5 for _, ratio in labels)):
            continue
        fit = 1.3*len(codes) + 1.5*len(matches) + (1 if need.codes else 3)*overlap
        if need.reason and _REASON.search(text) and (not need.codes or len(codes) >= min(2, len(need.codes))):
            fit += 1.6
            values[index, 'reason'] = 1.2 + min(4, len(_REASON.findall(text)))
        if (need.bound and numbers and 'clipped_quantity_unverified' not in item.get('quality_flags', [])
                and bound_sentence(need.text, text)):
            fit += 2.5
            values[index, 'limit'] = 3.0
        if need.quantity and units:
            fit += 0.7
        if need.quantity and not numbers:
            fit *= 0.65
        if need.codes and not codes and len(matches) < 2:
            fit *= 0.25
        if ids and grams:
            fit += len(ids)
            for name in ids:
                values[index, 'id', name] = 1 + proof
        for field, ratio in labels:
            if ratio >= 0.5 and (numbers or rule):
                # Once a field has a measurement, a mention of another
                # requested field is worth more than repeated numbers.
                values[index, 'field', field] = ratio * (1 + proof + int(bool(numbers)))
                fit += ratio
        if table and numbers and grams >= 2:
            fit += overlap * proof
        quality = fit * (1 + 0.3*proof)
        values[index] = quality
        for code in codes:
            occurrences = min(6, compact.count(code))
            values[index, code] = 1.2 + proof + 0.35*occurrences
            # A different statistic of an already covered field does not
            # answer another explicitly requested field.
            if stats and need.quantity and (not need.fields or _STAT.search(need.text)):
                values[index, code, 'statistic'] = 1.5 + 0.55*min(4, len(_STAT.findall(text)))
            if rule and occurrences >= 3:
                values[index, code, 'rule'] = min(4, rule)*0.45 + occurrences*0.3
        for concept in matches:
            values[index, concept] = 0.55 + 0.4*proof
    return values


def choose_evidence(needs, items, links, *, limit=6):
    """Greedy marginal support, keeping first-seen order on ties."""
    linked = {t['related_chunk_id']: t['chunk_id'] for t in links}
    by_id = {item['chunk_id']: item for item in items}
    options = []
    for rank, item in enumerate(items):
        ident = item['chunk_id']
        if _CONTENTS.search(item['text']):
            continue
        for start, end in _windows(item):
            text = item['text'][start:end]
            values = _features(text, item, needs)
            companion = by_id.get(linked.get(ident))
            if companion and end == len(item['text'].rstrip()):
                for key, value in _features(companion['text'], companion, needs).items():
                    values[key] = max(value, values.get(key, 0))
                if values:
                    values['structure'] = 2.0
            if not values:
                continue
            options.append((ident, start, end, values, 1/(1 + rank*.18)))
    selected, covered, seen, passages = [], {}, set(), set()
    if not options:
        return [], needs[0].query()
    # Within a candidate union, an identifier shared by most documents
    # discriminates poorly. Estimate specificity using distinct sources,
    # without incorporating documents outside the authorized result.
    docs = {i: item.get('document_id', i) for i, item in by_id.items()}
    frequency = defaultdict(set)
    for ident, _, _, values, _ in options:
        for key in values:
            frequency[key].add(docs[ident])
    anchor = docs[items[0]['chunk_id']]
    for ident, _, _, values, _ in options:
        for key in values:
            if isinstance(key, tuple):
                values[key] /= len(frequency.get(key[:2], frequency[key])) ** 0.5
        for index, need in enumerate(needs):
            if index in values and need.codes:
                distinct = [len(frequency[index, code]) for code in need.codes if (index, code) in values]
                if distinct:
                    values[index] *= 0.6 + 0.6 / min(distinct)**0.5
        if docs[ident] == anchor:
            for key in values:
                values[key] *= 1.15
    remaining = set(range(len(needs)))
    # Single-source terminology and duplicate paragraphs cannot crowd out an
    # unrepresented request. Only genuine improvements can reuse a covered key.
    while len(selected) < limit:
        best = None
        best_gain = 0.0
        for ident, start, end, values, prior in options:
            if ident in seen or by_id[ident]['text'][start:end] in passages:
                continue
            delta = sum(max(0, strength-covered.get(key, 0)) for key, strength in values.items())
            for index in remaining:
                delta += 1.5*values.get(index, 0)
            gain = delta * (0.42 + 0.58*prior) / (1 + (end-start)/4600)
            if not selected and ident == items[0]['chunk_id']:
                gain *= 1.65
            if ident in linked and end == len(by_id[ident]['text'].rstrip()):
                gain *= 1.6
            if gain > best_gain:
                best_gain = gain
                best = (ident, start, end, values)
        if best is None or (best_gain < 0.45 and selected):
            break
        ident, start, end, values = best
        selected.append({**by_id[ident], '_evidence_range': (start, end)})
        seen.add(ident)
        passages.add(by_id[ident]['text'][start:end])
        for key, value in values.items():
            covered[key] = max(value, covered.get(key, 0))
        if remaining:
            primary = max(sorted(remaining), key=lambda i: values.get(i, 0))
            if values.get(primary, 0):
                remaining.remove(primary)
        companion = linked.get(ident)
        if companion in by_id and companion not in seen and len(selected) < limit:
            selected.append(by_id[companion])
            seen.add(companion)
    # Follow up on one missing requirement only, using original language and
    # translations of its explicit concepts. Never constrain recall to one paper.
    missing = None
    for index, need in enumerate(needs):
        missing_codes = [c for c in need.codes if (index, c) not in covered]
        missing_bound = need.bound and not any(
            item.get('document_id') == selected[0].get('document_id')
            and bound_sentence(need.text, item['text'][slice(*item.get('_evidence_range', (0, None)))])
            for item in selected)
        if missing_bound or missing_codes or covered.get(index, 0) < 3:
            missing = need.query()
            if missing_codes:
                missing = ' '.join([*missing_codes, missing])[:2000]
            break
    return selected, missing
