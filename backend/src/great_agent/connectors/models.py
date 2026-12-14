"""Strict inputs and the first-party read-only service policy."""
from __future__ import annotations

import hashlib
import json
from typing import Literal
from uuid import UUID

from fastapi import HTTPException
from pydantic import BaseModel, ConfigDict, Field
from great_connector_contracts import ZOTERO


class ConnectorError(HTTPException):
    def __init__(self, code: str, message: str, status: int = 409):
        self.code, self.message, self.status = code, message, status
        super().__init__(status_code=status, detail={"code": code, "message": message}, headers={"Cache-Control": "no-store"})


def digest(value: str) -> str:
    return hashlib.sha256(value.encode("utf-8")).hexdigest()


def encoded(value) -> str:
    return json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":"), allow_nan=False)


class Input(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)


class Scope(Input):
    library_type: Literal["users", "groups"] = "users"
    library_id: str = Field(default="0", pattern=r"^\d{1,20}$")
    collection_key: str = Field(default="", pattern=r"^([A-Z0-9]{8})?$")


class AuthorizationStart(Input):
    installation_id: str = Field(min_length=16, max_length=100)
    name: str = Field(min_length=1, max_length=100)
    platform: str = Field(default="windows-x64", max_length=60)
    version: str = Field(default="1.0.0", max_length=40)
    token_commitment: str = Field(pattern=r"^[a-f0-9]{64}$")
    launch_request_id: str | None = None
    bootstrap_secret: str | None = Field(default=None, min_length=40, max_length=100, pattern=r'^[A-Za-z0-9_-]+$')


class DeviceCode(Input):
    device_code: str = Field(min_length=40, max_length=100)


class Activate(DeviceCode):
    token: str = Field(min_length=40, max_length=256)


class Lookup(Input):
    user_code: str = Field(min_length=8, max_length=12)


class DeviceUpdate(Input):
    name: str | None = Field(default=None, min_length=1, max_length=100)
    status: Literal["active", "paused"] | None = None


class ServiceCreate(Input):
    device_id: str
    provider_id: Literal["great-zotero"] = "great-zotero"
    name: str = Field(default="Zotero", min_length=1, max_length=100)
    scope: Scope = Field(default_factory=Scope)
    request_id: str | None = None


class ServiceApproval(Input):
    scope: Scope
    allowed_tools: list[str] = Field(min_length=1, max_length=20)
    local_approval_digest: str = Field(pattern=r"^[a-f0-9]{64}$")


class ServiceUpdate(Input):
    enabled: bool


class Claim(Input):
    wait_seconds: int = Field(default=0, ge=0, le=20)


class Health(Input):
    id: str
    status: Literal["ready", "waiting_zotero", "permission_required", "error", "pending_local", "stopped"]
    error_code: str | None = Field(default=None, max_length=80, pattern=r"^[A-Za-z0-9_]+$")
    provider_version: str | None = Field(default=None, max_length=40)
    policy_digest: str | None = Field(default=None, pattern=r'^[a-f0-9]{64}$')
    catalog_digest: str | None = Field(default=None, pattern=r'^[a-f0-9]{64}$')


class Heartbeat(Input):
    services: list[Health] = Field(default_factory=list, max_length=100)
    version: str | None = Field(default=None, max_length=40)
    build_id: str | None = Field(default=None, max_length=80, pattern=r'^[A-Za-z0-9_.-]+$')
    boot_id: str | None = Field(default=None, max_length=100, pattern=r'^[A-Za-z0-9_-]+$')


class LaunchAck(Input):
    boot_id: str = Field(min_length=1, max_length=100, pattern=r'^[A-Za-z0-9_-]+$')


class Lease(Input):
    lease_id: str = Field(min_length=20, max_length=100)
    attempt: int = Field(ge=1, le=2)


class Result(Lease):
    result: object = None
    failed: bool = False
    error_code: str | None = Field(default=None, max_length=80, pattern=r"^[A-Za-z0-9_]+$")


class Call(Input):
    tool_name: str = Field(min_length=1, max_length=128)
    arguments: dict = Field(default_factory=dict)
    request_id: str = Field(min_length=16, max_length=100)


class Test(Input):
    request_id: str = Field(min_length=16, max_length=100)


TOOLS = ZOTERO.tools
CATALOG = ZOTERO.catalog()


def validate_arguments(tool: str, arguments: dict):
    import re
    if tool not in TOOLS:
        raise ConnectorError("TOOL_NOT_ALLOWED", "此工具不在审核过的读取目录中。", 403)
    if not isinstance(arguments, dict) or set(arguments) - TOOLS[tool]:
        raise ConnectorError("INVALID_ARGUMENTS", "工具参数不受支持。", 422)
    try:
        size = len(encoded(arguments).encode())
    except (ValueError, TypeError):
        raise ConnectorError("INVALID_ARGUMENTS", "工具参数格式无效。", 422) from None
    if size > 12000:
        raise ConnectorError("ARGUMENTS_TOO_LARGE", "工具参数超过限制。", 413)
    for name, value in arguments.items():
        if name in {"item_key", "attachment_key"} or name in {"collection", "collection_key"} and value:
            if not isinstance(value, str) or not re.fullmatch(r"[A-Z0-9]{8}", value):
                raise ConnectorError("INVALID_ARGUMENTS", "条目或分类标识无效。", 422)
        elif name in {"start", "max_bytes", "expected_version"}:
            if name == "expected_version" and value is None:
                continue
            maximum = {"start": 1000000, "expected_version": 2**53 - 1, "max_bytes": 50 * 1024 * 1024}[name]
            if type(value) is not int or not (1 if name == "max_bytes" else 0) <= value <= maximum:
                raise ConnectorError("INVALID_ARGUMENTS", "分页或附件大小无效。", 422)
        elif name in {"cursor", "expected_server_id"} and value is None:
            continue
        elif not isinstance(value, str) or len(value) > 4000:
            raise ConnectorError("INVALID_ARGUMENTS", "工具参数类型无效。", 422)
    required = {"zotero_get_item": "item_key", "zotero_list_attachments": "item_key", "zotero_list_notes": "item_key",
                "zotero_export_bibliography": "item_key", "zotero_prepare_attachment": "attachment_key"}
    if required.get(tool) and required[tool] not in arguments:
        raise ConnectorError("INVALID_ARGUMENTS", "缺少条目标识。", 422)
    if "format" in arguments and arguments["format"] not in {"bibtex", "ris"}:
        raise ConnectorError("INVALID_ARGUMENTS", "导出格式无效。", 422)
    if "qmode" in arguments and arguments["qmode"] not in {"titleCreatorYear", "everything"}:
        raise ConnectorError("INVALID_ARGUMENTS", "检索模式无效。", 422)
    if len(arguments.get("query", "")) > 300 or len(arguments.get("tag", "")) > 200:
        raise ConnectorError("INVALID_ARGUMENTS", "检索文本超过限制。", 422)
