"""Exercise the ordinary PG hydration path with deterministic lexical candidates."""
from types import SimpleNamespace

import pytest
from sqlalchemy import event, text

from great_agent.db import knowledge_repository
from great_agent.knowledge.access import principal
from great_agent.pg import search
from test_knowledge_repository import parsed, publish, repo as repo, upload


def test_ordinary_search_batches_and_rechecks_scope(repo, monkeypatch):
    repository, engine = repo
    base, foreign = [repository.create_base(name)["id"] for name in ("target", "unrelated")]
    payload = parsed()
    payload["chunks"] = [{**payload["chunks"][0], "ordinal": i} for i in range(50)]
    source = publish(repository, upload(repository, foreign), payload=payload)
    document = publish(repository, upload(repository, base), payload=payload)
    other = publish(repository, upload(repository, base, digest="b" * 64))
    disabled = publish(repository, upload(repository, base, digest="c" * 64))
    chunks = repository.list_chunks(document["id"])["items"]
    rejected = [repository.list_chunks(d["id"])["items"][0]["id"] for d in (source, other, disabled)]
    repository.set_enabled(disabled["id"], False)
    with engine.begin() as conn:
        conn.execute(text("CREATE TABLE IF NOT EXISTS tool_imports "
                          "(id TEXT, document_id TEXT, provenance TEXT, created_at TEXT)"))
    candidates = [(row["id"], float(row["ordinal"])) for row in reversed(chunks)]
    monkeypatch.setattr(knowledge_repository, "pg", SimpleNamespace(postgres=lambda _: True))
    monkeypatch.setattr(search, "lexical", lambda *a, **kw: candidates[:a[3]])
    counts = []
    statements = []

    def count(*args):
        statements.append(args[2])

    event.listen(engine, "before_cursor_execute", count)
    try:
        for limit in (1, 5, 20, 50):
            statements.clear()
            items = repository.search(base, "clock", limit=limit)["items"]
            counts.append(len(statements))
            assert [(row["chunk_id"], row["score"]) for row in items] == candidates[:limit]
            assert all(row["document_id"] == document["id"] and row["text"]
                       and row["title"] == "A paper" for row in items)
        assert len(set(counts)) == 1
    finally:
        event.remove(engine, "before_cursor_execute", count)

    candidates[:0] = [(key, 100.0) for key in rejected]
    found = repository.search(base, "clock", [document["id"], disabled["id"]])["items"]
    assert not set(rejected).intersection(row["id"] for row in found)

    def revoke(session, *args, **kwargs):
        session.execute(text("UPDATE knowledge_base_access SET publication_status='draft' WHERE base_id=:id"),
                        {"id": base})
        return candidates[-1:]

    monkeypatch.setattr(search, "lexical", revoke)
    token = principal.set("account:reader")
    try:
        with pytest.raises(knowledge_repository.KnowledgeNotFound):
            repository.search(base, "clock")
    finally:
        principal.reset(token)
