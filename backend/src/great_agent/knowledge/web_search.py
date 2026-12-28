"""One explicit, bounded Search-Std request. Never fetch result URLs here."""
from __future__ import annotations

import asyncio
from dataclasses import asdict, dataclass
from datetime import datetime, timezone
import json
import re
from urllib.parse import urlsplit

import httpx
from pydantic import SecretStr

from .search_queries import authority, is_domain


SEARCH_URL = "https://open.bigmodel.cn/api/paas/v4/web_search"
MAX_SOURCES = 5


class SearchUnavailable(Exception):
    """Only local, fixed messages may reach the conversation."""


def _text(value, limit):
    if not isinstance(value, str):
        return ""
    return " ".join("".join(c for c in value if c.isprintable() or c.isspace()).split())[:limit]


def public_host(url):
    if (not isinstance(url, str) or len(url) > 2048 or "\\" in url
            or any(c.isspace() or not c.isprintable() for c in url)):
        return None
    try:
        parsed = urlsplit(url)
        if (parsed.scheme not in ("http", "https") or parsed.username is not None
                or parsed.port not in (None, 443 if parsed.scheme == 'https' else 80) or not parsed.hostname):
            return None
        host = parsed.hostname.encode("idna").decode("ascii").lower()
    except (ValueError, UnicodeError):
        return None
    # Reject numeric, local and ambiguous hosts, including legacy IPv4 formats.
    if (not re.fullmatch(r"(?:[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?\.)+[a-z][a-z0-9-]{1,62}", host)
            or host.endswith((".local", ".localhost", ".internal", ".lan", ".home", ".arpa"))):
        return None
    return host


@dataclass(frozen=True)
class WebSource:
    source_id: str
    title: str
    url: str
    host: str
    snippet: str
    published_at: str
    retrieved_at: str

    def evidence(self):
        # The model cites opaque IDs. Only the server attaches the canonical links.
        return {k: v for k, v in asdict(self).items() if k != 'url'}


@dataclass(frozen=True)
class AcademicSource(WebSource):
    doi: str
    work_id: str
    authors: str
    venue: str

    def evidence(self):
        result = super().evidence()
        for key in ('doi', 'work_id'):
            result.pop(key)
        if not self.snippet:
            result['scope'] = 'metadata only'
        return result


def sources_from(items, preferred_domain=''):
    seen, sources = set(), []
    now = datetime.now(timezone.utc).isoformat(timespec='seconds')
    def rank(item):
        host = public_host(item.get('link')) if isinstance(item, dict) else None
        return authority(host, preferred_domain) if host else -2

    for item in sorted(items[:50], key=rank, reverse=True):
        if not isinstance(item, dict):
            continue
        url = item.get('link')
        host = public_host(url)
        title, snippet = _text(item.get('title'), 160), _text(item.get('content'), 850)
        if not host or not title or not snippet:
            continue
        key = url.split('#', 1)[0].rstrip('/')
        if key in seen:
            continue
        seen.add(key)
        sources.append(WebSource(f'W{len(sources)+1}', title, url, host, snippet,
                                 _text(item.get('publish_date'), 32), now))
        if len(sources) == MAX_SOURCES:
            break
    return tuple(sources)


def cited_web_blocks(answer, source_ids, answerable, sources, document_ids=()):
    """Validate the complete S/W/A set; document FK rows are written separately."""
    items, counts = {}, {'W': 0, 'A': 0}
    for s in sources:
        if not isinstance(s, WebSource) or not s.host or public_host(s.url) != s.host:
            raise ValueError('invalid source')
        kind = 'A' if isinstance(s, AcademicSource) else 'W'
        counts[kind] += 1
        if s.source_id != f'{kind}{counts[kind]}' or counts[kind] > (4 if kind == 'A' else MAX_SOURCES):
            raise ValueError('invalid source numbering')
        if kind == 'A' and s.host not in ('doi.org', 'openalex.org'):
            raise ValueError('invalid scholarly source')
        items[s.source_id] = s
    labels = re.findall(r'\[([WSA]\d+)\]', answer)
    valid = set(items) | set(document_ids)
    if (len(set(source_ids)) != len(source_ids) or set(labels) != set(source_ids)
            or not set(source_ids) <= valid or (answerable and not source_ids)
            or re.search(r'(?i)https?://|\]\s*\(|\[[WSA]\d+[,，、\s]', answer)):
        raise ValueError('invalid search citations')
    return [{'type': 'academic_citation' if key.startswith('A') else 'web_citation', **asdict(items[key])}
            for key in dict.fromkeys(labels) if key in items]


class SearchTimeout(SearchUnavailable):
    pass


class WebSearch:
    def __init__(self, key: SecretStr, *, transport=None):
        self._key = key
        self.transport = transport

    @classmethod
    def from_settings(cls, settings):
        key = settings.knowledge.search_api_key
        model_url = settings.model.base_url
        if (not key.get_secret_value().strip() and model_url.scheme == 'https'
                and model_url.host == 'open.bigmodel.cn' and model_url.port in (443, None)):
            key = settings.model.api_key
        return cls(key)

    @property
    def configured(self):
        return bool(self._key.get_secret_value().strip())

    async def search(self, question, *, preferred_domain='', official=False, approved_query=False):
        if not self.configured:
            raise SearchUnavailable('服务器尚未配置智谱搜索密钥。请关闭联网搜索后提问，或联系管理员。')
        # Do not forward conversation IDs, account details, skills, notes or history.
        limit = 120 if approved_query else 70
        query = _text(question[:limit], limit)
        if not query:
            raise SearchUnavailable('请提供有效的搜索关键词。')
        body = {'search_engine': 'search_std', 'search_query': query, 'search_intent': False, 'count': 8}
        if official and preferred_domain:
            body['search_domain_filter'] = preferred_domain
        headers = {'Authorization': 'Bearer ' + self._key.get_secret_value().strip()}
        try:
            async with asyncio.timeout(12), httpx.AsyncClient(
                transport=self.transport, timeout=httpx.Timeout(10, connect=4), follow_redirects=False
            ) as client:
                async with client.stream('POST', SEARCH_URL, headers=headers, json=body) as response:
                    if response.status_code in (401, 403):
                        raise SearchUnavailable('智谱搜索授权失败，请管理员检查密钥和服务权限。')
                    if response.status_code in (402, 429):
                        raise SearchUnavailable('智谱搜索额度不足或请求过于频繁，请稍后再试。')
                    response.raise_for_status()
                    data = bytearray()
                    async for chunk in response.aiter_bytes():
                        data.extend(chunk)
                        if len(data) > 512_000:
                            raise ValueError('oversized response')
            result = json.loads(data)
            if not isinstance(result, dict) or not isinstance(result.get('search_result'), list):
                raise ValueError('invalid response')
            sources = sources_from(result['search_result'], preferred_domain)
            if official and preferred_domain:
                return tuple(s for s in sources if is_domain(s.host, preferred_domain))
            return sources
        except (TimeoutError, httpx.TimeoutException):
            raise SearchTimeout('联网搜索超时，本轮未获得网络资料。请稍后再试。') from None
        except (httpx.HTTPError, ValueError, RecursionError):
            raise SearchUnavailable('暂时无法获取智谱搜索结果。本轮未生成联网回答，请稍后再试。') from None
