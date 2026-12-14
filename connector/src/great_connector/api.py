"""Device-only HTTPS API. No browser credentials, proxies or redirects."""
from __future__ import annotations
import hashlib
import json
import platform
import re
import secrets
from urllib.parse import urlsplit, urlencode
from uuid import uuid4
import httpx
from . import __version__

TRUSTED_ORIGINS = frozenset({'https://great-assistant.com'})
DEFAULT_ORIGIN = 'https://great-assistant.com'
PREFIX = '/api/v1/connectors/device'


class APIError(RuntimeError):
    def __init__(self, code, status=0):
        super().__init__(code)
        self.code, self.status = code, status


class DeviceAPI:
    def __init__(self, origin=DEFAULT_ORIGIN, token='', *, transport=None, trusted_origins=TRUSTED_ORIGINS):
        if origin not in trusted_origins or urlsplit(origin).scheme != 'https':
            raise ValueError('Untrusted GREAT origin.')
        self.origin, self.token = origin, token
        self.client = httpx.AsyncClient(transport=transport, trust_env=False, follow_redirects=False,
                                       timeout=httpx.Timeout(30, connect=5))

    async def close(self):
        await self.client.aclose()

    async def request(self, method, path, *, body=None, content=None, headers=None, authenticated=True):
        if not path.startswith('/') or '..' in path or '?' in path or '#' in path:
            raise ValueError('Invalid device route.')
        request_headers = dict(headers or {})
        if authenticated:
            if not self.token:
                raise APIError('device_not_bound')
            request_headers['Authorization'] = 'Bearer ' + self.token
        try:
            async with self.client.stream(method, self.origin + PREFIX + path, json=body,
                    content=content, headers=request_headers) as response:
                data = bytearray()
                async for chunk in response.aiter_bytes():
                    data.extend(chunk)
                    if len(data) > 4 * 1024 * 1024:
                        raise APIError('response_too_large')
                if response.is_redirect:
                    raise APIError('redirect_refused', response.status_code)
                try:
                    value = json.loads(data)
                except ValueError:
                    raise APIError('invalid_response', response.status_code) from None
                if not response.is_success:
                    detail = value.get('detail', {}) if isinstance(value, dict) else {}
                    code = detail.get('code', 'device_request_failed') if isinstance(detail, dict) else 'device_request_failed'
                    if not isinstance(code, str) or re.fullmatch(r'[A-Za-z0-9_]{1,80}', code) is None:
                        code = 'device_request_failed'
                    raise APIError(code, response.status_code)
                if not isinstance(value, dict):
                    raise APIError('invalid_response')
                return value
        except httpx.HTTPError:
            raise APIError('network_unavailable') from None

    async def begin(self, store, request_id=None, *, resume=False):
        state = store.read(default={})
        installation = state.get('installation_id', str(uuid4()))
        pending = state.get('pending') if resume else None
        if not pending or pending.get('origin') != self.origin:
            pending = {'token': secrets.token_urlsafe(32), 'installation_id': installation, 'origin': self.origin,
                       'launch_request_id': request_id}
        pending.setdefault('bootstrap_secret', secrets.token_urlsafe(32))
        pending['phase'] = 'bootstrap_created'
        store.update(installation_id=installation, pending=pending)
        body = {'installation_id': installation, 'name': platform.node()[:80] or 'Windows computer',
                'platform': 'windows-x64', 'version': __version__, 'token_commitment': hashlib.sha256(pending['token'].encode()).hexdigest(),
                'bootstrap_secret': pending['bootstrap_secret']}
        if pending.get('launch_request_id'):
            body['launch_request_id'] = pending['launch_request_id']
        response = await self.request('POST', '/authorizations', body=body, authenticated=False)
        pending.update(response)
        pending['phase'] = 'code_issued'
        store.update(pending=pending)
        return pending

    async def poll_authorization(self, store):
        pending = store.read(default={}).get('pending')
        if not pending or pending.get('origin') != self.origin:
            raise APIError('no_pending_authorization')
        # Activation response may have been lost after the server committed.
        previous = self.token
        self.token = pending['token']
        try:
            recovered = await self.request('GET', '/self')
        except APIError as error:
            if error.status not in (401, 403, 404):
                self.token = previous
                raise
        else:
            device = recovered.get('device', recovered)
            store.update(binding={'origin': self.origin, 'token': self.token, 'device_id': device['device_id'] if 'device_id' in device else device['id']}, pending=None)
            # The device API's flat status is "active". Pairing completion is
            # a client event consumed by Controller._poll, so assign it last.
            return {**recovered, 'status': 'activated'}
        self.token = previous
        if not pending.get('device_code') or not pending.get('user_code'):
            pending = await self.begin(store, resume=True)
        status = await self.request('POST', '/authorizations/status', body={'device_code': pending['device_code']}, authenticated=False)
        if status['status'] == 'approved':
            store.update(pending={**pending, 'phase': 'activating'})
            activated = await self.request('POST', '/authorizations/activate',
                body={'device_code': pending['device_code'], 'token': pending['token']}, authenticated=False)
            device = activated.get('device', activated)
            self.token = pending['token']
            store.update(binding={'origin': self.origin, 'token': self.token, 'device_id': device.get('device_id', device.get('id'))}, pending=None)
            return {**activated, 'status': 'activated'}
        return {**status, 'pending': pending}

    def verification_url(self, pending):
        # Construct locally; never launch an arbitrary URL received from a server.
        return self.origin + '/#' + urlencode({'connector_code': pending['user_code']})

