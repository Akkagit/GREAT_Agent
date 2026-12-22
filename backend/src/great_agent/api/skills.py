from __future__ import annotations

from dataclasses import dataclass
from pathlib import PureWindowsPath
from typing import Literal
from uuid import UUID

from fastapi import APIRouter, Depends, Query, Request, Response
from pydantic import BaseModel, ConfigDict, Field
from starlette.concurrency import run_in_threadpool
from starlette.datastructures import UploadFile
from starlette.formparsers import MultiPartException, MultiPartParser
from python_multipart.exceptions import MultipartParseError

from great_agent.api.dependencies import get_services
from great_agent.api.knowledge_chat import call as knowledge_call
from great_agent.api.research import call as research_call
from great_agent.skills import sources
from great_agent.skills.archive import MAX_UPLOAD
from great_agent.skills.errors import SkillError

router = APIRouter(prefix="/api/v1/skills", tags=["skills"])


class Input(BaseModel):
    model_config = ConfigDict(extra="forbid")


class Preview(Input):
    source: Literal["github", "skillhub", "clawhub"]
    reference: str = Field(min_length=1, max_length=2048)
    version: str | None = Field(default=None, max_length=256)


class Install(Input):
    preview_id: str = Field(min_length=1, max_length=64)
    entry_path: str = Field(min_length=1, max_length=1024)
    update_skill_id: str | None = Field(default=None, max_length=64)


class State(Input):
    enabled: bool


class Selection(Input):
    skill_ids: list[str] = Field(max_length=5)


def library(services=Depends(get_services)):
    value = getattr(services, "skill_library", None)
    if value is None:
        raise SkillError("skills_unavailable", "共享技能库尚未启用。", 503)
    return value


@dataclass(frozen=True)
class Account:
    key: str
    label: str
    can_manage: bool


def identity(request: Request):
    if not request.app.state.settings.web_auth_enabled:
        return Account("local", "local", True)
    actor = getattr(request.state, "web_auth_username", None)
    user_id = getattr(request.state, "web_auth_user_id", None)
    if not actor or user_id is None:
        raise SkillError("login_required", "请先登录。", 401)
    return Account(f"account:{user_id}", actor, getattr(request.state, "web_auth_role", None) == "admin")


def admin(account=Depends(identity)):
    if not account.can_manage:
        raise SkillError("skill_admin_required", "管理已有共享技能需要管理员权限。", 403)
    return account.key


@router.get("")
def installed(lib=Depends(library), account=Depends(identity)):
    return {"items": lib.list_skills(), "can_manage": account.can_manage}


@router.get("/search")
async def search(source: Literal["github", "skillhub", "clawhub"], q: str = Query(max_length=512),
                 account=Depends(identity)):
    return {"items": await sources.search(source, q)}


@router.post("/preview")
async def preview(body: Preview, lib=Depends(library), account=Depends(identity)):
    package = await sources.fetch(body.source, body.reference, body.version)
    return await run_in_threadpool(lib.prepare, package, account.key)


@router.post("/upload")
async def upload(request: Request, lib=Depends(library), account=Depends(identity)):
    async def limited_body():
        total = 0
        async for chunk in request.stream():
            total += len(chunk)
            if total > MAX_UPLOAD + 65536:
                raise MultiPartException("文件超过 32 MiB。")
            yield chunk

    if request.headers.get("content-type", "").split(";")[0].lower() != "multipart/form-data":
        raise SkillError("invalid_upload", "请上传 multipart ZIP 文件。", 415)
    try:
        form = await MultiPartParser(request.headers, limited_body(), max_files=1, max_fields=0).parse()
    except (MultiPartException, MultipartParseError, UnicodeError, LookupError):
        raise SkillError("invalid_upload", "上传内容格式有误或超过 32 MiB。") from None
    try:
        file = form.get("file")
        if not isinstance(file, UploadFile) or not file.filename:
            raise SkillError("invalid_upload", "请选择 ZIP 文件。")
        filename = PureWindowsPath(file.filename).name
        package = sources.SourceArchive(source="zip", identity=filename, version="", revision="",
                                        origin_url="", archive=await file.read(MAX_UPLOAD + 1))
    finally:
        await form.close()
    return await run_in_threadpool(lib.prepare, package, account.key)


@router.post("/install")
def install(body: Install, lib=Depends(library), account=Depends(identity)):
    return lib.install(body.preview_id, body.entry_path, actor=account.key, actor_label=account.label, is_admin=account.can_manage,
                       update_skill_id=body.update_skill_id)


async def scope(scope_kind: Literal["conversation", "knowledge", "research"], scope_id: UUID,
                services=Depends(get_services), account=Depends(identity)):
    service = getattr(services, {"conversation": "conversation_service", "knowledge": "knowledge_chat_service",
                                 "research": "research_service"}[scope_kind], None)
    if service is None:
        raise SkillError("workspace_unavailable", "该工作区尚未启用。", 503)
    if scope_kind == "conversation":
        await run_in_threadpool(service.get_conversation, scope_id)
    elif scope_kind == "knowledge":
        await knowledge_call(service.repository.get_conversation, str(scope_id))
    else:
        await research_call(service.get_session, str(scope_id))
    return f"{scope_kind}:{scope_id}"


@router.get("/selection/{scope_kind}/{scope_id}")
def selection(key=Depends(scope), lib=Depends(library)):
    return {"skill_ids": lib.get_selection(key)}


@router.put("/selection/{scope_kind}/{scope_id}")
def set_selection(body: Selection, key=Depends(scope), lib=Depends(library)):
    return {"skill_ids": lib.set_selection(key, body.skill_ids)}


@router.post("/desktop-instructions")
def desktop_instructions(body: Selection, lib=Depends(library), account=Depends(identity)):
    """Only the selected, enabled instructions are passed to local models. No tools or files."""
    selected = lib.freeze(body.skill_ids)
    return {"items": [{k: item[k] for k in ("id", "name", "instructions")} for item in selected]}


@router.get("/{skill_id}")
def detail(skill_id: str, lib=Depends(library), account=Depends(identity)):
    return lib.detail(skill_id)


@router.patch("/{skill_id}")
def set_state(skill_id: str, body: State, lib=Depends(library), actor=Depends(admin)):
    return lib.set_enabled(skill_id, body.enabled, actor=actor)


@router.delete("/{skill_id}")
def uninstall(skill_id: str, lib=Depends(library), actor=Depends(admin)):
    return lib.uninstall(skill_id, actor=actor)


@router.get("/{skill_id}/download")
def download(skill_id: str, version_id: str | None = None, lib=Depends(library), account=Depends(identity)):
    return Response(lib.export(skill_id, version_id), media_type="application/zip",
                    headers={"Content-Disposition": f'attachment; filename="skill-{skill_id}.zip"'})
