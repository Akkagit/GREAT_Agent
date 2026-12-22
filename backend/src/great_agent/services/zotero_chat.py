"""Bind checkpointed Zotero research to existing private chat runs."""
from __future__ import annotations

import asyncio

from great_agent.knowledge.access import principal
from great_agent.monitoring.usage import usage_scope
from great_agent.runtime.zotero_topic_model import ZoteroTopicModel
from great_agent.tools.live_zotero import LiveZotero
from great_agent.tools.zotero import ToolError
from great_agent.tools.zotero_research import ZoteroResearchService, resume_requested, scope_identity
from great_agent.tools.zotero_research_store import ZoteroResearchStore
from great_agent.tools.zotero_topic_results import public_result


async def run_topic_turn(service, live, cid, run, snapshot, message, *, on_request, persist, progress, timings):
    actor = principal.get() or 'local'
    if live is None:
        return {'text': '请新建仅自己可见的对话后查询个人 Zotero 文献库；当前对话不读取私人连接。', 'answerable': False}
    store = ZoteroResearchStore(service.tool_store.path)
    saved = await asyncio.to_thread(store.latest, actor, cid) if resume_requested(message) else None
    if resume_requested(message) and not saved:
        return {'text': '这个对话没有可继续的文献检索，请重新描述要查找的主题。', 'answerable': False}
    state = saved['state'] if saved else None
    if state and state.get('binding_revision') != snapshot.get('binding_revision'):
        return {'text': '对话范围已变化，请重新描述主题开始检索。', 'answerable': False}
    question = state['question'] if state else message
    selected = service.model_settings.profile(snapshot['model_profile_id'])
    model = ZoteroTopicModel(selected, transport=getattr(service.engine, 'transport', None), on_request=on_request)

    async def guard():
        await asyncio.to_thread(service.repository.revalidate_snapshot, snapshot)
        # The run lease and explicit cancellation are also checked by persist.

    async def checkpoint(value):
        await guard()
        value['binding_revision'] = snapshot.get('binding_revision')
        await asyncio.to_thread(store.save, actor, cid, run.id, value)
        timings.update(zotero_research=public_result(value)['summary'],
            zotero_scope=[s['identity'] for s in value.get('scopes', [])],
            response_kind='tool_result', zotero_tool_calls=list(live.calls[-200:]),
            physical_model_requests=flow.requests,
            model_requests=flow.requests)
        await persist()

    async def report(action, summary):
        await progress('generating' if action == 'zotero_screen' else 'retrieving', action)

    flow = ZoteroResearchService(live, model, checkpoint=checkpoint, progress=report,
        guard=guard, seconds=service.zotero_research_seconds)
    with usage_scope(run_id=run.id, purpose='zotero_topic', skills=[]):
        try:
            result = await flow.run(question, state=state)
        except ToolError as error:
            # Revoked scope must not publish cached records. The repository also
            # rechecks the connection snapshot before returning saved results.
            if error.status == 403:
                from great_agent.db.knowledge_chat_repository import KnowledgeChatScopeChanged
                raise KnowledgeChatScopeChanged('zotero scope changed') from None
            return {'text': error.message, 'answerable': False}
    return {'text': result['text'], 'answerable': bool(live.calls),
            'conversation_title': (result['state'].get('plan') or {}).get('title')}


async def result_page(service, conversation_id, *, run_id=None, offset=0, limit=20):
    if type(offset) is not int or offset < 0 or type(limit) is not int or not 1 <= limit <= 50:
        raise ToolError('检索结果分页参数无效。')
    chat = await asyncio.to_thread(service.repository.get_conversation, str(conversation_id))
    if chat.get('visibility') != 'private' or not getattr(service, 'tool_store', None):
        raise ToolError('文献检索记录不可用。', 404)
    actor = principal.get() or 'local'
    store = ZoteroResearchStore(service.tool_store.path)
    saved = await asyncio.to_thread(store.latest, actor, str(conversation_id), run_id)
    if not saved:
        raise ToolError('文献检索记录不可用。', 404)
    state = saved['state']
    live = LiveZotero(service.tool_store, actor)
    catalog = await asyncio.to_thread(live.catalog)
    identities = {c['id']: scope_identity(c) for c in catalog['items']}
    if any(identities.get(s['id']) != s['identity'] for s in state.get('scopes', [])):
        raise ToolError('Zotero 连接权限或范围已变化，旧结果不可用。', 403)
    result = public_result(state)
    ordering = {'direct': 0, 'related': 1, 'uncertain': 2, 'excluded': 3}
    papers = sorted(result['papers'], key=lambda p: ordering[p['relation']])
    fields = ('id', 'title', 'authors', 'date', 'doi', 'relation', 'reason', 'subtype',
              'evidence', 'evidence_level', 'source_item_keys')
    return {'run_id': saved['run_id'], 'total': len(papers), 'offset': offset,
        'summary': result['summary'], 'items': [{k: p[k] for k in fields if k in p} for p in papers[offset:offset + limit]]}
