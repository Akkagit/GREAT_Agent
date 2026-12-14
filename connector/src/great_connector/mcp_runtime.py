"""Official MCP 2.3 client over bounded, supervised local stdio."""
from __future__ import annotations
import asyncio
from collections import deque
from contextlib import asynccontextmanager
import json
import re
from pathlib import Path
import time
import anyio
from mcp import Client
from mcp.shared.message import SessionMessage
from mcp.shared.exceptions import MCPError as SDKError
from mcp_types import jsonrpc_message_adapter
from jsonschema import Draft202012Validator
from jsonschema.exceptions import ValidationError
from .platform import ManagedProcess, minimal_environment

MAX_MESSAGE = 4 * 1024 * 1024
SUPPORTED = {'2026-07-28', '2025-11-25', '2025-06-18', '2025-03-26'}
CRASH_LIMIT = 3
CRASH_WINDOW_SECONDS = 300


class MCPError(RuntimeError):
    pass


def checked_validator(schema):
    # External references could make validation itself perform unintended I/O.
    def check(node):
        if isinstance(node, dict):
            if '$ref' in node and not str(node['$ref']).startswith('#'):
                raise MCPError('external_schema_reference')
            for child in node.values():
                check(child)
        elif isinstance(node, list):
            for child in node:
                check(child)
    check(schema)
    Draft202012Validator.check_schema(schema)
    return Draft202012Validator(schema)


def validate_schema(schema, value):
    checked_validator(schema).validate(value)


@asynccontextmanager
async def managed_stdio(command, config, cwd, diagnostics=lambda event: None):
    process = ManagedProcess(command, env=minimal_environment(config), cwd=cwd)
    started, stderr_bytes = time.monotonic(), 0
    incoming_writer, incoming = anyio.create_memory_object_stream(8)
    outgoing, outgoing_reader = anyio.create_memory_object_stream(8)

    async def read_stdout():
        try:
            async with incoming_writer:
                buffer = bytearray()
                while True:
                    chunk = await anyio.to_thread.run_sync(process.stdout.read, 65536, abandon_on_cancel=True)
                    if not chunk:
                        if buffer:
                            await incoming_writer.send(MCPError('incomplete_message'))
                        return
                    buffer.extend(chunk)
                    while b'\n' in buffer:
                        line, _, rest = buffer.partition(b'\n')
                        buffer = bytearray(rest)
                        if len(line) > MAX_MESSAGE:
                            await incoming_writer.send(MCPError('message_too_large'))
                            return
                        try:
                            message = SessionMessage(jsonrpc_message_adapter.validate_json(line))
                        except ValueError:
                            await incoming_writer.send(MCPError('invalid_stdout_message'))
                            return
                        await incoming_writer.send(message)
                    if len(buffer) > MAX_MESSAGE:
                        await incoming_writer.send(MCPError('message_too_large'))
                        return
        except (OSError, anyio.ClosedResourceError, anyio.BrokenResourceError):
            return

    async def write_stdin():
        try:
            async with outgoing_reader:
                async for message in outgoing_reader:
                    data = (message.message.model_dump_json(by_alias=True, exclude_unset=True) + '\n').encode()
                    if len(data) > MAX_MESSAGE:
                        await incoming_writer.send(MCPError('request_too_large'))
                        return
                    await anyio.to_thread.run_sync(process.stdin.write, data, abandon_on_cancel=True)
                    await anyio.to_thread.run_sync(process.stdin.flush, abandon_on_cancel=True)
        except (OSError, anyio.ClosedResourceError, anyio.BrokenResourceError):
            return

    async def drain_stderr():
        # Untrusted stderr can contain documents or credentials. Drain without
        # retaining it; diagnostics use our own bounded error codes instead.
        try:
            nonlocal stderr_bytes
            while chunk := await anyio.to_thread.run_sync(process.stderr.read, 65536, abandon_on_cancel=True):
                stderr_bytes += len(chunk)
        except OSError:
            pass

    async with anyio.create_task_group() as group:
        group.start_soon(read_stdout)
        group.start_soon(write_stdin)
        group.start_soon(drain_stderr)
        try:
            yield incoming, outgoing
        finally:
            with anyio.CancelScope(shield=True):
                await outgoing.aclose()
                await anyio.to_thread.run_sync(process.close)
                await incoming.aclose()
                diagnostics({'type': 'provider_exit', 'layer': 'mcp', 'stderr_bytes': stderr_bytes,
                             'elapsed_ms': int((time.monotonic() - started) * 1000)})
            group.cancel_scope.cancel()


class ServiceActor:
    """One long-lived task owns SDK contexts; requests never cross cancel scopes."""
    def __init__(self, command, config, cwd, *, mode='auto', idle_seconds=600, diagnostics=lambda event: None):
        self.command, self.config, self.cwd = command, config, Path(cwd)
        self.mode, self.idle_seconds = mode, idle_seconds
        self.queue = asyncio.Queue(maxsize=8)
        self.task = None
        self.status = 'stopped'
        self.catalog = {}
        self.version = None
        self._crashes = deque()
        self.restart_paused = False
        self.diagnostics = diagnostics

    def _record_crash(self):
        now = time.monotonic()
        while self._crashes and now - self._crashes[0] >= CRASH_WINDOW_SECONDS:
            self._crashes.popleft()
        self._crashes.append(now)
        # Latch the pause until an explicit local retry. Periodic health checks
        # must not create an endless new process every five minutes.
        self.restart_paused = len(self._crashes) >= CRASH_LIMIT
        self.status = 'crash_paused' if self.restart_paused else 'failed'

    async def retry(self):
        """Local user action; does not change scope, roots or tool approval."""
        await self.close()
        self._crashes.clear()
        self.restart_paused = False
        self.status = 'stopped'

    async def call(self, name, arguments, allowed, timeout=60):
        if name not in allowed:
            raise MCPError('tool_not_allowed')
        if self.restart_paused:
            raise MCPError('service_crash_paused')
        if self.task and self.status == 'failed' and not self.task.done():
            # A failed request can wake its caller before SDK cleanup finishes.
            # Finish that session before handing another request to a new one.
            await asyncio.shield(self.task)
        if self.restart_paused:
            raise MCPError('service_crash_paused')
        if self.task is None or self.task.done():
            self.task = asyncio.create_task(self._run())
        future = asyncio.get_running_loop().create_future()
        try:
            self.queue.put_nowait((name, arguments, future, timeout))
        except asyncio.QueueFull:
            raise MCPError('service_queue_full') from None
        try:
            return await future
        except asyncio.CancelledError:
            future.cancel()
            # The only managed operation in progress is this actor's request.
            # Closing its SDK context also closes/terminates its own process.
            await self.close()
            raise

    async def _run(self):
        self.status = 'starting'
        try:
            async with Client(managed_stdio(self.command, self.config, self.cwd, self.diagnostics), mode=self.mode,
                              read_timeout_seconds=15, cache=None) as client:
                self.version = client.session.protocol_version
                if self.version not in SUPPORTED:
                    raise MCPError('unsupported_protocol')
                cursor, seen = None, set()
                while True:
                    page = await client.list_tools(cursor=cursor)
                    raw = {'tools': [{'name': t.name, 'description': t.description or '',
                            'inputSchema': t.input_schema, **({'outputSchema': t.output_schema} if t.output_schema is not None else {}),
                            'annotations': t.annotations.model_dump(by_alias=True) if t.annotations else {}} for t in page.tools],
                           'nextCursor': page.next_cursor}
                    for tool in raw.get('tools', []):
                        if tool['name'] in self.catalog or len(self.catalog) >= 200:
                            raise MCPError('invalid_tool_catalog')
                        checked_validator(tool.get('inputSchema', {}))
                        if 'outputSchema' in tool:
                            checked_validator(tool['outputSchema'])
                        self.catalog[tool['name']] = tool
                    cursor = raw.get('nextCursor')
                    if not cursor:
                        break
                    if cursor in seen:
                        raise MCPError('repeated_catalog_cursor')
                    seen.add(cursor)
                self.status = 'ready'
                while True:
                    try:
                        item = await asyncio.wait_for(self.queue.get(), self.idle_seconds)
                    except TimeoutError:
                        return
                    if item is None:
                        return
                    name, arguments, future, timeout = item
                    if future.cancelled():
                        continue
                    checking_input = True
                    try:
                        if name not in self.catalog:
                            raise MCPError('unknown_tool')
                        validate_schema(self.catalog[name].get('inputSchema', {}), arguments)
                        checking_input = False
                        result = await asyncio.wait_for(client.call_tool(name, arguments, read_timeout_seconds=timeout), timeout)
                        value = {'content': [block.model_dump(by_alias=True, exclude_none=True) for block in result.content],
                                 'isError': result.is_error}
                        if result.structured_content is not None:
                            value['structuredContent'] = result.structured_content
                        if value.get('isError'):
                            raise MCPError('tool_failed')
                        if 'outputSchema' in self.catalog[name]:
                            if 'structuredContent' not in value:
                                raise MCPError('missing_structured_content')
                            validate_schema(self.catalog[name]['outputSchema'], value['structuredContent'])
                        if len(json.dumps(value, ensure_ascii=False)) > MAX_MESSAGE:
                            raise MCPError('result_too_large')
                        if not future.done():
                            future.set_result(value)
                    except asyncio.CancelledError:
                        if not future.done():
                            future.cancel()
                        raise
                    except Exception as error:
                        if not future.done():
                            code = str(error) if isinstance(error, MCPError) else 'tool_call_failed'
                            if isinstance(error, SDKError) and isinstance(error.data, dict):
                                remote_code = error.data.get('code', '')
                                if isinstance(remote_code, str) and re.fullmatch(r'[A-Za-z0-9_]{1,80}', remote_code):
                                    code = remote_code
                            future.set_exception(MCPError(code))
                        ordinary_error = (
                            isinstance(error, SDKError) and error.code != -32000
                        ) or (
                            isinstance(error, MCPError) and str(error) in {'unknown_tool', 'tool_failed'}
                        ) or (checking_input and isinstance(error, ValidationError))
                        if not ordinary_error:
                            # Transport/task failures and invalid output discard
                            # the process. Domain errors (including Zotero being
                            # unavailable) leave a healthy MCP session reusable.
                            self._record_crash()
                            return
        except asyncio.CancelledError:
            raise
        except Exception:
            if self.status not in {'failed', 'crash_paused'}:
                self._record_crash()
        finally:
            while not self.queue.empty():
                item = self.queue.get_nowait()
                if item is not None and not item[2].done():
                    item[2].set_exception(MCPError('service_unavailable'))
            if self.status not in {'failed', 'crash_paused'}:
                self.status = 'stopped'
            self.catalog = {}

    async def close(self):
        if self.task and not self.task.done():
            self.task.cancel()
            await asyncio.gather(self.task, return_exceptions=True)


class Supervisor:
    def __init__(self):
        self.actors = {}

    def register(self, identifier, command, config, cwd, **kwargs):
        if identifier in self.actors:
            raise MCPError('service_already_registered')
        self.actors[identifier] = ServiceActor(command, config, cwd, **kwargs)
        return self.actors[identifier]

    async def close(self):
        await asyncio.gather(*(actor.close() for actor in self.actors.values()))

