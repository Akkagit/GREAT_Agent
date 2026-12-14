"""User-owned instances from the fixed, audited first-party service catalog."""
from uuid import UUID

from fastapi import APIRouter, Depends

from great_agent.api.connectors import no_store, repository
from great_agent.api.skills import identity
from great_agent.connectors.catalog import service_catalog
from great_agent.connectors.models import CATALOG, Call, ServiceCreate, ServiceUpdate, Test

router = APIRouter(prefix="/api/v1", tags=["service-instances"], dependencies=[Depends(no_store)])


@router.get("/service-catalog")
def catalog(account=Depends(identity)):
    return {"items": [CATALOG]}


@router.get("/service-instances")
def services(account=Depends(identity), repo=Depends(repository)):
    return {"items": repo.list_services(account.key)}


@router.post("/service-instances", status_code=201)
def create(body: ServiceCreate, account=Depends(identity), repo=Depends(repository)):
    return repo.create_service(account.key, **body.model_dump())


@router.get("/service-instances/{service_id}")
def get(service_id: UUID, account=Depends(identity), repo=Depends(repository)):
    return repo.service(account.key, str(service_id))


@router.patch("/service-instances/{service_id}")
def update(service_id: UUID, body: ServiceUpdate, account=Depends(identity), repo=Depends(repository)):
    return repo.set_service_enabled(account.key, str(service_id), body.enabled)


@router.get("/service-instances/{service_id}/tools")
def tools(service_id: UUID, account=Depends(identity), repo=Depends(repository)):
    service = repo.service(account.key, str(service_id))
    return service_catalog(service)


@router.post("/service-instances/{service_id}/tools", status_code=202)
def call(service_id: UUID, body: Call, account=Depends(identity), repo=Depends(repository)):
    return repo.enqueue(account.key, str(service_id), body.tool_name, body.arguments, body.request_id)


@router.post("/service-instances/{service_id}/test", status_code=202)
def test(service_id: UUID, body: Test, account=Depends(identity), repo=Depends(repository)):
    return repo.enqueue(account.key, str(service_id), "zotero_health", {}, body.request_id)
