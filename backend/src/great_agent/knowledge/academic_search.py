"""OpenAlex Works and the shared, bounded search path for cloud and desktop."""
from __future__ import annotations

import asyncio
from dataclasses import asdict, dataclass
from datetime import datetime, timezone
import json
import re
from urllib.parse import quote

import httpx
from pydantic import SecretStr

from .search_queries import keywords
from .web_search import AcademicSource, SearchTimeout, SearchUnavailable, WebSearch, _text

OPENALEX_URL = 'https://api.openalex.org/works'
FIELDS = ('id,doi,title,publication_year,primary_location,authorships,abstract_inverted_index,'
          'is_retracted,type')


def _abstract(index, max_chars=760):
    if not isinstance(index, dict):
        return ''
    words = {}
    for token, positions in index.items():
        if isinstance(token, str) and isinstance(positions, list):
            for i in positions:
                if type(i) is int and 0 <= i < (160 if max_chars == 760 else 1000):
                    words[i] = token[:100]
    return _text(' '.join(words[i] for i in sorted(words)), max_chars)


def _name(record):
    return _text(record.get('display_name'), 96) if isinstance(record, dict) else ''


def works_from(rows):
    now = datetime.now(timezone.utc).isoformat(timespec='seconds')
    candidates = []
    for item in rows[:15]:
        if not isinstance(item, dict) or item.get('is_retracted') or item.get('type') in ('erratum', 'paratext'):
            continue
        work_id = _text(item.get('id'), 100)
        title = _text(item.get('title'), 190)
        if not title or not re.fullmatch(r'https://openalex\.org/W[0-9]{1,18}', work_id):
            continue
        doi = re.sub('^https?://(?:dx[.])?doi[.]org/', '', _text(item.get('doi'), 240), flags=re.I)
        if not re.fullmatch(r'10\.\d{4,9}/[^\s?#\\]+', doi):
            doi = ''
        url = 'https://doi.org/' + quote(doi, safe='/().:;_-') if doi else work_id
        year = item.get('publication_year')
        year = str(year) if type(year) is int and 1500 <= year <= 2200 else ''
        author_list = item.get('authorships')
        authors = [_name(a.get('author')) for a in author_list[:3] if isinstance(a, dict)] if isinstance(author_list, list) else []
        location = item.get('primary_location')
        venue = _name(location.get('source')) if isinstance(location, dict) else ''
        abstract = _abstract(item.get('abstract_inverted_index'))
        # Rank comparable records by metadata quality, not lifetime citations alone.
        score = 4 * bool(abstract) + 2 * bool(doi) + bool(venue) + (item.get('type') == 'article')
        candidates.append((score, dict(title=title, url=url, host='doi.org' if doi else 'openalex.org',
            snippet=abstract, published_at=year, retrieved_at=now, doi=doi, work_id=work_id,
            authors=', '.join(filter(None, authors)), venue=venue)))
    sources, seen = [], set()
    for _, record in sorted(candidates, key=lambda item: -item[0]):
        keys = {record['url'].casefold(), record['work_id'], record['title'].casefold()}
        if keys & seen:
            continue
        seen.update(keys)
        sources.append(AcademicSource(source_id=f'A{len(sources)+1}', **record))
        if len(sources) == 4:
            break
    return tuple(sources)


def work_query(plan):
    # OpenAlex joins whitespace with AND. Bound the number of required keywords.
    # Keep the research topic in the query when a compound acronym already
    # represents a long expansion. Do not spend the entire limit on synonyms.
    text = plan.en.lower()
    if re.search(r'\bppp\b', text):
        text = text.replace('precise point positioning', '')
    if re.search(r'\bgnss\b', text):
        text = text.replace('global navigation satellite system', '')
    tokens = re.findall(r'[a-z0-9][a-z0-9.+-]*|[一-鿿]+', text)
    if any(t.startswith('ppp-') for t in tokens):
        tokens = [t for t in tokens if t != 'ppp']
    if 'beidou' in tokens:
        tokens = [t for t in tokens if t != 'bds']
    tokens = list(dict.fromkeys(t for t in tokens if t not in ('and', 'or', 'not')))
    if 'igs' in tokens and 'rts' in tokens:
        tokens = [t for t in tokens if t not in ('service', 'real-time', 'precise', 'products')]
    return ' '.join(tokens[:6])[:150]


class OpenAlexSearch:
    def __init__(self, key: SecretStr | None = None, *, transport=None):
        self._key = key or SecretStr('')
        self.transport = transport

    async def lookup_doi(self, doi: str) -> dict:
        """Fetch exactly one public record. Never follow a publisher or OA link."""
        missing = {'found': False}
        if not re.fullmatch(r'10\.\d{4,9}/[^\s?#\\]+', doi) or any(
                part in ('.', '..') for part in doi.split('/')):
            return missing
        url = f"{OPENALEX_URL}/https://doi.org/{quote(doi, safe='/')}"
        params = {'select': 'doi,title,abstract_inverted_index,open_access,is_retracted'}
        headers = {'Accept': 'application/json'}
        if self._key.get_secret_value().strip():
            headers['Authorization'] = 'Bearer ' + self._key.get_secret_value().strip()
        try:
            async with asyncio.timeout(8), httpx.AsyncClient(
                    transport=self.transport, follow_redirects=False, timeout=8) as client:
                async with client.stream('GET', url, params=params, headers=headers) as response:
                    if response.status_code != 200:
                        return missing
                    raw = bytearray()
                    async for chunk in response.aiter_bytes():
                        if len(raw) + len(chunk) > 2_000_000:
                            return missing
                        raw.extend(chunk)
            row = json.loads(raw)
            if not isinstance(row, dict) or row.get('is_retracted'):
                return missing
            actual = re.sub(r'^https?://(?:dx\.)?doi\.org/', '', str(row.get('doi') or ''), flags=re.I)
            if actual and actual.casefold() != doi.casefold():
                return missing
            oa = row.get('open_access')
            oa = oa if isinstance(oa, dict) else {}
            url = _text(oa.get('oa_url'), 2000)
            return {'doi': doi, 'title': _text(row.get('title'), 500), 'source': 'openalex',
                    'abstract': _abstract(row.get('abstract_inverted_index'), 5000),
                    'is_oa': oa.get('is_oa') is True, 'oa_url': url if url.startswith('https://') else ''}
        except (TimeoutError, httpx.HTTPError, ValueError, RecursionError):
            return missing

    async def search(self, query):
        headers = {'Accept': 'application/json'}
        if self._key.get_secret_value().strip():
            headers['Authorization'] = 'Bearer ' + self._key.get_secret_value().strip()
        params = {'search': query, 'per_page': 10, 'select': FIELDS, 'filter': 'is_retracted:false'}
        try:
            async with asyncio.timeout(10), httpx.AsyncClient(
                    transport=self.transport, follow_redirects=False, timeout=httpx.Timeout(8, connect=4)) as client:
                async with client.stream('GET', OPENALEX_URL, params=params, headers=headers) as response:
                    if response.status_code in (401, 403, 429):
                        raise SearchUnavailable('OpenAlex 授权或额度受限，请检查密钥或稍后再试。')
                    response.raise_for_status()
                    raw = bytearray()
                    async for chunk in response.aiter_bytes():
                        if len(raw) + len(chunk) > 2_000_000:
                            raise ValueError('oversized response')
                        raw.extend(chunk)
            data = json.loads(raw)
            if not isinstance(data, dict) or not isinstance(data.get('results'), list):
                raise ValueError('invalid response')
            return works_from(data['results'])
        except (TimeoutError, httpx.TimeoutException):
            raise SearchTimeout('OpenAlex 论文检索超时，请稍后再试。') from None
        except (httpx.HTTPError, ValueError, RecursionError):
            raise SearchUnavailable('暂时无法获取 OpenAlex 论文，请稍后再试。') from None


@dataclass
class SearchBatch:
    sources: tuple
    notices: list[str]
    metrics: dict

    def desktop(self):
        return {'items': [{'type': 'academic_citation' if isinstance(s, AcademicSource) else 'web_citation',
                           **asdict(s)} for s in self.sources], 'notices': self.notices,
                'queries': self.metrics['search_queries'], 'channel_errors': self.metrics.get('channel_errors', [])}


async def retrieve(question, *, web, academic, web_search, academic_search,
                   web_query_override: str = '', academic_query_override: str = ''):
    """One request per enabled provider. Never include bindings, prompts, notes or history."""
    plan = keywords(question)
    web_query = web_query_override.strip()[:120]
    academic_query = academic_query_override.strip()[:150]
    queries, metrics, notices, errors = {}, {}, [], []
    providers = []
    if web_search:
        providers.append(('web', web if web and web.configured else None, web_query or plan.web, '网页'))
    if academic_search:
        providers.append(('academic', academic, academic_query or work_query(plan), 'OpenAlex 论文'))

    async def one(channel, provider, query, name):
        def failure(message, code='UNAVAILABLE', retryable=True):
            errors.append(dict(channel=channel, code=code, query=query, message=message, retryable=retryable))
            return (), message

        metrics[channel + '_search_calls'] = 0
        if not provider:
            return failure('服务器尚未配置智谱搜索密钥。' if channel == 'web' else '服务器未启用 OpenAlex。', retryable=False)
        if not query:
            return failure(f'未提取到有效的{name}检索词。', 'EMPTY', False)
        queries[channel] = query
        metrics[channel + '_search_calls'] = 1
        try:
            if channel == 'web' and web_query:
                # Never add a domain filter inferred from text outside the confirmed query.
                options = {'approved_query': True} if isinstance(provider, WebSearch) else {}
                items = await provider.search(query, **options)
            elif channel == 'web':
                items = await provider.search(query, preferred_domain=plan.domain, official=plan.official)
                if plan.official and plan.domain:
                    queries[channel] = f'{query} · {plan.domain}'
            else:
                items = await provider.search(query)
            return (items, '') if items else failure(f'未找到可引用的{name}结果。', 'EMPTY', False)
        except (TimeoutError, httpx.TimeoutException, SearchTimeout):
            return failure(f'{name}检索超时，请稍后再试。', 'TIMEOUT')
        except SearchUnavailable as exc:
            return failure(str(exc))
        except Exception:
            # A provider exception must not abort the other provider or local evidence.
            return failure(f'{name}检索服务不可用。')

    replies = await asyncio.gather(*(one(*p) for p in providers))
    sources = []
    for (channel, _, _, _), (items, notice) in zip(providers, replies):
        metrics[channel + '_result_count'] = len(items)
        sources.extend(items)
        if notice:
            notices.append(notice)
        if channel == 'web' and not web_query and plan.official and plan.domain and not items and metrics['web_search_calls']:
            notices.append(f'没有检索到 {plan.domain} 官网资料，请勿将第三方内容视为官方结论。')
    metrics['search_queries'] = queries
    metrics['channel_errors'] = errors
    return SearchBatch(tuple(sources), notices, metrics)
