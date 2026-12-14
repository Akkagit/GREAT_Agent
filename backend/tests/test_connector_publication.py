"""The publication transaction must fence changes after a successful download."""
from uuid import uuid4
import hashlib

import pytest
from sqlalchemy import create_engine, text
from sqlalchemy.orm import Session

from test_connector_protocol import repo, bind, approved_service, enqueue, attachment_result, page_result
from great_agent.connectors.models import ConnectorError, TOOLS
from great_agent.db.knowledge_repository import require_source_connection, KnowledgeValidationError
from great_agent.knowledge.access import KnowledgeForbidden, BASE_SCHEMA


def completed_download(repo):
    device, _, _ = bind(repo)
    service = approved_service(repo, device)
    enqueue(repo, device, service, "zotero_prepare_attachment", {"attachment_key": "PDF12345"})
    job = repo.claim(device)
    artifact = str(uuid4())
    data = b"%PDF-1.7\ntransaction fixture"
    sha = hashlib.sha256(data).hexdigest()
    repo.files.mkdir(parents=True, exist_ok=True)
    partial = repo.files / "fixture.part"
    partial.write_bytes(data)
    repo.publish_artifact(device, job["job_id"], job["lease_id"], 1, artifact, partial, sha, len(data), "attachment.pdf")
    repo.complete(device, job["job_id"], job["lease_id"], 1, attachment_result(job, artifact, sha, len(data)))
    source = {"connection_id": service["legacy_connection_id"], "owner": device["owner"], "sha256": sha,
              "connector_service_instance_id": service["id"], "connector_grant_revision": service["grant_revision"],
              "connector_job_id": job["job_id"], "connector_artifact_id": artifact,
              "connector_publish_to_shared_library": False}
    with repo.db() as db:
        db.execute(BASE_SCHEMA)
        db.execute("INSERT INTO knowledge_base_access VALUES ('target','alice','private','zotero','draft')")
    return device, service, source


def check(repo, source):
    engine = create_engine("sqlite:///" + repo.path.as_posix())
    try:
        with Session(engine) as session:
            session.execute(text("BEGIN IMMEDIATE"))
            require_source_connection(session, source, base_id="target")
            session.commit()
    finally:
        engine.dispose()


@pytest.mark.parametrize("change", ["device", "service", "grant", "job", "artifact", "owner"])
def test_revocation_or_receipt_change_after_download_blocks_publication(repo, change):
    device, service, source = completed_download(repo)
    check(repo, source)
    if change == "device":
        repo.update_device("alice", device["device_id"], status="revoked")
    elif change == "service":
        repo.set_service_enabled("alice", service["id"], False)
    elif change == "grant":
        repo.approve_service(device, service["id"], scope=service["scope"], allowed_tools=list(TOOLS), local_approval_digest="b" * 64)
    elif change == "job":
        with repo.db() as db:
            db.execute("UPDATE connector_jobs SET state='cancelled' WHERE job_id=?", (source["connector_job_id"],))
    elif change == "artifact":
        source["connector_artifact_id"] = str(uuid4())
    else:
        source["owner"] = "bob"
    with pytest.raises(KnowledgeValidationError):
        check(repo, source)


def test_private_to_shared_change_requires_original_explicit_consent(repo):
    _, _, source = completed_download(repo)
    check(repo, source)
    with repo.db() as db:
        db.execute("UPDATE knowledge_base_access SET visibility='shared',publication_status='published' WHERE base_id='target'")
    with pytest.raises(KnowledgeForbidden):
        check(repo, source)
    source["connector_publish_to_shared_library"] = True
    check(repo, source)


def test_publication_requires_full_snapshot_but_pre_download_check_does_not(repo):
    _, _, source = completed_download(repo)
    early = {"connection_id": source["connection_id"], "owner": source["owner"]}
    engine = create_engine("sqlite:///" + repo.path.as_posix())
    with Session(engine) as session:
        require_source_connection(session, early)
    engine.dispose()
    with pytest.raises(KnowledgeValidationError):
        check(repo, early)


def test_device_cannot_publish_wrong_source_or_malformed_page(repo):
    device, _, _ = bind(repo)
    service = approved_service(repo, device)
    enqueue(repo, device, service)
    job = repo.claim(device)
    for bad in ({"items": []}, {**page_result(job), "source_instance_id": str(uuid4())},
                {**page_result(job), "items": "not-an-array"}):
        with pytest.raises(ConnectorError) as error:
            repo.complete(device, job["job_id"], job["lease_id"], 1, bad)
        assert error.value.code == "INVALID_LITERATURE_RESULT"
    repo.complete(device, job["job_id"], job["lease_id"], 1, page_result(job))
