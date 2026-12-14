import json
import httpx
import pytest
from great_agent.tools.zotero import ZoteroAPI, ToolError


def test_notes_distinguish_annotations_and_strip_markup():
    def handle(request):
        if request.url.path.endswith('/children'):
            return httpx.Response(200, json=[{'key':'NOTE1234','version':2,'data':{'itemType':'note','note':'<p>My note<script>bad()</script></p>'}},
                {'key':'ANNO1234','version':3,'data':{'itemType':'annotation','annotationText':'Quoted text','annotationComment':'Opinion','annotationPageLabel':'4'}}], headers={'Total-Results':'2'})
        return httpx.Response(200,json={'key':'ITEM1234','version':1,'data':{'itemType':'journalArticle','title':'Paper'}})
    with ZoteroAPI(dict(backend='web',library_type='users',library_id='1'),transport=httpx.MockTransport(handle)) as api:
        value=api.notes('ITEM1234')
    assert value['items'][0]['kind']=='user_note'
    assert '<' not in value['items'][0]['text'] and 'bad()' not in value['items'][0]['text']
    assert value['items'][1]['kind']=='annotation' and value['items'][1]['page_label']=='4'


def test_export_is_plain_bibtex_and_scope_checked():
    def handle(request):
        if request.url.params.get('format')=='bibtex': return httpx.Response(200,text='@article{paper,title={Test}}')
        return httpx.Response(200,json={'key':'ITEM1234','data':{'collections':['OTHER123']}})
    with ZoteroAPI(dict(backend='web',library_type='users',library_id='1'),transport=httpx.MockTransport(handle)) as api:
        assert api.export('ITEM1234','bibtex').startswith('@article')
    with ZoteroAPI(dict(backend='web',library_type='users',library_id='1',collection_key='COLL1234'),transport=httpx.MockTransport(handle)) as api:
        with pytest.raises(ToolError): api.export('ITEM1234','bibtex')


def test_save_note_uses_stable_key_and_parent_version_and_is_idempotent():
    saved=[]
    def handle(request):
        if request.method=='POST':
            row=json.loads(request.content)[0]; saved.append(row)
            assert request.headers['Zotero-Write-Token']=='a'*32
            assert request.headers['If-Unmodified-Since-Version']=='12'
            return httpx.Response(200,json={'successful':{'0':{'key':row['key']}},'failed':{}})
        if request.url.path.endswith('/items'):
            return httpx.Response(200,json=[],headers={'Last-Modified-Version':'12'})
        if request.url.path.endswith('NOTE1234'):
            return httpx.Response(200,json={'key':'NOTE1234','data':saved[0]}) if saved else httpx.Response(404)
        return httpx.Response(200,json={'key':'ITEM1234','version':4,'data':{'itemType':'journalArticle'}})
    with ZoteroAPI(dict(backend='web',library_type='users',library_id='1'),transport=httpx.MockTransport(handle)) as api:
        args=('ITEM1234',4,'NOTE1234','<p>Report</p>','a'*32)
        assert api.save_note(*args)['key']=='NOTE1234'
        assert api.save_note(*args)['key']=='NOTE1234'
    assert len(saved)==1


def test_changed_parent_and_local_write_are_rejected():
    with ZoteroAPI(dict(backend='web',library_type='users',library_id='1'),transport=httpx.MockTransport(lambda r:httpx.Response(404) if r.url.path.endswith('NOTE1234') else httpx.Response(200,json={'key':'ITEM1234','version':5,'data':{'itemType':'journalArticle'}}))) as api:
        with pytest.raises(ToolError,match='更新'): api.save_note('ITEM1234',4,'NOTE1234','report','a'*32)
    with ZoteroAPI(dict(backend='local',library_type='users',library_id='0')) as api:
        with pytest.raises(ToolError,match='云端'): api.save_note('ITEM1234',4,'NOTE1234','report','a'*32)


async def test_model_can_read_only_frozen_selected_notes():
    from test_knowledge_chat_engine import engine, completion, call, evidence, read
    requests=[]
    def handle(request):
        body=json.loads(request.content); requests.append(body)
        names={t['function']['name'] for t in body.get('tools',[])}
        assert 'read_zotero_notes' in names and 'save_note' not in names
        if len(requests)==1: return httpx.Response(200,json=completion(calls=[call('read_zotero_notes',{'document_id':'selected'})]))
        assert 'personal observation' in str(body['messages'])
        return httpx.Response(200,json=completion(json.dumps({'answer':'个人笔记提供观察，但论文证据不足。','source_ids':[],'answerable':False})))
    result=await engine(handle).reply('查看笔记',history=[],search_knowledge=evidence,read_evidence=read,
        zotero_snapshots=[{'document_id':'selected','item':{'title':'Paper'},'items':[{'kind':'user_note','text':'personal observation'}]}])
    assert result['source_ids']==[] and len(requests)==2


def test_preview_confirm_owner_expiry_and_write_disable(knowledge_app,tmp_path):
    from fastapi.testclient import TestClient
    from great_agent.api.skills import Account, identity
    from great_agent.tools.store import ToolStore
    saved=[]
    knowledge_app.state.tool_store=ToolStore(tmp_path/'tools.db',protect=lambda s:s[::-1],unprotect=lambda s:s[::-1])
    def handle(request):
        if request.method=='POST':
            data=json.loads(request.content)[0]; saved.append(data)
            return httpx.Response(200,json={'successful':{'0':{'key':data['key']}}})
        if request.url.path.endswith('ITEM1234'): return httpx.Response(200,json={'key':'ITEM1234','version':4,'data':{'itemType':'journalArticle','title':'Paper'}})
        if request.url.path.endswith('/items'): return httpx.Response(200,json=[],headers={'Last-Modified-Version':'12'})
        return httpx.Response(404)
    knowledge_app.state.zotero_factory=lambda conn,**kwargs:ZoteroAPI(conn,transport=httpx.MockTransport(handle),**kwargs)
    knowledge_app.dependency_overrides[identity]=lambda:Account('alice','alice',True)
    root='/api/v1/tool-services/zotero'
    with TestClient(knowledge_app) as client:
        conn=client.post(root+'/connections',json={'name':'Cloud','backend':'web','library_id':'1','api_key':'test'}).json()['id']
        url=f'{root}/connections/{conn}'
        assert client.post(url+'/items/ITEM1234/note-previews',json={'text':'Report'}).status_code==403
        assert client.patch(url+'/write-access',json={'enabled':True}).status_code==200
        preview=client.post(url+'/items/ITEM1234/note-previews',json={'text':'<script>unsafe</script> Report'}).json()
        assert not saved
        confirm=root+'/note-previews/'+preview['id']+'/confirm'
        knowledge_app.dependency_overrides[identity]=lambda:Account('bob','bob',False)
        assert client.post(confirm,json={'confirmed':True}).status_code==404
        knowledge_app.dependency_overrides[identity]=lambda:Account('alice','alice',True)
        assert client.post(confirm,json={}).status_code==422
        assert client.post(confirm,json={'confirmed':True}).status_code==200
        assert client.post(confirm,json={'confirmed':True}).json()['duplicate'] is True
        assert len(saved)==1 and '<script>' not in saved[0]['note']
        client.patch(url+'/write-access',json={'enabled':False})
        assert client.post(confirm,json={'confirmed':True}).status_code==403


from test_knowledge_api import knowledge_app


def test_publish_notes_requires_matching_import_and_freezes_selection(knowledge_app,tmp_path):
    from fastapi.testclient import TestClient
    from test_zotero_routes import install_mock
    body=install_mock(knowledge_app,tmp_path)
    original=knowledge_app.state.zotero_factory
    note_text=['Private idea']
    def factory(conn,**kwargs):
        api=original(conn,**kwargs)
        api.notes=lambda item,start=0:{'item':{'title':'Paper'},'items':[{'text':note_text[0],'kind':'user_note'}], 'total':100,'start':start}
        return api
    knowledge_app.state.zotero_factory=factory
    root='/api/v1/tool-services/zotero/connections'
    with TestClient(knowledge_app) as client:
        conn=client.post(root,json=body).json()['id']
        base=client.post('/api/v1/knowledge/bases',json={'name':'Team'}).json()['id']
        imported=client.post(f'{root}/{conn}/imports',json={'base_id':base,'attachment_key':'PDF12345','publish_to_shared_library':True}).json()
        doc=imported['document']['id']
        store=knowledge_app.state.tool_store
        assert not store.shared_notes([doc])[0]['items']
        url=f'{root}/{conn}/items/PDF12345/publish-notes'
        digest=client.get(f'{root}/{conn}/items/PDF12345/notes').json()['preview_sha256']
        assert client.post(url,json={'document_id':doc}).status_code==422
        assert client.post(url,json={'document_id':doc,'publish_to_shared_library':True,'preview_sha256':digest}).status_code==200
        assert store.shared_notes([doc])[0]['items'][0]['text']=='Private idea'
        assert client.post(url,json={'document_id':doc,'publish_to_shared_library':True,'start':25,'preview_sha256':client.get(f'{root}/{conn}/items/PDF12345/notes?start=25').json()['preview_sha256']}).status_code==200
        assert len(store.shared_notes([doc])[0]['items'])==2
        with store.db() as db:
            db.execute('INSERT INTO tool_note_snapshots VALUES (?,?,?,?,?,?)',
                ('long',doc,'local',conn,json.dumps({'document_id':doc,'item':{'title':'Paper'},'item_key':'PDF12345',
                    'start':50,'items':[{'text':'x'*12000,'kind':'user_note'}]}),'2099'))
        long_notes=store.shared_notes([doc])
        assert long_notes and long_notes[0]['items']
        assert long_notes[0]['coverage']['complete'] is False
        assert len(long_notes[0]['items'][0]['text'])==2400
        assert client.post(url,json={'document_id':doc,'publish_to_shared_library':True,'preview_sha256':'0'*64}).status_code==409
        note_text[0]='New private content never previewed'
        assert client.post(url,json={'document_id':doc,'publish_to_shared_library':True,'preview_sha256':digest}).status_code==409
        assert 'New private content' not in json.dumps(store.shared_notes([doc]))
        assert store.shared_notes(['unselected'])==[]
        client.patch('/api/v1/knowledge/documents/'+doc,json={'enabled':False})
        assert store.shared_notes([doc])==[]


async def test_full_report_preloads_published_notes_when_tools_disabled():
    from test_knowledge_chat_engine import engine, completion, evidence, read
    def respond(request):
        body=json.loads(request.content)
        assert body['tool_choice']=='none'
        assert any(m['role']=='user' and 'Published personal note' in str(m['content']) for m in body['messages'])
        return httpx.Response(200,json=completion(json.dumps({'answer':'原文结论[S1]；个人笔记另有观察。','source_ids':['S1'],'answerable':True})))
    result=await engine(respond).reply('结合笔记生成报告',history=[],search_knowledge=evidence,read_evidence=read,
        full_document_context={'prompt':'Original paper [S1]','evidence':[{'source_id':'S1'}],'coverage':{}},
        zotero_snapshots=[{'document_id':'selected','item':{'title':'Paper'},'items':[{'text':'Published personal note'}]}])
    assert result['source_ids']==['S1']
