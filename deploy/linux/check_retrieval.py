"""Paired one-document top-five evaluation on a disposable PG clone and a SQLite copy."""

import argparse
import asyncio
import json
import os
import shutil
import tempfile
from pathlib import Path

from great_agent.config import AppSettings
from great_agent.db.engine import create_engine_and_session_factory
from great_agent.db.knowledge_chat_repository import KnowledgeChatRepository
from great_agent.knowledge.retrieval import KnowledgeRetriever
from great_agent.pg.runtime import DatabaseContext
from sqlalchemy import text

CHANNELS = ("sqlite_fts5", "pg_lexical", "sqlite_qdrant", "pg_hybrid")


def match_source(ctx, sqlite, sha):
    with ctx.engine.connect() as conn:
        base, doc, version = conn.execute(
            text("""SELECT d.base_id,d.id,d.active_version_id
          FROM app.knowledge_documents d
          JOIN app.knowledge_blobs b ON b.id=d.blob_id
          JOIN app.knowledge_base_access a ON a.base_id=d.base_id
          WHERE b.sha256=:sha AND a.visibility='shared' AND a.publication_status='published'
          AND d.enabled AND d.active_version_id IS NOT NULL"""),
            {"sha": sha},
        ).one()
        query = text("""SELECT id,ordinal,text,section FROM knowledge_chunks
                        WHERE version_id=:v ORDER BY ordinal""")
        chunks = conn.execute(query, {"v": version}).all()
    with sqlite.connect() as conn:
        assert chunks and chunks == conn.execute(query, {"v": version}).all()
    return base, doc, version, {item.id: item.ordinal for item in chunks}


def snapshot(repo, base, doc, version):
    conv = repo.create_conversation(base_id=base, document_ids=[doc])
    with repo.sessions() as session:
        frozen = repo._snapshot(session, *repo._conversation(session, conv["id"]))
    (source,) = frozen["document_versions"]
    assert (source["document_id"], source["version_id"]) == (doc, version)
    return frozen


async def evaluate(config, ctx, tmp, labels):
    engine, factory = create_engine_and_session_factory(tmp / "app.db")
    old = KnowledgeChatRepository(factory)
    new = KnowledgeChatRepository(ctx.sessions)
    base, doc, version, ordinals = match_source(ctx, engine, labels["document_sha256"])
    before = snapshot(old, base, doc, version)
    after = snapshot(new, base, doc, version)
    a = KnowledgeRetriever(old, config.knowledge, tmp / "qdrant")
    b = KnowledgeRetriever(new, config.knowledge, tmp / "pg")

    def lexical(repo, snap, query):
        return [
            ordinals[r["chunk_id"]]
            for r in repo.search_snapshot(snap, query, limit=5)["items"]
        ]

    async def hybrid(retriever, snap, query):
        result = await retriever.search(snap, query, limit=5)
        assert (
            result["mode"] == "hybrid"
            and result["semantic_coverage"]["searched_count"] == 1
        )
        if retriever is b:
            stats = result["semantic_coverage"]
            assert not stats.get("reason") and stats["parent_count"] > 0
            assert stats["vector_count"] == stats["expected_segment_count"] > 0
            channels = {t["channel"] for t in result["candidates"]}
            assert "dense" in channels
            if any(t.get("lexical_generation") for t in result["candidates"]):
                assert stats["fused"] and any(
                    "fusion_components" in t for t in result["candidates"]
                )
        return [ordinals[item["id"]] for item in result["items"]]

    try:
        job = await a.dense._ensure_version(version, before)
        if job:
            await job
        assert version in a.dense._ready
        results = []
        for case in labels["cases"]:
            query = case["query"]
            expected = set(case["expected"])
            if not expected or not expected <= set(ordinals.values()):
                raise ValueError("invalid evidence label")
            hits = [
                lexical(old, before, query),
                lexical(new, after, query),
                await hybrid(a, before, query),
                await hybrid(b, after, query),
            ]
            ranks = [
                next(
                    (
                        position
                        for position, ordinal in enumerate(rows, 1)
                        if ordinal in expected
                    ),
                    0,
                )
                for rows in hits
            ]
            results.append(dict(id=case["id"], rank=ranks, top5=hits))
        return results
    finally:
        await a.close()
        await b.close()
        engine.dispose()


def main(args):
    config = AppSettings.load(args.config, {})
    db = config.database
    if (
        not __debug__
        or config.profile != "cloud"
        or db.site != "lab"
        or not db.database.startswith("great_lab_")
        or db.database != os.environ["PGDATABASE"]
        or db.socket != Path(os.environ["PGHOST"])
        or db.port != int(os.environ["PGPORT"])
        or not config.knowledge.embedding_enabled
        or args.report.exists()
    ):
        raise RuntimeError("new report, local model and disposable lab clone required")
    labels = json.loads(args.labels.read_text("utf-8"))
    if len(labels["cases"]) < 30 or len(
        {item["id"] for item in labels["cases"]}
    ) != len(labels["cases"]):
        raise ValueError("at least 30 distinct cases required")
    ctx = DatabaseContext(db, config.project_root, config.run_root)
    try:
        with tempfile.TemporaryDirectory() as folder:
            tmp = Path(folder)
            shutil.copyfile(args.snapshot / "app.db", tmp / "app.db")
            results = asyncio.run(evaluate(config, ctx, tmp, labels))
    finally:
        ctx.engine.dispose()
    counts = [sum(item["rank"][i] > 0 for item in results) for i in range(4)]
    with args.report.open("x", encoding="utf-8") as stream:
        json.dump(dict(channels=CHANNELS, counts=counts, results=results), stream)
    print("paired top-five", len(results), dict(zip(CHANNELS, counts)))
    assert counts[1] >= counts[0] and counts[3] >= counts[2]
    if args.baseline:
        prior = json.loads(args.baseline.read_text("utf-8"))
        assert prior["channels"] == list(CHANNELS)
        assert [r["id"] for r in prior["results"]] == [r["id"] for r in results]
        for old, new in zip(prior["results"], results, strict=True):
            assert old["top5"][::2] == new["top5"][::2], "SQLite control changed"
        for i in (1, 3):
            lost = [
                new["id"]
                for old, new in zip(prior["results"], results, strict=True)
                if old["rank"][i] and not new["rank"][i]
            ]
            print(CHANNELS[i], "lost against baseline", lost)
            assert counts[i] >= prior["counts"][i], "PG recall regression"
    for case, result in zip(labels["cases"], results):
        if case.get("critical"):
            assert result["rank"][1] and result["rank"][3], "critical evidence missing"


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    for arg in ("config", "snapshot", "labels", "report"):
        parser.add_argument(arg, type=Path)
    parser.add_argument(
        "--baseline", type=Path, help="previous accepted report on the same labels"
    )
    main(parser.parse_args())
