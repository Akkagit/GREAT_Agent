from pathlib import Path
from uuid import uuid4
import json
import pytest


@pytest.mark.parametrize('question',[
    '如何按 Zotero 目录导入论文？','分析 Zotero 分类中论文并生成报告',
    '不要查询 Zotero 目录，解释怎么配置','How do I import Zotero collections?',
])
def test_directory_shortcut_does_not_override_help_skills_or_negation(question):
    from great_agent.tools.live_zotero import directory_requested
    assert not directory_requested(question)


def test_directory_query_uses_only_owned_connections_without_model(tmp_path):
    from great_agent.tools.store import ToolStore
    from great_agent.tools.live_zotero import LiveZotero, directory_requested
    store=ToolStore(tmp_path/'app.db')
    connection=store.create('alice',True,{'name':'My Zotero','backend':'local','library_type':'users','library_id':'0','roots':[]})
    class API:
        def __enter__(self):return self
        def __exit__(self,*args):pass
        def collections(self,start=0):return {'items':[{'key':'ROOT1234','name':'GNSS','parent':''},{'key':'CHLD1234','name':'PPP','parent':'ROOT1234'}],'total':2,'start':0}
    gateway=LiveZotero(store,'alice',allow_local=True,factory=lambda _:API())
    assert directory_requested('是否可以连接我本地的zotero文献库，返回文献库的目录结构')
    report=gateway.directory_report()
    assert 'GNSS' in report['text'] and 'PPP' in report['text']
    assert report['metrics']['physical_model_requests']==0
    assert LiveZotero(store,'bob').catalog()['items']==[]
    with pytest.raises(Exception):LiveZotero(store,'bob').collections(connection['id'],0)


async def test_empty_context_engine_can_answer_help_without_paper_citations():
    import httpx
    from test_knowledge_chat_engine import engine,completion,evidence,read
    result=await engine(lambda r:httpx.Response(200,json=completion(json.dumps({
        'answer':'打开文档与解析，选择 Zotero 后浏览分类。','source_ids':[],'answerable':True})))).reply(
            'Zotero怎么用',history=[],search_knowledge=evidence,read_evidence=read,allow_general=True)
    assert result['source_ids']==[] and result['answerable']


async def test_private_live_tools_are_real_callbacks_and_never_forge_paper_sources():
    import httpx
    from test_knowledge_chat_engine import engine,completion,call,evidence,read
    requests=[]
    class Live:
        def catalog(self):return {'items':[{'id':'connection','name':'My Zotero'}]}
        def collections(self,connection_id,start):
            assert connection_id=='connection'
            return {'items':[{'name':'GNSS'}],'total':1,'start':0}
    def respond(request):
        body=json.loads(request.content);requests.append(body)
        assert 'list_zotero_collections' in str(body.get('tools'))
        if len(requests)==1:return httpx.Response(200,json=completion(calls=[call('list_zotero_collections',{'connection_id':'connection','start':0})]))
        assert 'GNSS' in str(body['messages'])
        return httpx.Response(200,json=completion(json.dumps({'answer':'你的分类包括 GNSS。','source_ids':[],'answerable':True})))
    result=await engine(respond).reply('查询分类',history=[],search_knowledge=evidence,read_evidence=read,allow_general=True,live_zotero=Live())
    assert result['source_ids']==[] and len(requests)==2


from test_knowledge_api import knowledge_app


@pytest.mark.parametrize('slow',[False,True])
def test_empty_conversation_directory_request_runs_tool_without_any_model(knowledge_app,monkeypatch,slow):
    from contextlib import contextmanager
    from fastapi.testclient import TestClient
    from great_agent.tools.live_zotero import LiveZotero
    progress_at_tool_call=[]
    class API:
        def collections(self,start=0):
            events=service.repository.events(cid)
            progress_at_tool_call.extend(event['data']['retrieval'] for event in events
                                         if event['kind']=='retrieving')
            if slow:
                import time
                time.sleep(.2)
            return {'items':[{'key':'ROOT1234','name':'GNSS目录','parent':''}],'total':1,'start':0}
    @contextmanager
    def api(self,identifier):
        self.store.get(identifier,self.owner,secret=True)
        yield API()
    monkeypatch.setattr(LiveZotero,'api',api)
    service=knowledge_app.state.services.knowledge_chat_service
    if slow:service.timeout_seconds=.03
    async def forbidden(*args,**kwargs):raise AssertionError('No model requests allowed')
    monkeypatch.setattr(service.engine,'reply',forbidden)
    with TestClient(knowledge_app) as client:
        client.post('/api/v1/tool-services/zotero/connections',json={'name':'Local','backend':'local','library_type':'users','library_id':'0','roots':[]})
        base=client.post('/api/v1/knowledge/bases',json={'name':'Empty'}).json()['id']
        created=client.post('/api/v1/knowledge/conversations',json={'base_id':base,'document_ids':[],'scope_mode':'selected','model_profile_id':'default'})
        assert created.status_code==201,created.text
        assert created.json()['visibility']=='private'
        cid=created.json()['id']
        response=client.post(f'/api/v1/knowledge/conversations/{cid}/messages',json={'message':'查看我的 Zotero 文献库目录结构','request_id':str(uuid4())})
        assert response.status_code==200,response.text
        result=response.json()
        assert result['status']=='completed'
        assert result['timings']['physical_model_requests']==0
        assert progress_at_tool_call
        assert all(event['mode']=='zotero_tools' and event['action']=='zotero_collections'
                   for event in progress_at_tool_call)
        assert ('目录查询超时' if slow else 'GNSS目录') in result['assistant_message']['blocks'][0]['text']
        assert client.get(f'/api/v1/knowledge/conversations/{cid}').json()['visibility']=='private'


async def test_explicit_library_tool_is_traced_with_selected_paper(tmp_path):
    import httpx
    from great_agent.tools.store import ToolStore
    from great_agent.tools.live_zotero import LiveZotero
    from test_knowledge_chat_engine import engine,completion,call,evidence,read
    store=ToolStore(tmp_path/'app.db')
    store.create('alice',True,{'name':'My Zotero','backend':'local','library_type':'users','library_id':'0','roots':[]})
    gateway=LiveZotero(store,'alice',allow_local=True)
    gateway.catalog()
    assert not gateway.calls  # Prompt preloading is not a tool execution.
    count=0
    def respond(request):
        nonlocal count
        count+=1
        if count==1:return httpx.Response(200,json=completion(calls=[call('list_zotero_libraries',{})]))
        assert 'My Zotero' in str(json.loads(request.content)['messages'])
        return httpx.Response(200,json=completion(json.dumps({'answer':'连接为 My Zotero。','source_ids':[],'answerable':True})))
    result=await engine(respond).reply('Zotero有哪些连接？',history=[],search_knowledge=evidence,read_evidence=read,live_zotero=gateway)
    assert result['metrics']['response_kind']=='tool_result'
    assert result['metrics']['zotero_tool_calls']==[{'tool':'list_zotero_libraries','returned':1}]
