"""PG parent fusion, scope checks and separate evidence for split tables."""
from types import SimpleNamespace
import json

import pytest
from sqlalchemy import event

from great_agent.db import knowledge_chat_repository as chat_repository
from great_agent.db.knowledge_chat_models import KnowledgeRetrievalTraceModel
from great_agent.knowledge.retrieval import KnowledgeRetriever
from great_agent.services.knowledge_chat_service import KnowledgeChatService
from test_knowledge_chat_evidence import CallbackEngine, republish
import test_knowledge_chat_repository as chat_fixtures
from test_knowledge_chat_repository import evidence_for
from test_knowledge_chat_service import service
from test_knowledge_repository import parsed, publish


env = chat_fixtures.env
SNAPSHOT = {"document_versions": [{"document_id": "d", "version_id": "v"}]}


def _parent(ident, **values):
    return {"id": ident, "chunk_id": ident, "document_id": "d", "version_id": "v",
            "text": "immutable text", **values}


def _segment(ident, segment, start=0):
    return {"parent_chunk_id": ident, "document_id": "d", "version_id": "v",
            "segment_id": segment, "source_spans": [
                {"start": start, "end": start + 3, "offset_unit": "unicode_codepoint"}]}


class _PgRepository:
    sessions = SimpleNamespace(kw={"bind": SimpleNamespace(dialect=SimpleNamespace(name="postgresql"))})

    def __init__(self, lexical, coverage):
        self.lexical = lexical
        self.coverage = coverage
        self.calls = []

    def revalidate_snapshot(self, snapshot):
        assert snapshot == SNAPSHOT

    def search_snapshot(self, snapshot, query, limit, *, ids_only):
        assert ids_only and limit == 20 and query == "C59"
        return {"lexical_generation": 12, "items": [
            {"chunk_id": ident, "score": score} for ident, score in self.lexical]}

    def read_retrieval_parents(self, snapshot, query, chunk_ids, *, include_coverage, generation):
        assert generation == 12
        self.calls.append((query, chunk_ids, include_coverage))
        return {i: _parent(i) for i in chunk_ids if i != "foreign"}, self.coverage if include_coverage else None


async def _retrieve(tmp_path, repo, segments):
    async def search(snapshot, query, limit):
        assert query == "semantic question" and limit == 20
        return segments

    retriever = KnowledgeRetriever(repo, SimpleNamespace(), tmp_path, dense=SimpleNamespace(search=search))
    return await retriever.search_with_queries(SNAPSHOT, "C59", "semantic question")


async def test_pg_union_fusion_counts_each_parent_once_and_keeps_raw_rrf(tmp_path):
    repo = _PgRepository([("rare", 10), ("middle", 6), ("common", 2)],
                         {"rare": 1.0, "dense": 0.8, "common": 0.05})
    segments = [_segment("common", "s1"), _segment("common", "s2", 5),
                _segment("dense", "s3"), _segment("foreign", "s4"),
                {**_segment("rare", "s5"), "version_id": "forged"}]
    result = await _retrieve(tmp_path, repo, segments)
    assert repo.calls == [("C59", ["rare", "middle", "common", "dense", "foreign"], True)]
    rare, common, middle, dense = result["items"]
    assert [i["id"] for i in result["items"]] == ["rare", "common", "middle", "dense"]
    assert rare["fusion_score"] == pytest.approx(1.3)
    assert rare["rrf_score"] == pytest.approx(1 / 61)
    assert common["rrf_score"] == pytest.approx(1 / 61 + 1 / 63)
    assert middle["fusion_components"]["L"] == 0.3
    assert dense["fusion_components"] == pytest.approx({"R": 30.5 / 62, "L": 0.0, "C": 0.16})
    assert [s["start"] for s in common["matched_source_spans"]] == [0, 5]
    traces = [t for t in result["candidates"] if t["channel"] == "dense"]
    assert [t["parent_rank"] for t in traces] == [1, 1, 2]
    assert [t["rank"] for t in traces] == [1, 2, 3]
    assert traces[0]["fusion_score"] == common["fusion_score"]
    assert traces[0]["lexical_generation"] == "12"
    assert "foreign" not in str(result) and "forged" not in str(result)


async def test_pg_equal_lexical_scores_and_ties_preserve_first_parent_order(tmp_path):
    repo = _PgRepository([("a", 2), ("b", 2)], {})
    result = await _retrieve(tmp_path, repo, [_segment("b", "s1"), _segment("a", "s2")])
    assert [i["id"] for i in result["items"]] == ["a", "b"]
    assert [i["fusion_components"]["L"] for i in result["items"]] == [0.0, 0.0]


@pytest.mark.parametrize("lexical,dense", [([("a", 3), ("b", 1)], []),
                                            ([], [_segment("a", "s1"), _segment("b", "s2")])])
async def test_pg_single_channel_keeps_order_without_fusion(tmp_path, lexical, dense):
    repo = _PgRepository(lexical, {"b": 1.0})
    result = await _retrieve(tmp_path, repo, dense)
    assert repo.calls == [("C59", ["a", "b"], False)]
    assert [i["id"] for i in result["items"]] == ["a", "b"]
    assert all("fusion_score" not in i for i in result["items"])


def test_batch_reads_local_parents_once_preserving_history_and_scope(env, monkeypatch):
    from great_agent.pg import search

    repo, knowledge, base, first, _, conversation, sessions = env
    republish(env, first, "A\n\nB", chunks=["A", "B"])
    _, _, snapshot = repo.claim_turn(conversation["id"], "C59", "batch-scope", 60)
    chunks = repo.list_snapshot_chunks(snapshot)
    ids = [c["id"] for c in chunks]
    job = knowledge.queue_reparse(first["id"], "baseline", "replacement")
    publish(knowledge, {"document": first, "job": job}, payload=parsed("replacement"))
    statements = []
    calls = []

    def lexical(session, library, query, limit, docs, versions, *, expanded, return_generation):
        assert return_generation and expanded
        return [(ids[0], 2.0)], 12

    def coverage(session, library, query, local_ids, docs, versions, *, generation):
        assert generation == 12
        calls.append((library, query, set(local_ids), docs, versions))
        return {ids[0]: 0.6}

    def observe(conn, cursor, statement, parameters, context, executemany):
        if "knowledge_chunks" in statement:
            statements.append(statement)

    # Run the PG repository branch against the same relational schema with a
    # stand-in for the postings query. The access layer still checks the real ACL.
    monkeypatch.setattr(chat_repository, "pg", SimpleNamespace(postgres=lambda _: True))
    monkeypatch.setattr(search, "lexical", lexical)
    monkeypatch.setattr(search, "lexical_coverage", coverage)
    lexical_hits = repo.search_snapshot(snapshot, "C59", ids_only=True)
    assert lexical_hits["items"] == [{"chunk_id": ids[0], "score": 2.0}]
    engine = sessions.kw["bind"]
    event.listen(engine, "before_cursor_execute", observe)
    try:
        result, values = repo.read_retrieval_parents(snapshot, "C59", ids + ["outside"], include_coverage=True,
                                                     generation=lexical_hits["lexical_generation"])
    finally:
        event.remove(engine, "before_cursor_execute", observe)
    assert len(statements) == 1
    assert [result[i] for i in ids] == chunks
    assert calls == [(base["id"], "C59", set(ids), [first["id"]], [chunks[0]["version_id"]])]
    assert values == {ids[0]: 0.6}
    knowledge.set_enabled(first["id"], False)
    with pytest.raises(chat_repository.KnowledgeChatScopeChanged):
        repo.read_retrieval_parents(snapshot, "C59", ids, include_coverage=True)
    assert len(calls) == 1


async def test_pg_trace_round_trip_validates_each_span_against_fresh_parents(env, monkeypatch, tmp_path):
    from great_agent.pg import search

    repo = env[0]
    run, _, snapshot = repo.claim_turn(env[5]["id"], "ambiguity", "pg-trace", 60)
    evidence = evidence_for(repo, snapshot)
    ident = evidence["chunk_id"]
    monkeypatch.setattr(chat_repository, "pg", SimpleNamespace(postgres=lambda _: True, lock=chat_repository.pg.lock))
    monkeypatch.setattr(search, "lexical", lambda *args, **kwargs: ([(ident, 1.5)], 7))
    monkeypatch.setattr(search, "lexical_coverage", lambda *args, **kwargs: {ident: 0.75})

    async def dense(snapshot, query, limit):
        return [{"parent_chunk_id": ident, "document_id": evidence["document_id"],
                 "version_id": evidence["version_id"], "segment_id": "segment"}]

    wrapper = SimpleNamespace(sessions=_PgRepository.sessions, revalidate_snapshot=repo.revalidate_snapshot,
                              search_snapshot=repo.search_snapshot, read_retrieval_parents=repo.read_retrieval_parents)
    retriever = KnowledgeRetriever(wrapper, SimpleNamespace(), tmp_path, dense=SimpleNamespace(search=dense))
    result = await retriever.search(snapshot, "ambiguity")
    kwargs = dict(queries=result["queries"], candidates=result["candidates"], outbound_messages=[],
                  budget={}, timings=result["timings"], mode=result["mode"])
    with monkeypatch.context() as local:
        local.setattr(repo, "_chunk", lambda *args: pytest.fail("unexpected individual parent read"))
        repo.save_trace(run.id, evidence=[evidence], **kwargs)
        forged = {**evidence, "source_spans": [{**evidence["source_spans"][0], "chunk_id": "outside"}]}
        with pytest.raises(chat_repository.KnowledgeChatValidationError):
            repo.save_trace(run.id, evidence=[forged], **kwargs)
    with env[-1]() as session:
        trace = session.get(KnowledgeRetrievalTraceModel, run.id)
        first, second = json.loads(trace.candidates_json)
        assert first["fusion_score"] == second["fusion_score"] == pytest.approx(1.15)
        assert second["lexical_generation"] == "7"
        assert json.loads(trace.evidence_json) == [evidence]
    repo.complete_turn(run.id, answer="Evidence [S1].", source_ids=["S1"], timings={})


async def test_split_caption_without_explicit_table_request_is_separately_citable(env):
    header = "Types and validity\n\n表 6-12 信息标称有效期"
    rows = "表 6-12 信息标称有效期\n\n类别 | 秒\n轨道 | 96\n偏差 | 86400\n钟差 | 12"
    republish(env, env[3], header + "\n\n" + rows, chunks=[header, rows])

    async def inspect(search, read):
        result = await search("信息类型的标称有效期是多少秒")
        assert [i["evidence_text"] for i in result["items"]] == [header, rows]
        return {"text": "Validity [S1] [S2].", "source_ids": ["S1", "S2"], "answerable": True,
                "metrics": {}, "outbound_messages": []}

    async def ranked(snapshot, query, limit):
        return {"mode": "lexical", "items": env[0].list_snapshot_chunks(snapshot)[:1]}

    chat = service(env, CallbackEngine(inspect))
    chat.retriever.search = ranked
    result = await chat.send_message(env[5]["id"], "question", "implicit-split-table")
    with env[-1]() as session:
        trace = session.get(KnowledgeRetrievalTraceModel, result["run_id"])
        evidence = json.loads(trace.evidence_json)
        candidate, = json.loads(trace.candidates_json)
        search_pass, = json.loads(trace.timings_json)["retrieval_passes"]
    ids = [item["chunk_id"] for item in evidence]
    assert len(set(ids)) == 2
    assert candidate["related_chunk_id"] == ids[0] and candidate["chunk_id"] == ids[1]
    assert candidate["section_role"] == "table_body" and candidate["table_number"] == "6-12"
    assert search_pass["retrieval_top5"] == ids[:1]
    assert search_pass["evidence_source_ids"] == ["S1", "S2"]


@pytest.mark.parametrize("change", [{"version_id": "other"}, {"document_id": "other"},
                                    {"ordinal": 4}, {"locations": [{"page_index": 1}]},
                                    {"text": "Table 6-13\nA | B"}, {"text": "ordinary discussion"}])
async def test_implicit_table_matching_rejects_unrelated_neighbors(change):
    anchor = _parent("a", ordinal=2, text="Summary\nTable 6-12", locations=[{"page_index": 0}])
    neighbor = _parent("b", ordinal=3, kind="table", text="Table 6-12\nA | B", locations=[{"page_index": 0}])
    repository = SimpleNamespace(following_snapshot_chunks=lambda *_: {"a": {**neighbor, **change}})
    chat = SimpleNamespace(repository=repository)
    original = [_parent("first"), anchor]
    assert await KnowledgeChatService._table_context(chat, SNAPSHOT, "validity", original) == (original, [])
