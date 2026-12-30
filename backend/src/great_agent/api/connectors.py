"""Device endpoints use their own Bearer/code authority; browser endpoints use identity."""
from __future__ import annotations
from great_agent.pg import runtime as pg

import asyncio
import hashlib
import json
import sqlite3
import time
from uuid import UUID, uuid4

from fastapi import APIRouter, Depends, Header, Request, Response
from fastapi.responses import FileResponse
from pydantic import Field
from starlette.concurrency import run_in_threadpool

from great_agent.api.skills import identity
from great_agent.connectors.models import (
    Activate, AuthorizationStart, Claim, ConnectorError, DeviceCode, DeviceUpdate,
    Heartbeat, Input, Lease, Lookup, Result, ServiceApproval, LaunchAck,
)
from great_agent.connectors.repository import ConnectorRepository, MAX_RESULT


def repository(request: Request):
    existing = getattr(request.app.state, 'connector_repository', None)
    if existing is not None:
        return existing
    settings = request.app.state.settings
    validator = None
    if settings.web_auth_enabled:
        path = getattr(settings,'store',None) or settings.database_path

        def validator(owner):
            if not owner.startswith("account:") or not owner[8:].isdigit():
                return False
            try:
                with pg.account_reader(path) as db:
                    row = db.execute("SELECT enabled FROM account WHERE id=?", (int(owner[8:]),)).fetchone()
                    return bool(row and row[0])
            except sqlite3.Error:
                return False
    # Constructed once at application startup; all requests share a stateless
    # repository whose methods open their own short-lived SQLite connections.
    value = ConnectorRepository(getattr(settings,'store',None) or settings.database_path, account_validator=validator)
    request.app.state.connector_repository = value
    return value


def no_store(response: Response):
    response.headers["Cache-Control"] = "no-store"


router = APIRouter(prefix="/api/v1/connectors", tags=["connectors"], dependencies=[Depends(no_store)])
jobs_router = APIRouter(prefix="/api/v1/tool-jobs", tags=["connector-jobs"], dependencies=[Depends(no_store)])


def device(authorization: str = Header(default=""), repo=Depends(repository)):
    if not authorization.startswith("Bearer "):
        raise ConnectorError("DEVICE_UNAUTHORIZED", "需要设备 Bearer 凭据。", 401)
    return repo.authenticate(authorization[7:], active=False)


@router.post("/requests", status_code=201)
def create_request(account=Depends(identity), repo=Depends(repository)):
    return repo.create_request(account.key)


@router.get("/requests/{request_id}")
def request_status(request_id: UUID, account=Depends(identity), repo=Depends(repository)):
    return repo.request(account.key, str(request_id))


@router.post("/authorizations/lookup")
def lookup(body: Lookup, request: Request, account=Depends(identity), repo=Depends(repository)):
    # Limit attempts before lookup, including successful ones; secret codes are not logged.
    repo.rate_limit("lookup-account:" + account.key, 5)
    repo.rate_limit("lookup-ip:" + (request.client.host if request.client else "unknown"), 20)
    return repo.lookup_authorization(account.key, body.user_code)


@router.get("/authorizations/{request_id}")
def authorization(request_id: UUID, account=Depends(identity), repo=Depends(repository)):
    return repo.authorization(account.key, str(request_id))


@router.post("/authorizations/{request_id}/approve")
def approve(request_id: UUID, account=Depends(identity), repo=Depends(repository)):
    return repo.approve_authorization(account.key, str(request_id), account.label)


@router.post("/authorizations/{request_id}/reject")
def reject(request_id: UUID, account=Depends(identity), repo=Depends(repository)):
    return repo.approve_authorization(account.key, str(request_id), account.label, reject=True)


@router.get("/devices")
def devices(account=Depends(identity), repo=Depends(repository)):
    return {"items": repo.list_devices(account.key)}


@router.patch("/devices/{device_id}")
def update(device_id: UUID, body: DeviceUpdate, account=Depends(identity), repo=Depends(repository)):
    return repo.update_device(account.key, str(device_id), **body.model_dump(exclude_none=True))


@router.delete("/devices/{device_id}")
def revoke(device_id: UUID, account=Depends(identity), repo=Depends(repository)):
    return repo.update_device(account.key, str(device_id), status="revoked")


@router.post("/device/authorizations", status_code=201)
def begin(body: AuthorizationStart, request: Request, repo=Depends(repository)):
    repo.rate_limit("authorization-ip:" + (request.client.host if request.client else "unknown"), 10)
    return repo.begin_authorization(**body.model_dump())


@router.post("/device/authorizations/status")
def status(body: DeviceCode, repo=Depends(repository)):
    repo.rate_limit("authorization-poll:" + body.device_code, 20)
    return repo.authorization_status(body.device_code)


@router.post("/device/authorizations/activate")
def activate(body: Activate, repo=Depends(repository)):
    repo.rate_limit("authorization-activate:" + body.device_code, 20)
    return repo.activate(body.device_code, body.token)


@router.get("/device/self")
def self_identity(d=Depends(device), repo=Depends(repository)):
    return {**repo._device_public(d), "services": repo.list_services(d["owner"], d["device_id"])}


@router.post("/device/services/{service_id}/approve")
def approve_service(service_id: UUID, body: ServiceApproval, d=Depends(device), repo=Depends(repository)):
    return repo.approve_service(d, str(service_id), **body.model_dump())


@router.post('/device/requests/{request_id}/ack')
def acknowledge_request(request_id: UUID, body: LaunchAck, d=Depends(device), repo=Depends(repository)):
    return repo.acknowledge_request(d, str(request_id), body.boot_id)


@router.post("/device/work/heartbeat")
def heartbeat(body: Heartbeat, d=Depends(device), repo=Depends(repository)):
    return repo.heartbeat(d, [value.model_dump() for value in body.services], version=body.version, build_id=body.build_id, boot_id=body.boot_id)


@router.post("/device/work/claim")
async def claim(body: Claim, request: Request, d=Depends(device), repo=Depends(repository)):
    deadline = time.monotonic() + body.wait_seconds
    while True:
        job = await run_in_threadpool(repo.claim, d)
        if job is not None or time.monotonic() >= deadline or await request.is_disconnected():
            return {"job": job}
        await asyncio.sleep(min(.5, max(0, deadline - time.monotonic())))


@router.post("/device/jobs/{job_id}/started")
def started(job_id: UUID, body: Lease, d=Depends(device), repo=Depends(repository)):
    return repo.renew(d, str(job_id), body.lease_id, body.attempt, started=True)


@router.post("/device/jobs/{job_id}/renew")
def renew(job_id: UUID, body: Lease, d=Depends(device), repo=Depends(repository)):
    return repo.renew(d, str(job_id), body.lease_id, body.attempt)


@router.post("/device/jobs/{job_id}/result")
async def result(job_id: UUID, request: Request, d=Depends(device), repo=Depends(repository)):
    data = bytearray()
    async for chunk in request.stream():
        data.extend(chunk)
        if len(data) > MAX_RESULT:
            raise ConnectorError("RESULT_TOO_LARGE", "任务结果超过限制。", 413)
    try:
        body = Result.model_validate_json(data)
    except ValueError:
        raise ConnectorError("INVALID_RESULT", "任务结果格式无效。", 422) from None
    return await run_in_threadpool(repo.complete, d, str(job_id), body.lease_id, body.attempt,
                                  body.result, failed=body.failed, error_code=body.error_code)


@router.post("/device/jobs/{job_id}/artifacts/{artifact_id}")
async def upload(job_id: UUID, artifact_id: UUID, request: Request,
                 x_lease_id: str = Header(), x_attempt: int = Header(),
                 x_content_sha256: str = Header(), x_filename: str = Header(default="attachment.pdf"),
                 d=Depends(device), repo=Depends(repository)):
    limit = await run_in_threadpool(repo.validate_upload, d, str(job_id), x_lease_id, x_attempt)
    repo.files.mkdir(parents=True, exist_ok=True)
    partial = repo.files / (str(uuid4()) + ".part")
    size, sha = 0, hashlib.sha256()
    try:
        with partial.open("xb") as stream:
            async for chunk in request.stream():
                size += len(chunk)
                if size > limit:
                    raise ConnectorError("ARTIFACT_TOO_LARGE", "附件超过大小限制。", 413)
                sha.update(chunk)
                await run_in_threadpool(stream.write, chunk)
        with partial.open("rb") as stream:
            if not stream.read(1024).lstrip().startswith(b"%PDF-"):
                raise ConnectorError("INVALID_PDF", "附件不是有效 PDF。", 422)
        if sha.hexdigest() != x_content_sha256:
            raise ConnectorError("ARTIFACT_DIGEST_MISMATCH", "附件摘要不一致。", 422)
        return await run_in_threadpool(repo.publish_artifact, d, str(job_id), x_lease_id, x_attempt,
                                       str(artifact_id), partial, sha.hexdigest(), size, x_filename)
    finally:
        partial.unlink(missing_ok=True)


class Migration(Input):
    legacy_token: str = Field(min_length=40, max_length=256)


@router.post("/device/migrations")
def migrate(body: Migration, d=Depends(device), repo=Depends(repository)):
    return repo.migrate_legacy(d, body.legacy_token)


@router.post("/device/migrations/{service_id}/commit")
def commit_migration(service_id: UUID, d=Depends(device), repo=Depends(repository)):
    return repo.commit_migration(d, str(service_id))


@router.post("/migrations/{service_id}/rollback")
def rollback_migration(service_id: UUID, account=Depends(identity), repo=Depends(repository)):
    return repo.rollback_migration(account.key, str(service_id))


@jobs_router.get("/{job_id}")
def job(job_id: UUID, account=Depends(identity), repo=Depends(repository)):
    return repo.job(account.key, str(job_id))


@jobs_router.post("/{job_id}/cancel")
def cancel(job_id: UUID, account=Depends(identity), repo=Depends(repository)):
    return repo.cancel(account.key, str(job_id))


@router.get("/artifacts/{artifact_id}")
def artifact(artifact_id: UUID, account=Depends(identity), repo=Depends(repository)):
    item = repo.artifact(account.key, str(artifact_id))
    return FileResponse(item["path"], media_type="application/pdf", filename=item["filename"], headers={"Cache-Control": "no-store"})


async def cleanup_loop(path, interval=60):
    """Attach to app lifespan and cancel/await it at shutdown."""
    repo = ConnectorRepository(path, initialize=False)
    while True:
        try:
            await run_in_threadpool(repo.cleanup)
        except (sqlite3.OperationalError, OSError, pg.PoolTimeout, pg.DBAPIError):
            import logging
            # Transient locks must not silently stop cleanup; don't log private paths.
            logging.getLogger(__name__).warning("Connector staging cleanup failed; retrying next interval")
        await asyncio.sleep(interval)
