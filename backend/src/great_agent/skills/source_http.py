"""Bounded public HTTPS reads, with DNS pinning across every redirect hop."""
from __future__ import annotations

import asyncio
import ipaddress
import json
import socket
from urllib.parse import urljoin, urlsplit

import httpx

from .errors import SkillError

MAX_DOWNLOAD = 32 * 1024 * 1024


async def _resolve(host: str) -> list[str]:
    result = await asyncio.wait_for(asyncio.to_thread(
        socket.getaddrinfo, host, 443, type=socket.SOCK_STREAM), timeout=15)
    return list(dict.fromkeys(item[4][0] for item in result))


def _public(address: str) -> bool:
    try:
        ip = ipaddress.ip_address(address)
        return ip.is_global and not ip.is_multicast and not ip.is_unspecified
    except ValueError:
        return False


class RemoteClient:
    def __init__(self, *, transport=None, resolver=None):
        self._resolver = resolver or _resolve
        self._client = httpx.AsyncClient(
            trust_env=False, follow_redirects=False, transport=transport,
            # Pool keys use the pinned IP. Never reuse one TLS connection for a
            # different original hostname that happens to share that IP.
            limits=httpx.Limits(max_keepalive_connections=0, max_connections=8),
            timeout=httpx.Timeout(30, connect=12),
            headers={'User-Agent': 'GREAT-Assistant-Skills/1.0', 'Accept-Encoding': 'identity'})

    async def __aenter__(self):
        return self

    async def __aexit__(self, *args):
        await self._client.aclose()

    async def get(self, url: str, *, limit: int = MAX_DOWNLOAD) -> bytes:
        try:
            async with asyncio.timeout(90):
                return await self._get(url, limit)
        except SkillError:
            raise
        except (httpx.HTTPError, OSError, TimeoutError, ValueError):
            # Never expose signed object-store URLs, headers or filesystem details.
            raise SkillError('source_unavailable', '技能来源暂时无法连接，请稍后重试。', 502) from None

    async def _get(self, url: str, limit: int) -> bytes:
        for hop in range(6):
            parsed = urlsplit(url)
            if (parsed.scheme != 'https' or not parsed.hostname or parsed.username or parsed.password
                    or parsed.port not in (None, 443) or parsed.fragment or '\\' in url):
                raise SkillError('unsafe_source_url', '仅支持无认证信息的公网 HTTPS 地址。')
            host = parsed.hostname
            try:
                literal = ipaddress.ip_address(host)
            except ValueError:
                literal = None
            addresses = [str(literal)] if literal else await self._resolver(host)
            if not addresses or not all(_public(address) for address in addresses):
                raise SkillError('unsafe_source_url', '技能来源及下载跳转必须使用公网地址。')
            # Connect to the validated IP itself, preserving Host and TLS SNI.
            # A second DNS resolution cannot redirect this connection into a LAN.
            target = httpx.URL(url).copy_with(host=addresses[0])
            self._client.cookies.clear()
            async with self._client.stream('GET', target, headers={'Host': host},
                    extensions={'sni_hostname': host}) as response:
                if response.status_code in (301, 302, 303, 307, 308):
                    location = response.headers.get('location')
                    if not location or hop == 5:
                        raise SkillError('source_redirect_error', '技能下载跳转次数过多或地址无效。', 502)
                    url = urljoin(url, location)
                    continue
                if response.status_code == 429:
                    raise SkillError('source_rate_limited', '技能来源请求过于频繁，请稍后重试。', 429)
                if response.status_code in (401, 403):
                    raise SkillError('source_access_denied', '技能来源拒绝访问；第一版仅支持公开可下载的技能。', 403)
                if response.status_code in (404, 410):
                    raise SkillError('source_not_found', '未找到公开的技能或指定版本。', 404)
                if not 200 <= response.status_code < 300:
                    raise SkillError('source_unavailable', '技能来源暂时无法下载，请稍后重试。', 502)
                if response.headers.get('content-encoding', 'identity').lower() != 'identity':
                    raise SkillError('source_encoding_unsupported', '技能来源返回了不支持的传输编码。', 502)
                length = response.headers.get('content-length', '')
                if length.isdigit() and int(length) > limit:
                    raise SkillError('source_too_large', '技能下载超过允许的大小限制。', 413)
                data = bytearray()
                async for chunk in response.aiter_bytes(chunk_size=65536):
                    data.extend(chunk)
                    if len(data) > limit:
                        raise SkillError('source_too_large', '技能下载超过允许的大小限制。', 413)
                return bytes(data)
        raise AssertionError('unreachable redirect state')

    async def json(self, url: str, *, limit: int = 8 * 1024 * 1024) -> dict:
        try:
            value = json.loads(await self.get(url, limit=limit))
            if not isinstance(value, dict):
                raise ValueError('object required')
            return value
        except (ValueError, UnicodeError):
            raise SkillError('source_invalid_response', '技能来源返回了无法识别的数据。', 502) from None
