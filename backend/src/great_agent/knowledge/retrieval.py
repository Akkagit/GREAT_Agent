"""Fixed-snapshot lexical/dense retrieval and rank fusion of immutable parents."""
from __future__ import annotations

import asyncio
from pathlib import Path
import time

from great_agent.db.knowledge_chat_repository import KnowledgeChatScopeChanged
from great_agent.knowledge.embedding import OnnxE5Embedding
from great_agent.knowledge.vector_index import QdrantVectorIndex


# Quick turns share 60 seconds between up to two searches and answer generation.
QUICK_SEMANTIC_TIMEOUT_SECONDS = 8
SEMANTIC_WARNINGS = {
    "resources_unconfigured": "Embedding resources are not configured.",
    "index_building": "Some semantic indices are still building.",
    "index_failed": "Some semantic indices could not be built.",
    "search_failed": "Semantic retrieval is unavailable.",
}


class KnowledgeRetriever:
    def __init__(self, repository, settings, root, *, dense=None):
        self.repository = repository
        self.settings = getattr(settings, "knowledge", settings)
        self.root = Path(root)
        self.dense = dense
        self._closed = False
        self._unavailable = False
        if dense is None and getattr(self.settings, "embedding_enabled", False):
            model = getattr(self.settings, "embedding_model_path", None)
            tokenizer = getattr(self.settings, "embedding_tokenizer_path", None)
            if model and tokenizer and Path(model).is_file() and Path(tokenizer).is_file():
                embedding = OnnxE5Embedding(model, tokenizer, min_available_mb=getattr(self.settings, "embedding_min_available_mb", 384))
                sessions = getattr(repository,"sessions",None)
                if getattr(getattr(getattr(sessions,"kw",{}).get("bind"),"dialect",None),"name",None) == "postgresql":
                    from great_agent.pg.search import PgVectorIndex
                    self.dense = PgVectorIndex(repository, embedding)
                else:
                    self.dense = QdrantVectorIndex(repository, embedding, self.root / "vectors")
            else:
                self._unavailable = True

    def _parent(self, snapshot, candidate):
        chunk_id = candidate.get("parent_chunk_id", candidate.get("chunk_id", candidate.get("id")))
        allowed = {(v["document_id"], v["version_id"]) for v in snapshot["document_versions"]}
        if (candidate.get("document_id"), candidate.get("version_id")) not in allowed:
            return None
        try:
            chunk = self.repository.read_snapshot_chunk(snapshot, chunk_id)
        except (KeyError, ValueError):
            return None
        if not chunk or (chunk.get("document_id"), chunk.get("version_id")) not in allowed:
            return None
        return chunk

    def start_indexing(self):
        if callable(getattr(self.dense, "start", None)):
            self.dense.start()

    async def search(self, snapshot: dict, query: str, limit=8):
        return await self.search_with_queries(snapshot, query, query, limit=limit)

    async def _lexical(self, snapshot, query):
        started = time.perf_counter()
        matches = await asyncio.to_thread(self.repository.search_snapshot, snapshot, query, limit=20)
        return matches["items"], (time.perf_counter() - started) * 1000

    async def _semantic(self, snapshot, query):
        started = time.perf_counter()
        total = len(snapshot["document_versions"])
        coverage = {"document_count": total, "ready_count": 0, "searched_count": 0,
                    "pending_count": 0, "failed_count": 0, "reason": "disabled"}
        matches = []
        if self.dense is not None:
            timeout = QUICK_SEMANTIC_TIMEOUT_SECONDS if snapshot.get("analysis_depth") == "quick" else None
            try:
                async with asyncio.timeout(timeout):
                    search_with_coverage = getattr(self.dense, "search_with_coverage", None)
                    if search_with_coverage is not None:
                        matches, coverage = await search_with_coverage(snapshot, query, limit=20)
                    else:
                        matches = await self.dense.search(snapshot, query, limit=20)
                        coverage = {**coverage, "ready_count": total, "searched_count": total}
                        coverage.pop("reason")
            except KnowledgeChatScopeChanged:
                raise
            except Exception:
                coverage["reason"] = "search_failed"
        elif self._unavailable:
            coverage["reason"] = "resources_unconfigured"
        return matches, coverage, (time.perf_counter() - started) * 1000

    async def search_with_queries(self, snapshot: dict, keyword_query: str, semantic_query: str, limit=8):
        if self._closed:
            raise RuntimeError("knowledge retriever is closed")
        if any(not isinstance(query, str) or not query.strip() or len(query) > 2000
               for query in (keyword_query, semantic_query)):
            raise ValueError("search query must contain 1–2000 characters")
        if not 1 <= limit <= 20:
            raise ValueError("retrieval limit must be 1–20")
        started = time.perf_counter()
        self.repository.revalidate_snapshot(snapshot)
        (lexical, lexical_ms), (dense, coverage, dense_ms) = await asyncio.gather(
            self._lexical(snapshot, keyword_query), self._semantic(snapshot, semantic_query))
        reason = coverage.get("reason")
        warning = SEMANTIC_WARNINGS.get(reason)
        mode = "hybrid" if coverage["searched_count"] else "lexical_degraded" if warning else "lexical"
        # Revalidate after both channels finish, before returning any source text.
        self.repository.revalidate_snapshot(snapshot)
        ranks, parents, candidates, spans = {}, {}, [], {}
        for channel, matches in (("lexical", lexical), ("dense", dense)):
            seen = set()
            parent_rank = 0
            for rank, candidate in enumerate(matches, 1):
                parent = self._parent(snapshot, candidate)
                if parent is None:
                    continue
                ident = parent["id"]
                parents[ident] = parent
                trace = {"channel": channel, "rank": rank, "chunk_id": ident,
                    "document_id": parent["document_id"], "version_id": parent["version_id"],
                    **({"segment_id": candidate["segment_id"]} if "segment_id" in candidate else {})}
                for field in ("score", "embedding_fingerprint"):
                    if field in candidate:
                        trace[field] = candidate[field]
                matched_spans = []
                if channel == "dense":
                    for span in candidate.get("source_spans", []):
                        if span.get("offset_unit") == "unicode_codepoint" and type(span.get("start")) is int and type(span.get("end")) is int:
                            if 0 <= span["start"] < span["end"] <= len(parent["text"]) and span.get("chunk_id", ident) == ident:
                                normalized = {"chunk_id": ident, **span}
                                matched_spans.append(normalized)
                                if normalized not in spans.setdefault(ident, []):
                                    spans[ident].append(normalized)
                    trace["source_spans"] = matched_spans
                candidates.append(trace)
                if ident not in seen:
                    seen.add(ident)
                    parent_rank += 1
                    ranks[ident] = ranks.get(ident, 0) + 1 / (60 + parent_rank)
        ordered = sorted(ranks, key=lambda ident: -ranks[ident])[:limit]
        items = []
        for ident in ordered:
            parent = parents[ident]
            # Evidence uses full immutable parents; hit spans remain separately
            # available for trace/highlight rather than claiming contiguous text.
            items.append({**parent, "rrf_score": ranks[ident],
                "source_spans": [{"chunk_id": ident, "start": 0, "end": len(parent["text"]), "offset_unit": "unicode_codepoint"}],
                "matched_source_spans": spans.get(ident, [])})
        result = {"mode": mode, "items": items, "candidates": candidates, "queries": [keyword_query],
                  "semantic_coverage": coverage,
                  "timings": {"lexical_ms": round(lexical_ms, 2), "dense_ms": round(dense_ms, 2),
                              "total_ms": round((time.perf_counter() - started) * 1000, 2)}}
        if warning:
            result["warning"] = warning
        return result

    async def close(self):
        if not self._closed:
            self._closed = True
            if self.dense:
                await self.dense.close()
