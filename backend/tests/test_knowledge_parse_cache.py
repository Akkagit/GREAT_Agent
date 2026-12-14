from uuid import uuid4

import pytest
from sqlalchemy import select, text

from great_agent.db.engine import create_engine_and_session_factory
from great_agent.db.knowledge_models import KnowledgeElementModel as Element
from great_agent.db.knowledge_repository import KnowledgeRepository
from great_agent.db.models import Base
from great_agent.knowledge.parsers import parse_document


@pytest.fixture
def repository(tmp_path):
    engine, sessions = create_engine_and_session_factory(tmp_path / "test.db")
    Base.metadata.create_all(engine)
    yield KnowledgeRepository(sessions)
    engine.dispose()


def upload(repo, name, parser_name="pdfplumber"):
    import hashlib
    digest = hashlib.sha256(b"A useful observation.").hexdigest()
    base = repo.create_base(name)
    item = repo.register_upload(base["id"], digest, 21, "text/plain", f"blobs/{digest}.txt",
                                f"{name}.txt", parser_name)
    return item["document"], repo.claim_job("worker")


def test_reuse_clones_complete_version_and_destination_provenance(repository, tmp_path):
    repo = repository
    original, first_job = upload(repo, "original")
    source = tmp_path / "paper.txt"
    source.write_text("A useful observation.", encoding="utf-8")
    parsed = parse_document(source, "text/plain").model_dump(mode="json")
    descriptor = {**parsed["parser"], "adapter_version": "1"}
    assert repo.publish_job(first_job["id"], "worker", parsed, cache_descriptor=descriptor)
    first = repo.get_document(original["id"])
    chunk = repo.list_chunks(first["id"])["items"][0]
    repo.set_enabled(first["id"], False)
    other, other_job = upload(repo, "other")
    assert not repo.reuse_parsed_job(other_job["id"], "different-owner", descriptor)
    for mismatch in ({"version": "2"}, {"name": "docling"}, {"adapter_version": "2"}, {"config": {"chunker": "new"}}):
        assert not repo.reuse_parsed_job(other_job["id"], "worker", {**descriptor, **mismatch})
    assert repo.reuse_parsed_job(other_job["id"], "worker", descriptor)
    second = repo.get_document(other["id"])
    copied = repo.list_chunks(second["id"])["items"][0]
    assert second["active_version_id"] != first["active_version_id"]
    assert copied["text"] == chunk["text"] and copied["id"] != chunk["id"]
    assert copied["document_id"] == other["id"]
    assert copied["element_ids"] != chunk["element_ids"]
    with repo.sessions() as session:
        assert session.scalar(select(Element.version_id).where(Element.id == copied["element_ids"][0])) == second["active_version_id"]
        for table, column in (("pages", "raw_text"), ("elements", "text"), ("chunks", "text")):
            assert session.scalar(text(f"SELECT count(*) FROM knowledge_{table} WHERE {column} != ''")) == 1
        assert session.scalar(text("SELECT count(*) FROM knowledge_chunks_fts_docsize")) == 1
    assert repo.search(second["base_id"], "observation")["items"][0]["id"] == copied["id"]
    assert repo.search(first["base_id"], "observation")["items"] == []
    new_job = repo.queue_reparse(second["id"], "pdfplumber", str(uuid4()))
    assert repo.claim_job("worker")["id"] == new_job["id"]
    assert not repo.reuse_parsed_job(new_job["id"], "worker", descriptor)


async def test_worker_looks_up_before_parsing_and_force_reparse_keeps_history(repository, tmp_path):
    from great_agent.knowledge.storage import KnowledgeStorage
    from great_agent.services.knowledge_service import KnowledgeService

    service = KnowledgeService(repository, KnowledgeStorage(tmp_path / "storage"))
    service.owner_id = "worker"
    source = tmp_path / "paper.txt"
    source.write_text("A useful observation.", encoding="utf-8")
    seen = []

    async def counted_parse(job):
        seen.append(job["id"])
        return parse_document(source, "text/plain")

    service._parse = counted_parse
    _, first_job = upload(repository, "source")
    await service._process_job(first_job)
    target, second_job = upload(repository, "copy")
    await service._process_job(second_job)
    assert seen == [first_job["id"]]
    initial = repository.get_document(target["id"])["active_version_id"]
    assert initial
    repository.queue_reparse(target["id"], "pdfplumber", "force")
    forced_job = repository.claim_job("worker")
    await service._process_job(forced_job)
    assert seen == [first_job["id"], forced_job["id"]]
    assert repository.get_document(target["id"])["active_version_id"] != initial
    assert repository.list_chunks(target["id"], initial)["items"][0]["text"] == "A useful observation."


async def test_skill_adapter_runs_only_the_bound_host_parser(repository, tmp_path):
    from great_agent.knowledge.storage import KnowledgeStorage
    from great_agent.services.knowledge_service import KnowledgeService

    def resolve(name, media_type, *, max_pages, artifacts_path):
        return {"host_parser": "pdfplumber", "descriptor": {"name": "text", "version": "1",
                "adapter_version": name, "config": {"media_type": media_type, "max_pages": max_pages}}}

    service = KnowledgeService(repository, KnowledgeStorage(tmp_path / "store"), parser_resolver=resolve)
    service.owner_id = "worker"
    source = tmp_path / "input.txt"
    source.write_text("A useful observation.", encoding="utf-8")
    seen = []

    async def parse(job):
        seen.append(job["parser_name"])
        return parse_document(source, job["blob"]["media_type"], job["parser_name"])

    service._parse = parse
    for i, version in enumerate(("a", "a", "b")):
        doc, job = upload(repository, f"library{i}", "skill:" + version * 32)
        await service._process_job(job)
        registered = repository.get_document(doc["id"])
        assert registered["latest_job"]["parser_name"] == "skill:" + version * 32
        assert registered["versions"][0]["parser"]["config"]["ingestion_adapter"]["adapter_version"] == job["parser_name"]
    assert seen == ["pdfplumber", "pdfplumber"]


async def test_overlapping_jobs_share_extraction_and_rechunk_without_parser(repository, tmp_path):
    import asyncio
    from great_agent.knowledge.storage import KnowledgeStorage
    from great_agent.services.knowledge_service import KnowledgeService
    from great_agent.knowledge.parser_adapters import parser_cache_descriptor
    from great_agent.knowledge import parsers

    source = tmp_path / "paper.txt"
    source.write_text("A useful observation.", encoding="utf-8")
    target = parsers.TARGET_TOKENS

    def plan(name, media_type, **options):
        descriptor = parser_cache_descriptor(name, media_type, **options)
        descriptor["config"]["target_estimated_tokens"] = target
        return {"host_parser": name, "descriptor": descriptor}

    service = KnowledgeService(repository, KnowledgeStorage(tmp_path / "store"), parser_resolver=plan)
    service.owner_id = "worker"
    calls = []

    async def parse(job):
        calls.append(job["id"])
        await asyncio.sleep(0.1)
        return parse_document(source, "text/plain")

    service._parse = parse
    first, first_job = upload(repository, "one")
    second, second_job = upload(repository, "two")
    await asyncio.gather(service._process_job(first_job), service._process_job(second_job))
    assert len(calls) == 1
    target = 3
    third, third_job = upload(repository, "three")
    await service._process_job(third_job)
    assert len(calls) == 1
    assert repository.list_chunks(third["id"])["total"] > repository.list_chunks(first["id"])["total"]
    with repository.sessions() as session:
        assert session.scalar(text("SELECT count(*) FROM knowledge_pages WHERE raw_text != ''")) == 1
