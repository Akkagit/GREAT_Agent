"""Rebuildable SQLite/Qdrant index, owned exclusively by one worker thread."""
from __future__ import annotations

import asyncio
from concurrent.futures import ThreadPoolExecutor
from hashlib import sha256
import json
from itertools import islice
import logging
from pathlib import Path
import time
from uuid import uuid4

from sqlalchemy import delete, func, select

from great_agent.db import knowledge_artifacts as artifacts
from great_agent.db.knowledge_chat_repository import KnowledgeChatScopeChanged
from great_agent.db.knowledge_models import (
    KnowledgeChunkModel as Chunk,
    KnowledgeDocumentModel as Document,
    KnowledgeVersionModel as Version,
)
from great_agent.knowledge.embedding import EmbeddingUnavailable


logger = logging.getLogger(__name__)
INDEX_BATCH_SIZE = 8
INDEX_RETRY_SECONDS = 60
INDEX_POLL_SECONDS = 5
PUBLISHED_VERSIONS = ("ready", "completed_with_warnings")


class QdrantVectorIndex:
    def __init__(self, repository, embedding, path):
        self.repository, self.embedding, self.path = repository, embedding, Path(path)
        self._executor = ThreadPoolExecutor(max_workers=1, thread_name_prefix="knowledge-vector")
        self._client = None
        self._builds = {}
        self._ready = {}
        self._missing = set()
        self._failures = {}
        self._initialization_lock = asyncio.Lock()
        self._build_lock = asyncio.Lock()
        self._background = None
        self._closed = False
        self.collection = "e5_" + embedding.fingerprint[:20]

    async def _run(self, callback, *args):
        return await asyncio.get_running_loop().run_in_executor(self._executor, callback, *args)

    def _open(self):
        if self._client is not None:
            return self._client
        from qdrant_client import QdrantClient, models
        self.path.mkdir(parents=True, exist_ok=True)
        client = QdrantClient(path=str(self.path))
        try:
            if not client.collection_exists(self.collection):
                client.create_collection(self.collection, vectors_config=models.VectorParams(
                    size=self.embedding.dimensions, distance=models.Distance.COSINE))
        except BaseException:
            client.close()
            raise
        self._client = client
        return client

    @staticmethod
    def _filter(**values):
        from qdrant_client import models
        return models.Filter(must=[models.FieldCondition(key=k, match=models.MatchValue(value=v)) for k, v in values.items()])

    def _generation(self, version_id):
        from great_agent.db.knowledge_chat_models import KnowledgeIndexGenerationModel as Generation, KnowledgeIndexSegmentModel as Segment
        with self.repository.sessions() as session:
            generations = session.scalars(select(Generation).where(Generation.version_id == version_id,
                Generation.embedding_fingerprint == self.embedding.fingerprint,
                Generation.tokenizer_fingerprint == self.embedding.tokenizer_fingerprint,
                Generation.config_fingerprint == self.embedding.config_fingerprint,
                Generation.dimensions == self.embedding.dimensions, Generation.status == "ready").order_by(Generation.created_at.desc())).all()
            if not generations:
                return None
            client = self._open()
            for generation in generations:
                count = client.count(self.collection, count_filter=self._filter(generation_id=generation.id), exact=True).count
                segments = session.scalar(select(func.count()).select_from(Segment).where(
                    Segment.generation_id == generation.id))
                if count == segments == generation.point_count and count > 0:
                    return generation.id
        return None

    def _start_generation(self, version_id):
        from great_agent.db.knowledge_chat_models import KnowledgeIndexGenerationModel as Generation, KnowledgeIndexSegmentModel as Segment
        # Check the model before claiming a generation or touching persistent vectors.
        self.embedding.embed_query("index readiness")
        client = self._open()
        generation_id = str(uuid4())
        with self.repository.sessions.begin() as session:
            abandoned = session.scalars(select(Generation.id).where(
                Generation.version_id == version_id,
                Generation.embedding_fingerprint == self.embedding.fingerprint,
                Generation.tokenizer_fingerprint == self.embedding.tokenizer_fingerprint,
                Generation.config_fingerprint == self.embedding.config_fingerprint,
                Generation.status.in_(("staging", "failed")),
            )).all()
            for previous in abandoned:
                client.delete(self.collection, points_selector=self._filter(generation_id=previous), wait=True)
                session.execute(delete(Segment).where(Segment.generation_id == previous))
                session.execute(delete(Generation).where(Generation.id == previous))
            session.add(Generation(id=generation_id, version_id=version_id,
                embedding_fingerprint=self.embedding.fingerprint,
                tokenizer_fingerprint=self.embedding.tokenizer_fingerprint,
                config_fingerprint=self.embedding.config_fingerprint,
                status="staging", dimensions=self.embedding.dimensions, point_count=0))
        return generation_id

    def _segments(self, chunks):
        for chunk in chunks:
            for ordinal, span in enumerate(self.embedding.split_passage(chunk["text"])):
                yield chunk, ordinal, span

    def _write_batch(self, generation_id, version_id, segments, remaining):
        from great_agent.db.knowledge_chat_models import KnowledgeIndexSegmentModel as Segment
        from qdrant_client import models
        batch = list(islice(segments, INDEX_BATCH_SIZE))
        if not batch:
            return 0
        if len(batch) > remaining:
            raise EmbeddingUnavailable("local semantic index point limit reached")
        rows, points = [], []
        for chunk, ordinal, span in batch:
            segment_id = str(uuid4())
            passage = chunk["text"][span["start"]:span["end"]]
            payload = {"segment_id": segment_id, "generation_id": generation_id,
                       "parent_chunk_id": chunk["id"], "document_id": chunk["document_id"], "version_id": version_id}
            rows.append(Segment(id=segment_id, generation_id=generation_id, parent_chunk_id=chunk["id"],
                ordinal=ordinal, source_spans_json=json.dumps([{"chunk_id": chunk["id"], **span}]),
                embedding_text_hash=sha256(("passage: " + passage).encode()).hexdigest(), embedding_text=passage))
            points.append(models.PointStruct(id=segment_id, vector=self.embedding.embed_passage(passage), payload=payload))
        with self.repository.sessions.begin() as session:
            session.add_all(rows)
        self._open().upsert(self.collection, points=points, wait=True)
        return len(batch)

    def _finish_generation(self, generation_id, count):
        from great_agent.db.knowledge_chat_models import KnowledgeIndexGenerationModel as Generation, KnowledgeIndexSegmentModel as Segment
        points = self._open().count(self.collection, count_filter=self._filter(generation_id=generation_id), exact=True).count
        with self.repository.sessions.begin() as session:
            segments = session.scalar(select(func.count()).select_from(Segment).where(Segment.generation_id == generation_id))
            if not count or points != count or segments != count:
                raise EmbeddingUnavailable("semantic index verification failed")
            generation = session.get(Generation, generation_id)
            generation.status, generation.point_count = "ready", count

    def _fail_generation(self, generation_id):
        from great_agent.db.knowledge_chat_models import KnowledgeIndexGenerationModel as Generation
        with self.repository.sessions.begin() as session:
            generation = session.get(Generation, generation_id)
            if generation is not None and generation.status == "staging":
                generation.status, generation.error_message = "failed", "semantic indexing interrupted or failed"

    async def _build(self, version_id, chunks):
        generation = await self._run(self._start_generation, version_id)
        count = 0
        try:
            segments = self._segments(chunks)
            while not self._closed:
                # Yield the single Qdrant owner between batches so search can run.
                added = await self._run(self._write_batch, generation, version_id, segments, 20000 - count)
                if not added:
                    await self._run(self._finish_generation, generation, count)
                    return generation
                count += added
            raise EmbeddingUnavailable("semantic index has closed")
        except BaseException:
            await self._run(self._fail_generation, generation)
            raise

    def _published_versions(self):
        canonical = func.coalesce(artifacts.Artifact.chunk_version_id, Version.id)
        with self.repository.sessions() as session:
            return list(session.scalars(select(canonical).select_from(Document)
                .join(Version, (Version.document_id == Document.id) & (Version.id == Document.active_version_id))
                .outerjoin(artifacts.Binding, artifacts.Binding.version_id == Version.id)
                .outerjoin(artifacts.Artifact, artifacts.Artifact.id == artifacts.Binding.artifact_id)
                .where(Document.enabled.is_(True), Version.status.in_(PUBLISHED_VERSIONS))
                .group_by(canonical).order_by(func.max(Document.updated_at).desc(), canonical)))

    def start(self):
        if self._background is None and not self._closed:
            self._background = asyncio.create_task(self._reconcile())

    async def _reconcile(self):
        while not self._closed:
            try:
                versions = await asyncio.to_thread(self._published_versions)
                # Discover existing generations across the library, but admit
                # only one background build before checking for newer versions.
                task = None
                for version in versions:
                    candidate = await self._ensure_version(version, schedule=task is None)
                    if task is None:
                        task = candidate
                if task is not None:
                    await asyncio.shield(task)
                    continue
            except Exception as error:
                logger.warning("knowledge_vector_reconcile_failed exception_type=%s", type(error).__name__)
            await asyncio.sleep(INDEX_POLL_SECONDS)

    def _scope(self, session, snapshot):
        self.repository._revalidate(session, snapshot)
        versions = {}
        for source in snapshot["document_versions"]:
            local = source["version_id"]
            artifact = artifacts.artifact_for(session, local)
            canonical = artifact.chunk_version_id if artifact else local
            versions.setdefault(canonical, []).append(source)
        return versions

    def _chunks_to_index(self, version_id, snapshot):
        with self.repository.sessions() as session:
            if snapshot is not None and version_id not in self._scope(session, snapshot):
                return []
            return [dict(row) for row in session.execute(select(Chunk.id, Chunk.document_id, Chunk.text)
                .where(Chunk.version_id == version_id, Chunk.text != "").order_by(Chunk.ordinal)).mappings()]

    def _record_failure(self, version_id, error):
        self._failures[version_id] = time.monotonic() + INDEX_RETRY_SECONDS
        logger.warning("knowledge_vector_index_failed version_id=%s exception_type=%s", version_id, type(error).__name__)

    async def _build_version(self, version_id, snapshot):
        try:
            async with self._build_lock:
                if self._closed:
                    return
                chunks = await asyncio.to_thread(self._chunks_to_index, version_id, snapshot)
                if self._closed:
                    return
                if not chunks:
                    raise EmbeddingUnavailable("published version has no text segments")
                self._ready[version_id] = await self._build(version_id, chunks)
                self._missing.discard(version_id)
        except KnowledgeChatScopeChanged:
            # Another authorized binding can still index the same published bytes.
            return
        except Exception as error:
            if not self._closed:
                self._record_failure(version_id, error)
        finally:
            self._builds.pop(version_id, None)

    async def _ensure_version(self, version_id, snapshot=None, *, schedule=True):
        async with self._initialization_lock:
            if self._closed or version_id in self._ready:
                return None
            if version_id in self._builds:
                return self._builds[version_id]
            retry_at = self._failures.get(version_id)
            if retry_at is not None and time.monotonic() < retry_at:
                return None
            self._failures.pop(version_id, None)
            if version_id not in self._missing:
                try:
                    ready = await self._run(self._generation, version_id)
                except Exception as error:
                    self._record_failure(version_id, error)
                    return None
                if ready:
                    self._ready[version_id] = ready
                    return None
                self._missing.add(version_id)
            if self._closed or not schedule:
                return None
            task = asyncio.create_task(self._build_version(version_id, snapshot))
            self._builds[version_id] = task
            return task

    def _localize(self, snapshot, hits, limit):
        with self.repository.sessions() as session:
            versions = self._scope(session, snapshot)
            parent_ids = {hit["parent_chunk_id"] for hit in hits}
            parents = {row.id: row for row in session.execute(select(Chunk.id, Chunk.version_id, Chunk.ordinal)
                       .where(Chunk.id.in_(parent_ids)))}
            local_versions = [source["version_id"] for sources in versions.values() for source in sources]
            local = {(row.version_id, row.ordinal): row for row in session.execute(
                select(Chunk.id, Chunk.version_id, Chunk.document_id, Chunk.ordinal)
                .where(Chunk.version_id.in_(local_versions), Chunk.ordinal.in_({p.ordinal for p in parents.values()})))}
            result = []
            for hit in hits:
                parent = parents.get(hit["parent_chunk_id"])
                if not parent or parent.version_id != hit["version_id"]:
                    continue
                for source in versions.get(parent.version_id, []):
                    row = local.get((source["version_id"], parent.ordinal))
                    if row is None or row.document_id != source["document_id"]:
                        continue
                    spans = [{**span, "chunk_id": row.id} for span in hit["source_spans"]
                             if span.get("chunk_id") == parent.id]
                    if spans:
                        result.append({**hit, "document_id": row.document_id, "version_id": row.version_id,
                                       "parent_chunk_id": row.id, "source_spans": spans})
            return result[:limit]

    def _search(self, generation_ids, query, limit):
        from great_agent.db.knowledge_chat_models import KnowledgeIndexGenerationModel as Generation, KnowledgeIndexSegmentModel as Segment
        from qdrant_client import models
        vector = self.embedding.embed_query(query)
        hits = self._open().query_points(self.collection, query=vector, query_filter=models.Filter(must=[
            models.FieldCondition(key="generation_id", match=models.MatchAny(any=generation_ids))]),
            limit=limit, with_payload=True, with_vectors=False).points
        result = []
        with self.repository.sessions() as session:
            for hit in hits:
                payload = hit.payload or {}
                segment = session.get(Segment, str(hit.id))
                generation = session.get(Generation, payload.get("generation_id", ""))
                if (not segment or not generation or generation.status != "ready"
                        or segment.generation_id != generation.id or generation.id not in generation_ids):
                    continue
                if generation.embedding_fingerprint != self.embedding.fingerprint or generation.version_id != payload.get("version_id"):
                    continue
                if segment.parent_chunk_id != payload.get("parent_chunk_id"):
                    continue
                result.append({"segment_id": segment.id, "generation_id": generation.id, "version_id": generation.version_id,
                               "parent_chunk_id": segment.parent_chunk_id, "score": float(hit.score),
                               "source_spans": json.loads(segment.source_spans_json), "embedding_fingerprint": self.embedding.fingerprint})
        return result

    async def search_with_coverage(self, snapshot, query, limit=20):
        if self._closed:
            raise EmbeddingUnavailable("semantic index has closed")
        with self.repository.sessions() as session:
            versions = self._scope(session, snapshot)
        schedule = self._background is None or snapshot.get("scope_mode") == "selected"
        for version in versions:
            await self._ensure_version(version, snapshot, schedule=schedule)
        ready = [version for version in versions if version in self._ready]
        failed = sum(len(sources) for version, sources in versions.items() if version in self._failures)
        total = sum(len(sources) for sources in versions.values())
        ready_count = sum(len(versions[version]) for version in ready)
        coverage = {"document_count": total, "ready_count": ready_count, "searched_count": 0,
                    "pending_count": total - ready_count - failed, "failed_count": failed}
        if failed:
            coverage["reason"] = "index_failed"
        elif coverage["pending_count"]:
            coverage["reason"] = "index_building"
        if not ready:
            return [], coverage
        try:
            hits = await self._run(self._search, [self._ready[version] for version in ready], query, limit)
        except Exception as error:
            logger.warning("knowledge_vector_query_failed exception_type=%s", type(error).__name__)
            return [], {**coverage, "reason": "search_failed"}
        coverage["searched_count"] = ready_count
        return self._localize(snapshot, hits, limit), coverage

    async def search(self, snapshot, query, limit=20):
        items, coverage = await self.search_with_coverage(snapshot, query, limit)
        if coverage["document_count"] and not coverage["searched_count"]:
            if coverage.get("reason") == "index_building":
                raise EmbeddingUnavailable("semantic index is building; lexical retrieval remains available")
            raise EmbeddingUnavailable("semantic index is unavailable; lexical retrieval remains available")
        return items

    async def close(self):
        if self._closed:
            return
        self._closed = True
        if self._background is not None:
            self._background.cancel()
            await asyncio.gather(self._background, return_exceptions=True)
        if self._builds:
            await asyncio.gather(*list(self._builds.values()), return_exceptions=True)
        def close_owner():
            if self._client is not None:
                self._client.close()
                self._client = None
            self.embedding.close()
        await self._run(close_owner)
        self._executor.shutdown(wait=True)
