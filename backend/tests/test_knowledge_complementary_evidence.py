"""Evidence packing is separate from the immutable ranking."""

import json

from great_agent.db.knowledge_chat_models import KnowledgeRetrievalTraceModel
from test_knowledge_chat_evidence import CallbackEngine, republish
import test_knowledge_chat_repository as chat_fixtures
from test_knowledge_chat_service import service

from great_agent.services.knowledge_chat_service import (
    _comparison_followup,
    _numeric_companion,
)


env = chat_fixtures.env


def test_quantity_evidence_is_local_and_does_not_change_rankings():
    items = [
        dict(document_id="d", version_id="v", text=t, chunk_id=str(i))
        for i, t in enumerate(
            [
                "Correction protocol",
                "Part A",
                "Part B",
                "the system can transmit atmost9-satellites",
            ]
        )
    ]
    q = "短消息最多能传多少颗卫星？"
    assert _numeric_companion(q, items) is items[-1]
    assert _numeric_companion("短消息的编码过程是什么？", items) is None
    assert _numeric_companion(q, [items[-1], items[0]]) is None
    assert [x["chunk_id"] for x in items] == ["0", "1", "2", "3"]
    for field in ("document_id", "version_id"):
        assert _numeric_companion(q, [items[0], {**items[-1], field: "other"}]) is None


def test_separate_comparison_question_uses_only_terms_in_the_second_clause():
    assert _comparison_followup("两者有何差异？") is None
    assert _comparison_followup("两者有何差异，尤其在城市中？") is None
    assert _comparison_followup("讨论相位，单频解的平均收敛时间是多少？") is None
    followup = _comparison_followup("两厂时钟有何差异，单频解的平均收敛时间是多少？")
    assert "单频解" in followup and "single-frequency" in followup
    assert "dual-frequency" not in followup and "两厂" not in followup


async def test_capacity_excerpt_is_anchored_to_numeric_sentence(env):
    intro = "A protocol description. " * 75
    prefix = "Unrelated background. " * 210 + "\n"
    statement = "A single message covers at most 9 satellites."
    body = prefix + statement
    republish(env, env[3], intro + "\n\n" + body, chunks=[intro, body])

    async def ranked(snapshot, query, limit):
        items = env[0].list_snapshot_chunks(snapshot)[:2]
        items[1]["matched_source_spans"] = [{"start": 0}]
        return {"mode": "lexical", "items": items}

    async def inspect(search, read):
        result = await search("一条短消息最多能覆盖多少颗卫星？")
        assert [v["evidence_text"] for v in result["items"]] == [intro, statement]
        return {"text": "Capacity [S2].", "source_ids": ["S2"], "answerable": True,
                "metrics": {}, "outbound_messages": []}

    chat = service(env, CallbackEngine(inspect))
    chat.retriever.search = ranked
    result = await chat.send_message(env[5]["id"], "question", "capacity-excerpt")
    with env[-1]() as session:
        trace = session.get(KnowledgeRetrievalTraceModel, result["run_id"])
        source = json.loads(trace.evidence_json)[1]
        search_pass = json.loads(trace.timings_json)["retrieval_passes"][0]
    span, = source["source_spans"]
    assert span["start"] == len(prefix) and span["end"] == len(body)
    assert search_pass["constraint_chunk_id"] == source["chunk_id"]
