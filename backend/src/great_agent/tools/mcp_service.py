"""Bounded Streamable HTTP MCP client. No shell, redirects or shared sessions."""
import base64
import ipaddress
import json
import socket
import re
from urllib.parse import urlsplit
from time import monotonic

import httpx

from .http_logging import private_http
from .zotero import ToolError


def validate_endpoint(url, allow_loopback=False):
    parsed=urlsplit(url)
    if parsed.scheme not in ('https','http') or not parsed.hostname or parsed.username or parsed.password or parsed.query or parsed.fragment:
        raise ValueError('MCP 地址必须是无认证参数的 HTTP(S) 地址。')
    try: address=ipaddress.ip_address(parsed.hostname)
    except ValueError: address=None
    if parsed.scheme!='https' and not (address and address.is_loopback and allow_loopback):
        raise ValueError('远程 MCP 必须使用 HTTPS；本机服务需明确允许。')
    if address and not address.is_global and not (address.is_loopback and allow_loopback):
        raise ValueError('不能访问内部网络或云元数据地址。')
    if parsed.port == 8765 and address and address.is_loopback:
        raise ValueError('不能把网站自身设置为 MCP 服务。')
    return parsed


class _PinnedTransport(httpx.BaseTransport):
    def __init__(self, endpoint, allow_loopback):
        self.parsed=validate_endpoint(endpoint,allow_loopback)
        self.allow_loopback=allow_loopback
        self.transport=httpx.HTTPTransport(retries=0,trust_env=False)
    def handle_request(self, request):
        parsed=self.parsed
        addresses=socket.getaddrinfo(parsed.hostname,parsed.port or (443 if parsed.scheme=='https' else 80),type=socket.SOCK_STREAM)
        ips=list(dict.fromkeys(value[4][0] for value in addresses))
        if not ips or any(not ipaddress.ip_address(ip).is_global and not (ipaddress.ip_address(ip).is_loopback and self.allow_loopback) for ip in ips):
            raise ToolError('MCP 地址解析到未授权的网络。',403)
        # Connect to the validated IP, retain original Host and TLS SNI. DNS
        # cannot change between our policy decision and the socket connection.
        for index,ip in enumerate(ips):
            pinned=httpx.Request(request.method,request.url.copy_with(host=ip),headers=request.headers,
                content=request.content,extensions={**request.extensions,'sni_hostname':parsed.hostname.encode('ascii')})
            try:return self.transport.handle_request(pinned)
            except (httpx.ConnectError,httpx.ConnectTimeout):
                # A failed connection has not delivered the RPC. Never retry a
                # read/protocol failure after a server may have run the tool.
                if index==len(ips)-1:raise
    def close(self): self.transport.close()


MODERN_VERSION = '2026-07-28'
LEGACY_VERSIONS = ('2025-11-25', '2025-06-18', '2025-03-26')
MODERN_ERRORS = {-32020, -32021, -32022}


class _RPCFailure(ToolError):
    def __init__(self, status, error=None):
        super().__init__('MCP 服务拒绝请求，请检查版本、凭据和工具权限。', 502, code='MCP_RPC_ERROR')
        self.http_status = status
        self.rpc_code = error.get('code') if isinstance(error, dict) else None
        self.data = error.get('data') if isinstance(error, dict) else None


def _header_value(value):
    value = str(value)
    if (value != value.strip() or any(ord(c) < 32 or ord(c) > 126 for c in value)
            or value.startswith('=?base64?') and value.endswith('?=')):
        return '=?base64?' + base64.b64encode(value.encode()).decode('ascii') + '?='
    return value


def _schema_validator(schema):
    """Validate JSON Schema locally. Neither $ref nor $schema may fetch a URL."""
    from jsonschema import Draft202012Validator
    from jsonschema.validators import validator_for
    from referencing import Registry
    from referencing.exceptions import NoSuchResource
    if not isinstance(schema, dict) or len(json.dumps(schema)) > 65536:
        raise ToolError('MCP 工具 schema 格式无效或超过限制。', 502, code='MCP_INVALID_SCHEMA')
    nodes = [0]
    def inspect(value, depth=0):
        nodes[0] += 1
        if depth > 40 or nodes[0] > 10000:
            raise ValueError('schema complexity')
        if isinstance(value, dict):
            for key in ('$ref', '$dynamicRef', '$recursiveRef'):
                if key in value and (not isinstance(value[key], str) or not value[key].startswith('#')):
                    raise ValueError('external schema reference')
            for child in value.values():
                inspect(child, depth + 1)
        elif isinstance(value, list):
            for child in value:
                inspect(child, depth + 1)
    def no_retrieve(uri):
        raise NoSuchResource(ref=uri)
    try:
        inspect(schema)
        dialect = schema.get('$schema', '')
        if dialect and dialect.rstrip('#') not in {
            'https://json-schema.org/draft/2020-12/schema', 'https://json-schema.org/draft/2019-09/schema',
            'http://json-schema.org/draft-07/schema', 'http://json-schema.org/draft-06/schema', 'http://json-schema.org/draft-04/schema',
        }:
            raise ValueError('unsupported schema dialect')
        validator = validator_for(schema, default=Draft202012Validator)
        validator.check_schema(schema)
        return validator(schema, registry=Registry(retrieve=no_retrieve))
    except (ValueError, TypeError, RecursionError) as error:
        raise ToolError('MCP 工具 schema 不受支持。', 502, code='MCP_INVALID_SCHEMA') from None
    except Exception:
        # SchemaError and reference-resolution failures must not disclose tool values.
        raise ToolError('MCP 工具 schema 无效。', 502, code='MCP_INVALID_SCHEMA') from None


def _validate_schema(schema, value):
    validator = _schema_validator(schema)
    try:
        validator.validate(value)
    except Exception:
        raise ToolError('MCP 工具数据不符合声明的 schema。', 502, code='MCP_SCHEMA_MISMATCH') from None


def _parameter_headers(schema):
    """Reject malformed x-mcp-header annotations; paths may traverse properties only."""
    found, names = [], set()
    def walk(node, path=(), reachable=True):
        if isinstance(node, dict):
            if 'x-mcp-header' in node:
                name = node['x-mcp-header']
                if (not reachable or not path or not isinstance(name, str)
                        or not re.fullmatch(r"[!#$%&'*+.^_`|~0-9A-Za-z-]+", name)
                        or name.lower() in names or node.get('type') not in ('string', 'integer', 'boolean')):
                    raise ValueError('invalid x-mcp-header')
                names.add(name.lower())
                found.append((path, name, node['type']))
            for key, child in node.items():
                if key == 'properties' and isinstance(child, dict):
                    for field, field_schema in child.items():
                        walk(field_schema, path + (field,), reachable)
                elif isinstance(child, (dict, list)):
                    walk(child, path, False)
        elif isinstance(node, list):
            for child in node:
                walk(child, path, False)
    walk(schema)
    return found


class MCPHTTP:
    def __init__(self, url, token='', allow_loopback=False, *, transport=None):
        validate_endpoint(url, allow_loopback)
        self.url, self.session, self.seq = url, '', 0
        self.initialized, self.protocol_version = False, None
        self.deadline = monotonic() + 60
        self.headers = {'Accept': 'application/json, text/event-stream', 'Content-Type': 'application/json'}
        if token:
            self.headers['Authorization'] = 'Bearer ' + token
        self.client = httpx.Client(transport=transport or _PinnedTransport(url, allow_loopback),
                                  timeout=httpx.Timeout(20, connect=5), follow_redirects=False, trust_env=False)
        self.tools = None
        self.rejected_tools = []

    def __enter__(self):
        return self

    def __exit__(self, *args):
        # No GET background stream, remote DELETE, automatic RPC replay or shared session.
        self.client.close()

    def _read_message(self, response, ident, deadline):
        buffer = bytearray()
        size = 0
        sse = 'text/event-stream' in response.headers.get('content-type', '')
        for chunk in response.iter_bytes():
            if monotonic() >= deadline:
                raise ToolError('MCP 调用超时，请检查服务。', 504)
            size += len(chunk)
            if size > 2 * 1024 * 1024:
                raise ToolError('MCP 返回内容超过 2 MiB。', 502)
            buffer.extend(chunk)
            if sse:
                # Normalize only complete CRLF pairs; preserve a trailing CR across chunks.
                buffer = bytearray(bytes(buffer).replace(b'\r\n', b'\n'))
                while b'\n\n' in buffer:
                    event, _, remainder = buffer.partition(b'\n\n')
                    buffer = bytearray(remainder)
                    value = '\n'.join(line[5:].removeprefix(' ') for line in event.decode('utf-8').split('\n') if line.startswith('data:'))
                    if not value:
                        continue
                    message = json.loads(value)
                    if not isinstance(message, dict):
                        raise ValueError('invalid event')
                    if 'method' in message:
                        if 'id' in message:
                            raise ToolError('此 MCP 服务要求尚未启用的客户端交互能力。', 502, code='MCP_UNSUPPORTED_CAPABILITY')
                        continue
                    if message.get('id') == ident or message.get('error'):
                        return message
        if sse:
            raise ToolError('MCP 响应流未返回完整结果。', 502)
        if not buffer:
            return None
        return json.loads(buffer)

    def rpc(self, method, params=None, *, notification=False, extra_headers=None):
        deadline = min(self.deadline, monotonic() + 30)
        if monotonic() >= deadline:
            raise ToolError('MCP 调用超时，请检查服务。', 504)
        self.seq += 1
        ident = self.seq
        params = dict(params or {})
        headers = dict(self.headers)
        modern = self.protocol_version == MODERN_VERSION
        if modern:
            params['_meta'] = {
                'io.modelcontextprotocol/protocolVersion': MODERN_VERSION,
                'io.modelcontextprotocol/clientInfo': {'name': 'great-assistant', 'version': '3.1'},
                'io.modelcontextprotocol/clientCapabilities': {},
            }
            headers['MCP-Protocol-Version'] = MODERN_VERSION
            headers['Mcp-Method'] = method
            if method == 'tools/call':
                headers['Mcp-Name'] = _header_value(params['name'])
        elif self.session:
            headers['Mcp-Session-Id'] = self.session
        headers.update(extra_headers or {})
        payload = {'jsonrpc': '2.0', 'method': method, 'params': params}
        if not notification:
            payload['id'] = ident
        try:
            with private_http(), self.client.stream('POST', self.url, json=payload, headers=headers) as response:
                if notification and response.status_code in (200, 202):
                    return None
                try:
                    message = self._read_message(response, ident, deadline)
                except (ValueError, UnicodeError):
                    if response.status_code in (400, 404, 405):
                        raise _RPCFailure(response.status_code) from None
                    raise
                if response.status_code not in (200, 202):
                    raise _RPCFailure(response.status_code, message.get('error') if isinstance(message, dict) else None)
                if not modern:
                    session = response.headers.get('Mcp-Session-Id')
                    if session:
                        if len(session) > 200 or any(ord(c) < 33 or ord(c) > 126 for c in session):
                            raise ToolError('MCP 会话标识无效。', 502)
                        self.session = session
                if not isinstance(message, dict) or message.get('id') != ident:
                    raise ToolError('MCP 服务未确认本次调用。', 502)
                if message.get('error'):
                    raise _RPCFailure(response.status_code, message['error'])
                result = message.get('result')
                if not isinstance(result, dict):
                    raise ToolError('MCP 服务返回了无效结果。', 502)
                if result.get('resultType', 'complete') != 'complete':
                    raise ToolError('此 MCP 服务要求尚未启用的交互或后台任务能力。', 502, code='MCP_UNSUPPORTED_CAPABILITY')
                return result
        except (httpx.HTTPError, OSError, ValueError, UnicodeError):
            raise ToolError('MCP 连接或响应格式有误。', 502) from None

    def _legacy_initialize(self, preferred=LEGACY_VERSIONS[0]):
        self.protocol_version = None
        self.session = ''
        self.headers.pop('MCP-Protocol-Version', None)
        result = self.rpc('initialize', {'protocolVersion': preferred, 'capabilities': {},
                                        'clientInfo': {'name': 'great-assistant', 'version': '3.1'}})
        version = result.get('protocolVersion')
        if version not in LEGACY_VERSIONS:
            raise ToolError('MCP 协议版本暂不支持。', 502, code='MCP_UNSUPPORTED_VERSION')
        self.protocol_version = version
        self.headers['MCP-Protocol-Version'] = version
        self.rpc('notifications/initialized', notification=True)
        self.initialized = True

    def initialize(self):
        if self.initialized:
            return
        self.protocol_version = MODERN_VERSION
        try:
            result = self.rpc('server/discover')
        except _RPCFailure as error:
            if error.rpc_code == -32022:
                supported = error.data.get('supported', []) if isinstance(error.data, dict) else []
                if not isinstance(supported, list) or not all(isinstance(v, str) for v in supported):
                    raise ToolError('MCP 协议版本响应无效。', 502, code='MCP_UNSUPPORTED_VERSION') from None
                # Explicitly advertised handshake versions are a negotiation, not blind fallback.
                legacy = next((v for v in LEGACY_VERSIONS if v in supported), None)
                if MODERN_VERSION not in supported and legacy:
                    self._legacy_initialize(legacy)
                    return
                raise ToolError('远程 MCP 不接受当前协议版本。', 502, code='MCP_UNSUPPORTED_VERSION') from None
            if error.rpc_code in MODERN_ERRORS or error.http_status in (401, 403, 429) or error.http_status >= 500:
                raise
            if error.http_status in (400, 405) or error.http_status == 200 and error.rpc_code == -32601:
                self._legacy_initialize()
                return
            # 404/-32601 is the modern unknown-method signal; do not reinterpret it.
            raise
        supported = result.get('supportedVersions')
        if not isinstance(supported, list) or not all(isinstance(v, str) for v in supported):
            # Some legacy implementations return an era-ambiguous result for unknown methods.
            self._legacy_initialize()
            return
        if MODERN_VERSION not in supported:
            legacy = next((v for v in LEGACY_VERSIONS if v in supported), None)
            if legacy:
                self._legacy_initialize(legacy)
                return
            raise ToolError('MCP 协议版本暂不支持。', 502, code='MCP_UNSUPPORTED_VERSION')
        if not isinstance(result.get('capabilities'), dict):
            raise ToolError('MCP 能力声明无效。', 502)
        self.initialized = True

    def discover(self):
        self.initialize()
        tools, names, cursors = [], set(), set()
        seen_count = 0
        cursor = None
        for _ in range(201):
            result = self.rpc('tools/list', {'cursor': cursor} if cursor is not None else {})
            page = result.get('tools')
            if not isinstance(page, list):
                raise ToolError('MCP 工具列表超过限制或格式有误。', 502)
            seen_count += len(page)
            if seen_count > 200:
                raise ToolError('MCP 工具列表超过限制或格式有误。', 502)
            for tool in page:
                if not isinstance(tool, dict) or not isinstance(tool.get('name'), str) or not 1 <= len(tool['name']) <= 128 or tool['name'] in names:
                    raise ToolError('MCP 工具名称无效或重复。', 502)
                name = tool['name']
                names.add(name)
                schema = tool.get('inputSchema', {})
                _schema_validator(schema)
                if tool.get('outputSchema') is not None:
                    _schema_validator(tool['outputSchema'])
                if not isinstance(tool.get('annotations', {}), dict):
                    raise ToolError('MCP 工具注解无效。', 502)
                if self.protocol_version == MODERN_VERSION:
                    try:
                        _parameter_headers(schema)
                    except ValueError:
                        self.rejected_tools.append({'name': name, 'code': 'INVALID_PARAMETER_HEADER'})
                        continue
                tools.append({'name': name, 'description': str(tool.get('description', ''))[:1000], 'inputSchema': schema,
                              **({'outputSchema': tool['outputSchema']} if 'outputSchema' in tool else {}),
                              'annotations': tool.get('annotations', {})})
            cursor = result.get('nextCursor')
            if cursor is None:
                self.tools = {tool['name']: tool for tool in tools}
                return tools
            if not isinstance(cursor, str) or not cursor or len(cursor) > 4096 or cursor in cursors:
                raise ToolError('MCP 分页游标无效或重复。', 502)
            cursors.add(cursor)
        raise ToolError('MCP 工具分页超过限制。', 502)

    def call(self, name, arguments, allowed):
        if name not in allowed:
            raise ValueError('此工具未获管理员允许。')
        if re.search(r'(^|[_.-])(delete|remove|create|write|update|merge|execute|run|install|save|set|patch)([_.-]|$)', name.lower()):
            raise ValueError('此入口只允许读取工具，写入工具不可调用。')
        if not isinstance(arguments, dict) or len(json.dumps(arguments, ensure_ascii=False)) > 12000:
            raise ValueError('工具参数超过限制或格式无效。')
        if self.tools is None:
            self.discover()
        tool = self.tools.get(name)
        if tool is None:
            raise ToolError('MCP 工具未被服务声明或其定义无效。', 502, code='MCP_TOOL_UNAVAILABLE')
        hints = tool.get('annotations', {})
        if hints.get('destructiveHint') is True or hints.get('readOnlyHint') is False:
            raise ValueError('此入口只允许读取工具，请重新核对工具权限。')
        _validate_schema(tool['inputSchema'], arguments)
        headers = {}
        if self.protocol_version == MODERN_VERSION:
            for path, header, kind in _parameter_headers(tool['inputSchema']):
                value = arguments
                for part in path:
                    value = value.get(part) if isinstance(value, dict) else None
                if value is None:
                    continue
                if kind == 'integer' and (type(value) is not int or not -(2**53 - 1) <= value <= 2**53 - 1):
                    raise ValueError('MCP 标头整数超出安全范围。')
                headers['Mcp-Param-' + header] = _header_value(('true' if value else 'false') if type(value) is bool else value)
        result = self.rpc('tools/call', {'name': name, 'arguments': arguments}, extra_headers=headers)
        if result.get('isError'):
            raise ToolError('MCP 工具执行失败。', 502)
        blocks = result.get('content', [])
        if not isinstance(blocks, list) or any(not isinstance(b, dict) or not isinstance(b.get('type'), str) for b in blocks):
            raise ToolError('MCP 内容块格式无效。', 502)
        structured = result.get('structuredContent')
        if 'outputSchema' in tool:
            if 'structuredContent' not in result:
                raise ToolError('MCP 工具缺少声明的结构化结果。', 502, code='MCP_SCHEMA_MISMATCH')
            _validate_schema(tool['outputSchema'], structured)
        text = '\n'.join(str(b.get('text', '')) for b in blocks if b['type'] == 'text')
        if not text and structured is not None:
            text = json.dumps(structured, ensure_ascii=False)
        return {'text': text[:60000], 'truncated': len(text) > 60000, 'content': blocks,
                **({'structuredContent': structured} if 'structuredContent' in result else {}),
                **({'outputSchema': tool['outputSchema']} if 'outputSchema' in tool else {}),
                'annotations': tool['annotations'], 'protocol_version': self.protocol_version,
                'notice': '外部工具返回资料，未验证为论文原文。'}


def initialize_mcp(path):
    import sqlite3
    with sqlite3.connect(path) as db:
        db.execute('''CREATE TABLE IF NOT EXISTS tool_mcp_services (id TEXT PRIMARY KEY,owner TEXT NOT NULL,name TEXT NOT NULL,
            endpoint TEXT NOT NULL,credential TEXT NOT NULL,allow_loopback INTEGER NOT NULL,allowed TEXT NOT NULL,enabled INTEGER NOT NULL)''')
