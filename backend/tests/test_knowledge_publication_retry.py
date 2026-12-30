"""Real queue state transitions with faults at the publication boundary."""
import asyncio
from datetime import timedelta
import threading

from psycopg import errors
import pytest
from sqlalchemy import select
from sqlalchemy.exc import OperationalError

from great_agent.db.knowledge_models import (
    KnowledgeExtractionClaimModel as Claim,
    KnowledgeJobModel as Job,
    KnowledgeVersionModel as Version,
)
from great_agent.db.models import utc_now
from great_agent.knowledge.parsers import parse_document
from great_agent.knowledge.storage import KnowledgeStorage
from great_agent.services.knowledge_service import KnowledgeService
from test_knowledge_parse_cache import repository as repository, upload


def worker(repo, tmp_path, parses):
    service = KnowledgeService(repo, KnowledgeStorage(tmp_path / "store"), poll_interval_seconds=0.01)
    service.owner_id = "worker"
    file = tmp_path / "paper.txt"
    file.write_text("A useful observation.", encoding="utf-8")

    async def parse(job):
        parses.append(job["id"])
        return parse_document(file, "text/plain")

    service._parse = parse
    return service


def due(repo, key):
    with repo.sessions.begin() as session:
        job = session.get(Job, key)
        assert job.status == "queued" and job.error_code == "ingestion_retry"
        assert session.scalar(select(Claim).where(Claim.job_id == key)) is None
        job.started_at = utc_now() - timedelta(seconds=1)


@pytest.mark.parametrize("wrapped", [True, False])
@pytest.mark.parametrize("succeeds", [True, False])
async def test_publication_retry_is_bounded_and_survives_restart(repository, tmp_path, wrapped, succeeds):
    service = worker(repository, tmp_path, parses := [])
    _, first = upload(repository, "one")
    key = first["id"]
    original = repository.publish_job
    publications = []

    def flaky(job_id, *args, **kwargs):
        if job_id == key:
            publications.append(job_id)
            if not succeeds or len(publications) == 1:
                error = errors.LockNotAvailable("lock timeout")
                if wrapped:
                    raise OperationalError("COPY", {}, error)
                raise error
        return original(job_id, *args, **kwargs)

    repository.publish_job = flaky
    await service._process_job(first)
    assert repository.claim_job("worker") is None
    # A second job gets the queue and the same extraction key during backoff.
    _, other = upload(repository, "two")
    await service._process_job(other)
    assert repository.get_job(other["id"])["status"] == "completed"
    service = worker(repository, tmp_path, parses)
    service.owner_id = "successor"
    repository.recover_jobs(service.owner_id)
    for attempt in range(1, 4):
        due(repository, key)
        job = repository.claim_job(service.owner_id)
        assert job["_retry"]["attempt"] == attempt
        await service._process_job(job)
        if succeeds:
            break
    assert parses == [key, other["id"]]
    assert len(publications) == (2 if succeeds else 4)
    status = repository.get_job(key)
    assert status["status"] == ("completed" if succeeds else "failed")
    assert status["error_code"] == (None if succeeds else "publish_retry_exhausted")
    assert not list((tmp_path / "store/staging").glob("publish-*"))
    assert repository.claim_job("worker") is None


@pytest.mark.parametrize("message,code", [
    ("canceling statement due to statement timeout", "publish_statement_timeout"),
    ("canceling statement due to user request", "publish_cancelled"),
])
async def test_timeout_and_cancel_keep_previous_publication(repository, tmp_path, message, code):
    service = worker(repository, tmp_path, parses := [])
    document, job = upload(repository, "one")
    await service._process_job(job)
    previous = repository.get_job(job["id"])["version_id"]
    repository.queue_reparse(document["id"], "pdfplumber", "retry-test")
    next_job = repository.claim_job(service.owner_id)

    def cancel(*args, **kwargs):
        raise errors.QueryCanceled(message)

    repository.publish_job = cancel
    await service._process_job(next_job)
    assert repository.get_job(next_job["id"])["error_code"] == code
    assert repository.get_document(document["id"])["active_version_id"] == previous
    assert repository.claim_job(service.owner_id) is None
    assert len(parses) == 2


async def test_uncertain_commit_read_back_by_job_id(repository, tmp_path):
    service = worker(repository, tmp_path, parses := [])
    _, job = upload(repository, "one")
    original = repository.publish_job

    def lost_reply(*args, **kwargs):
        assert original(*args, **kwargs)
        raise errors.ConnectionFailure("reply lost")

    repository.publish_job = lost_reply
    await service._process_job(job)
    assert repository.publication_state(job["id"], "worker") == "committed"
    assert repository.claim_job("worker") is None
    with repository.sessions() as session:
        assert len(session.scalars(select(Version)).all()) == 1
    assert parses == [job["id"]]


async def test_cancel_waits_for_publishing_transaction(repository, tmp_path):
    service = worker(repository, tmp_path, [])
    _, job = upload(repository, "one")
    started, release = threading.Event(), threading.Event()
    original = repository.publish_job

    def pause(*args, **kwargs):
        started.set()
        assert release.wait(5)
        return original(*args, **kwargs)

    repository.publish_job = pause
    task = asyncio.create_task(service._process_job(job))
    try:
        assert await asyncio.to_thread(started.wait, 3)
        task.cancel()
        await asyncio.sleep(0.03)
        assert not task.done()
    finally:
        release.set()
    with pytest.raises(asyncio.CancelledError):
        await task
    assert repository.publication_state(job["id"], "worker") == "committed"


async def test_release_fault_waiter_yields_to_unrelated_work_and_expired_lease(repository, tmp_path):
    service = worker(repository, tmp_path, parses := [])
    _, first = upload(repository, "one")
    _, second = upload(repository, "two")
    from great_agent.knowledge.parser_adapters import parser_cache_descriptor
    descriptor = parser_cache_descriptor("pdfplumber", "text/plain", max_pages=300, artifacts_path=None)
    assert repository.claim_extraction(first["id"], "worker", descriptor) == "claimed"

    def fail_release(*args):
        raise errors.LockNotAvailable("release timeout")

    await service._settle(first["id"], fail_release)
    assert first["id"] in service._pending
    await service._process_job(second)
    assert repository.get_job(second["id"])["status"] == "queued"
    base = repository.create_base("three")
    digest = "a" * 64
    item = repository.register_upload(base["id"], digest, 21, "text/plain", f"blobs/{digest}.txt",
                                      "three.txt", "pdfplumber")
    independent = repository.claim_job("worker")
    assert independent["id"] == item["job"]["id"]
    await service._process_job(independent)
    assert parses == [independent["id"]]
    assert repository.recover_jobs("other", expired_before=utc_now()) == 0
    assert repository.recover_jobs("worker", expired_before=utc_now()) == 1
    assert repository.get_job(first["id"])["error_code"] == "ingestion_lease_expired"
    with repository.sessions() as session:
        assert session.scalar(select(Claim)) is None


@pytest.mark.parametrize("tamper", ["config", "file"])
async def test_checkpoint_must_match_output_and_configuration(repository, tmp_path, tamper):
    service = worker(repository, tmp_path, parses := [])
    _, job = upload(repository, "one")

    def busy(*args, **kwargs):
        raise errors.LockNotAvailable("timeout")

    repository.publish_job = busy
    await service._process_job(job)
    due(repository, job["id"])
    if tamper == "config":
        service.max_pages -= 1
    else:
        checkpoint, = (tmp_path / "store/staging").glob("publish-*.json")
        checkpoint.write_bytes(b"{}")
    await service._process_job(repository.claim_job("worker"))
    assert repository.get_job(job["id"])["error_code"] == "checkpoint_failed"
    assert parses == [job["id"]]
