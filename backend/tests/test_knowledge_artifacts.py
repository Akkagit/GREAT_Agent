"""Cross-library content reuse, lease recovery, and upgrade of retained physical rows."""
from pathlib import Path

from alembic import command
import pytest
from sqlalchemy import text

from great_agent.db.knowledge_chat_repository import KnowledgeChatRepository, KnowledgeChatValidationError
from great_agent.db.knowledge_repository import KnowledgeNotFound
from great_agent.knowledge.access import principal
from great_agent.knowledge.parsers import parse_document
from test_knowledge_parse_cache import repository, upload  # noqa: F401


def parse(tmp_path, body="A useful observation."):
    path = tmp_path / "input.txt"
    path.write_text(body, encoding="utf-8")
    return parse_document(path, "text/plain").model_dump(mode="json")


@pytest.mark.parametrize("restore_original", [False, True])
def test_reuse_tracks_latest_extraction_then_chunk_policy(repository, tmp_path, restore_original):
    repo = repository
    payload = parse(tmp_path)
    descriptor = {**payload["parser"], "adapter_version": "test"}
    alt = {**descriptor, "config": {**descriptor["config"], "target_estimated_tokens": 3}}
    source, first = upload(repo, "initial")
    repo.publish_job(first["id"], "worker", payload, cache_descriptor=descriptor)
    old, earlier = upload(repo, "old_policy")
    repo.reuse_parsed_job(earlier["id"], "worker", alt)
    old_chunks = repo.list_chunks(old["id"])["items"]
    def force(data, token):
        repo.queue_reparse(source["id"], "pdfplumber", token)
        job = repo.claim_job("worker")
        assert repo.publish_job(job["id"], "worker", data, cache_descriptor=descriptor)
    force(parse(tmp_path, "Replacement extraction."), "force-b")
    if restore_original:
        force(payload, "back-to-a")
    later, job = upload(repo, "latest")
    assert repo.reuse_parsed_job(job["id"], "worker", descriptor if restore_original else alt)
    content = "".join(c["text"].replace(" ", "") for c in repo.list_chunks(later["id"])["items"])
    assert content == ("Ausefulobservation." if restore_original else "Replacementextraction.")
    assert repo.list_chunks(old["id"])["items"] == old_chunks


def test_fts_generation_refresh_reindexes_only_physical_rows(repository, tmp_path, monkeypatch):
    from great_agent.db import knowledge_artifacts as artifacts
    repo = repository
    payload = parse(tmp_path)
    descriptor = {**payload["parser"], "adapter_version": "test"}
    source, first = upload(repo, "first")
    repo.publish_job(first["id"], "worker", payload, cache_descriptor=descriptor)
    # Simulate an older installed lexical generation without current postings.
    with repo.sessions.begin() as session:
        session.execute(text("INSERT INTO knowledge_chunks_fts(knowledge_chunks_fts) VALUES('delete-all')"))
    monkeypatch.setattr(artifacts, "FTS_VERSION", "fts-test-generation-v2")
    assert repo.search(source["base_id"], "observation")["items"][0]["document_id"] == source["id"]
    target, job = upload(repo, "second")
    assert repo.reuse_parsed_job(job["id"], "worker", descriptor)
    assert repo.search(target["base_id"], "observation")["items"][0]["document_id"] == target["id"]
    with repo.sessions() as session:
        key = artifacts.processing_keys(source["blob"]["sha256"], descriptor)[2]
        assert session.execute(text("SELECT fts_key FROM knowledge_artifacts")).scalars().all() == [key]
        assert session.scalar(text("SELECT count(*) FROM knowledge_chunks_fts_docsize")) == 1


def test_backup_digest_uses_persisted_defaults_and_sqlite_dimensions(repository):
    from contextlib import closing
    import sqlite3
    from test_knowledge_repository import parsed
    from great_agent.db.knowledge_schema import verify_artifact_manifest
    repo = repository
    payload = parsed()
    payload["pages"][0].update(width=600, height=800)
    for block in [*payload["elements"], *payload["chunks"]]:
        block.pop("section")
    payload["pages"].append({"page_index": 1, "page_label": "ii", "raw_text": "", "role": "empty"})
    _, job = upload(repo, "sqlite-normalization")
    assert repo.publish_job(job["id"], "worker", payload)
    with closing(sqlite3.connect(repo.sessions.kw["bind"].url.database)) as db:
        verify_artifact_manifest(db)


def test_alias_page_evidence_and_chunks_keep_private_provenance(repository, tmp_path):
    from great_agent.knowledge.full_document_context import build_full_document_context
    repo = repository
    chat = KnowledgeChatRepository(repo.sessions)
    payload = parse(tmp_path)
    descriptor = {**payload["parser"], "adapter_version": "test"}
    token = principal.set("account:101")
    try:
        original, job = upload(repo, "private-original")
        repo.publish_job(job["id"], "worker", payload, cache_descriptor=descriptor)
        private_chunk = repo.list_chunks(original["id"])["items"][0]
        repo.set_enabled(original["id"], False)
    finally:
        principal.reset(token)
    token = principal.set("account:202")
    try:
        target, job = upload(repo, "private-target")
        assert repo.reuse_parsed_job(job["id"], "worker", descriptor)
        with pytest.raises(KnowledgeNotFound):
            repo.get_chunk(private_chunk["id"])
        conversation = chat.create_conversation(base_id=target["base_id"], document_ids=[target["id"]])
        run, _, snapshot = chat.claim_turn(conversation["id"], "Read", "read", 60)
        pages = chat.read_snapshot_pages(snapshot, include_elements=True)
        assert pages[0]["raw_text"] == pages[0]["elements"][0]["text"] == "A useful observation."
        chunk = chat.search_snapshot(snapshot, "observation")["items"][0]
        assert chunk["filename"] == "private-target.txt" and chunk["document_id"] == target["id"]
        assert chunk["element_ids"] != private_chunk["element_ids"]
        with pytest.raises(KnowledgeChatValidationError):
            chat.read_snapshot_chunk(snapshot, private_chunk["id"])
        evidence = build_full_document_context(chat, snapshot)["evidence"]
        chat.save_trace(run.id, queries=[], candidates=[], evidence=evidence, outbound_messages=[],
                        budget={}, timings={}, mode="full_document")
        message = chat.complete_turn(run.id, answer="Observed [S1].", source_ids=["S1"], timings={})["assistant_message"]
        # A force run can return different bytes under the same descriptor.
        repo.queue_reparse(target["id"], "pdfplumber", "force")
        forced = repo.claim_job("worker")
        repo.publish_job(forced["id"], "worker", parse(tmp_path, "Updated extraction."), cache_descriptor=descriptor)
        assert repo.list_chunks(target["id"])["items"][0]["text"] == "Updated extraction."
        citation = chat.get_citation(conversation["id"], message["id"], "S1")
        assert citation["available"] and citation["page_id"] == pages[0]["id"]
        assert citation["evidence_text"] == "A useful observation."
        assert repo.get_chunk(chunk["id"])["text"] == citation["evidence_text"]
    finally:
        principal.reset(token)


@pytest.mark.parametrize("transition", ["release", "restart", "failure"])
def test_extraction_reservation_follows_job_owner(repository, tmp_path, transition):
    repo = repository
    payload = parse(tmp_path)
    descriptor = {**payload["parser"], "adapter_version": "test"}
    _, first = upload(repo, "owner")
    _, second = upload(repo, "waiter")
    assert repo.claim_extraction(first["id"], "worker", descriptor) == "claimed"
    assert repo.claim_extraction(second["id"], "worker", descriptor) == "busy"
    if transition == "restart":
        assert repo.recover_jobs("new-worker") == 2
        owner = "new-worker"
        job = repo.claim_job(owner)
    else:
        if transition == "release":
            assert repo.release_job(first["id"], "worker")
        else:
            assert repo.fail_job(first["id"], "worker", "parse_error", "test")
        owner, job = "worker", second
    assert not repo.publish_job(first["id"], "stale-worker", payload, cache_descriptor=descriptor)
    assert repo.claim_extraction(job["id"], owner, descriptor) == "claimed"
    assert repo.publish_job(job["id"], owner, payload, cache_descriptor=descriptor)
    with repo.sessions() as session:
        assert session.scalar(text("SELECT count(*) FROM knowledge_extraction_claims")) == 0


def test_preartifact_database_preserves_legacy_ids_and_registers_only_verified_results(repository, tmp_path):
    from great_agent.db.knowledge_schema import ARTIFACT_TABLE_ORDER, _OLD_TRIGGERS
    from great_agent.db.schema import upgrade_runtime_database
    from test_knowledge_migration import config
    repo = repository
    payload = parse(tmp_path)
    descriptor = {**payload["parser"], "adapter_version": "test"}
    original, first = upload(repo, "preupgrade")
    repo.publish_job(first["id"], "worker", payload, cache_descriptor=descriptor)
    chunk = repo.list_chunks(original["id"])["items"][0]
    engine = repo.sessions.kw["bind"]
    database = Path(engine.url.database)
    with engine.begin() as connection:
        for table in reversed(ARTIFACT_TABLE_ORDER):
            connection.exec_driver_sql(f"DROP TABLE {table}")
        for name, ddl in _OLD_TRIGGERS.items():
            connection.exec_driver_sql(f"DROP TRIGGER {name}")
            connection.exec_driver_sql(ddl)
    command.stamp(config(database), "0011")
    assert upgrade_runtime_database(database).is_file()
    assert repo.get_chunk(chunk["id"]) == chunk
    with repo.sessions() as session:
        assert session.scalar(text("SELECT count(*) FROM knowledge_artifacts")) == 0
    target, later = upload(repo, "new-library")
    assert not repo.reuse_parsed_job(later["id"], "worker", {**descriptor, "version": "different"})
    assert repo.reuse_parsed_job(later["id"], "worker", descriptor)
    local = repo.search(target["base_id"], "observation")["items"][0]
    assert local["document_id"] == target["id"] and local["id"] != chunk["id"]
    with repo.sessions() as session:
        assert session.scalar(text("SELECT count(*) FROM knowledge_chunks_fts_docsize")) == 1


def test_cold_custom_chunk_config_matches_the_persisted_result(repository, tmp_path):
    payload = parse(tmp_path)
    descriptor = {**payload["parser"], "config": {**payload["parser"]["config"], "target_estimated_tokens": 2}}
    target, job = upload(repository, "cold")
    assert repository.publish_job(job["id"], "worker", payload, cache_descriptor=descriptor)
    chunks = repository.list_chunks(target["id"])["items"]
    assert len(chunks) > 1
    assert repository.get_document(target["id"])["versions"][0]["parser"]["config"]["target_estimated_tokens"] == 2


@pytest.mark.parametrize("damage", ["missing_chunk", "changed_chunk", "changed_page", "missing_binding", "wrong_element"])
def test_backup_verification_rejects_missing_content_behind_an_alias(repository, tmp_path, damage):
    import hashlib
    from great_agent.services.backup_service import _reference_checks
    repo = repository
    payload = parse(tmp_path)
    descriptor = {**payload["parser"], "adapter_version": "test"}
    source, job = upload(repo, "source")
    repo.publish_job(job["id"], "worker", payload, cache_descriptor=descriptor)
    target, later = upload(repo, "target")
    repo.reuse_parsed_job(later["id"], "worker", descriptor)
    original = tmp_path / "knowledge" / target["blob"]["original_relpath"]
    original.parent.mkdir(parents=True)
    original.write_bytes(b"A useful observation.")
    assert hashlib.sha256(original.read_bytes()).hexdigest() == target["blob"]["sha256"]
    database = Path(repo.sessions.kw["bind"].url.database)
    _reference_checks(database, tmp_path, tmp_path / "runs")
    local_chunk = repo.list_chunks(target["id"])["items"][0]
    with repo.sessions.begin() as session:
        if damage == "missing_chunk":
            session.execute(text("DELETE FROM knowledge_chunks WHERE document_id=:id"), {"id": source["id"]})
        elif damage == "changed_chunk":
            session.execute(text("UPDATE knowledge_chunks SET text='changed' WHERE document_id=:id"), {"id": source["id"]})
        elif damage == "changed_page":
            session.execute(text("UPDATE knowledge_pages SET raw_text='changed' WHERE raw_text!=''"))
        elif damage == "missing_binding":
            session.execute(text("DELETE FROM knowledge_artifact_bindings WHERE version_id=:v"), {"v": local_chunk["version_id"]})
        else:
            session.execute(text("UPDATE knowledge_chunks SET element_ids_json='[]' WHERE id=:id"), {"id": local_chunk["id"]})
    with pytest.raises(RuntimeError, match="artifact"):
        _reference_checks(database, tmp_path, tmp_path / "runs")
    if damage in ("missing_chunk", "missing_binding"):
        with pytest.raises(KnowledgeNotFound):
            repo.get_chunk(local_chunk["id"])
