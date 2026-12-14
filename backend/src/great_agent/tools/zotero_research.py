"""Owner-scoped, checkpointed topic discovery and inventory orchestration."""
from __future__ import annotations

import asyncio
import copy
import json
import re
import time

from pydantic import ValidationError

from great_agent.adapters.model_provider import ModelProviderError, ModelOutputTruncatedError
from great_agent.runtime.zotero_topic_model import TopicPlan, TopicScreen
from .zotero import ToolError
from .zotero_topic_results import checked_judgment, digest, normalized, papers_from_state, public_result


def resume_requested(question):
    return bool(re.fullmatch(r'\s*(?:继续|恢复)(?:上次)?(?:文献检索|文献盘点|检索|盘点)[。！!]?\s*', question))


def topic_requested(question):
    if resume_requested(question):
        return True
    if re.search(r'(?:不要|无需|不用|别)\s*(?:再|去|帮我)?\s*(?:检索|搜索|查询|查找|连接|访问|读取)|如何|怎么配置|教程|how\s+(?:to|do)', question, re.I):
        return False
    from .live_zotero import directory_requested
    if directory_requested(question):
        return False
    library = re.search(r'zotero|文献库|论文库|我的(?:文献|论文)|my\s+library', question, re.I)
    action = re.search(r'检索|搜索|查找|找出|查一|查询|相关|多少|哪些|几篇|全部|列出|有没有|search|find|how many|related|list|show|which', question, re.I)
    return bool(library and action)


def inventory_requested(question):
    return bool(re.search(r'多少|几篇|数量|统计|盘点|全部|所有|分别是|有哪些|how many|count|all papers', question, re.I))


def scope_identity(connection):
    return {k: connection.get(k, '') for k in ('id', 'backend', 'library_type', 'library_id', 'collection_key')}


def explicit_connection(question, name):
    name = re.escape(normalized(name))
    question = normalized(question)
    quoted = r'(?:连接|文献库)\s*[「“\"]' + name + r'[」”\"]'
    exclusive = r'(?:只|仅)(?:在|从|查询|检索|搜索|查看|使用)?\s*(?:连接|文献库)\s*' + name + r'(?=\s|中|里|内|的|[，,。？?]|$)'
    return bool(re.search(quoted, question) or re.search(exclusive, question))


class ZoteroResearchService:
    def __init__(self, live, model, *, checkpoint=None, progress=None, guard=None,
                 max_pages=40, max_model_requests=16, seconds=240):
        self.live, self.model = live, model
        self.checkpoint, self.progress, self.guard = checkpoint, progress, guard
        self.max_pages, self.max_model_requests, self.seconds = max_pages, max_model_requests, seconds
        self.state = None
        self.requests = 0

    async def _guard(self):
        if self.guard:
            await self.guard()
        if self.state and self.state.get('scopes'):
            catalog = await asyncio.to_thread(self.live.catalog)
            current = {c['id']: scope_identity(c) for c in catalog['items']}
            if any(current.get(s['id']) != s['identity'] for s in self.state['scopes']):
                raise ToolError('Zotero 连接权限或范围已变化，旧结果不可继续使用。', 403)

    async def _read(self, fn, *args, **kwargs):
        await self._guard()
        if self._remaining() <= 0:
            raise TimeoutError('topic budget exhausted')
        result = await asyncio.wait_for(asyncio.to_thread(fn, *args, **kwargs), timeout=min(35, self._remaining()))
        await self._guard()
        return result

    def warn(self, code):
        if code not in self.state['warnings']:
            self.state['warnings'].append(code)

    async def _publish(self, action):
        await self._guard()
        self.state['model_requests_total'] = self.state.get('model_requests_before', 0) + self.requests
        if self.checkpoint:
            await self.checkpoint(self.state)
        if self.progress:
            await self.progress(action, public_result(self.state)['summary'])

    def _remaining(self):
        return self.seconds - (time.monotonic() - self.started)

    async def _model(self, fn, *args):
        await self._guard()
        if self.requests >= self.max_model_requests or self._remaining() <= 0:
            raise TimeoutError('topic budget exhausted')
        self.requests += 1
        value = await asyncio.wait_for(fn(*args), timeout=min(65, max(.01, self._remaining())))
        await self._guard()
        return value

    async def _collection(self, connection, name):
        if ((name or connection.get('collection_key')) and
                re.search(r'子分类|子集合|子目录|递归|subcollections?|descendants?', self.state['question'], re.I)):
            raise ToolError('当前分类盘点只读取直接归属条目，尚不支持合并子分类；请改用已授权的整库连接检索，以免漏算。')
        if not name:
            return connection.get('collection_key', '')
        if normalized(name) not in normalized(self.state['question']):
            raise ToolError('分类名称必须由当前问题明确指定，不能自动缩小检索范围。')
        matches, start = [], 0
        for _ in range(40):
            result = await self._read(self.live.collections, connection['id'], start)
            matches.extend(r['key'] for r in result['items'] if normalized(r['name']) == normalized(name))
            start += len(result['items'])
            if not result['items'] or start >= result.get('total', start + 1):
                break
        if len(matches) != 1:
            raise ToolError('指定分类未找到或名称不唯一，请使用明确的连接和分类范围。')
        return matches[0]

    async def run(self, question, *, state=None):
        self.started = time.monotonic()
        catalog = await asyncio.to_thread(self.live.catalog)
        connections = catalog['items']
        if state:
            self.state = copy.deepcopy(state)
            if self.state.get('question') != question or self.state.get('owner') != self.live.owner:
                raise ToolError('检索记录不属于当前问题或账号。', 403)
            await self._guard()
            self.state['warnings'] = [w for w in self.state['warnings'] if w not in
                ('budget_limit', 'model_unavailable', 'model_invalid', 'source_unavailable', 'repeated_page')]
            self.state['model_requests_before'] = self.state.get('model_requests_total', 0)
            for scope in self.state['scopes']:
                scope['verified_end'] = False
        else:
            self.state = {'schema': 1, 'owner': self.live.owner, 'question': question,
                'purpose': 'inventory' if inventory_requested(question) else 'discover', 'plan': None,
                'scopes': [], 'records': {}, 'judgments': {}, 'queries': [], 'warnings': [], 'stale': False}
        if not connections:
            raise ToolError('当前账号没有可用的 Zotero 连接，请先连接文献库。', 409)
        if catalog.get('total', len(connections)) > len(connections):
            self.warn('scope_limited')
        if not self.state['plan']:
            try:
                self.state['plan'] = TopicPlan.model_validate(await self._model(self.model.plan, question, connections)).model_dump()
            except (ModelProviderError, TimeoutError, ValidationError):
                self.warn('model_unavailable')
                await self._publish('zotero_planning')
                return {**public_result(self.state), 'state': self.state}
        if not self.state['scopes']:
            # A named connection is an explicit narrowing. Otherwise use all
            # authorized catalog entries; model text cannot pick a private ID.
            named = [c for c in connections if c.get('name') and explicit_connection(question, c['name'])]
            for connection in named or connections:
                collection_name = self.state['plan']['collection_name']
                collection = await self._collection(connection, collection_name)
                self.state['scopes'].append({'id': connection['id'], 'identity': scope_identity(connection),
                    'name': connection['name'], 'collection': collection, 'collection_name': collection_name,
                    'cursor': 0, 'query_index': 0, 'query_rows': 0, 'complete': False,
                    'raw_seen': 0, 'seen': [], 'query_seen': [], 'page_signatures': [], 'source_version': '', 'server_id': '',
                    'query_list': [{'query': ''}] if self.state['purpose'] == 'inventory' else
                        [{'query': q.strip()} for q in dict.fromkeys(self.state['plan']['queries'])]})
        await self._publish('zotero_planning')
        changed = bool(self.state.get('stale'))
        for scope in self.state['scopes']:
            try:
                probe = await self._read(self.live.topic_capabilities, scope['id'])
            except (ToolError, TimeoutError):
                await self._guard()
                scope['available'] = False
                self.warn('source_unavailable')
                continue
            scope['available'] = True
            version, server = probe.get('source_version', ''), probe.get('server_id', '')
            if state and (scope['source_version'] != version or scope['server_id'] != server or not version or
                          (scope['identity']['backend'] != 'web' and not server)):
                changed = True
            scope.update(source_version=version, server_id=server, capabilities=probe.get('capabilities', {}))
            if not scope['capabilities'].get('topic_metadata_v1'):
                self.warn('legacy_metadata')
                scope['query_list'] = [{'query': '', 'fallback_reason': 'legacy_catalog'}]
                scope['query_index'] = min(scope['query_index'], 1)
        if changed:
            self.state.update(records={}, judgments={}, stale=False, queries=[])
            self.warn('source_changed')
            for scope in self.state['scopes']:
                scope.update(cursor=0, query_index=0, query_rows=0, complete=False, raw_seen=0, seen=[], query_seen=[], page_signatures=[])
        pages = 0
        for scope in self.state['scopes']:
            if not scope.get('available'):
                continue
            while not scope['complete'] and pages < self.max_pages and self._remaining() > 0:
                entry = scope['query_list'][scope['query_index']]
                try:
                    page = await self._read(self.live.topic_page, scope['id'], query=entry['query'],
                        start=scope['cursor'], collection=scope['collection'], capabilities=scope['capabilities'])
                    pages += 1
                    if not page['items'] and page.get('total_known') and scope['cursor'] < page.get('total', 0):
                        self.warn('source_unavailable')
                        break
                    if ((page.get('source_version') and scope['source_version'] and page['source_version'] != scope['source_version']) or
                        (page.get('server_id') and scope['server_id'] and page['server_id'] != scope['server_id'])):
                        self.state['stale'] = True
                        self.warn('source_unstable')
                        break
                    signature = digest([entry['query'], [(r['key'], r.get('version')) for r in page['items']]])
                    if page['items'] and signature in scope['page_signatures']:
                        self.warn('repeated_page')
                        self.state['stale'] = True
                        break
                    page_keys = [r['key'] for r in page['items']]
                    query_seen = set(scope.get('query_seen', []))
                    next_start = page.get('next_start')
                    expected_next = scope['cursor'] + len(page_keys)
                    bad_cursor = next_start is not None and (type(next_start) is not int or next_start != expected_next)
                    bad_total = page.get('total_known') and (expected_next > page['total'] or
                        (next_start is None and len(query_seen | set(page_keys)) != page['total']))
                    if len(set(page_keys)) != len(page_keys) or query_seen.intersection(page_keys) or bad_cursor or bad_total:
                        self.warn('pagination_inconsistent')
                        self.state['stale'] = True
                        break
                    records = dict(self.state['records'])
                    for row in page['items']:
                        if row.get('item_type') in ('note', 'annotation'):
                            continue
                        if row.get('item_type') == 'attachment':
                            if not row.get('parent_key'):
                                continue
                            row = await self._read(self.live.metadata, scope['id'], row['parent_key'])
                        elif 'abstract' not in row:
                            row = await self._read(self.live.metadata, scope['id'], row['key'])
                        if row.get('item_type') not in ('attachment', 'note', 'annotation'):
                            records[scope['id'] + ':' + row['key']] = {**row, 'connection_id': scope['id']}
                    if len(records) > 1000 or len(json.dumps(records, ensure_ascii=False).encode()) > 18 * 1024 * 1024:
                        self.warn('capacity_limit')
                        break
                    self.state['records'] = records
                    scope['page_signatures'].append(signature)
                    scope['query_seen'] = sorted(query_seen | set(page_keys))
                    seen = set(scope['seen']); seen.update(r['key'] for r in page['items'])
                    scope.update(seen=sorted(seen), raw_seen=len(seen))
                    scope['query_rows'] += len(page['items'])
                    self.state['queries'].append({'connection_id': scope['id'], **entry,
                        'start': scope['cursor'], 'returned': len(page['items']), 'query_applied': page.get('query_applied', True)})
                    if next_start is None:
                        if entry['query'] and scope['query_rows'] == 0:
                            tokens = re.findall(r'[a-zA-Z][a-zA-Z0-9+-]*', entry['query'])
                            if len(tokens) > 1 and not any(q['query'] == tokens[0] for q in scope['query_list']):
                                scope['query_list'].append({'query': tokens[0], 'fallback_reason': 'empty_query_simplified'})
                        scope.update(query_index=scope['query_index'] + 1, cursor=0, query_rows=0, query_seen=[])
                        if scope['query_index'] == len(scope['query_list']):
                            if not scope['seen'] and self.state['purpose'] == 'discover' and all(q['query'] for q in scope['query_list']):
                                scope['query_list'].append({'query': '', 'fallback_reason': 'empty_queries_catalog'})
                            else:
                                scope['complete'] = True
                    else:
                        scope['cursor'] = next_start
                    await self._publish('zotero_scan')
                except (ToolError, TimeoutError):
                    await self._guard()
                    self.warn('source_unavailable')
                    break
            if self.state.get('stale'):
                break
        if not all(s['complete'] for s in self.state['scopes']) and (pages >= self.max_pages or self._remaining() <= 0):
            self.warn('budget_limit')
        await self._publish('zotero_screen')
        papers, _ = papers_from_state(self.state)
        pending = [p for p in papers if not p['screened']]
        batch_size = 6
        while pending and not self.state.get('stale') and self.requests < self.max_model_requests and self._remaining() > 0:
            batch, chars = [], 0
            for item in pending[:batch_size]:
                size = len(json.dumps(item, ensure_ascii=False))
                if batch and chars + size > 26000:
                    break
                batch.append(item); chars += size
            try:
                response = TopicScreen.model_validate(await self._model(self.model.screen, question, self.state['plan'], batch))
                by_id = {p['id']: p for p in batch}
                ids = [v.paper_id for v in response.items]
                if len(set(ids)) != len(ids) or any(identifier not in by_id for identifier in ids):
                    raise ValueError('unknown or duplicate model paper ID')
                for judgment in response.items:
                    item = by_id[judgment.paper_id]
                    checked = checked_judgment(item, judgment)
                    self.state['judgments'][item['id']] = checked
                    if checked.get('retryable'):
                        self.warn('model_invalid')
                if set(ids) != set(by_id):
                    self.warn('model_invalid')
                pending = pending[len(batch):]
                await self._publish('zotero_screen')
            except ModelOutputTruncatedError:
                if batch_size > 1:
                    batch_size = max(1, batch_size // 2)
                    continue
                self.warn('model_unavailable')
                break
            except (ValidationError, ValueError):
                self.warn('model_invalid')
                break
            except (ModelProviderError, TimeoutError):
                await self._guard()
                self.warn('model_unavailable')
                break
        if pending and (self.requests >= self.max_model_requests or self._remaining() <= 0):
            self.warn('budget_limit')
        # Recheck version after model latency; a stable scan before screening
        # does not prove the library stayed unchanged while the model worked.
        for scope in self.state['scopes']:
            if not scope.get('available') or self._remaining() <= 0:
                scope['verified_end'] = False
                continue
            try:
                probe = await self._read(self.live.topic_capabilities, scope['id'])
                scope['verified_end'] = bool(probe.get('source_version'))
                if probe.get('source_version', '') != scope['source_version'] or probe.get('server_id', '') != scope['server_id']:
                    self.state['stale'] = True
                    self.warn('source_unstable')
            except (ToolError, TimeoutError):
                await self._guard()
                scope['verified_end'] = False
                self.warn('source_unavailable')
        await self._publish('zotero_complete')
        return {**public_result(self.state), 'state': self.state}
