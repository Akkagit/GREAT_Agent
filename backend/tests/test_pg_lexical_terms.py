"""Regression checks for the canonical analyzer shared by publication and backfill."""

from great_agent.pg.lexical_terms import analyze_v4 as analyze, query_weights, ranges


def test_frequencies_and_length_use_terms_not_octets_or_duplicate_fields():
    length, counts = analyze("7 7 C29 C29 PPP-B2b 标 称有效", "C29 C29")
    assert counts["7"] == 2 and counts["c29"] == 3
    assert counts["pppb2b"] == counts["b2b"] == counts["ppp"] == 1
    assert counts["标称"] == counts["称有"] == counts["有效"] == 1
    assert length == 6 + 3 + 2
    assert analyze("", "") == (1, {})


def test_identifier_weight_and_mixed_query_balance():
    weights = query_weights("C59 C61 5 与 测距精度分析")
    assert weights["c59"] == weights["c61"] == 1.0
    assert weights["5"] == 0.25
    assert "与" not in weights and weights["测距"] == 2 / 6
    assert query_weights("测距精度")["测距"] == 1
    assert query_weights("BDSBAS")["bdsbas"] == 1


def test_range_mentions_and_time_windows_are_not_loose_page_numbers():
    assert (
        list(ranges("12 至 18 分钟"))
        == list(ranges("12–18minofinterruption"))
        == ["range_12_18_min"]
    )
    assert not list(ranges("12–18"))
    assert "duration_14_d" in analyze("14-day sampling period", "")[1]
    assert "duration_14_d" in query_weights("14天")
    assert "duration_14_d" not in analyze("C14-days", "")[1]
    assert not any(k.startswith("duration_") for k in query_weights("14 15 页"))


def test_domain_aliases_handle_glued_pdf_text_and_bound_synonym_contributions():
    weights = query_weights("SISRE 与空间信号测距误差")
    assert weights["concept_sisre"] == 1 and weights["sisre"] == 1
    _, freq = analyze("Signal-in-space range error and SISRE SISRE", "")
    assert freq["concept_sisre"] == 3
    _, freq = analyze(
        "globalSMC atmost8-satellite message fromasinglereferencestation", ""
    )
    assert (
        freq["concept_smc"]
        == freq["concept_upper_bound"]
        == freq["concept_single_station"]
        == 1
    )
    assert "concept_smc" not in analyze("xsmccy", "")[1]
    assert "concept_upper_bound" in query_weights("最多能传输多少条短消息")


def test_reverse_expansion_only_for_bounded_lookups_and_index_terms_fit_postgres():
    assert "轨道" in query_weights("orbital")
    assert "轨道" not in query_weights("orbital performance comparison")
    assert "钟差" in query_weights("clock")
    assert len(query_weights(" ".join(f"V{x}" for x in range(800)))) <= 128
    assert not analyze("x" * 2500, "")[1]
    assert not query_weights("X" * 2500)
