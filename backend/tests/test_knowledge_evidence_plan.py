"""Compound-query evidence selection, immutable offsets and fallback behavior."""
import json
from types import SimpleNamespace

import pytest

from great_agent.db.knowledge_chat_models import KnowledgeRetrievalTraceModel
from great_agent.services.knowledge_chat_service import KnowledgeChatService
from great_agent.services.knowledge_evidence import choose_evidence, plan_question
from test_knowledge_chat_evidence import republish
from test_knowledge_chat_repository import env  # noqa: F401
from test_knowledge_chat_service import service


@pytest.fixture(autouse=True)
def _v3_profile(monkeypatch):
    monkeypatch.setenv("GREAT_AGENT_RETRIEVAL_PROFILE", "v3")


def _item(i, body, *, kind="text", page=1, version="v"):
    return dict(id=str(i), chunk_id=str(i), ordinal=i, document_id="d", version_id=version, kind=kind,
                text=body, locations=[{"page_index": page}])


def test_question_structure_and_joint_table():
    assert not plan_question("在雨天，使用新设备，定位精度是多少？")
    assert not plan_question("Can you explain the method, including its limitations?")
    requirements = plan_question("对比 TXA、TXB、TXC 的精度各是多少？")
    assert len(requirements) == 1
    table = _item(4, "Table II\nSignal | accuracy\nTXA | 4 mm\nTXB | 6 mm\nTXC | 8 mm", kind="table")
    items = [_item(1, "TXA method development"), _item(2, "TXB method development"), table]
    chosen, missing = choose_evidence(requirements, items, [])
    assert chosen[0]["chunk_id"] == "4"
    assert missing is None
    assert "_evidence_range" not in table


async def test_multiple_tables_and_cross_page_sentence_use_distinct_sources():
    anchors = [_item(1, "Observation data\nTable II"),
               _item(3, "测站汇总\n表 4-2"),
               _item(5, "The definition applies to all channels provided that the receiver")]
    others = {"1": _item(2, "Table II\nA | 15", kind="table"),
              "3": _item(4, "表 4-2\nB | 29", kind="table"),
              "5": _item(6, "is not restarted during the interval.", page=2)}
    repo = SimpleNamespace(following_snapshot_chunks=lambda snapshot, selected: others)
    items, links = await KnowledgeChatService._table_context(
        SimpleNamespace(repository=repo), {}, "observations", anchors, continuations=True)
    assert [x["ordinal"] for x in items] == [1, 2, 3, 4, 5, 6]
    assert [x["section_role"] for x in links] == ["table_body", "table_body", "page_continuation"]
    others["1"]["version_id"] = "wrong"
    others["3"]["text"] = "表 4-3\nB | 29"
    others["5"]["locations"] = [{"page_index": 3}]
    items, links = await KnowledgeChatService._table_context(
        SimpleNamespace(repository=repo), {}, "observations", anchors, continuations=True)
    assert items == anchors and not links


def test_unrelated_candidates_do_not_invent_support():
    query = "XRA 与 XRB 有什么区别，XRC 的位置误差是多少？"
    requirements = plan_question(query)
    assert len(requirements) == 2
    order, missing = choose_evidence(requirements, [_item(0, "Contents only.")], [])
    assert not order and missing
    assert "XRC" not in missing and "XRA" in missing


def test_contents_entries_do_not_count_as_answers():
    requirements = plan_question("LTA 的充电时间是多少，LTB 的续航时间是多少？")
    directory = _item(1, "表目录\n表 2-1 LTA 充电时间 .............. 18\n"
                         "表 2-2 LTB 续航时间 .............. 24\n表 2-3 电池寿命 .............. 33")
    chosen, missing = choose_evidence(requirements, [directory], [])
    assert not chosen and missing
    answers = [_item(2, "LTA 的充电时间为 40 分钟。"), _item(3, "LTB 的续航时间为 12 小时。")]
    chosen, _ = choose_evidence(requirements, [directory, *answers], [], limit=2)
    assert {row["chunk_id"] for row in chosen} == {"2", "3"}


def test_parallel_fields_use_distinct_short_answers_before_repeated_measurements():
    requirements = plan_question("TR7 记录仪的唤醒延迟、记录周期、休眠功耗分别是多少？")
    assert requirements
    rows = [_item(1, "TR7 记录仪唤醒延迟为 15 ms。"),
            _item(2, "重复测试时 TR7 记录仪唤醒延迟均为 15 ms。"),
            _item(3, "TR7 记录仪的唤醒延迟平均值为 15 ms。"),
            _item(4, "TR7 记录仪记录周期为 8 秒。"),
            _item(5, "TR7 记录仪休眠功耗为 30 mW。")]
    chosen, _ = choose_evidence(requirements, rows, [], limit=3)
    selected = {row["chunk_id"] for row in chosen}
    assert {"4", "5"} <= selected and selected & {"1", "2", "3"}


class _Sink:
    async def reply(self, question, *, initial_evidence, **kwargs):
        self.items = initial_evidence
        return {"text": "Evidence [S1].", "source_ids": ["S1"], "answerable": True,
                "metrics": {}, "outbound_messages": []}


async def test_two_complete_sources_fit_before_weak_candidates_consume_the_budget(env):
    # The opening and closing measurements cannot both fit in one excerpt.
    first = ("RFA 的待机时间为 65 小时。" + "The fixture was checked before each run. " * 75
             + "RFA 的连续工作时间为 9 小时。")
    second = "RFB 的刷新延迟为 23 ms。" + "A separate instrument recorded the readings. " * 30
    incidental = ("RFA 和 RFB 分别对应两个实验台，均采用标准接线。"
                  + "The test log includes a drawing of the connectors. " * 13)
    republish(env, env[3], first + "\n\n" + incidental, chunks=[first, incidental])
    republish(env, env[4], second)
    env[0].update_binding(env[5]["id"], expected_revision=1, scope_mode="selected",
                          document_ids=[env[3]["id"], env[4]["id"]], model_profile_id="default")
    sink = _Sink()
    chat = service(env, sink)

    async def ranked(snapshot, query, limit):
        by_text = {row["text"]: row for row in env[0].list_snapshot_chunks(snapshot)}
        return {"mode": "lexical", "items": [by_text[text] for text in (first, second, incidental)]}

    chat.retriever.search = ranked
    message = "RFA 的待机时间和连续工作时间各是多少，RFB 的刷新延迟是多少？"
    assert len(plan_question(message)) >= 2
    await chat.send_message(env[5]["id"], message, "intact-sources", analysis_depth="quick")
    wire = json.dumps(sink.items, ensure_ascii=False, separators=(",", ":"))
    assert len(wire) <= 5200
    assert {first, second} <= {item["evidence_text"] for item in sink.items}


@pytest.mark.parametrize("empty", [False, True])
async def test_compound_turn_retrieves_missing_requirement_keeps_budget_and_offsets(env, empty):
    prefix = "Technical introduction with no figures. " * 135
    first = "XRA and XRB have mean errors of 4 mm and 6 mm, respectively."
    second = "XRC has an accuracy of 8 mm in the same configuration."
    chunks = [prefix + first, "Overview of the test.", prefix + second]
    republish(env, env[3], "\n\n".join(chunks), chunks=chunks)
    sink, calls = _Sink(), []
    chat = service(env, sink)

    async def ranked(snapshot, query, limit):
        sources = env[0].list_snapshot_chunks(snapshot)
        calls.append(query)
        if len(calls) == 1:
            return {"mode": "lexical", "items": sources[:2]}
        return {"mode": "lexical", "items": [] if empty else sources[2:]}

    chat.retriever.search = ranked
    message = "XRA 与 XRB 的误差有何差异，XRC 的定位精度是多少？"
    result = await chat.send_message(env[5]["id"], message, "multi", analysis_depth="quick")
    assert len(calls) == 2 and calls[0] == message and "XRC" in calls[1] and "XRA" not in calls[1]
    wire = json.dumps(sink.items, ensure_ascii=False, separators=(",", ":"))
    assert len(wire) <= 5200 and len(sink.items) <= 8
    assert first in wire and (second in wire) != empty
    with env[-1]() as session:
        trace = session.get(KnowledgeRetrievalTraceModel, result["run_id"])
        stored = json.loads(trace.evidence_json)
        passes = json.loads(trace.timings_json)["retrieval_passes"]
    assert len(passes) == 2 and len(passes[0]["retrieval_top5"]) == 2
    assert len(stored) == len(sink.items)
    for row, sent in zip(stored, sink.items):
        span, = row["source_spans"]
        assert span["chunk_id"] == row["chunk_id"]
        assert row["evidence_text"] == sent["evidence_text"]
        assert any(body[span["start"]:span["end"]] == row["evidence_text"] for body in chunks)
