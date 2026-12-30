"""PG model startup must not stall quick lexical queries."""

import asyncio
import threading
from types import SimpleNamespace

import pytest

from great_agent.pg.search import PgVectorIndex


@pytest.mark.parametrize("failed", [False, True])
async def test_pg_warmup_quick_fallback_and_recovery(failed):
    release = threading.Event()
    started = threading.Event()
    pending = threading.Event()
    calls = []

    def warmup():
        started.set()
        assert release.wait(5)
        if failed:
            raise RuntimeError("transient model failure")

    repo = SimpleNamespace(revalidate_snapshot=lambda snap: calls.append("scope"))
    model = SimpleNamespace(
        warmup=warmup,
        embed_query=lambda q: calls.append(q) or [1.0] * 384,
        close=lambda: calls.append("closed"),
    )
    index = PgVectorIndex(repo, model)
    index._pending = lambda: pending.set()
    index.query = lambda *args: ([], {"searched_count": 1})
    snapshot = {"analysis_depth": "quick", "document_versions": [{}]}
    try:
        index.start()
        index.start()
        assert await asyncio.to_thread(started.wait, 3)
        hits, coverage = await index.search_with_coverage(snapshot, "early")
        assert not hits and coverage["reason"] == "model_loading"
        assert coverage["pending_count"] == 1 and coverage["searched_count"] == 0
        assert calls == ["scope"]
        release.set()
        assert await asyncio.to_thread(pending.wait, 3)
        _, coverage = await index.search_with_coverage(snapshot, "ready")
        assert coverage["searched_count"] == 1
        assert calls == ["scope", "scope", "ready"]
    finally:
        release.set()
        await index.close()
    assert calls[-1] == "closed"
