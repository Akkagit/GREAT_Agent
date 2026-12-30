"""Exercise the real desktop API, research worker, and HTTP clients against mock providers."""
import json
from uuid import uuid4

import httpx
import pytest

from great_agent.research.engine import MODES, ResearchEngine
from great_agent.research.tools import ResearchToolset
from great_agent.tools.mcp_service import MCPHTTP
from model_stream_fixtures import streaming_response
from test_mcp_modern import discovery, reply
from test_research_api import research_app, client
from test_research_engine import completion


ROOT = '/api/v1/research'
QUESTION = '我想使用连接的NASA MCP来下载广播星历数据'


async def test_quick_web_and_mcp_excerpts_use_one_copy_no_unusable_tools(research_app):
    service = research_app.state.services.research_service
    requests = []

    def respond(request):
        requests.append(json.loads(request.content))
        return streaming_response(completion('{"answer":"已查到目录 [L1]，参见网页 [L2]","source_ids":["L1","L2"]}'))

    service.engine = ResearchEngine(service.model_settings, transport=httpx.MockTransport(respond))
    extracts = [{'ref_id': 'mcp_test', 'title': 'MCP · get_collections', 'kind': 'literature',
                 'form': 'excerpt', 'location': 'MCP 查询', 'text': 'BRDC ' + '说明' * 250}]
    extracts.extend({'ref_id': f'search_{n}', 'title': '检索资料' + str(n), 'kind': 'literature',
                     'form': 'summary', 'location': '网页摘要', 'text': '星历' * 425}
                    for n in range(4))
    async with client(research_app) as api:
        sid = (await api.post(ROOT + '/sessions', json={})).json()['id']
        body = dict(message=QUESTION, request_id=str(uuid4()), expected_version=1,
                    objective='analysis', mode='quick', local_extracts=extracts)
        url = ROOT + '/sessions/' + sid + '/desktop-runs'
        res = await api.post(url, json=body)
        assert res.status_code == 202, res.text
        rid = res.json()['id']
        await research_app.state.research_worker.run_once()
        run = (await api.get(ROOT + '/runs/' + rid)).json()
        assert run['status'] == 'completed', run.get('error_code')
        assert len(requests) == 1 and not requests[0].get('tools')
        prompt = json.dumps(requests[0]['messages'][-1]['content'], ensure_ascii=False)
        assert prompt.count('检索资料0') == 1 and 'BRDC' in prompt and 'desktop_ref' not in prompt
        assert run['result']['metrics']['input_tokens_estimated_peak'] <= MODES['quick']['input_tokens']
        for i, item in enumerate(extracts, 1):
            evidence = (await api.get(ROOT + f'/runs/{rid}/evidence/L{i}')).json()
            assert evidence['locator']['desktop_ref'] == item['ref_id']
            assert evidence['text'] == item['text']
        assert (await api.post(url, json=body)).json()['id'] == rid


async def test_desktop_mixed_materials_keep_authorized_cloud_tools():
    class Materials:
        def validate(self, snapshot):
            pass
    tools = ResearchToolset(Materials(), {})
    cloud = [{'kind': 'literature', 'material_id': 'doc'}, {'kind': 'experiment', 'material_id': 'exp'}]
    assert tools.scope_to_cloud([*cloud, {'kind': 'desktop'}]) == cloud
    names = {t['function']['name'] for t in tools.definitions()}
    assert {'read_literature_evidence', 'compare_existing_metrics', 'search_literature'} <= names
    assert 'search_code' not in names
    assert (await tools.call('list_research_materials', {}))['items'] == cloud


async def test_suggestion_is_stateless_rejects_undeclared_calls_and_bad_input(research_app):
    service = research_app.state.services.research_service
    requests = []
    proposal = {'name': 'get_collections', 'arguments': {'keyword': 'BRDC'}, 'note': '先检查集合'}
    def respond(request):
        requests.append(json.loads(request.content))
        return httpx.Response(200, json=completion(json.dumps(proposal)))

    service.engine = ResearchEngine(service.model_settings, transport=httpx.MockTransport(respond))
    body = {'model_profile_id': 'default', 'message': QUESTION, 'tools': [
        {'name': 'get_collections', 'inputSchema': {'type': 'object'}}]}
    async with client(research_app) as api:
        url = ROOT + '/desktop-mcp-plan'
        assert (await api.get(ROOT + '/capabilities')).json()['desktop_mcp_plan'] == 1
        assert (await api.post(url, json={**body, 'endpoint': 'https://example.com'})).status_code == 422
        missing = await api.post(url, json={**body, 'model_profile_id': 'missing'})
        assert missing.status_code == 409 and missing.json()['error']['code'] == 'cloud_model_not_found'
        assert (await api.post(url, json={**body, 'tools': body['tools'] * 2})).status_code == 422
        assert not requests
        res = await api.post(url, json=body)
        assert res.status_code == 200, res.text
        assert res.json() == proposal and len(requests) == 1
        assert not requests[0].get('tools') and 'get_collections' in str(requests[0]['messages'])
        proposal['name'] = 'get_unapproved'
        assert (await api.post(url, json=body)).status_code == 502
        assert len(requests) == 2
        assert not (await api.get(ROOT + '/sessions')).json()['items']


@pytest.mark.parametrize('hints', [{'destructiveHint': True}, {'readOnlyHint': False}])
def test_rediscovered_unsafe_tool_cannot_be_called_even_when_allowlisted(hints):
    def handle(request):
        method = json.loads(request.content)['method']
        if method == 'server/discover':
            return discovery(request)
        assert method == 'tools/list'
        return reply(request, {'tools': [{'name': 'get_collections', 'inputSchema': {}, 'annotations': hints}]})
    with MCPHTTP('https://example.com/mcp', transport=httpx.MockTransport(handle)) as api:
        with pytest.raises(ValueError, match='读取工具'):
            api.call('get_collections', {}, ['get_collections'])
