"""Shared, per-request cloud model configuration for the API and research worker."""
from __future__ import annotations
from great_agent.pg import runtime as pg

import asyncio
from contextlib import closing, contextmanager
from datetime import datetime, timezone
import ipaddress
import json
import re
import socket
import sqlite3
from time import monotonic
from typing import Literal
from urllib.parse import urlsplit
from uuid import uuid4

import httpx
from pydantic import BaseModel, ConfigDict, Field, SecretStr, ValidationError, field_validator

from great_agent.config import ModelSettings
from great_agent.errors import GreatAgentError
from great_agent.tools import credentials
from great_agent.tools.http_logging import private_http

MODULES = ('conversation', 'knowledge', 'research')
_SCHEMA = """
CREATE TABLE IF NOT EXISTS cloud_model_schema(version INTEGER PRIMARY KEY);
INSERT OR IGNORE INTO cloud_model_schema VALUES (1);
CREATE TABLE IF NOT EXISTS cloud_model_service(
    id TEXT PRIMARY KEY CHECK(id='global'), enabled INTEGER NOT NULL, seeded INTEGER NOT NULL,
    version INTEGER NOT NULL, updated_at TEXT NOT NULL, updated_by TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS cloud_model_profiles(
    id TEXT PRIMARY KEY CHECK(id!='default'), display_name TEXT NOT NULL, provider TEXT NOT NULL,
    deployment_type TEXT NOT NULL DEFAULT 'cloud' CHECK(deployment_type='cloud'),
    base_url TEXT NOT NULL, model_name TEXT NOT NULL, api_key_encrypted TEXT NOT NULL,
    api_key_tail TEXT NOT NULL, modules_json TEXT NOT NULL, response_format TEXT NOT NULL,
    thinking TEXT, max_tokens INTEGER NOT NULL, connect_timeout_seconds REAL NOT NULL,
    read_timeout_seconds REAL NOT NULL, request_timeout_seconds REAL NOT NULL,
    enabled INTEGER NOT NULL, is_default INTEGER NOT NULL, sort_order INTEGER NOT NULL DEFAULT 100,
    last_test_status TEXT NOT NULL DEFAULT 'unchecked', last_test_message TEXT NOT NULL DEFAULT '',
    last_test_at TEXT, version INTEGER NOT NULL DEFAULT 1, created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL, updated_by TEXT NOT NULL);
CREATE UNIQUE INDEX IF NOT EXISTS cloud_model_default ON cloud_model_profiles(is_default) WHERE is_default=1;
CREATE TABLE IF NOT EXISTS cloud_model_audit_logs(
    id TEXT PRIMARY KEY, action TEXT NOT NULL, profile_id TEXT, actor TEXT NOT NULL,
    summary_json TEXT NOT NULL, created_at TEXT NOT NULL);
"""
_ORDER = ' ORDER BY sort_order, created_at, '
_URL_ERROR = '请使用无账号、查询参数或片段的公网 HTTPS 地址。'


class CloudModelError(GreatAgentError):
    def __init__(self, code, message, status_code=409):
        super().__init__(message)
        self.code, self.message, self.status_code = code, message, status_code


def _public(ip):
    address = ipaddress.ip_address(ip)
    if address == ipaddress.ip_address('168.63.129.16'):  # Azure platform virtual IP
        return False
    if isinstance(address, ipaddress.IPv6Address):
        if address.ipv4_mapped:
            return _public(address.ipv4_mapped)
        if address.sixtofour or address.teredo or address.is_site_local:
            return False
    return address.is_global and not (address.is_reserved or address.is_multicast or address.is_link_local)


def validate_public_model_url(url: str) -> str:
    try:
        if not isinstance(url, str) or not url or any(c in url for c in '\\?#') or any(c.isspace() or not c.isprintable() for c in url):
            raise ValueError()
        parsed = urlsplit(url)
        if (parsed.scheme != 'https' or not parsed.hostname or '@' in parsed.netloc
                or '%' in parsed.netloc or parsed.port == 0):
            raise ValueError()
        normalized = httpx.URL(url)
        host = normalized.raw_host.decode('ascii')
        if host != parsed.hostname.encode('idna').decode('ascii').lower():
            raise ValueError()
        try:
            ipaddress.ip_address(host)
        except ValueError:
            if ('.' not in host.rstrip('.') or host.rstrip('.').endswith(('.localhost', '.local'))
                    or not re.fullmatch(r'[a-z0-9.-]+', host) or host.rstrip('.').split('.')[-1].isdigit()):
                raise ValueError()
        else:
            if not _public(host):
                raise ValueError()
        return str(normalized).rstrip('/')
    except (ValueError, httpx.InvalidURL):
        raise CloudModelError('invalid_model_url', _URL_ERROR, 422) from None


def _addresses(url):
    try:
        records = socket.getaddrinfo(url.raw_host.decode('ascii'), url.port or 443, type=socket.SOCK_STREAM)
        ips = list(dict.fromkeys(record[4][0] for record in records))
        if ips and all(_public(ip) for ip in ips):
            return ips
    except (OSError, ValueError):
        pass
    raise CloudModelError('invalid_model_dns', '模型域名必须仅解析到公网地址。', 422)


class PublicModelTransport(httpx.AsyncHTTPTransport):
    """Pin the actual TCP destination. Preserve HTTP Host, TLS SNI and hostname verification."""
    def __init__(self):
        super().__init__(trust_env=False, retries=0)

    async def handle_async_request(self, request):
        validate_public_model_url(str(request.url))
        ips = await asyncio.to_thread(_addresses, request.url)
        for index, ip in enumerate(ips):
            pinned = httpx.Request(request.method, request.url.copy_with(host=ip), headers=request.headers,
                                   stream=request.stream, extensions={**request.extensions,
                                   'sni_hostname': request.url.raw_host.decode('ascii')})
            try:
                return await super().handle_async_request(pinned)
            except (httpx.ConnectError, httpx.ConnectTimeout):
                if index == len(ips) - 1:
                    raise


class Profile(BaseModel):
    model_config = ConfigDict(extra='forbid', str_strip_whitespace=True, allow_inf_nan=False)
    id: str = Field(pattern=r'^[A-Za-z0-9_-]{1,100}$')
    display_name: str = Field(min_length=1, max_length=100)
    provider: str = Field(min_length=1, max_length=64)
    base_url: str = Field(min_length=1, max_length=2048)
    model_name: str = Field(min_length=1, max_length=200)
    api_key: SecretStr = SecretStr('')
    modules: list[Literal['conversation', 'knowledge', 'research']] = Field(min_length=1)
    response_format: Literal['json_schema', 'json_object'] = 'json_schema'
    thinking: Literal['enabled', 'disabled'] | None = None
    max_tokens: int = Field(default=2048, ge=128, le=32768)
    connect_timeout_seconds: float = Field(default=10, gt=0, le=60)
    read_timeout_seconds: float = Field(default=120, gt=0, le=600)
    request_timeout_seconds: float = Field(default=180, gt=0, le=600)
    enabled: bool = True
    is_default: bool = False
    sort_order: int = Field(default=100, ge=-2147483648, le=2147483647)

    @field_validator('id')
    @classmethod
    def valid_id(cls, value):
        if value == 'default':
            raise ValueError('reserved id')
        return value


def _now():
    return datetime.now(timezone.utc).isoformat()


def _profile(row):
    data = dict(row)
    data['has_api_key'] = bool(data.pop('api_key_encrypted'))
    data['modules'] = json.loads(data.pop('modules_json'))
    data.update(enabled=bool(data['enabled']), is_default=bool(data['is_default']))
    return data


def _audit(db, action, actor, profile_id=None, **summary):
    db.execute('INSERT INTO cloud_model_audit_logs VALUES (?,?,?,?,?,?)',
               (uuid4().hex, action, profile_id, actor, json.dumps(summary), _now()))


def _check_version(row, expected):
    if row['version'] != expected:
        raise CloudModelError('revision_conflict', '配置已更新，请刷新后重试。')


def _get(db, identifier):
    row = db.execute('SELECT * FROM cloud_model_profiles WHERE id=?', (identifier,)).fetchone()
    if row is None:
        raise CloudModelError('cloud_model_not_found', '所选云端模型已被删除或不存在，请重新选择模型。')
    return row


def _clear_default(db, actor):
    db.execute('''UPDATE cloud_model_profiles SET is_default=0, version=version+1,
                  updated_at=?, updated_by=? WHERE is_default=1''', (_now(), actor))


class CloudModelRegistry:
    def __init__(self, db_path, seed_model: ModelSettings, protect=None, unprotect=None):
        self.path = db_path
        self.protect = protect or credentials.protect
        self.unprotect = unprotect or credentials.unprotect
        if pg.postgres(db_path):
            self.protect = protect or db_path.credentials.protect
            self.unprotect = unprotect or db_path.credentials.unprotect
            return
        with closing(sqlite3.connect(db_path)) as db:
            db.executescript(_SCHEMA)
        with self._db(write=True) as db:
            db.execute("INSERT OR IGNORE INTO cloud_model_service VALUES ('global',1,0,1,?,'system')", (_now(),))
            if not db.execute('SELECT seeded FROM cloud_model_service').fetchone()[0]:
                if not db.execute('SELECT 1 FROM cloud_model_profiles LIMIT 1').fetchone():
                    self._seed(db, seed_model)
                db.execute('UPDATE cloud_model_service SET seeded=1')

    @contextmanager
    def _db(self, write=False):
        if pg.postgres(self.path):
            with self.path.store() as db:
                if write:
                    pg.lock(db)
                yield db
            return
        with closing(sqlite3.connect(self.path)) as db, db:
            db.row_factory = sqlite3.Row
            db.execute('BEGIN IMMEDIATE' if write else 'BEGIN')
            yield db

    def _seed(self, db, model):
        names = model.profile_names()
        slug = re.sub(r'[^A-Za-z0-9_-]+', '-', model.name.lower()).strip('-')[:100] or 'model'
        primary = slug
        index = 1
        while primary in names:
            index += 1
            primary = f'{slug[:94]}-{index}'
        for identifier in names:
            selected = model.profile(identifier)
            main = identifier == 'default'
            if any(c in str(selected.base_url) for c in '?#') or selected.base_url.username or selected.base_url.password:
                raise CloudModelError('invalid_model_url', _URL_ERROR, 422)
            profile = Profile(
                id=primary if main else identifier, display_name=selected.name[:100],
                provider='DeepSeek' if selected.is_deepseek else 'OpenAI-compatible',
                base_url=str(selected.base_url).rstrip('/'), model_name=selected.name,
                api_key=selected.api_key, modules=list(MODULES), enabled=selected.configured, is_default=main,
                response_format=selected.response_format, thinking=selected.thinking, max_tokens=selected.max_tokens,
                connect_timeout_seconds=min(60, selected.connect_timeout_seconds),
                read_timeout_seconds=min(600, selected.read_timeout_seconds),
                request_timeout_seconds=min(600, selected.request_timeout_seconds))
            self._save(db, profile, 'system')
        _audit(db, 'seed', 'system', count=len(names))

    def _save(self, db, profile, actor, existing=None):
        values = profile.model_dump(exclude={'api_key', 'modules'})
        key = profile.api_key.get_secret_value().strip()
        if key or existing is None:
            values['api_key_encrypted'] = self.protect(key) if key else ''
            values['api_key_tail'] = ('****' + (key[-4:] if len(key) >= 8 else '')) if key else ''
        values.update(modules_json=json.dumps(list(dict.fromkeys(profile.modules))),
                      updated_at=_now(), updated_by=actor)
        # SQL identifiers come exclusively from the validated Profile and fixed internal fields.
        if existing is None:
            values['created_at'] = values['updated_at']
            db.execute(f"INSERT INTO cloud_model_profiles ({','.join(values)}) VALUES ({','.join('?' for _ in values)})",
                       tuple(values.values()))
        else:
            values.pop('id')
            fields = ','.join(f'{name}=?' for name in values)
            db.execute(f"""UPDATE cloud_model_profiles SET {fields},version=version+1,
                          last_test_status='unchecked', last_test_message='', last_test_at=NULL WHERE id=?""",
                       (*values.values(), profile.id))

    def service_enabled(self):
        with self._db() as db:
            return bool(db.execute('SELECT enabled FROM cloud_model_service').fetchone()[0])

    def _available(self, module):
        with self._db() as db:
            if not db.execute('SELECT enabled FROM cloud_model_service').fetchone()[0]:
                raise CloudModelError('cloud_models_paused', '管理员已暂时停用全部云端模型服务。')
            rows = db.execute("SELECT * FROM cloud_model_profiles WHERE enabled=1 AND api_key_encrypted!=''"
                              f" ORDER BY is_default DESC, sort_order, created_at, {pg.creation_order(db)}")
            return [row for row in rows if module in json.loads(row['modules_json'])]

    def list_public_profiles(self, module):
        try:
            rows = self._available(module)
        except CloudModelError:
            return []
        return [dict(id=row['id'], name=row['display_name'], configured=True, provider=row['provider'],
                     location='cloud', is_default=index == 0) for index, row in enumerate(rows)]

    def resolve(self, profile_id, module):
        if profile_id == 'default':
            rows = self._available(module)
            if not rows:
                raise CloudModelError('cloud_models_unavailable', '当前模块暂无可用的云端模型，请联系管理员。')
            row = rows[0]
        else:
            with self._db() as db:
                if not db.execute('SELECT enabled FROM cloud_model_service').fetchone()[0]:
                    raise CloudModelError('cloud_models_paused', '管理员已暂时停用全部云端模型服务。')
                row = _get(db, profile_id)
            if not row['enabled']:
                raise CloudModelError('cloud_model_paused', '所选云端模型已被管理员暂停，请切换其他可用模型。')
            if module not in json.loads(row['modules_json']):
                raise CloudModelError('cloud_model_module_disabled', '所选云端模型未对当前模块开放，请重新选择。')
            if not row['api_key_encrypted']:
                raise CloudModelError('cloud_model_unconfigured', '所选云端模型尚未配置有效密钥，请联系管理员。')
        research = module == 'research'
        thinking = row['thinking']
        if research and thinking is None and row['model_name'].lower().startswith('glm'):
            thinking = 'enabled'
        return ModelSettings(
            base_url=row['base_url'], name=row['model_name'], api_key=SecretStr(self.unprotect(row['api_key_encrypted'])),
            response_format=row['response_format'], thinking=thinking,
            max_tokens=max(row['max_tokens'], 8192) if research else row['max_tokens'],
            connect_timeout_seconds=row['connect_timeout_seconds'], read_timeout_seconds=row['read_timeout_seconds'],
            request_timeout_seconds=row['request_timeout_seconds'])

    def audit(self, limit):
        with self._db() as db:
            return [dict(row) for row in db.execute(
                f'SELECT * FROM cloud_model_audit_logs ORDER BY created_at DESC, {pg.creation_order(db)} DESC LIMIT ?', (limit,))]

    def overview(self):
        with self._db() as db:
            service = dict(db.execute('SELECT * FROM cloud_model_service').fetchone())
            service['enabled'] = bool(service['enabled'])
            items = [_profile(row) for row in db.execute('SELECT * FROM cloud_model_profiles' + _ORDER + pg.creation_order(db))]
        return dict(service=service, items=items, audit_recent=self.audit(10))

    def toggle_service(self, enabled, expected_version, actor):
        with self._db(write=True) as db:
            _check_version(db.execute('SELECT version FROM cloud_model_service').fetchone(), expected_version)
            db.execute('UPDATE cloud_model_service SET enabled=?,version=version+1,updated_at=?,updated_by=?',
                       (enabled, _now(), actor))
            _audit(db, 'service_toggle', actor, enabled=enabled)
            return dict(enabled=enabled, version=expected_version + 1)

    def save(self, data, actor, identifier=None, expected_version=None):
        existing = None
        if identifier is not None:
            with self._db() as db:
                existing = _get(db, identifier)
                _check_version(existing, expected_version)
            original = {k: v for k, v in _profile(existing).items() if k in Profile.model_fields}
            data = {**original, **data}
        try:
            profile = Profile.model_validate(data)
        except ValidationError:
            raise CloudModelError('invalid_model', '请检查模型 ID、适用模块和模型参数。', 422) from None
        if existing and identifier != profile.id:
            raise CloudModelError('invalid_model_id', '模型 ID 不允许修改。', 422)
        profile.base_url = validate_public_model_url(profile.base_url)
        _addresses(httpx.URL(profile.base_url))
        new_key = bool(profile.api_key.get_secret_value().strip())
        if existing and not new_key and existing['api_key_encrypted'] and profile.base_url != existing['base_url']:
            raise CloudModelError('new_key_required', '更改模型地址时请重新填写密钥。', 422)
        with self._db(write=True) as db:
            if existing:
                current = _get(db, identifier)
                _check_version(current, expected_version)
                if current['created_at'] != existing['created_at']:
                    raise CloudModelError('revision_conflict', '配置已更新，请刷新后重试。')
            elif db.execute('SELECT 1 FROM cloud_model_profiles WHERE id=?', (profile.id,)).fetchone():
                raise CloudModelError('duplicate_model', '模型 ID 已存在。')
            if profile.is_default and not (existing and existing['is_default']):
                if not profile.enabled or not (new_key or existing and existing['api_key_encrypted']):
                    raise CloudModelError('invalid_default', '请先启用模型并配置密钥。')
                _clear_default(db, actor)
            self._save(db, profile, actor, existing)
            _audit(db, 'update' if existing else 'create', actor, profile.id, enabled=profile.enabled,
                   is_default=profile.is_default, modules=profile.modules, key_changed=new_key)
            return _profile(_get(db, profile.id))

    def change(self, identifier, action, expected_version, actor, enabled=None):
        with self._db(write=True) as db:
            row = _get(db, identifier)
            _check_version(row, expected_version)
            if action == 'delete':
                if row['is_default'] and db.execute(
                        'SELECT 1 FROM cloud_model_profiles WHERE id!=? AND enabled=1', (identifier,)).fetchone():
                    raise CloudModelError('default_protected', '请先将其他已启用模型设为默认，再删除当前默认模型。')
                db.execute('DELETE FROM cloud_model_profiles WHERE id=?', (identifier,))
                _audit(db, action, actor, identifier)
                return {'ok': True}
            if action == 'set_default':
                if not row['enabled'] or not row['api_key_encrypted']:
                    raise CloudModelError('invalid_default', '请先启用模型并配置密钥。')
                if not row['is_default']:
                    _clear_default(db, actor)
                db.execute('''UPDATE cloud_model_profiles SET is_default=1,version=version+1,
                              updated_at=?,updated_by=? WHERE id=?''', (_now(), actor, identifier))
            elif action == 'toggle':
                db.execute('''UPDATE cloud_model_profiles SET enabled=?,version=version+1,
                              updated_at=?,updated_by=? WHERE id=?''', (enabled, _now(), actor, identifier))
            else:
                raise ValueError('Invalid action')
            _audit(db, action, actor, identifier, enabled=enabled)
            return _profile(_get(db, identifier))

    async def probe(self, *, profile_id=None, base_url='', model_name='', api_key='', saved=False, thinking=None):
        if profile_id:
            with self._db() as db:
                row = _get(db, profile_id)
            if saved:
                base_url, model_name, thinking = row['base_url'], row['model_name'], row['thinking']
            if not api_key and row['api_key_encrypted']:
                # A session-only draft probe must never forward a stored bearer to a different endpoint.
                if validate_public_model_url(base_url) != row['base_url']:
                    raise CloudModelError('new_key_required', '更改测试地址时请重新填写密钥。', 422)
                api_key = self.unprotect(row['api_key_encrypted'])
        url = validate_public_model_url(base_url)
        if not api_key:
            raise CloudModelError('cloud_model_unconfigured', '请先填写模型密钥。', 422)
        payload = dict(model=model_name, messages=[{'role': 'user', 'content': 'Reply OK.'}], max_tokens=16, stream=False)
        if thinking or httpx.URL(url).host == 'api.deepseek.com':
            payload['thinking'] = {'type': thinking or 'disabled'}
        start = monotonic()
        try:
            with private_http():
                async with asyncio.timeout(15), httpx.AsyncClient(
                        transport=PublicModelTransport(), timeout=15, follow_redirects=False) as client:
                    async with client.stream('POST', url + '/chat/completions', json=payload,
                                             headers={'Authorization': 'Bearer ' + api_key}) as response:
                        response.raise_for_status()
                        data = bytearray()
                        async for chunk in response.aiter_bytes():
                            if len(data) + len(chunk) > 65536:
                                raise ValueError('Probe response too large')
                            data.extend(chunk)
                        answer = json.loads(data)['choices'][0]['message']
                        ok = bool(answer.get('content') or answer.get('reasoning_content'))
        except Exception:
            ok = False
        result = dict(ok=ok, message='模型连接成功。' if ok else '模型连接失败，请检查地址、密钥和模型名称。',
                      latency_ms=round((monotonic() - start) * 1000))
        if saved:
            result.update(last_test_status='ok' if ok else 'failed', last_test_at=_now())
            with self._db(write=True) as db:
                db.execute('''UPDATE cloud_model_profiles SET last_test_status=?,last_test_message=?,last_test_at=?
                              WHERE id=? AND version=? AND created_at=?''',
                           (result['last_test_status'], result['message'], result['last_test_at'],
                            profile_id, row['version'], row['created_at']))
        return result
