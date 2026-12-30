"""Invariants for new generations and scoring; no application data required."""

import pytest

from great_agent.db.knowledge_repository import _lexical_terms
from great_agent.knowledge.retrieval import _fusion_scores
from great_agent.pg.lexical_terms import (
    analyze_v4,
    durations,
    query_weights,
    ranges,
    tokens,
)
from great_agent.pg.search import _lexical_params


def plan(value):
    return _lexical_params("base", ["doc"], ["v"], value, _lexical_terms(value))


def test_domain_phrases_survive_questions_and_normalization():
    question = plan("如何确定宽巷的参考卫星，静态水平方向精度如何？")
    assert {"horizontal", "static", "accuracy"} <= set(question["terms"])
    assert "(reference <-> satellite)" in question["phrases"]
    j = question["phrases"].index("(wide <-> lane)")
    assert question["phrase_groups"][j] == "concept_wide_lane"
    assert plan("ＰＰＰ") == plan("PPP")
    assert query_weights("空 间 信 号 测 距 误 差") == query_weights("空间信号测距误差")
    assert not query_weights("the and")
    missing = plan("the missing999")
    assert missing["terms"] == ["missing999"] and missing["required"] == [True]


def test_heading_and_body_use_the_same_features_without_duplicate_dl():
    assert analyze_v4("ordinary text", "SISRE SISRE")[0] == 4
    assert analyze_v4("neutral", "SISRE")[1]["concept_sisre"] == 1
    assert analyze_v4("SISRE " * 25, "")[1]["concept_sisre"] == 25
    assert analyze_v4("标 称 有 效 期", "") == analyze_v4("标称有效期", "")
    assert analyze_v4("neutral", "标 称 有 效 期")[1]["有效"] == 1


@pytest.mark.parametrize(
    "body",
    ["甲" * 1000 + "神" + "乙" * 1000, "C42 " * 2300 + "C1234", "标\ue000称 有效期"],
)
def test_complete_postings_match_independent_audit(body):
    result = analyze_v4(body, "", raw_tokens=tokens(body), section_tokens=tokens(""))
    assert result == analyze_v4(body, "")
    if "C1234" in body:
        assert result[1]["c1234"] == 1
    if "乙" in body:
        assert result[1]["乙乙"] == 999


def test_units_are_not_prefixes_or_interval_endpoints():
    assert not list(ranges("1-2 minimum 1-2 sections C12-18min"))
    assert not list(durations("12-18 min"))
    assert list(durations("05 mins 5 min 7 secs 8 hrs 9 h 10 s")) == [
        "duration_5_min",
        "duration_5_min",
        "duration_7_s",
        "duration_8_h",
        "duration_9_h",
        "duration_10_s",
    ]
    assert list(ranges("12–18minofinterruption")) == ["range_12_18_min"]


def test_minmax_does_not_promote_noise_or_ties_to_full_strength():
    for scores in ({"a": 0.501, "b": 0.500}, {"a": 2}, {"a": 1, "b": 1}):
        output = _fusion_scores({"a": 1 / 70, "b": 1 / 61}, scores, {})
        assert output["a"]["fusion_components"]["L"] < 0.01
        assert output["a"]["fusion_score"] < output["b"]["fusion_score"]
