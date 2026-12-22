import json
import httpx
import pytest


def test_mcp_initialization_allowlist_and_json_response():
    from great_agent.tools.mcp_service import MCPHTTP
    seen=[]
    def handle(request):
        payload=json.loads(request.content);seen.append(payload)
        assert request.headers['Authorization']=='Bearer private'
        if payload['method']=='initialize': result={'protocolVersion':'2025-06-18','capabilities':{'tools':{}},'serverInfo':{'name':'fixture','version':'1'}}
        elif payload['method']=='notifications/initialized': return httpx.Response(202)
        elif payload['method']=='tools/list': result={'tools':[{'name':'search','inputSchema':{'type':'object'}},{'name':'delete_item','inputSchema':{}}]}
        else: result={'content':[{'type':'text','text':'Read-only result'}]}
        return httpx.Response(200,json={'jsonrpc':'2.0','id':payload['id'],'result':result},headers={'Mcp-Session-Id':'session'})
    with MCPHTTP('http://127.0.0.1:9911/mcp','private',True,transport=httpx.MockTransport(handle)) as client:
        assert len(client.discover())==2
        assert client.call('search',{'query':'GNSS'},['search'])['text']=='Read-only result'
        with pytest.raises(ValueError): client.call('delete_item',{},['search'])
    assert sum(p['method']=='tools/call' for p in seen)==1


def test_mcp_sse_and_no_redirect_or_server_requests():
    from great_agent.tools.mcp_service import MCPHTTP
    def handle(request):
        value=json.loads(request.content)
        if value['method']=='initialize': return httpx.Response(200,json={'jsonrpc':'2.0','id':value['id'],'result':{'protocolVersion':'2025-06-18'}})
        if value['method']=='notifications/initialized': return httpx.Response(202)
        result={'jsonrpc':'2.0','id':value['id'],'result':{'tools':[]}}
        return httpx.Response(200,text='event: message\ndata: '+json.dumps(result)+'\n\n',headers={'content-type':'text/event-stream'})
    with MCPHTTP('http://127.0.0.1:9911/mcp','',True,transport=httpx.MockTransport(handle)) as client:
        assert client.discover()==[]


def test_mcp_heartbeats_cannot_keep_request_alive_forever(monkeypatch):
    import great_agent.tools.mcp_service as module
    from great_agent.tools.zotero import ToolError
    clock=[0.0]
    monkeypatch.setattr(module,'monotonic',lambda:clock[0],raising=False)
    class Heartbeats(httpx.SyncByteStream):
        def __iter__(self):
            for _ in range(10):
                clock[0]+=19
                yield b': heartbeat\n\n'
    with module.MCPHTTP('http://127.0.0.1:9911/mcp','',True,transport=httpx.MockTransport(lambda r:httpx.Response(200,stream=Heartbeats(),headers={'content-type':'text/event-stream'}))) as client:
        with pytest.raises(ToolError,match='超时'):client.rpc('tools/list')


@pytest.mark.parametrize('url',['http://169.254.169.254/mcp','https://name:secret@example.com/mcp','http://127.0.0.1/mcp?key=secret'])
def test_mcp_rejects_unsafe_endpoints(url):
    from great_agent.tools.mcp_service import validate_endpoint
    with pytest.raises(ValueError): validate_endpoint(url,False)


@pytest.fixture
def mcp_app(tmp_path):
    # This API needs the tool store, not CLI/model/research-worker initialization.
    from types import SimpleNamespace
    from fastapi import FastAPI
    from fastapi.responses import JSONResponse
    from great_agent.api.tool_mcp import router
    from great_agent.tools.store import ToolStore
    from great_agent.tools.zotero import ToolError
    app = FastAPI()
    app.state.settings = SimpleNamespace(database_path=tmp_path/'app.db', web_auth_enabled=False)
    app.state.tool_store = ToolStore(app.state.settings.database_path)
    app.include_router(router)
    @app.exception_handler(ToolError)
    async def tool_error(request, error):
        return JSONResponse({'error': error.message}, status_code=error.status)
    return app


def test_mcp_api_admin_configuration_owner_isolation_and_allowlist(mcp_app):
    from fastapi.testclient import TestClient
    from great_agent.api.skills import identity,Account
    from great_agent.tools.mcp_service import MCPHTTP
    calls=[]
    def handle(request):
        payload=json.loads(request.content);calls.append(payload['method'])
        if payload['method']=='notifications/initialized':return httpx.Response(202)
        result={'protocolVersion':'2025-06-18'} if payload['method']=='initialize' else {'tools':[{'name':'search','inputSchema':{}}]} if payload['method']=='tools/list' else {'content':[{'type':'text','text':'Result'}]}
        return httpx.Response(200,json={'id':payload['id'],'jsonrpc':'2.0','result':result})
    mcp_app.state.mcp_factory=lambda *args:MCPHTTP(*args,transport=httpx.MockTransport(handle))
    root='/api/v1/tool-services/mcp'
    mcp_app.dependency_overrides[identity]=lambda:Account('alice','alice',True)
    with TestClient(mcp_app) as client:
        created=client.post(root,json={'name':'Research MCP','endpoint':'http://127.0.0.1:9999/mcp','allow_loopback':True})
        assert created.status_code==201,created.text
        identifier=created.json()['id']
        assert client.post(root+'/'+identifier+'/call',json={'name':'search','arguments':{}}).status_code==422
        assert not calls
        assert client.patch(root+'/'+identifier,json={'allowed':['search'],'enabled':True}).status_code==200
        assert client.post(root+'/'+identifier+'/discover').status_code==200
        assert client.post(root+'/'+identifier+'/call',json={'name':'search','arguments':{'q':'GNSS'}}).json()['text']=='Result'
        mcp_app.dependency_overrides[identity]=lambda:Account('bob','bob',False)
        assert client.get(root).json()['items']==[]
        assert client.post(root+'/'+identifier+'/discover').status_code==404
        assert client.post(root,json={'name':'No','endpoint':'https://example.com/mcp'}).status_code==403


def test_preview_never_stores_or_grants(mcp_app):
    from contextlib import nullcontext
    from types import SimpleNamespace
    from fastapi.testclient import TestClient
    from great_agent.api.skills import identity, Account
    calls = []
    def probe(*args):
        calls.append(args)
        return nullcontext(SimpleNamespace(discover=lambda: [{'name': 'list'}]))
    mcp_app.state.mcp_factory = probe
    root = '/api/v1/tool-services/mcp'
    body = dict(name='test', endpoint='https://tools.example/mcp', token='fixture')
    with TestClient(mcp_app) as client:
        assert client.post(root+'/preview', json=body).json() == {'count': 1}
        assert client.get(root).json()['items'] == []
        assert client.post(root+'/preview', json={**body, 'endpoint':'http://127.0.0.1/mcp', 'allow_loopback':True}).status_code == 422
        mcp_app.dependency_overrides[identity] = lambda: Account('member','member',False)
        assert client.post(root+'/preview', json=body).status_code == 403
        assert calls == [(body['endpoint'], 'fixture', False)]


def test_pinned_transport_falls_back_only_between_validated_addresses(monkeypatch):
    import great_agent.tools.mcp_service as module
    monkeypatch.setattr(module.socket,'getaddrinfo',lambda *args,**kwargs:[(0,0,0,'',('2606:4700::1111',443)),(0,0,0,'',('1.1.1.1',443))])
    transport=module._PinnedTransport('https://example.com/mcp',False)
    seen=[]
    class Network:
        def handle_request(self,request):
            seen.append(request.url.host)
            assert request.headers['Host']=='example.com'
            if len(seen)==1:raise httpx.ConnectError('IPv6 unavailable')
            return httpx.Response(200,content=b'{}')
        def close(self):pass
    transport.transport.close();transport.transport=Network()
    result=transport.handle_request(httpx.Request('POST','https://example.com/mcp',content=b'{}'))
    assert result.status_code==200 and seen==['2606:4700::1111','1.1.1.1']
