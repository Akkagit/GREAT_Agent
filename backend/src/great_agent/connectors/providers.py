"""First-party, read-only literature MCP. Never receives a device credential.

The MCP SDK owns transport/version negotiation. This module only registers the
fixed literature contract; arbitrary attributes of ZoteroAPI are not tools.
"""
from __future__ import annotations

import base64
from contextlib import contextmanager
import hashlib
import json
import os
from pathlib import Path
from typing import Any, Annotated, Literal
from uuid import uuid4

from pydantic import BaseModel, ConfigDict, Field
from great_connector_contracts import ZOTERO

from great_agent.tools.zotero import ZoteroAPI, ToolError, attachment_snapshot, verified_download

CONFIG_ENV = 'GREAT_CONNECTOR_PROVIDER_CONFIG_JSON'
MAX_PDF = 50 * 1024 * 1024
TOOLS = tuple(ZOTERO.tools)
Key = Annotated[str, Field(pattern=r'^[A-Z0-9]{8}$')]
Offset = Annotated[int, Field(ge=0, le=1000000)]


class Scope(BaseModel):
    model_config = ConfigDict(extra='forbid')
    library_type: Literal['users', 'groups'] = 'users'
    library_id: str = Field(default='0', pattern=r'^\d{1,20}$')
    collection_key: str = Field(default='', pattern=r'^([A-Z0-9]{8})?$')


class ProviderConfig(BaseModel):
    model_config = ConfigDict(extra='forbid')
    instance_id: str = Field(min_length=1, max_length=200)
    scope: Scope = Field(default_factory=Scope)
    roots: list[str] = Field(default_factory=list, max_length=10)
    staging_dir: str


class Page(BaseModel):
    model_config = ConfigDict(extra='forbid')
    schema_version: Literal['great.literature/1'] = 'great.literature/1'
    source_instance_id: str
    server_id: str = ''
    source_version: str = ''
    items: list[dict[str, Any]]
    start: int = 0
    next_start: int | None = None
    next_cursor: str | None = None
    total: int | None = None
    total_known: bool = False
    scanned_count: int = 0
    item: dict[str, Any] | None = None
    notice: str = ''
    coverage: dict[str, Any] = Field(default_factory=dict)


class LiteratureProvider:
    def __init__(self, config: dict, *, api_factory=ZoteroAPI):
        self.config = ProviderConfig.model_validate(config)
        self.api_factory = api_factory
        roots = []
        for value in self.config.roots:
            path = Path(value)
            if not path.is_absolute() or path.resolve() == Path(path.anchor):
                raise ValueError('An attachment root must be an existing specific absolute directory')
            if path.is_symlink() or path.resolve() != path:
                raise ValueError('Attachment roots must be canonical directories')
            roots.append(str(path))
        staging = Path(self.config.staging_dir)
        if not staging.is_absolute() or staging.resolve() == Path(staging.anchor) or staging.is_symlink():
            raise ValueError('A private absolute staging directory is required')
        staging.mkdir(parents=True, exist_ok=True)
        if staging.resolve() != staging:
            raise ValueError('Staging directory must not traverse a junction')
        self.staging = staging
        self.connection = {'backend': 'local', **self.config.scope.model_dump(), 'roots': roots}

    @contextmanager
    def api(self):
        with self.api_factory(self.connection) as api:
            yield api

    def _binding(self, operation: str, arguments: dict) -> str:
        value = [self.config.instance_id, self.config.scope.model_dump(), operation, arguments]
        return hashlib.sha256(json.dumps(value, sort_keys=True, ensure_ascii=False).encode()).hexdigest()

    def _cursor(self, cursor: str | None, start: int, binding: str):
        if cursor is None:
            return start, None
        try:
            if start or len(cursor) > 4096:
                raise ValueError
            value = json.loads(base64.urlsafe_b64decode(cursor.encode()))
            if (value['binding'] != binding or type(value['start']) is not int
                    or not 0 <= value['start'] <= 1000000
                    or not isinstance(value['server'], str) or not isinstance(value['version'], str)):
                raise ValueError
            return value['start'], value
        except (ValueError, KeyError, TypeError, UnicodeError):
            raise ToolError('分页游标不属于当前来源或查询，请刷新。', 409, code='INVALID_CURSOR') from None

    def _page(self, payload: dict, binding: str, previous: dict | None) -> Page:
        server = str(payload.get('server_id', ''))
        version = str(payload.get('source_version', ''))
        if previous and (previous['server'] != server or previous['version'] != version):
            raise ToolError('文献来源在分页期间发生变化，请刷新。', 409, code='SOURCE_CHANGED')
        next_start = payload.get('next_start')
        cursor = None
        if next_start is not None:
            cursor = base64.urlsafe_b64encode(json.dumps({
                'binding': binding, 'start': next_start, 'server': server, 'version': version,
            }, separators=(',', ':')).encode()).decode()
        known = bool(payload.get('total_known'))
        return Page(source_instance_id=self.config.instance_id, server_id=server,
                    source_version=version, items=payload['items'], start=payload.get('start', 0),
                    next_start=next_start, next_cursor=cursor,
                    total=payload.get('total') if known else None, total_known=known,
                    scanned_count=payload.get('scanned_count', len(payload['items'])),
                    item=payload.get('item'), notice=payload.get('notice', ''),
                    coverage={'complete': next_start is None, 'version_checked': bool(server and version)})

    def health(self) -> dict[str, Any]:
        with self.api() as api:
            result = api.test()
        return {**result, 'schema_version': 'great.literature/1',
                'source_instance_id': self.config.instance_id, 'scope': self.config.scope.model_dump()}

    def libraries(self) -> dict[str, Any]:
        # Only disclose the approved library. Selecting a different library is
        # an explicit local grant, never a mutable global MCP session option.
        value = self.health()
        return {'items': [{**self.config.scope.model_dump(), 'server_id': value['server_id']}],
                'source_instance_id': self.config.instance_id, 'coverage': 'authorized_scope'}

    def collections(self, start=0, cursor=None) -> Page:
        binding = self._binding('collections', {})
        start, previous = self._cursor(cursor, start, binding)
        with self.api() as api:
            return self._page(api.collections(start), binding, previous)

    def items(self, query='', tag='', collection='', start=0, qmode='titleCreatorYear', cursor=None) -> Page:
        arguments = dict(query=query, tag=tag, collection=collection, qmode=qmode)
        binding = self._binding('items', arguments)
        start, previous = self._cursor(cursor, start, binding)
        with self.api() as api:
            return self._page(api.items(**arguments, start=start), binding, previous)

    def item(self, item_key) -> dict[str, Any]:
        with self.api() as api:
            row = api.item(item_key)
            # Keep Zotero's structured creators/data for imports, not a rendered string.
            return {**row, 'server_id': api.server_id, 'source_instance_id': self.config.instance_id}

    def children(self, kind, item_key, start=0, cursor=None) -> Page:
        binding = self._binding(kind, {'item_key': item_key})
        start, previous = self._cursor(cursor, start, binding)
        with self.api() as api:
            payload = api.attachments(item_key, start) if kind == 'attachments' else api.notes(item_key, start)
            return self._page(payload, binding, previous)

    def export(self, item_key, format='bibtex') -> dict[str, Any]:
        with self.api() as api:
            value = api.export(item_key, format)
            return {'text': value, 'format': format, 'server_id': api.server_id}

    def prepare(self, attachment_key, max_bytes=MAX_PDF, expected_version=None, expected_server_id=None):
        identifier = str(uuid4())
        target = self.staging / (identifier + '.pdf')
        try:
            with self.api() as api:
                snapshot = attachment_snapshot(api, attachment_key)
                if ((expected_version is not None and snapshot['attachment_version'] != expected_version)
                        or (expected_server_id is not None and snapshot['server_id'] != expected_server_id)):
                    raise ToolError('附件来源已改变，请重新选择。', 409, code='SOURCE_CHANGED')
                result = verified_download(api, snapshot, target, min(max_bytes, MAX_PDF))
            return {**result, 'artifact_id': identifier, 'size_bytes': target.stat().st_size,
                    'source_instance_id': self.config.instance_id}
        except BaseException:
            target.unlink(missing_ok=True)
            raise


def create_server(config: dict, *, api_factory=ZoteroAPI):
    return _create_server(LiteratureProvider(config, api_factory=api_factory))


async def tool_definitions():
    """Describe the real SDK registrations without opening a library or a path."""
    return await _create_server(None).list_tools()


def _create_server(provider: LiteratureProvider | None):
    from mcp.server.mcpserver import MCPServer
    from mcp.shared.exceptions import MCPError
    from mcp.types import ToolAnnotations

    server = MCPServer(ZOTERO.id, version=ZOTERO.version, subscriptions=False, log_level='ERROR',
                       instructions='只读访问当前已授权的 Zotero 文献范围。')
    annotations = ToolAnnotations(read_only_hint=True, destructive_hint=False, open_world_hint=False)

    def call(method, *args, **kwargs):
        # Metadata discovery deliberately has no local configuration or client.
        if provider is None:
            raise MCPError(code=-32603, message='Tool discovery has no execution context.')
        try:
            return getattr(provider, method)(*args, **kwargs)
        except ToolError as error:
            raise MCPError(code=-32010, message=error.message,
                           data={'code': error.code, 'status': error.status, 'retry_after': error.retry_after}) from None

    @server.tool(annotations=annotations)
    def zotero_health() -> dict[str, Any]:
        """检测已授权文献来源，不修改 Zotero。"""
        return call('health')

    @server.tool(annotations=annotations)
    def zotero_list_libraries() -> dict[str, Any]:
        """返回本实例已经获得读取授权的文献库。"""
        return call('libraries')

    @server.tool(annotations=annotations)
    def zotero_list_collections(start: Offset = 0, cursor: str | None = None) -> Page:
        """分页读取分类树；下一页使用 next_cursor。"""
        return call('collections', start, cursor)

    @server.tool(annotations=annotations)
    def zotero_list_items(query: Annotated[str, Field(max_length=300)] = '',
                          tag: Annotated[str, Field(max_length=200)] = '',
                          collection: Annotated[str, Field(pattern=r'^([A-Z0-9]{8})?$')] = '',
                          start: Offset = 0,
                          qmode: Literal['titleCreatorYear', 'everything'] = 'titleCreatorYear',
                          cursor: str | None = None) -> Page:
        """检索并读取一页元数据，不下载全库原文。"""
        return call('items', query, tag, collection, start, qmode, cursor)

    @server.tool(annotations=annotations)
    def zotero_get_item(item_key: Key) -> dict[str, Any]:
        """读取指定条目的结构化元数据。"""
        return call('item', item_key)

    @server.tool(annotations=annotations)
    def zotero_list_attachments(item_key: Key, start: Offset = 0, cursor: str | None = None) -> Page:
        """分页列出附件，未知附件总量返回 null。"""
        return call('children', 'attachments', item_key, start, cursor)

    @server.tool(annotations=annotations)
    def zotero_list_notes(item_key: Key, start: Offset = 0, cursor: str | None = None) -> Page:
        """读取个人笔记/批注，明确与论文原文区分。"""
        return call('children', 'notes', item_key, start, cursor)

    @server.tool(annotations=annotations)
    def zotero_export_bibliography(item_key: Key, format: Literal['bibtex', 'ris'] = 'bibtex') -> dict[str, Any]:
        """导出所选条目的书目信息。"""
        return call('export', item_key, format)

    @server.tool(annotations=annotations)
    def zotero_prepare_attachment(attachment_key: Key,
                                  max_bytes: Annotated[int, Field(ge=1, le=MAX_PDF)] = MAX_PDF,
                                  expected_version: Annotated[int, Field(ge=0)] | None = None,
                                  expected_server_id: str | None = None) -> dict[str, Any]:
        """将选定 PDF 复制到受控暂存区，仅返回附件句柄，不返回本机路径。"""
        return call('prepare', attachment_key, max_bytes, expected_version, expected_server_id)

    return server


def main():
    raw = os.environ.pop(CONFIG_ENV, '')
    if not raw or len(raw) > 32768:
        raise SystemExit('Missing or invalid GREAT provider configuration')
    create_server(json.loads(raw)).run(transport='stdio')


if __name__ == '__main__':
    main()
