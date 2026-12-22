import asyncio
import json
import time
import httpx
import pytest
from test_multi_account_auth import root
from great_agent.monitoring.usage import UsageStore, usage_scope, tracked_send
from great_agent.adapters.model_streaming import send_with_preview, model_preview
from great_agent.api.usage import summary


@pytest.mark.parametrize('stream', [False, True])
async def test_physical_request_usage_and_unknown_first_token(tmp_path, stream):
    store = UsageStore(tmp_path/'usage.db')
    body = {'model':'test','choices':[{'index':0,'message':{'role':'assistant','content':'ok'},'finish_reason':'stop'}],
            'usage':{'prompt_tokens':100,'completion_tokens':20,'prompt_tokens_details':{'cached_tokens':80}}}
    def handler(request):
        if stream:
            chunks = [{'choices':[{'index':0,'delta':{'content':'ok'},'finish_reason':None}]},
                      {'choices':[{'index':0,'delta':{},'finish_reason':'stop'}],'usage':body['usage']}]
            return httpx.Response(200,headers={'content-type':'text/event-stream'},content=''.join('data: '+json.dumps(c)+'\n\n' for c in chunks)+'data: [DONE]\n\n')
        return httpx.Response(200,json=body)
    async def emit(value): pass
    async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
        with usage_scope(store=store, account='alice',module='knowledge'), model_preview(emit) if stream else usage_scope():
            await tracked_send(client,client.build_request('POST','https://fixture.invalid',json={'model':'test'}),send_with_preview)
    rows = store.rows('2000','2100')
    assert len(rows)==1 and rows[0]['account']=='alice'
    assert (rows[0]['input_tokens'],rows[0]['output_tokens'],rows[0]['cached_tokens'])==(100,20,80)
    assert (rows[0]['first_ms'] is not None) == stream
    assert summary(rows)['cache_ratio']==.8


async def test_failure_missing_usage_and_concurrent_accounts(tmp_path):
    store = UsageStore(tmp_path/'usage.db')
    async def invoke(account, fail):
        async def sender(client,request):
            await asyncio.sleep(.001)
            if fail: raise httpx.ReadTimeout('private error')
            return httpx.Response(200,json={'choices':[{'finish_reason':'stop'}]})
        with usage_scope(store=store,account=account,module='research'):
            try:
                await tracked_send(None,httpx.Request('POST','https://example.invalid',json={'model':'test'}),sender)
            except httpx.ReadTimeout: pass
    await asyncio.gather(invoke('alice',True),invoke('bob',False))
    rows=store.rows('2000','2100')
    assert {r['account']:r['status'] for r in rows}=={'alice':'timeout','bob':'succeeded'}
    assert all(r['input_tokens'] is None for r in rows)
    assert summary(rows)['input_tokens'] is None


def test_api_permissions_filtering_and_csv(tmp_path):
    from fastapi import FastAPI
    from fastapi.testclient import TestClient
    from types import SimpleNamespace
    from great_agent.api.usage import router
    app=FastAPI();app.include_router(router)
    store=UsageStore(tmp_path/'usage.db');app.state.usage_store=store
    app.state.settings=SimpleNamespace(web_auth_enabled=True)
    role=['member']
    @app.middleware('http')
    async def identity(request,call_next):
        request.state.web_auth_role=role[0]
        return await call_next(request)
    with TestClient(app) as client:
        assert client.get('/api/v1/admin/usage').status_code==403
        role[0]='admin'
        ident=store.start({'module':'knowledge','account':'alice','skills':[]},{'model':'test'},'fixture.invalid')
        store.finish(ident,{'clock':time.monotonic(),'usage':{'prompt_tokens':12,'completion_tokens':3}},'succeeded')
        response=client.get('/api/v1/admin/usage')
        assert response.status_code==200 and response.json()['summary']['requests']==1
        assert client.get('/api/v1/admin/usage?account=bob').json()['total']==0
        assert client.get('/api/v1/admin/usage?export=true').headers['content-type'].startswith('text/csv')
        assert client.get('/api/v1/admin/usage?start=2020-01-01&end=2025-01-01').status_code==422


def test_authenticated_middleware_fixes_account_before_capture(root):
    from fastapi import FastAPI
    from fastapi.testclient import TestClient
    from great_agent.web_auth import install_web_auth
    from great_agent.monitoring.usage import UsageMiddleware, context
    app=FastAPI()
    store=UsageStore(root/'usage.db')
    app.add_middleware(UsageMiddleware,store=store)
    install_web_auth(app,root)
    @app.get('/api/v1/knowledge/probe')
    def probe():
        meta=context.get()
        return {'account':meta['account'],'module':meta['module']}
    with TestClient(app,base_url='http://127.0.0.1:8765') as client:
        client.post('/api/v1/auth/login',headers={'Origin':'http://127.0.0.1:8765'},json={'username':'owner','password':'test-admin-password-2026!'})
        assert client.get('/api/v1/knowledge/probe',headers={'X-Username':'attacker'}).json()=={'account':'owner','module':'knowledge'}


def test_historical_import_once_preserves_unknown_fields(tmp_path):
    import sqlite3
    path=tmp_path/'old.db'
    with sqlite3.connect(path) as db:
        db.executescript('''CREATE TABLE research_runs(id TEXT,session_id TEXT,context_json TEXT,budget_json TEXT);
        CREATE TABLE research_model_calls(id TEXT,run_id TEXT,status TEXT,usage_json TEXT,created_at TEXT);''')
        db.execute('INSERT INTO research_runs VALUES (?,?,?,?)',('r','s','{}','{}'))
        db.execute('INSERT INTO research_model_calls VALUES (?,?,?,?,?)',('c','r','completed',json.dumps({'prompt_tokens':100,'completion_tokens':20}),'2026-12-06 01:00:00'))
    UsageStore(path);store=UsageStore(path)
    rows=store.rows('2000','2100')
    assert len(rows)==1 and rows[0]['input_tokens']==100
    assert rows[0]['account'] is None and rows[0]['first_ms'] is None
    assert rows[0]['source'] is None
    assert summary(rows)['success_rate'] is None


async def test_cancelled_stream_keeps_received_usage(tmp_path):
    from great_agent.monitoring.usage import observe
    store=UsageStore(tmp_path/'usage.db')
    async def cancelled(client, request):
        observe({'choices':[{'delta':{'content':'first'}}],'usage':{'prompt_tokens':10,'completion_tokens':1}})
        raise asyncio.CancelledError()
    with usage_scope(store=store,module='knowledge'):
        with pytest.raises(asyncio.CancelledError):
            await tracked_send(None,httpx.Request('POST','https://fixture.invalid',json={'model':'test'}),cancelled)
    row=store.rows('2000','2100')[0]
    assert row['status']=='cancelled' and row['input_tokens']==10 and row['first_ms'] is not None


def test_add_source_to_existing_ledger_without_rewriting_history(tmp_path):
    path = tmp_path / 'old.db'
    store = UsageStore(path)
    ident = store.start({'module':'research'}, {'model':'before'}, 'test')
    with store.db() as db:
        db.execute('ALTER TABLE model_usage_calls DROP COLUMN source')
    UsageStore(path)
    rows = UsageStore(path).rows('2000', '2100')
    assert len(rows) == 1 and rows[0]['id'] == ident and rows[0]['source'] is None


def test_combined_usage_session_bound_and_csv(root):
    import csv
    import io
    from datetime import datetime, timezone
    from types import SimpleNamespace
    from uuid import uuid4
    from fastapi import FastAPI
    from fastapi.testclient import TestClient
    from great_agent.web_auth import install_web_auth
    from great_agent.api.usage import router
    from great_agent.monitoring.usage import UsageMiddleware, context
    from test_multi_account_auth import ORIGIN, PASSWORD, MEMBER_PASSWORD
    app = FastAPI()
    app.state.settings = SimpleNamespace(web_auth_enabled=True)
    store = app.state.usage_store = UsageStore(root/'calls.db')
    app.add_middleware(UsageMiddleware, store=store)
    install_web_auth(app, root)
    app.include_router(router)

    @app.get('/api/v1/knowledge/probe')
    def probe():
        key = store.start(context.get(), {'model':'shared'}, 'test')
        store.finish(key, {'clock': time.monotonic()}, 'succeeded')
        return {'ok': True}

    desktop = {'X-GREAT-Client':'desktop'}
    call = dict(id=str(uuid4()), started=datetime.now(timezone.utc).isoformat(),
                model='qwen3:8b', status='succeeded', first_ms=22, elapsed_ms=201,
                input_tokens=15, output_tokens=8)
    path = '/api/v1/usage/desktop'
    with TestClient(app, base_url=ORIGIN, headers={'Origin': ORIGIN}) as client:
        assert client.post(path, headers=desktop, json=call).status_code == 401
        assert client.post('/api/v1/auth/login',json={'username':'owner','password':PASSWORD}).is_success
        assert client.post('/api/v1/auth/users',json={'username':'alice','password':MEMBER_PASSWORD,
                                                     'current_password':PASSWORD}).is_success
        with TestClient(app, base_url=ORIGIN, headers={'Origin':ORIGIN}) as member:
            assert member.post('/api/v1/auth/login',json={'username':'alice','password':MEMBER_PASSWORD}).is_success
            assert member.get('/api/v1/admin/usage',headers=desktop).status_code == 403
            assert member.get('/api/v1/knowledge/probe').is_success
            assert member.get('/api/v1/knowledge/probe',headers=desktop).is_success
            assert member.post(path,json=call).status_code == 403
            for extra in [{'account':'owner'}, {'prompt':'secret'}, {'input_tokens':-1}, {'first_ms':400}]:
                assert member.post(path,headers=desktop,json={**call,**extra}).status_code == 422
            for _ in range(2):
                assert member.post(path,headers=desktop,json=call).json() == {'ok':True}
        data = client.get('/api/v1/admin/usage?account=alice').json()
        assert data['summary']['requests'] == data['groups']['account'][0]['requests'] == 3
        assert sorted(r['source'] for r in data['items']) == ['desktop','desktop','web']
        assert data['summary']['input_tokens'] == 15 and data['summary']['output_tokens'] == 8
        text = client.get('/api/v1/admin/usage?export=true').content.decode('utf-8-sig')
        rows = list(csv.DictReader(io.StringIO(text)))
        assert sorted(r['来源'] for r in rows) == ['桌面版','桌面版','网页版']
