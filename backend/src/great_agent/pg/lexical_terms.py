"""Bounded, deterministic lexical features for PG. Never rewrite citation text."""

import re
import unicodedata
from collections import Counter


def tokens(value, *, complete=False):
    value = unicodedata.normalize("NFKC", value or "").lower()
    words, terms, pairs = [], [], []
    for word in re.findall(r"[a-z0-9]+(?:[-‐‑–][a-z0-9]+)*|[\u3400-\u9fff]+", value):
        if "\u3400" <= word[0] <= "\u9fff":
            pairs.extend(
                word[i : i + 2]
                for i in range(len(word) - 1 if complete else min(len(word) - 1, 1024))
            )
        else:
            parts = re.split("[-‐‑–]", word)
            words.extend(parts)
            if len(parts) > 1 or any(c.isdigit() for c in word):
                terms.append("".join(parts))
    return [
        " ".join(group if complete else group[:2048]) for group in (terms, words, pairs)
    ]


# Additional Chinese technical expressions for cross-language search. Keep
# English multiword expansions adjacent, e.g. "reference satellite" is one hit.
_DOMAIN_PHRASES = {
    "模糊度": ("ambiguity", "ambiguities"),
    "宽巷": ("wide lane", "wl"),
    "窄巷": ("narrow lane", "nl"),
    "多频": ("multi frequency", "multifrequency"),
    "多路径": ("multipath",),
    "周跳": ("cycle slip", "cycle slips"),
    "参考站": ("reference station", "reference stations"),
    "参考卫星": ("reference satellite",),
    "流动站": ("rover", "rovers"),
    "收敛": ("convergence",),
    "静态": ("static",),
    "动态": ("kinematic", "dynamic"),
    "水平": ("horizontal", "horizontal component"),
    "精度": ("accuracy", "precision"),
    "改善": ("improvement", "improved"),
    "定权": ("weighting", "weight"),
    "低仰角": ("low elevation",),
    "偏差": ("bias", "biases"),
    "伪距": ("pseudorange", "pseudoranges"),
    "单差": ("single difference", "sd"),
    "时变": ("time varying",),
    "时间变化": ("time varying",),
    "整数性": ("integer property",),
    "整数特性": ("integer property",),
    "实时": ("real time",),
    "历元": ("epoch", "epochs"),
    "观测方程": ("observation equation", "observation equations"),
    "斜距": ("slant range",),
    "载波相位": ("carrier phase",),
}


_FUNCTION_WORDS = frozenset(
    "a an the and or for in of to with by at on as is are was were which how what where why does do".split()
)


# Translate domain concepts, including OCR/column extraction with missing
# spaces. Only listed technical phrases are matched inside glued words.
# An alias family generates a single posting, independent of the spelling.
_CONCEPTS = {
    "sisre": (
        ("空间信号测距误差", "空间信号距离误差"),
        ("signal in space range error", "signal in space ranging error"),
        ("sisre",),
    ),
    "radial": (("径向",), ("radial component", "radial direction"), ("radial",)),
    "weight": (
        ("权重系数", "权因子", "权重因子"),
        ("weight factor", "weight coefficient", "weighting factor"),
        (),
    ),
    "discontinuity": (("不连续性", "跳变"), ("discontinuity", "discontinuities"), ()),
    "percentile": (("百分位", "分位数"), ("percentile",), ()),
    "smc": (("短报文", "短消息"), ("short message",), ("smc",)),
    "broadcast": (("播发", "广播"), ("broadcast",), ()),
    "upper_bound": (
        ("最多", "上限", "最大容量"),
        ("at most", "maximum number", "upper limit", "upper bound"),
        (),
    ),
    "internet": (("互联网", "因特网"), ("internet",), ()),
    "single_station": (
        ("单站", "单个参考站", "单参考站", "单基站"),
        ("single station", "single reference station", "single base station"),
        (),
    ),
    "reference_station": (
        ("参考站", "基准站"),
        ("reference station", "base station"),
        (),
    ),
    "clock_bias": (
        ("钟差偏差", "卫星钟偏", "卫星钟差偏差"),
        ("clock bias", "clock offset bias"),
        ("scb",),
    ),
    "encoding": (
        ("编码", "编解码"),
        ("encoding", "encoded with", "encode and broadcast"),
        (),
    ),
    "clock_datum": (("钟差基准", "钟基准"), ("clock datum", "clock reference"), ()),
    "satellite_pco": (
        ("天线相位中心偏移", "相位中心偏差"),
        ("phase center offset", "phase centre offset"),
        ("pco",),
    ),
    "phase_bias": (
        ("相位偏差", "相位偏移"),
        ("phase bias", "phase observable specific bias"),
        (),
    ),
    "cycle_slip": (("周跳",), ("cycle slip",), ()),
    "iono_free": (
        ("消电离层组合", "无电离层组合"),
        ("ionosphere free combination",),
        (),
    ),
    "line_of_sight": (("视线方向", "视距方向"), ("line of sight",), ("los",)),
    "wide_lane": (("宽巷",), ("wide lane",), ("wl",)),
    "narrow_lane": (("窄巷",), ("narrow lane",), ("nl",)),
}
_ENGLISH = re.compile(r"[a-z0-9]+(?:[-‐‑–][a-z0-9]+)*")
_HAN_GAP = re.compile(r"(?<=[\u3400-\u9fff])[\uE000-\uF8FF \t]+(?=[\u3400-\u9fff])")
_RANGE = re.compile(
    r"(?<![\d.])([0-9]{1,12})\s*(?:到|至|[-‐‑–—−~])\s*([0-9]{1,12})\s*"
    # Some publishers omit spaces after unit abbreviations in PDF text.
    r"(分钟|小时|秒|天|周|minutes?|min|hours?|hr|seconds?|sec|days?|weeks?)"
)
_DURATION = re.compile(
    r"(?<![a-z\d.])([0-9]{1,8})\s*[-‐‑–]?\s*"
    r"(分钟|小时|秒|天|周|minutes?|min|hours?|hr|seconds?|sec|days?|weeks?)(?![a-z])"
)
_UNITS = {
    "min": ("分钟", "min"),
    "h": ("小时", "hour", "hr"),
    "s": ("秒", "sec"),
    "d": ("天", "day"),
    "w": ("周", "week"),
}


def normalize(value):
    return _HAN_GAP.sub("", unicodedata.normalize("NFKC", value or "").lower())


def _legacy_ranges(value):
    for m in _RANGE.finditer(value):
        lo, hi, unit = m.groups()
        label = next(k for k, prefixes in _UNITS.items() if unit.startswith(prefixes))
        yield f"range_{lo}_{hi}_{label}"


def _legacy_durations(value):
    # Bind a window to its unit (e.g. 3 days, 3-day, 3 天).
    for match in _DURATION.finditer(value):
        amount, unit = match.groups()
        label = next(k for k, prefixes in _UNITS.items() if unit.startswith(prefixes))
        yield f"duration_{amount}_{label}"


def concepts(value):
    compact = re.sub(r"[\s‐‑–—-]+", "", value)
    words = set(re.findall(r"[a-z0-9]+", value))
    for name, (chinese, english, codes) in _CONCEPTS.items():
        if (
            any(c in value for c in chinese)
            or any(p.replace(" ", "") in compact for p in english)
            or any(t in words for t in codes)
        ):
            yield "concept_" + name


def analyze_v2(body, section, *, raw_tokens=None, section_tokens=None):
    """Return dl and positive per-lexeme TF. Extra features do not inflate dl."""
    normalized = normalize(body)
    if raw_tokens is None or _HAN_GAP.search(unicodedata.normalize("NFKC", body or "")):
        raw_tokens = tokens(normalized)
    exact, words, pairs = (Counter(group.split()) for group in raw_tokens)
    headings = Counter(" ".join(section_tokens or tokens(section)).split())
    counts = (exact | words) + pairs
    counts.update(headings.keys())
    counts.update(_legacy_ranges(normalized))
    counts.update(_legacy_durations(normalized))
    counts.update(concepts(normalized))
    # In PDFs with missing spaces, an uppercase initialism often survives
    # between lowercase words. Use only unambiguous codes from the lexicon.
    joined = set(re.findall(r"(?<![A-Z])[A-Z]{3,}(?![A-Z])", body))
    for name, (_, _, codes) in _CONCEPTS.items():
        if any(code.upper() in joined for code in codes):
            counts["concept_" + name] = 1
    dl = max(1, words.total() + pairs.total() + headings.total())
    return dl, {t: n for t, n in counts.items() if len(t.encode()) <= 2046}


_GLUED = re.compile(r"(?<![A-Za-z0-9])(?:[A-Za-z0-9]{1,512})(?![A-Za-z0-9])")
_ABBREVIATION = re.compile(
    r"(?<![A-Z0-9])(?:[A-Z]\d[a-z]|[A-Z]{1,8}\d{1,3}|[A-Z]{2,10})(?![A-Z0-9])"
)
_SPLIT_NAME = re.compile(
    r"\b([A-Z][a-z]{1,7})[ \t]+([A-Z][bcdfghjklmnpqrstvwxyz]{1,5})\b"
)
_WRAPPED = re.compile(r"\b([A-Za-z]{2,23})[-‐][ \t]{0,2}\r?\n[ \t]{0,4}([a-z]{2,23})\b")


def _compound_terms(body):
    """Recover bounded identifiers without indexing arbitrary substrings."""
    for match in _GLUED.finditer(body):
        word = match[0]
        if len(word) < 4 or word.isupper() or word.islower():
            continue
        for part in _ABBREVIATION.finditer(word):
            if part[0] != word:
                yield part[0].lower()
    for pattern in (_SPLIT_NAME, _WRAPPED):
        for left, right in pattern.findall(body):
            yield (left + right).lower()


def analyze(body, section, *, raw_tokens=None, section_tokens=None):
    """V3 adds aliases without changing parent length or counting inherited headers."""
    dl, counts = analyze_v2(
        body, section, raw_tokens=raw_tokens, section_tokens=section_tokens
    )
    for term in _compound_terms(body):
        counts.setdefault(term, 1)
    return dl, counts


# V2/V3 are immutable: old generations must still verify against their original
# token streams. V4 changes both length accounting and domain tokenization.
_UNIT_V4 = (
    r"(分钟|小时|秒|天|周|minutes?|mins?|hours?|hrs?|seconds?|secs?|days?|weeks?|h|s)"
    r"(?=$|[^a-z]|of(?:interruption|observation|data)\b)"
)
_RANGE_V4 = re.compile(
    r"(?<![a-z\d.])(\d{1,12})\s*(?:到|至|[-‐‑–—−~])\s*(\d{1,12})\s*" + _UNIT_V4
)
_DURATION_V4 = re.compile(r"(?<![a-z\d.])(\d{1,8})\s*[-‐‑–]?\s*" + _UNIT_V4)


def _unit_v4(unit):
    if unit in {"h", "s"}:
        return unit
    return next(k for k, prefixes in _UNITS.items() if unit.startswith(prefixes))


def ranges(value):
    for lo, hi, unit in _RANGE_V4.findall(value.lower()):
        yield f"range_{int(lo)}_{int(hi)}_{_unit_v4(unit)}"


def durations(value):
    value = value.lower()
    # Mask both endpoints, including a range attached to a satellite ID.
    rest = re.sub(
        r"\d{1,12}\s*(?:到|至|[-‐‑–—−~])\s*\d{1,12}\s*" + _UNIT_V4, " ", value
    )
    for amount, unit in _DURATION_V4.findall(rest):
        yield f"duration_{int(amount)}_{_unit_v4(unit)}"


def _pattern(chinese, english, codes):
    # Longest first avoids rewarding a shorter alias at the same position.
    aliases = list(chinese) + [
        r"[\s‐‑–—-]*".join(map(re.escape, s.split())) for s in english
    ]
    if codes:
        aliases.append(r"(?<![a-z0-9])(?:" + "|".join(codes) + r")(?![a-z0-9])")
    return re.compile("|".join(sorted(aliases, key=len, reverse=True)))


_MENTIONS = {"concept_" + name: _pattern(*group) for name, group in _CONCEPTS.items()}
_FAMILIES = {
    code: "concept_" + name
    for name, (_, _, codes) in _CONCEPTS.items()
    for code in codes
}


# An exact label, abbreviation and its positional translation represent
# one concept. Do not group arbitrary component words such as "station".
for _name, (_chinese, _english, _) in _CONCEPTS.items():
    for _alias in (*_chinese, *_english):
        _key = "(" + _alias.replace(" ", " <-> ") + ")" if " " in _alias else _alias
        _FAMILIES[_key] = "concept_" + _name


def _features(original, raw_tokens):
    normalized = normalize(original)
    # The GIN lexer's bounded output can be reused on ordinary chunks. Long
    # tables need the entire stream for postings even though GIN is bounded.
    if (
        not raw_tokens
        or _HAN_GAP.search(unicodedata.normalize("NFKC", original))
        or any(g.count(" ") >= 2047 for g in raw_tokens)
        or (len(normalized) > 1024 and re.search(r"[\u3400-\u9fff]{1026}", normalized))
    ):
        raw_tokens = tokens(normalized, complete=True)
    exact, words, pairs = (Counter(g.split()) for g in raw_tokens)
    counts = (exact | words) + pairs
    counts.update(ranges(normalized))
    counts.update(durations(normalized))
    for name, pattern in _MENTIONS.items():
        n = sum(1 for _ in pattern.finditer(normalized))
        if n:
            counts[name] = n
    for term in _compound_terms(original):
        counts.setdefault(term, 1)
    for code in set(re.findall(r"(?<![A-Z])[A-Z]{3,}(?![A-Z])", original)):
        if family := _FAMILIES.get(code.lower()):
            counts.setdefault(family, 1)
    return counts, words.total() + pairs.total()


def analyze_v4(body, section, *, raw_tokens=None, section_tokens=None):
    counts, dl = _features(body, raw_tokens)
    if section:
        headings, heading_length = _features(section, section_tokens)
        counts.update(headings.keys())
        dl += heading_length
    return max(1, dl), {t: n for t, n in counts.items() if len(t.encode()) <= 2046}


def query_weights(query, expanded=None):
    value = normalize(query).strip()
    if expanded is None or _HAN_GAP.search(unicodedata.normalize("NFKC", query)):
        from great_agent.db.knowledge_repository import _lexical_terms

        expanded = _lexical_terms(value)
    terms = list(dict.fromkeys(" ".join(tokens(value)).split()))[:100]
    terms = [t for t in terms if t not in _FUNCTION_WORDS]
    n_cn = sum(not term.isascii() for term in terms)
    n_en = sum(not term.isdigit() for term in set(_ENGLISH.findall(value)))
    cn_scale = min(1.0, n_en / n_cn) if n_cn and n_en else 1.0
    weights = {}
    for term in terms:
        if not term.isascii():
            weights[term] = cn_scale
        else:
            weights[term] = 0.25 if term.isdigit() and len(term) == 1 else 1.0
    for term in expanded:
        if term.isalnum() and term.isascii() and term not in _FUNCTION_WORDS:
            weights.setdefault(term, 0.25)
    weights.update({t: 1.0 for t in ranges(value)})
    weights.update({t: 1.0 for t in durations(value)})
    for t in concepts(value):
        codes = _CONCEPTS[t.removeprefix("concept_")][2]
        base = 1.0 if t == "concept_upper_bound" else 0.75
        weights[t] = max([base, *(weights.get(code, 0.0) for code in codes)])
    if re.fullmatch(r"[a-z][a-z0-9-]*|[\u3400-\u9fff]{1,6}", value):
        for alias in expanded:
            if not alias.isascii() and alias not in value:
                for p in tokens(alias)[2].split():
                    weights.setdefault(p, 0.25)
    for key, aliases in _DOMAIN_PHRASES.items():
        if key in value:
            for alias in aliases:
                if alias.isalnum():
                    weights.setdefault(alias, 0.25)
    return dict([(t, w) for t, w in weights.items() if len(t.encode()) <= 2046][:128])
