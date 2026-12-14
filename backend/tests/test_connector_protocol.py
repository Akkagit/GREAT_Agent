"""Fault, authorization and retry boundaries for the outbound connector protocol."""
import hashlib
import secrets
from types import SimpleNamespace
from uuid import uuid4

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from great_agent.api.skills import Account, identity
from great_agent.connectors.models import ConnectorError, TOOLS, digest
from great_agent.connectors.repository import ConnectorRepository


@pytest.fixture
def repo(tmp_path):
    clock = [1000.0]
    store = ConnectorRepository(tmp_path / "app.db", clock=lambda: clock[0])
    store.test_clock = clock
    return store


def bind(repo, owner="alice"):
    token = secrets.token_urlsafe(32)
    attempt = repo.begin_authorization(installation_id=str(uuid4()), name="Laptop", platform="windows-x64", version="1.0.0", token_commitment=digest(token))
    repo.lookup_authorization(owner, attempt["user_code"])
    repo.approve_authorization(owner, attempt["request_id"], owner)
    paired = repo.activate(attempt["device_code"], token)
    return repo.authenticate(token), token, attempt


def approved_service(repo, device):
    instance = repo.create_service(device["owner"], device_id=device["device_id"], scope={})
    return repo.approve_service(device, instance["id"], scope=instance["scope"], allowed_tools=list(TOOLS), local_approval_digest="a" * 64)


def enqueue(repo, device, service, tool="zotero_list_items", args=None, request=None):
    return repo.enqueue(device["owner"], service["id"], tool, args or {}, request or str(uuid4()))


def page_result(job):
    return {"source_instance_id": job["service_instance_id"], "items": []}


def attachment_result(job, artifact_id, sha256, size):
    return {"source_instance_id": job["service_instance_id"], "artifact_id": artifact_id,
            "sha256": sha256, "size_bytes": size, "filename": "attachment.pdf", "attachment_key": "PDF12345",
            "attachment_version": 1, "server_id": "zotero-instance", "item_key": "ITEM1234"}


def test_activation_commitment_response_loss_and_self_recovery(repo):
    device, token, auth = bind(repo)
    assert repo.activate(auth["device_code"], token)["device_id"] == device["device_id"]
    with pytest.raises(ConnectorError) as failure:
        repo.activate(auth["device_code"], secrets.token_urlsafe(32))
    assert failure.value.code == "INVALID_DEVICE_CODE"
    repo.test_clock[0] += 700
    assert repo.authenticate(token)["device_id"] == device["device_id"]
    assert token.encode() not in repo.path.read_bytes()
    assert auth["device_code"].encode() not in repo.path.read_bytes()
    assert len(repo.list_devices("alice")) == 1
    assert repo.list_devices("bob") == []


def test_approval_requires_code_lookup_and_never_rebinds_account(repo):
    token = secrets.token_urlsafe(32)
    auth = repo.begin_authorization(installation_id=str(uuid4()), name="Laptop", platform="windows", version="1", token_commitment=digest(token))
    with pytest.raises(ConnectorError):
        repo.approve_authorization("alice", auth["request_id"])
    repo.lookup_authorization("alice", auth["user_code"])
    repo.lookup_authorization("bob", auth["user_code"])
    repo.approve_authorization("alice", auth["request_id"])
    with pytest.raises(ConnectorError):
        repo.approve_authorization("bob", auth["request_id"])
    assert repo.activate(auth["device_code"], token)["owner"] == "alice"


def test_launch_request_cannot_be_approved_by_another_account(repo):
    launch = repo.create_request("alice")
    token = secrets.token_urlsafe(32)
    auth = repo.begin_authorization(installation_id=str(uuid4()), name="Laptop", platform="windows", version="1", token_commitment=digest(token), launch_request_id=launch["request_id"])
    repo.lookup_authorization("bob", auth["user_code"])
    with pytest.raises(ConnectorError) as failure:
        repo.approve_authorization("bob", auth["request_id"])
    assert failure.value.code == "ACCOUNT_MISMATCH"
    assert repo.request("alice", launch["request_id"])["authorization_id"] == auth["request_id"]


def test_owner_grant_and_global_switch_boundaries(repo):
    device, _, _ = bind(repo)
    other, _, _ = bind(repo, "bob")
    instance = repo.create_service("alice", device_id=device["device_id"])
    with pytest.raises(ConnectorError):
        enqueue(repo, device, instance)
    with pytest.raises(ConnectorError):
        repo.create_service("bob", device_id=device["device_id"])
    with pytest.raises(ConnectorError):
        repo.approve_service(other, instance["id"], scope=instance["scope"], allowed_tools=list(TOOLS), local_approval_digest="a" * 64)
    with pytest.raises(ConnectorError):
        repo.approve_service(device, instance["id"], scope=instance["scope"], allowed_tools=["shell"], local_approval_digest="a" * 64)
    instance = repo.approve_service(device, instance["id"], scope=instance["scope"], allowed_tools=list(TOOLS), local_approval_digest="a" * 64)
    assert instance["grant_revision"] == 1
    assert repo.approve_service(device, instance["id"], scope=instance["scope"], allowed_tools=list(TOOLS), local_approval_digest="a" * 64)["grant_revision"] == 1
    with repo.db() as db:
        db.execute("UPDATE tool_services SET enabled=0 WHERE id='zotero'")
    with pytest.raises(ConnectorError) as failure:
        enqueue(repo, device, instance)
    assert failure.value.code == "SERVICE_DISABLED"


def test_job_idempotency_covers_tool_and_grant_not_only_arguments(repo):
    device, _, _ = bind(repo)
    instance = approved_service(repo, device)
    request = str(uuid4())
    first = enqueue(repo, device, instance, "zotero_health", request=request)
    assert enqueue(repo, device, instance, "zotero_health", request=request)["job_id"] == first["job_id"]
    with pytest.raises(ConnectorError) as failure:
        enqueue(repo, device, instance, "zotero_list_libraries", request=request)
    assert failure.value.code == "IDEMPOTENCY_CONFLICT"
    repo.approve_service(device, instance["id"], scope=instance["scope"], allowed_tools=list(TOOLS), local_approval_digest="b" * 64)
    with pytest.raises(ConnectorError):
        enqueue(repo, device, instance, "zotero_health", request=request)


def test_claim_serializes_service_and_limits_device_slots(repo):
    device, _, _ = bind(repo)
    services = [approved_service(repo, device) for _ in range(3)]
    first = enqueue(repo, device, services[0])
    enqueue(repo, device, services[0])
    enqueue(repo, device, services[1])
    enqueue(repo, device, services[2])
    claimed = repo.claim(device)
    assert claimed["job_id"] == first["job_id"]
    second = repo.claim(device)
    assert second["service_instance_id"] == services[1]["id"]
    assert repo.claim(device) is None
    repo.complete(device, claimed["job_id"], claimed["lease_id"], claimed["attempt"], page_result(claimed))
    assert repo.claim(device)["service_instance_id"] == services[0]["id"]


def test_expired_lease_fences_late_result_and_has_two_attempt_limit(repo):
    device, _, _ = bind(repo)
    instance = approved_service(repo, device)
    enqueue(repo, device, instance, "zotero_prepare_attachment", {"attachment_key": "PDF12345"})
    first = repo.claim(device)
    repo.test_clock[0] += 46
    second = repo.claim(device)
    assert second["job_id"] == first["job_id"] and second["attempt"] == 2
    assert second["lease_id"] != first["lease_id"]
    with pytest.raises(ConnectorError) as failure:
        repo.complete(device, first["job_id"], first["lease_id"], 1, {})
    assert failure.value.code == "STALE_LEASE"
    repo.test_clock[0] += 46
    assert repo.claim(device) is None
    assert repo.job("alice", first["job_id"])["state"] == "expired"


def test_result_retry_cancel_and_cross_device_fencing(repo):
    device, _, _ = bind(repo)
    other, _, _ = bind(repo, "bob")
    instance = approved_service(repo, device)
    enqueue(repo, device, instance)
    job = repo.claim(device)
    with pytest.raises(ConnectorError):
        repo.complete(other, job["job_id"], job["lease_id"], job["attempt"], {})
    assert repo.complete(device, job["job_id"], job["lease_id"], 1, page_result(job))["accepted"]
    assert repo.complete(device, job["job_id"], job["lease_id"], 1, page_result(job))["duplicate"]
    with pytest.raises(ConnectorError) as failure:
        repo.complete(device, job["job_id"], job["lease_id"], 1, {"items": [1]})
    assert failure.value.code == "RESULT_CONFLICT"
    enqueue(repo, device, instance)
    cancelled = repo.claim(device)
    repo.cancel("alice", cancelled["job_id"])
    with pytest.raises(ConnectorError):
        repo.complete(device, cancelled["job_id"], cancelled["lease_id"], 1, {})
    assert cancelled["job_id"] in repo.heartbeat(device)["cancelled_job_ids"]


def test_account_disabled_device_revoked_and_scope_revision_rechecked(repo):
    device, token, _ = bind(repo)
    instance = approved_service(repo, device)
    enqueue(repo, device, instance)
    job = repo.claim(device)
    repo.account_validator = lambda owner: False
    with pytest.raises(ConnectorError) as failure:
        repo.renew(device, job["job_id"], job["lease_id"], 1)
    assert failure.value.code == "ACCOUNT_DISABLED"
    repo.account_validator = None
    repo.update_device("alice", device["device_id"], status="revoked")
    with pytest.raises(ConnectorError):
        repo.authenticate(token)
    with pytest.raises(ConnectorError):
        repo.complete(device, job["job_id"], job["lease_id"], 1, {})


@pytest.fixture
def api(repo):
    from great_agent.api.connectors import router, jobs_router, repository
    from great_agent.api.service_instances import router as services_router
    app = FastAPI()
    app.state.settings = SimpleNamespace(database_path=repo.path, web_auth_enabled=False)
    app.include_router(router)
    app.include_router(jobs_router)
    app.include_router(services_router)
    app.dependency_overrides[repository] = lambda: repo
    app.dependency_overrides[identity] = lambda: Account("alice", "alice", False)
    with TestClient(app) as client:
        yield client


def test_api_device_bearer_and_complete_authorization_flow(repo, api):
    token = secrets.token_urlsafe(32)
    root = "/api/v1/connectors"
    body = {"installation_id": str(uuid4()), "name": "PC", "platform": "windows-x64", "version": "1.0.0", "token_commitment": digest(token)}
    created = api.post(root + "/device/authorizations", json=body)
    assert created.status_code == 201, created.text
    auth = created.json()
    assert api.get(root + "/device/self").status_code == 401
    assert api.post(root + "/authorizations/lookup", json={"user_code": auth["user_code"]}).status_code == 200
    assert api.post(root + "/authorizations/" + auth["request_id"] + "/approve").status_code == 200
    activated = api.post(root + "/device/authorizations/activate", json={"device_code": auth["device_code"], "token": token})
    assert activated.status_code == 200, activated.text
    assert api.get(root + "/device/self", headers={"Authorization": "Bearer " + token}).json()["device_id"] == activated.json()["device_id"]
    assert api.get(root + "/devices").headers["cache-control"] == "no-store"
    bad = api.post("/api/v1/service-instances", json={"device_id": activated.json()["device_id"], "provider_id": "shell", "command": "calc"})
    assert bad.status_code == 422


def test_artifact_digest_lease_owner_and_cancel_boundaries(repo, api):
    device, token, _ = bind(repo)
    instance = approved_service(repo, device)
    enqueue(repo, device, instance, "zotero_prepare_attachment", {"attachment_key": "PDF12345", "max_bytes": 1000})
    job = repo.claim(device)
    artifact_id = str(uuid4())
    data = b"%PDF-1.7\nfixture"
    sha = hashlib.sha256(data).hexdigest()
    headers = {"Authorization": "Bearer " + token, "X-Lease-Id": job["lease_id"], "X-Attempt": "1", "X-Content-SHA256": sha}
    url = f"/api/v1/connectors/device/jobs/{job['job_id']}/artifacts/{artifact_id}"
    assert api.post(url, content=data, headers={**headers, "X-Content-SHA256": "0" * 64}).status_code == 422
    assert api.post(url, content=data, headers=headers).status_code == 200
    assert api.post(url, content=data, headers=headers).status_code == 200
    assert api.get("/api/v1/connectors/artifacts/" + artifact_id).status_code == 404
    with pytest.raises(ConnectorError) as invalid:
        repo.complete(device, job["job_id"], job["lease_id"], 1, attachment_result(job, artifact_id, "b" * 64, len(data)))
    assert invalid.value.code == "INVALID_ARTIFACT"
    repo.complete(device, job["job_id"], job["lease_id"], 1, attachment_result(job, artifact_id, sha, len(data)))
    assert api.get("/api/v1/connectors/artifacts/" + artifact_id).content == data
    with pytest.raises(ConnectorError):
        repo.artifact("bob", artifact_id)
    repo.test_clock[0] += 86401
    assert repo.cleanup()["artifacts_removed"] == 1
    assert not repo.artifact_file(artifact_id).exists()


def test_unuploaded_artifact_cannot_be_published(repo):
    device, _, _ = bind(repo)
    instance = approved_service(repo, device)
    enqueue(repo, device, instance, "zotero_prepare_attachment", {"attachment_key": "PDF12345"})
    job = repo.claim(device)
    with pytest.raises(ConnectorError) as failure:
        repo.complete(device, job["job_id"], job["lease_id"], 1, attachment_result(job, str(uuid4()), "a" * 64, 20))
    assert failure.value.code == "INVALID_ARTIFACT"


def test_parallel_claims_cannot_deliver_one_job_twice(repo):
    from concurrent.futures import ThreadPoolExecutor
    device, _, _ = bind(repo)
    instance = approved_service(repo, device)
    enqueue(repo, device, instance)
    with ThreadPoolExecutor(max_workers=4) as pool:
        claims = list(pool.map(lambda _: repo.claim(device), range(4)))
    assert sum(job is not None for job in claims) == 1


def test_migration_requires_owner_local_grant_and_health_then_preserves_legacy_id(repo):
    from great_agent.tools.bridge import BridgeStore
    from great_agent.tools.zotero import ToolError
    bridge = BridgeStore(repo.path)
    old = bridge.pair(bridge.create_pair("alice", "Old", "users", "0", "")["code"], "users", "0", "")
    device, _, _ = bind(repo)
    bob, _, _ = bind(repo, "bob")
    with pytest.raises(ConnectorError):
        repo.migrate_legacy(bob, old["token"])
    service = repo.migrate_legacy(device, old["token"])
    assert service["status"] == "pending_local"
    assert bridge.device(old["token"])["connection_id"] == old["connection_id"]
    with pytest.raises(ConnectorError):
        repo.commit_migration(device, service["id"])
    service = repo.approve_service(device, service["id"], scope=service["scope"], allowed_tools=list(TOOLS), local_approval_digest="a" * 64)
    with pytest.raises(ConnectorError) as failure:
        repo.commit_migration(device, service["id"])
    assert failure.value.code == "HEALTH_CHECK_REQUIRED"
    enqueue(repo, device, service, "zotero_health")
    job = repo.claim(device)
    repo.complete(device, job["job_id"], job["lease_id"], 1,
                  {"schema_version": "great.literature/1", "status": "connected", "read_only": True,
                   "server_id": "zotero-instance", "scope": service["scope"], "source_instance_id": service["id"]})
    migrated = repo.commit_migration(device, service["id"])
    assert migrated["legacy_connection_id"] == old["connection_id"]
    assert repo.service_by_connection(old["connection_id"], "alice")["id"] == service["id"]
    with pytest.raises(ToolError):
        bridge.device(old["token"])
    assert repo.commit_migration(device, service["id"])["legacy_connection_id"] == old["connection_id"]
    repo.rollback_migration("alice", service["id"])
    assert bridge.device(old["token"])["connection_id"] == old["connection_id"]
    with repo.db() as db:
        assert db.execute("SELECT backend FROM tool_connections WHERE id=?", (old["connection_id"],)).fetchone()[0] == "bridge"


def test_api_authorization_account_disable_revalidated_from_auth_db(repo):
    import sqlite3
    from great_agent.api.connectors import router
    device, token, _ = bind(repo, "account:1")
    auth_path = repo.path.with_name("web_auth.db")
    with sqlite3.connect(auth_path) as db:
        db.execute("CREATE TABLE account(id INTEGER PRIMARY KEY,enabled INTEGER)")
        db.execute("INSERT INTO account VALUES (1,1)")
    app = FastAPI()
    app.state.settings = SimpleNamespace(database_path=repo.path, web_auth_enabled=True)
    app.include_router(router)
    with TestClient(app) as client:
        headers = {"Authorization": "Bearer " + token}
        assert client.get("/api/v1/connectors/device/self", headers=headers).status_code == 200
        with sqlite3.connect(auth_path) as db:
            db.execute("UPDATE account SET enabled=0")
        response = client.get("/api/v1/connectors/device/self", headers=headers)
        assert response.status_code == 401
        assert response.json()["detail"]["code"] == "ACCOUNT_DISABLED"
        assert response.headers["cache-control"] == "no-store"


def test_api_result_boundary_and_upload_after_cancel(repo, api):
    device, token, _ = bind(repo)
    service = approved_service(repo, device)
    enqueue(repo, device, service, "zotero_prepare_attachment", {"attachment_key": "PDF12345"})
    job = repo.claim(device)
    headers = {"Authorization": "Bearer " + token}
    base = "/api/v1/connectors/device/jobs/" + job["job_id"]
    invalid = api.post(base + "/result", content='{"lease_id":"' + job["lease_id"] + '","attempt":1,"result":NaN}', headers=headers)
    assert invalid.status_code == 422
    repo.cancel("alice", job["job_id"])
    data = b"%PDF-1.7\nfixture"
    response = api.post(base + "/artifacts/" + str(uuid4()), content=data, headers={**headers, "X-Lease-Id": job["lease_id"], "X-Attempt": "1", "X-Content-SHA256": hashlib.sha256(data).hexdigest()})
    assert response.status_code == 409
    assert not repo.files.exists() or not list(repo.files.iterdir())


def test_client_lowercase_machine_error_finishes_job_without_local_details(repo, api):
    device, token, _ = bind(repo)
    service = approved_service(repo, device)
    enqueue(repo, device, service)
    job = repo.claim(device)
    response = api.post('/api/v1/connectors/device/jobs/' + job['job_id'] + '/result',
                        headers={'Authorization': 'Bearer ' + token},
                        json={'lease_id': job['lease_id'], 'attempt': 1, 'failed': True,
                              'error_code': 'local_execution_failed', 'result': 'C:/private/should-not-persist'})
    assert response.status_code == 200
    stored = repo.job('alice', job['job_id'])
    assert stored['state'] == 'failed' and stored['error_code'] == 'LOCAL_EXECUTION_FAILED'
    assert stored['result'] is None
