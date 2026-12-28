"""SQLite + real turn orchestration, with no external traffic or model charges."""
import asyncio
import json
from uuid import uuid4

import httpx
import pytest
from fastapi.testclient import TestClient
from pydantic import SecretStr

from great_agent.db.knowledge_chat_repository import KnowledgeChatConflict, KnowledgeChatValidationError
from great_agent.knowledge.access import principal
from great_agent.knowledge.academic_search import OpenAlexSearch, works_from, retrieve, work_query
from great_agent.knowledge.search_queries import keywords
from great_agent.knowledge.web_search import WebSearch, sources_from, cited_web_blocks
from test_knowledge_api import knowledge_app
from test_knowledge_chat_engine import engine
from test_knowledge_chat_repository import env
from test_knowledge_chat_service import service
from test_model_streaming import Wire, frame

WEB = {'title': 'Orbit and clock', 'link': 'https://igs.org/rts/', 'content': 'official summary'}
WORK = {'id': 'https://openalex.org/W123', 'title':'Ambiguity solution', 'doi':'https://doi.org/10.1000/abc',
        'publication_year': 2025, 'type':'article', 'authorships':[{'author':{'display_name':'J. Test'}}],
        'primary_location':{'source':{'display_name':'Journal'}},
        'abstract_inverted_index': {'evidence':[1], 'Test':[0,2]}}
QUESTION = 'IGS 官方实时轨道和钟差产品 ambiguity'


def tools(log, status=200):
    def web(req):
        log.append(req)
        return httpx.Response(status, json={'search_result': [
            {**WEB,'link':'https://blog.51cto.com/test'}, WEB, {**WEB,'link':'https://igs.org.evil.org/'}
        ]})
    def academic(req):
        log.append(req)
        return httpx.Response(200, json={'results':[WORK, WORK, dict(WORK,is_retracted=True)]})
    return dict(web=WebSearch(SecretStr('std-key'),transport=httpx.MockTransport(web)),
                academic=OpenAlexSearch(SecretStr('oa-key'),transport=httpx.MockTransport(academic)))


def test_queries_and_authority():
    plan = keywords(QUESTION)
    assert '钟差' in plan.zh and 'orbit' in plan.en and 'clock' in plan.en
    assert plan.domain=='igs.org' and 'clock' in plan.web and plan.official
    assert 'clock' in work_query(plan)
    assert '精密单点定位' in keywords('PPP convergence').zh
    assert 'secret' not in str(keywords('中'*70 + 'secret'))
    assert sources_from([{**WEB, 'link':'https://igs.org.bad.com/a'}, WEB], 'igs.org')[0].host=='igs.org'


def test_chinese_boundaries_and_gnss_compounds():
    for term, domain in [('IGS', 'igs.org'), ('bds', 'beidou.gov.cn'), ('ESA', 'esa.int')]:
        plan = keywords(f'请查{term}官网的实时产品')
        assert plan.domain == domain and plan.official
    assert '动态' in keywords('请查目前IGS官网的最新动态').web
    assert not keywords('PIGS官网').domain
    assert not keywords('对比IGS和BDS的官网').domain
    assert not keywords('查IGS产品，优先权威来源').official
    assert '轨道' in keywords('PPP-AR orbit').zh
    assert '模糊度固定' in keywords('PPP-AR convergence').zh
    query = work_query(keywords('北斗PPP-B2b多频精密单点定位模糊度固定'))
    assert {'ppp-b2b', 'ambiguity', 'resolution', 'multi-frequency'} <= set(query.split())
    assert '地球重力场' in work_query(keywords('2025年地球重力场研究'))


def test_metadata_filters_and_source_binding():
    paper, = works_from([{}, None, {**WORK,'is_retracted':True}, WORK, WORK,
                         {**WORK,'id':'https://evil.com/W123'}])
    assert paper.source_id=='A1' and paper.snippet=='Test evidence Test'
    assert paper.venue=='Journal' and paper.authors=='J. Test'
    assert paper.url=='https://doi.org/10.1000/abc'
    assert 'doi' not in paper.evidence() and 'work_id' not in paper.evidence()
    sparse, = works_from([{**WORK,'abstract_inverted_index':None,'doi':'javascript:test'}])
    assert sparse.url==WORK['id'] and sparse.evidence()['scope']=='metadata only'
    for ids in (['A2'],['W1'],['S2'],['A1','A1']):
        with pytest.raises(ValueError):
            cited_web_blocks(''.join(f'[{i}]' for i in ids),ids,True,[paper],['S1'])


@pytest.mark.asyncio
async def test_mixed_sources_one_generation_and_replay(env):
    repo, _, base, doc, _, old_chat, _ = env
    log, models = [], []
    providers=tools(log)
    def generate(req):
        payload=json.loads(req.content)
        models.append(payload)
        content=json.dumps(payload,ensure_ascii=False)
        assert 'official summary' in content and 'Test evidence Test' in content and 'S1' in content
        assert not payload.get('tools') and 'https://doi.org' not in content
        answer=json.dumps({'answer':'Local[S1], official[W1], paper[A1]', 'source_ids':['S1','W1','A1'], 'answerable':True})
        return httpx.Response(200,headers={'content-type':'text/event-stream'},
                stream=Wire(frame({'content':answer}, 'stop')+b'data: [DONE]\n\n'))
    s=service(env,engine(generate),web_search=providers['web'],academic_search=providers['academic'])
    with pytest.raises(KnowledgeChatValidationError):
        await s.send_message(old_chat['id'],'ambiguity',str(uuid4()),academic_search=True)
    token=principal.set('phase2')
    try:
        cid=repo.create_conversation(base_id=base['id'],document_ids=[doc['id']])['id']
        rid=str(uuid4())
        opts=dict(analysis_depth='quick',web_search=True,academic_search=True)
        sent=await s.send_message(cid,'ambiguity',rid,**opts)
        assert sent['answerable']
        assert sent['timings']['physical_model_requests']==1
        assert sent['timings']['retrieval_mode']=='joint_search'
        blocks=sent['assistant_message']['blocks']
        assert [b['type'] for b in blocks]==['text','web_citation','academic_citation','citation']
        assert blocks[-1]['document_id']==doc['id'] and blocks[-1]['source_id']=='S1'
        saved=repo.get_conversation(cid)['messages'][-1]['blocks']
        assert saved[:3]==blocks[:3]
        assert saved[-1]['available'] and saved[-1]['source_id']=='S1'
        assert saved[-1]['evidence_text']==blocks[-1]['evidence_text']
        assert await s.send_message(cid,'ambiguity',rid,**opts)==sent
        with pytest.raises(KnowledgeChatConflict):
            await s.send_message(cid,'ambiguity',rid,web_search=True,analysis_depth='quick')
        assert len(models)==1 and len(log)==2
        for req in log:
            sent_data=str(req.url)+req.content.decode()
            assert doc['id'] not in sent_data and base['id'] not in sent_data and 'Clocks' not in sent_data
        other=principal.set('other-account')
        try:
            from great_agent.db.knowledge_chat_repository import KnowledgeChatNotFound
            with pytest.raises(KnowledgeChatNotFound):
                repo.get_conversation(cid)
        finally:
            principal.reset(other)
    finally:
        principal.reset(token)
        await s.close()


def test_desktop_sources_only_and_isolation(knowledge_app):
    calls=[]
    p=tools(calls)
    s=knowledge_app.state.services.knowledge_chat_service
    s.web_search=p['web']
    s.academic_search=p['academic']
    data={'message':QUESTION,'web_search':True,'academic_search':True}
    route='/api/v1/knowledge/search'
    with TestClient(knowledge_app) as client:
        for bad in ({'documents':['no']},{'message':'x'*151},{'web_search':'true'},{'academic_search':1},
                    {'academic_search':False,'web_search':False}):
            assert client.post(route,json={**data,**bad}).status_code==422
        assert not calls
        result=client.post(route,json=data)
        assert result.status_code==200 and 'oa-key' not in result.text
        body=result.json()
        assert [s['source_id'] for s in body['items']]==['W1','A1']
        assert body['items'][0]['host']=='igs.org'
        assert len(calls)==2
        web,oa=calls
        assert web.headers['authorization']=='Bearer std-key' and web.url.host=='open.bigmodel.cn'
        assert oa.headers['authorization']=='Bearer oa-key' and oa.url.host=='api.openalex.org'
        assert 'oa-key' not in str(oa.url)
        assert oa.url.params['search']==body['queries']['academic']
        assert json.loads(web.content)['search_query'] in body['queries']['web']
        assert json.loads(web.content)['search_domain_filter']=='igs.org'


@pytest.mark.asyncio
async def test_partial_failure_and_anonymous_openalex():
    calls=[]
    batch=await retrieve(QUESTION,**tools(calls,429),web_search=True,academic_search=True)
    assert len(calls)==2 and batch.sources[0].source_id=='A1' and batch.notices
    assert batch.metrics['web_result_count']==0
    def timeout(req):
        assert 'authorization' not in req.headers
        raise httpx.ReadTimeout('never expose this token')
    s=OpenAlexSearch(transport=httpx.MockTransport(timeout))
    batch=await retrieve(QUESTION,web=None,academic=s,web_search=False,academic_search=True)
    assert not batch.sources and 'OpenAlex' in batch.notices[0] and 'token' not in str(batch)
    assert 'web_search_calls' not in batch.metrics


@pytest.mark.asyncio
async def test_fallback_to_local_when_remote_unavailable(env):
    repo, _, base, doc, *_ = env
    def respond(req):
        payload=json.loads(req.content)
        assert 'S1' in json.dumps(payload) and not payload.get('tools')
        text=json.dumps({'answer':'Clocks [S1]', 'source_ids':['S1'], 'answerable':True})
        return httpx.Response(200,headers={'content-type':'text/event-stream'},
                stream=Wire(frame({'content':text}, 'stop')+b'data: [DONE]\n\n'))
    s=service(env,engine(respond),web_search=tools([],429)['web'])
    token=principal.set('fallback')
    try:
        cid=repo.create_conversation(base_id=base['id'],document_ids=[doc['id']])['id']
        result=await s.send_message(cid,'ambiguity',str(uuid4()),web_search=True)
        assert result['answerable'] and result['timings']['web_result_count']==0
        assert '额度不足' in result['assistant_message']['blocks'][0]['search_info']['notices'][0]
        assert result['assistant_message']['blocks'][-1]['source_id']=='S1'
    finally:
        principal.reset(token)
        await s.close()


@pytest.mark.asyncio
async def test_both_cancelled():
    pending,stopped=[],[]
    async def block(req):
        pending.append(req)
        try: await asyncio.Event().wait()
        finally: stopped.append(req)
    wire=httpx.MockTransport(block)
    task=asyncio.create_task(retrieve('PPP',web=WebSearch(SecretStr('a'),transport=wire),
        academic=OpenAlexSearch(transport=wire),web_search=True,academic_search=True))
    for _ in range(50):
        if len(pending)==2: break
        await asyncio.sleep(0.005)
    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await task
    assert len(stopped)==2
