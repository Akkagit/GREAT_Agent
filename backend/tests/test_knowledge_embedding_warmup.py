"""Concurrent model loading uses small local resources and real embed logic."""
from concurrent.futures import ThreadPoolExecutor

import pytest

from great_agent.knowledge import embedding
from test_knowledge_embedding import Session, Tokenizer


def test_shared_warmup_cooldown_resource_changes_and_close(tmp_path, monkeypatch):
    model, tokenizer = tmp_path / "model", tmp_path / "tokenizer"
    model.write_bytes(b"test model")
    tokenizer.write_bytes(b"test tokenizer")
    hashes = []
    runs = []
    original = embedding.file_hash
    monkeypatch.setattr(embedding, "MODEL_SHA256", original(model))
    monkeypatch.setattr(embedding, "TOKENIZER_SHA256", original(tokenizer))
    monkeypatch.setattr(embedding, "file_hash", lambda path: hashes.append(path) or original(path))

    class Inference(Session):
        def run(self, outputs, feeds):
            runs.append(True)
            return super().run(outputs, feeds)

    def create_session(path):
        if unavailable:
            raise RuntimeError("test initialization failure")
        return Inference()

    options = dict(tokenizer_factory=lambda path: Tokenizer(), session_factory=create_session,
                   min_available_mb=0)
    first, second = [embedding.OnnxE5Embedding(model, tokenizer, **options) for _ in range(2)]
    unavailable = True
    with ThreadPoolExecutor(max_workers=4) as pool:
        jobs = [pool.submit(adapter.warmup) for adapter in [first, second] * 3]
        for job in jobs:
            with pytest.raises(embedding.EmbeddingUnavailable):
                job.result()
    assert hashes == [model, tokenizer] and not runs
    unavailable = False
    with pytest.raises(embedding.EmbeddingUnavailable, match="cooling"):
        second.embed_query("test")
    assert len(hashes) == 2
    # A changed resource invalidates the cooldown but still requires verification.
    model.write_bytes(b"broken")
    with pytest.raises(embedding.EmbeddingUnavailable, match="checksum"):
        second.warmup()
    assert len(hashes) == 3
    model.write_bytes(b"test model")
    with ThreadPoolExecutor(max_workers=4) as pool:
        snapshots = list(pool.map(lambda adapter: adapter.warmup(), [first, second] * 3))
    assert len(hashes) == 5 and len(runs) == 1
    assert all(set(row) == {"load_ms", "first_inference_ms"} for row in snapshots)
    first.close()
    assert len(second.embed_query("test")) == 384 and len(runs) == 2
    assert "warm_ms" in second.warmup()
    second.close()


def test_warmup_validates_inference_and_can_recover(tmp_path, monkeypatch):
    class Faulty(Session):
        def run(self, outputs, feeds):
            if faulty:
                return []
            return super().run(outputs, feeds)

    now = 100.0
    from types import SimpleNamespace
    monkeypatch.setattr(embedding, "time", SimpleNamespace(monotonic=lambda: now))
    model = embedding.OnnxE5Embedding(
        tmp_path / "model", tmp_path / "tokenizer", verify_resources=False,
        min_available_mb=0, tokenizer_factory=lambda _: Tokenizer(), session_factory=lambda _: Faulty(),
    )
    faulty = True
    with pytest.raises(embedding.EmbeddingUnavailable, match="warmup failed"):
        model.warmup()
    faulty = False
    with pytest.raises(embedding.EmbeddingUnavailable, match="cooling"):
        model.embed_query("test")
    now += 31
    assert "first_inference_ms" in model.warmup()
