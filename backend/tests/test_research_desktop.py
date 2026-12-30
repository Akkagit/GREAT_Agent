"""Desktop protocol, tested against the real router, worker, DB, and a local mock transport."""
import json
from uuid import uuid4

import httpx
import pytest

from great_agent.knowledge.access import principal
from great_agent.research.engine import ResearchEngine, ModelProviderError
from great_agent.research.errors import ResearchError
from model_stream_fixtures import streaming_response
from test_research_api import research_app, client
from test_research_materials import material_context
from test_research_engine import completion

ROOT = '/api/v1/research'


def packet():
    return {'request_id': str(uuid4()), 'expected_version': 1, 'message': '如何设计对照？',
            'objective': 'experiment_plan', 'mode': 'deep', 'cloud_refs': [],
            'local_extracts': [
                {'ref_id': kind, 'title': kind, 'text': text, 'form': 'summary', 'kind': kind}
                for kind, text in [('code', 'reset_window'), ('experiment', '{"p50":12,"unit":"min"}'),
                                   ('literature', '配对比较'), ('history_summary', '先排除混杂因素')]]}


@pytest.mark.parametrize("profile", ["default", "secondary"])
async def test_desktop_request_replay_and_real_worker(research_app, profile, monkeypatch):
    service = research_app.state.services.research_service
    expected = service.model_settings.name
    if profile == 'secondary':
        monkeypatch.setattr('great_agent.cloud_models._addresses', lambda url: ['8.8.8.8'])
        expected = 'alternate-research'
        service.model_registry.save(dict(id=profile, display_name=profile, provider='test',
            model_name=expected, base_url='https://model.example.com', api_key='test-key', modules=['research']), 'admin')
    requests = []

    def respond(req):
        requests.append(json.loads(req.content))
        result = {'answer': '先核对 [C1] 和 [E1]，参考 [L1]，讨论线索 [H1]。',
                  'source_ids': ['E1','H1','C1','L1'],
                  'routes': [{'title': '配对检验', 'support': ['E1']}], 'paper_outline': '研究设计',
                  'experiment_plan': {'purpose': '拆分效应', 'schemes': [{'mode':'static','amb':'fixed','freq':2}]},
                  'numeric_claims': [{'evidence_id':'E1','value':12,'pointer':'/p50','unit':'min'}]}
        return streaming_response(completion(json.dumps(result, ensure_ascii=False)))

    service.engine = ResearchEngine(service.model_settings, transport=httpx.MockTransport(respond))
    async with client(research_app) as api:
        assert (await api.get(ROOT + '/capabilities')).json()['private_sessions']
        key = {'creation_key':str(uuid4())}
        sid = (await api.post(ROOT+'/sessions', json=key)).json()['id']
        assert (await api.post(ROOT+'/sessions', json=key)).json()['id'] == sid
        url = ROOT+'/sessions/'+sid+'/desktop-runs'
        body = packet()
        if profile != "default":
            body["model_profile_id"] = profile
        response = await api.post(url, json=body)
        assert response.status_code == 202, response.text
        rid = response.json()['id']
        assert (await api.post(url, json=body)).json()['id'] == rid
        assert (await api.post(url, json={**body, 'objective':'paper'})).status_code == 409
        await research_app.state.research_worker.run_once()
        run = (await api.get(ROOT+'/runs/'+rid)).json()
        assert run['status'] == 'completed', (run, len(requests))
        assert run['result']['experiment_plan']['schemes'][0]['freq'] == 2
        assert requests[0]['model'] == expected
        assert service.engine.settings.name == service.model_settings.name
        assert 'reset_window' in str(requests[0]['messages'])
        assert len(requests) == 1
        for alias in ['E1','H1','C1','L1']:
            data = (await api.get(ROOT+'/runs/'+rid+'/evidence/'+alias)).json()
            assert data['available'] and data['locator']['desktop_ref']
        assert 'model_stream' in (await api.get(ROOT+'/sessions/'+sid+'/events?once=true')).text
        assert 'reset_window' not in (await api.get(ROOT+'/sessions')).text


async def test_desktop_skills_and_model_are_bound_to_the_run(research_app, tmp_path):
    from test_shared_skill_library import SkillLibrary, install, package
    s = research_app.state.services.research_service
    s.skill_library = SkillLibrary(tmp_path / 'skills')
    skill = install(s.skill_library, package("approved-method"))
    async with client(research_app) as api:
        assert (await api.get(ROOT + '/capabilities')).json()['desktop_options'] == 1
        sid = (await api.post(ROOT+'/sessions', json={})).json()['id']
        url = ROOT+'/sessions/'+sid+'/desktop-runs'
        body = dict(packet(), skill_ids=[skill['id']], model_profile_id='default')
        invalid = await api.post(url, json=dict(body, model_profile_id='invalid'))
        assert invalid.status_code == 409 and invalid.json()['error']['code'] == 'cloud_model_not_found'
        accepted = await api.post(url, json=body)
        assert accepted.status_code == 202, accepted.text
        rid = accepted.json()['id']
        assert (await api.post(url, json=body)).json()['id'] == rid
        assert (await api.post(url, json=dict(body, skill_ids=[]))).status_code == 409
        ctx = s.repository.get_run_context(rid)
        assert not ctx['messages'] and 'approved-method' in ctx['skills'][0]['instructions']


async def test_desktop_rejects_paths_and_raw_history(research_app):
    async with client(research_app) as api:
        sid = (await api.post(ROOT+'/sessions', json={})).json()['id']
        for field, value in [('text',r'C:\private\key.txt'), ('location',r'D:\private\run.txt'), ('form','excerpt')]:
            body = packet()
            body['local_extracts'][-1][field] = value
            response = await api.post(ROOT+'/sessions/'+sid+'/desktop-runs', json=body)
            assert response.status_code == 422, response.text


def test_research_owner_enforced_on_all_read_and_write_paths(research_app):
    s = research_app.state.services.research_service
    token = principal.set('account:1')
    try:
        sid = s.create_session(creation_key='per-user')['id']
        run = s.submit(sid, request_id='example', message='private', expected_version=1)
        principal.set('account:2')
        assert not s.repository.list_sessions()
        assert not s.catalog()['sources']
        assert s.create_session(creation_key='per-user')['id'] != sid
        for fn in [lambda:s.get_session(sid),lambda:s.get_run(run['id']),lambda:s.stream_events(sid,after=0),
                   lambda:s.reports(sid),lambda:s.cancel(run['id']),lambda:s.evidence(run['id'],'H1'),
                   lambda:s.repository.rename_session(sid,title='forged'),
                   lambda:s.submit(sid,request_id='example',message='private',expected_version=1)]:
            with pytest.raises(ResearchError):
                fn()
    finally:
        principal.reset(token)


def test_no_history_as_empirical_evidence():
    with pytest.raises(ModelProviderError):
        ResearchEngine.validate({'answer':'x','source_ids':['H1'],'routes':[{'title':'x','support':['H1']}]},
                                [{'alias':'H1'}])


async def test_two_signed_in_accounts_and_worker_identity(valid_config):
    from great_agent.cli import build_app
    from great_agent.config import AppSettings
    from great_agent.web_auth import initialize_web_auth
    from test_multi_account_auth import PASSWORD, MEMBER_PASSWORD

    settings = AppSettings.load(valid_config, {'GREAT_AGENT_MODEL_API_KEY':'fixture-only'})
    settings.web_auth_enabled = True
    initial = settings.project_root / 'deploy/local/gateway-owner-credentials.json'
    initial.parent.mkdir(parents=True, exist_ok=True)
    initial.write_text(json.dumps({'username':'owner', 'password':PASSWORD}), encoding='utf-8')
    initialize_web_auth(settings.project_root, database_path=settings.database_path.with_name('web_auth.db'))
    app = build_app(settings)
    origin = f'http://127.0.0.1:{settings.port}'
    service = app.state.services.research_service
    answer = {'answer':'历史线索 [H1]，实测 [E1]','source_ids':['H1','E1']}
    service.engine = ResearchEngine(service.model_settings, transport=httpx.MockTransport(
        lambda req: streaming_response(completion(json.dumps(answer, ensure_ascii=False)))))
    def account():
        return httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url=origin, headers={'Origin':origin})
    async with account() as a, account() as b:
        assert (await a.post('/api/v1/auth/login', json={'username':'owner','password':PASSWORD})).status_code == 200
        from great_agent.web_auth import AuthStore, COOKIE
        auth_store = AuthStore(settings.project_root, database_path=settings.database_path.with_name("web_auth.db"))
        auth_store.create_user(a.cookies.get(COOKIE), "member", MEMBER_PASSWORD, PASSWORD)
        assert (await b.post('/api/v1/auth/login', json={'username':'member','password':MEMBER_PASSWORD})).status_code == 200
        assert not (await b.get(ROOT+'/catalog')).json()['sources']
        from datetime import datetime, timezone
        usage_path = '/api/v1/usage/desktop/research'
        header = {'X-GREAT-Client':'desktop'}
        call = {'id':str(uuid4()), 'started':datetime.now(timezone.utc).isoformat(), 'model':'test:local',
                'status':'succeeded','input_tokens':28,'output_tokens':12,'first_ms':30,'elapsed_ms':140}
        assert (await b.post(usage_path, headers=header, json={**call,'question':'forbidden'})).status_code == 422
        for _ in range(2):
            assert (await b.post(usage_path, headers=header, json=call)).json()['ok']
        with app.state.usage_store.db() as database:
            rows = database.execute("SELECT module,account FROM model_usage_calls WHERE model='test:local'").fetchall()
            assert [tuple(r) for r in rows] == [('research','member')]
        sid = (await b.post(ROOT+'/sessions',json={})).json()['id']
        url = ROOT+'/sessions/'+sid
        rid = (await b.post(url+'/desktop-runs',json=packet())).json()['id']
        await app.state.research_worker.run_once()
        run = ROOT+'/runs/'+rid
        record = (await b.get(run)).json()
        assert record['status'] == 'completed', record
        assert (await b.get(run+'/evidence/H1')).json()['available']
        assert (await a.get(ROOT+'/sessions')).json()['items'] == []
        for path in [url, url+'/events?once=true', url+'/reports', url+'/items', run, run+'/evidence/H1']:
            assert (await a.get(path)).status_code == 404, path
        assert (await a.post(run+'/cancel',json={})).status_code == 404


def test_cloud_preview_pins_versions_and_enforces_experiment_sharing(material_context):
    from great_agent.research.desktop import preview
    from test_research_materials import add_literature, add_artifact, experiment_selection
    ctx = material_context
    _, doc, version = add_literature(ctx)
    ref = {'kind':'literature','document_id':doc,'version_id':version}
    clip = preview(ctx.materials, ref)
    assert clip['parts'][0]['text'] == 'Historical reset equation'
    assert clip['parts'][0]['locations'][0]['page_label'] == 'i'
    file = add_artifact(ctx,'metrics.json','{"p50":12}')
    selection = experiment_selection()
    old = preview(ctx.materials, selection)
    file.write_text('{"p50":14}', encoding='utf8')
    assert old['revision'] != preview(ctx.materials, selection)['revision']
    token = principal.set('account:2')
    try:
        with pytest.raises(ValueError):
            preview(ctx.materials, selection)
        ctx.materials.settings.research.shared_experiments = [selection['experiment_id']]
        assert preview(ctx.materials, selection)['parts'][-1]['text'] == '{"p50":14}'
    finally:
        principal.reset(token)
