from __future__ import annotations

import asyncio
from pathlib import Path
from typing import Annotated

from fastapi import APIRouter, Depends, HTTPException, Query, Request, Response
from fastapi.responses import FileResponse
from fastapi.routing import APIRoute
from pydantic import BaseModel, ConfigDict, Field
from starlette.concurrency import run_in_threadpool
from starlette.background import BackgroundTask

from great_agent.solver_config.catalog import VARIANTS, catalog
from great_agent.solver_config.proposer import propose
from great_agent.solver_config.store import ConfigurationStore, Conflict
from great_agent.solver_config.xml_config import ConfigurationError


class ConfigurationRoute(APIRoute):
    def get_route_handler(self):
        handler = super().get_route_handler()
        async def wrapped(request):
            try:
                if request.headers.get("content-type", "").startswith("application/json"):
                    chunks, size = [], 0
                    async for chunk in request.stream():
                        size += len(chunk)
                        if size > 4 * 1024**2:
                            raise HTTPException(413, "配置请求不得超过 4 MiB。")
                        chunks.append(chunk)
                    request._body = b"".join(chunks)
                response = await handler(request)
                response.headers["Cache-Control"] = "no-store"
                return response
            except Conflict as error:
                raise HTTPException(409, str(error)) from error
            except ConfigurationError as error:
                raise HTTPException(422, str(error)) from error
            except FileNotFoundError as error:
                raise HTTPException(404, "配置或文件不存在，或无权访问。") from error
        return wrapped


router = APIRouter(prefix="/api/v1/solver-configurations", tags=["solver-configurations"], route_class=ConfigurationRoute)


class Input(BaseModel):
    model_config = ConfigDict(extra="forbid")


class Create(Input):
    variant: str = Field(max_length=64)
    task: str = Field(max_length=32)
    xml: str | None = Field(default=None, max_length=2 * 1024**2)
    filename: str = Field(default="config.xml", min_length=1, max_length=256)
    template: bool = False


class Revision(Input):
    expected_revision: int = Field(ge=1)


class Bind(Revision):
    bindings: dict[str, str | None] = Field(default_factory=dict, max_length=10000)
    excluded: list[str] | None = Field(default=None, max_length=64)
    role_files: dict[str, list[str]] = Field(default_factory=dict, max_length=64)


class Proposal(Revision):
    changes: dict[str, str | float | bool] | None = Field(default=None, max_length=100)
    message: str | None = Field(default=None, min_length=1, max_length=4000)


def owner(request: Request):
    if not request.app.state.settings.web_auth_enabled:
        return "local"
    value = getattr(request.state, "web_auth_user_id", None)
    if value is None:
        raise HTTPException(401, "请先登录。")
    return f"account:{value}"


def store(request: Request) -> ConfigurationStore:
    return request.app.state.solver_configuration_store


@router.get("/catalog")
def get_catalog(request: Request, actor=Depends(owner)):
    result = catalog()
    result["limits"] = {"max_file_bytes": store(request).max_file_bytes, "max_files": store(request).max_files,
                        "max_total_bytes": store(request).max_total_bytes}
    return result


@router.get("")
def list_configurations(lib=Depends(store), actor=Depends(owner)):
    return {"items": lib.list(actor)}


@router.post("", status_code=201)
def create(body: Create, lib=Depends(store), actor=Depends(owner)):
    if body.template:
        if body.xml is not None or body.variant not in VARIANTS or body.task not in VARIANTS[body.variant]["tasks"]:
            raise ConfigurationError("请选择有效的程序模板。")
        name = f"{body.variant}_{body.task}.xml"
        content = (Path(__file__).parents[1] / "solver_config" / "templates" / name).read_text(encoding="utf-8-sig")
    else:
        if body.xml is None:
            raise ConfigurationError("请选择程序模板或上传算例 XML。")
        name, content = body.filename, body.xml
    return lib.create(actor, body.variant, body.task, content, name, source="template" if body.template else "xml")


@router.get("/{config_id}")
def get_configuration(config_id: str, lib=Depends(store), actor=Depends(owner)):
    return lib.get(actor, config_id)


@router.get("/{config_id}/original")
def original(config_id: str, lib=Depends(store), actor=Depends(owner)):
    return Response(lib.original(actor, config_id), media_type="application/xml")


@router.patch("/{config_id}/bindings")
def bind(config_id: str, body: Bind, lib=Depends(store), actor=Depends(owner)):
    return lib.update(actor, config_id, body.expected_revision, bindings=body.bindings, excluded=body.excluded, role_files=body.role_files)


@router.post("/{config_id}/files", status_code=201)
async def upload(config_id: str, request: Request, name: str = Query(max_length=1536), size: int = Query(gt=0),
                 lib=Depends(store), actor=Depends(owner)):
    token, path = await run_in_threadpool(lib.begin_upload, actor, config_id, name, size)
    completed = False
    try:
        count = 0
        with path.open("xb") as handle:
            async for block in request.stream():
                count += len(block)
                if count > size:
                    raise ConfigurationError("上传大小超过文件清单。")
                await run_in_threadpool(handle.write, block)
        result = await run_in_threadpool(lib.finish_upload, actor, config_id, token)
        completed = True
        return result
    finally:
        if not completed:
            await run_in_threadpool(lib.abort_upload, actor, config_id, token)


@router.post("/{config_id}/proposals")
async def proposal(config_id: str, body: Proposal, request: Request, lib=Depends(store), actor=Depends(owner)):
    if (body.changes is None) == (body.message is None):
        raise ConfigurationError("请提交手动参数变化，或一条自然语言要求。")
    current = await run_in_threadpool(lib.get, actor, config_id)
    if current["revision"] != body.expected_revision:
        raise Conflict("配置已更新，请重新生成修改提案。")
    changes = body.changes
    if body.message is not None:
        from great_agent.cloud_models import PublicModelTransport
        settings = request.app.state.cloud_model_registry.resolve('default', 'conversation')
        task = asyncio.create_task(propose(settings, current, body.message, transport=PublicModelTransport()))
        try:
            while not task.done():
                if await request.is_disconnected():
                    task.cancel()
                    raise HTTPException(499, "修改请求已取消。")
                await asyncio.wait({task}, timeout=0.25)
            changes = await task
        finally:
            if not task.done():
                task.cancel()
            await asyncio.gather(task, return_exceptions=True)
    return await run_in_threadpool(lib.prepare_proposal, actor, config_id, body.expected_revision, changes)


@router.post("/{config_id}/proposals/{proposal_id}/accept")
def accept(config_id: str, proposal_id: str, lib=Depends(store), actor=Depends(owner)):
    return lib.accept(actor, config_id, proposal_id)


@router.post("/{config_id}/check")
def check(config_id: str, body: Revision, lib=Depends(store), actor=Depends(owner)):
    return lib.check(actor, config_id, body.expected_revision)


@router.get("/{config_id}/bundle")
def bundle(config_id: str, revision: Annotated[int, Query(ge=1)], lib=Depends(store), actor=Depends(owner)):
    path = lib.bundle(actor, config_id, revision)
    def cleanup():
        path.unlink(missing_ok=True)
        path.parent.rmdir()
    return FileResponse(path, media_type="application/zip", filename="GREAT-configuration.zip", background=BackgroundTask(cleanup))
