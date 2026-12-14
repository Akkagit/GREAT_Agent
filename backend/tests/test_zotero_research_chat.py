import asyncio
from contextlib import contextmanager
from uuid import uuid4

import httpx
import pytest

from test_knowledge_chat_repository import env
from test_knowledge_chat_service import service
from test_zotero_research import Judge, paper


def setup(env, tmp_path, monkeypatch, rows=None, judge=None, owner='local'):
    from great_agent.tools.store import ToolStore
    from great_agent.tools.live_zotero import LiveZotero
    from great_agent.tools.zotero import ZoteroAPI
    from great_agent.runtime.zotero_topic_model import ZoteroTopicModel
    rows = rows or [paper('PAPER001', doi='10.1234/example')]
    judge = judge or Judge()
    store = ToolStore(tmp_path / 'chat.sqlite')
    connection = store.create(owner, True, {'name': 'Local Zotero', 'backend': 'local',
        'library_type': 'users', 'library_id': '0', 'roots': []})
    def raw(row):
        return {'key': row['key'], 'version': 1, 'data': {'itemType': row['item_type'],
            'title': row['title'], 'abstractNote': row['abstract'], 'DOI': row['doi'],
            'date': row['date'], 'creators': [{'name': row['authors']}], 'collections': []}}
    def respond(request):
        start = int(request.url.params.get('start', '0'))
        limit = int(request.url.params.get('limit', '25'))
        return httpx.Response(200, json=[raw(r) for r in rows[start:start + limit]],
            headers={'Total-Results': str(len(rows)), 'Last-Modified-Version': '7', 'Zotero-Server-ID': 'local-a'})
    @contextmanager
    def api(self, identifier):
        config = self.store.get(identifier, self.owner, secret=True)
        with ZoteroAPI(config, transport=httpx.MockTransport(respond)) as value:
            yield value
        self.store.get(identifier, self.owner, secret=True)
    monkeypatch.setattr(LiveZotero, 'api', api)
    async def plan(_self, question, catalog): return await judge.plan(question, catalog)
    async def screen(_self, question, plan, papers): return await judge.screen(question, plan, papers)
    monkeypatch.setattr(ZoteroTopicModel, 'plan', plan)
    monkeypatch.setattr(ZoteroTopicModel, 'screen', screen)
    s = service(env)
    s.tool_store = store
    chat = env[0].create_conversation(base_id=env[2]['id'], document_ids=[])
    return s, chat['id'], connection, judge


async def test_private_library_inventory_is_a_real_chat_result_and_replays_without_rescreen(env, tmp_path, monkeypatch):
    s, cid, conn, judge = setup(env, tmp_path, monkeypatch)
    request = str(uuid4())
    result = await s.send_message(cid, '文献库中 B2b 固定解相关论文有多少篇？', request)
    summary = result['retrieval_summary']
    assert summary['mode'] == 'zotero_research'
    assert summary['zotero_research']['direct_count'] == 1
    assert 'Clock constraints' in result['assistant_message']['blocks'][0]['text']
    assert len(judge.seen) == 1
    replay = await s.send_message(cid, '文献库中 B2b 固定解相关论文有多少篇？', request)
    assert replay['run_id'] == result['run_id'] and len(judge.seen) == 1
    events = env[0].events(cid)
    assert any(e['data'].get('retrieval', {}).get('zotero_research', {}).get('unique_papers') == 1 for e in events)
    await s.close()


async def test_subscriber_disconnect_keeps_inventory_running_but_explicit_cancel_stops_it(env, tmp_path, monkeypatch):
    entered, release = asyncio.Event(), asyncio.Event()
    class Slow(Judge):
        async def screen(self, *args):
            entered.set()
            await release.wait()
            return await super().screen(*args)
    s, cid, _, judge = setup(env, tmp_path, monkeypatch, judge=Slow())
    request = str(uuid4())
    subscriber = asyncio.create_task(s.send_message(cid, '文献库 B2b 相关论文有多少篇', request))
    await asyncio.wait_for(entered.wait(), 4)
    subscriber.cancel()
    with pytest.raises(asyncio.CancelledError): await subscriber
    assert env[0].get_conversation(cid)['active_run_id']
    release.set()
    for _ in range(80):
        if env[0].get_conversation(cid)['active_run_id'] is None: break
        await asyncio.sleep(.02)
    assert env[0].get_conversation(cid)['messages'][-1]['status'] == 'completed'
    entered.clear(); release.clear()
    request = str(uuid4())
    second = asyncio.create_task(s.send_message(cid, '文献库 B2b 相关论文有多少篇', request))
    await asyncio.wait_for(entered.wait(), 4)
    assert (await s.cancel(cid, request))['status'] == 'interrupted'
    with pytest.raises(asyncio.CancelledError): await second
    assert env[0].get_conversation(cid)['active_run_id'] is None
    await s.close()


async def test_completed_results_and_history_are_withheld_after_connection_revocation(env, tmp_path, monkeypatch):
    s, cid, conn, judge = setup(env, tmp_path, monkeypatch)
    request = str(uuid4())
    result = await s.send_message(cid, '文献库 B2b 固定解有多少篇', request)
    s.tool_store.set_enabled(conn['id'], 'local', False)
    detail = env[0].get_conversation(cid)
    assert detail['retrieval_summary']['available'] is False
    assert 'Clock constraints' not in str(detail['messages'])
    replay = await s.send_message(cid, '文献库 B2b 固定解有多少篇', request)
    assert 'Clock constraints' not in str(replay)
    with pytest.raises(Exception):
        await s.zotero_results(cid, run_id=result['run_id'])
    await s.close()


async def test_partial_model_run_can_resume_after_service_recreation(env, tmp_path, monkeypatch):
    s, cid, _, judge = setup(env, tmp_path, monkeypatch, judge=Judge(fail_batch=True))
    first = await s.send_message(cid, '文献库 B2b 固定解有多少篇', str(uuid4()))
    assert first['retrieval_summary']['zotero_research']['can_resume'] is True
    await s.close()
    next_service = service(env); next_service.tool_store = s.tool_store
    judge.fail_batch = False
    second = await next_service.send_message(cid, '继续文献检索', str(uuid4()))
    assert second['retrieval_summary']['zotero_research']['direct_count'] == 1
    assert second['retrieval_summary']['zotero_research']['can_resume'] is False
    assert len(judge.seen) == 1
    page = await next_service.zotero_results(cid, run_id=second['run_id'], offset=0, limit=20)
    assert page['total'] == 1 and page['items'][0]['title'] == 'Clock constraints'
    assert 'abstract' not in page['items'][0]
    await next_service.close()


async def test_shared_chat_never_reads_private_zotero_metadata(env, tmp_path, monkeypatch):
    s, _, _, judge = setup(env, tmp_path, monkeypatch)
    result = await s.send_message(env[5]['id'], 'Zotero 文献库 B2b 有多少篇', str(uuid4()))
    assert '仅自己可见' in result['assistant_message']['blocks'][0]['text']
    assert not judge.seen
    await s.close()


async def test_planning_failure_is_a_resumable_incomplete_result_not_a_502(env, tmp_path, monkeypatch):
    from great_agent.adapters.model_provider import ModelTimeout
    class FailedPlan(Judge):
        async def plan(self, *args):
            raise ModelTimeout('provider unavailable')
    s, cid, _, _ = setup(env, tmp_path, monkeypatch, judge=FailedPlan())
    result = await s.send_message(cid, '文献库 B2b 有多少篇', str(uuid4()))
    assert result['status'] == 'completed'
    assert result['retrieval_summary']['zotero_research']['exact_count'] is False
    assert result['retrieval_summary']['zotero_research']['can_resume'] is True
    await s.close()


async def test_local_admin_privilege_is_rechecked_for_saved_topic_results(env, tmp_path, monkeypatch):
    import sqlite3
    from great_agent.knowledge.access import principal
    with sqlite3.connect(tmp_path / 'web_auth.db') as db:
        db.execute('CREATE TABLE account(id INTEGER PRIMARY KEY, role TEXT, enabled INTEGER)')
        db.execute("INSERT INTO account VALUES(2,'admin',1)")
    token = principal.set('account:2')
    try:
        owned_env = list(env)
        owned_env[2] = env[1].create_base('Owned library')
        s, cid, _, _ = setup(owned_env, tmp_path, monkeypatch, owner='account:2')
        await s.send_message(cid, '文献库 B2b 有多少篇', str(uuid4()))
        with sqlite3.connect(tmp_path / 'web_auth.db') as db:
            db.execute("UPDATE account SET role='user' WHERE id=2")
        detail = env[0].get_conversation(cid)
        assert detail['retrieval_summary']['available'] is False
        assert 'Clock constraints' not in str(detail['messages'])
        await s.close()
    finally:
        principal.reset(token)
