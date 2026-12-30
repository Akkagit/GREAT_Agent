"""Offline integration coverage. Only test credentials and temporary databases."""
import json
import socket
import sqlite3
from uuid import uuid4

import httpx
import pytest
from fastapi.testclient import TestClient

from great_agent.app import create_app
from great_agent.cli import build_app
from great_agent.cloud_models import CloudModelError, CloudModelRegistry, validate_public_model_url
from great_agent.config import AppSettings, ModelSettings
from great_agent.web_auth import COOKIE, initialize_web_auth
from test_research_api import client
from test_web_auth import ORIGIN, PASSWORD, write_initial_credentials

ROOT = '/api/v1/admin/models'
KEY = 'isolated-model-fixture'
PROFILE = dict(id='second', display_name='Second', provider='Demo', model_name='glm-small',
               base_url='https://provider.example/v1', api_key=KEY, modules=['research', 'research'])
AUTH = {'current_password': PASSWORD}
V1 = dict(AUTH, expected_version=1)


def dns(monkeypatch, *ips):
    monkeypatch.setattr(socket, 'getaddrinfo', lambda *a, **kw: [(0, 0, 0, '', (ip, 443)) for ip in ips])


def test_encrypted_seed_restart_and_clear(tmp_path):
    path = tmp_path / 'registry.db'
    model = ModelSettings(name='glm-4.7', base_url='http://localhost:3000', api_key=KEY,
                          alternatives={'glm-4-7': 'other'})
    model.add_deepseek('mock')
    registry = CloudModelRegistry(path, model)
    items = registry.overview()['items']
    assert [row['id'] for row in items] == ['glm-4-7-2', 'glm-4-7', 'deepseek-flash', 'deepseek-v4-pro']
    assert items[0]['api_key_tail'] == '****ture' and items[-1]['api_key_tail'] == '****'
    assert KEY not in json.dumps(registry.overview())
    with sqlite3.connect(path) as db:
        assert KEY not in '\n'.join(db.iterdump())
    assert registry.resolve('default', 'research').api_key.get_secret_value() == KEY
    for row in reversed(items):
        registry.change(row['id'], 'delete', 1, 'admin')
    restarted = CloudModelRegistry(path, model)
    assert restarted.overview()['items'] == []
    assert [entry['action'] for entry in restarted.audit(10)].count('seed') == 1


@pytest.mark.parametrize('url', [
    'http://example.com', 'https://168.63.129.16', 'https://localhost', 'https://169.254.169.254/latest',
    'https://10.0.0.1', 'https://127.1', 'https://[::1]', 'https://[fc00::1]',
    'https://[::ffff:127.0.0.1]', 'https://224.0.0.2', 'https://192.168.1.1',
    'https://user@example.com', 'https://example.com/?token', 'https://example.com/#fragment',
])
def test_blocked_urls(url):
    with pytest.raises(CloudModelError):
        validate_public_model_url(url)


def test_module_fallback_hot_reload(tmp_path, monkeypatch):
    dns(monkeypatch, '8.8.8.8')
    model = ModelSettings(name='main', base_url='https://provider.example', api_key=KEY)
    first, other = [CloudModelRegistry(tmp_path / 'registry.db', model) for _ in range(2)]
    first.save(PROFILE, 'owner')
    first.change('second', 'set_default', 1, 'owner')
    assert [row['id'] for row in other.list_public_profiles('knowledge')] == ['main']
    assert other.resolve('default', 'knowledge').name == 'main'
    selected = other.resolve('default', 'research')
    assert selected.max_tokens >= 8192 and selected.thinking == 'enabled'
    with pytest.raises(CloudModelError) as error:
        other.resolve('second', 'conversation')
    assert error.value.code == 'cloud_model_module_disabled'
    first.change('second', 'toggle', 2, 'owner', False)
    assert other.resolve('default', 'research').name == 'main'
    with pytest.raises(CloudModelError) as error:
        other.resolve('second', 'research')
    assert error.value.code == 'cloud_model_paused'
    first.toggle_service(False, 1, 'owner')
    assert not other.service_enabled() and not other.list_public_profiles('research')
    with pytest.raises(CloudModelError) as error:
        other.resolve('missing', 'knowledge')
    assert error.value.code == 'cloud_models_paused'


@pytest.fixture
def admin(valid_config, monkeypatch):
    settings = AppSettings.load(valid_config, {'GREAT_AGENT_MODEL_API_KEY': KEY})
    settings.web_auth_enabled = True
    write_initial_credentials(settings.project_root)
    initialize_web_auth(settings.project_root)
    app = create_app(settings)
    store = app.state.web_auth_store
    with TestClient(app, base_url=ORIGIN, headers={'Origin': ORIGIN}) as api:
        assert api.get(ROOT).status_code == 403
        api.cookies.set(COOKIE, store.register('member', PASSWORD))
        assert api.post(ROOT + '/test-draft', json={}).status_code == 403
        api.cookies.set(COOKIE, store.login('owner', PASSWORD))
        dns(monkeypatch, '8.8.8.8')
        yield api


def test_admin_password_versions_default_and_audit(admin):
    api = admin
    assert api.post(ROOT, json=dict(PROFILE, current_password='wrong')).status_code == 401
    bad = api.post(ROOT, json=dict(PROFILE, **AUTH, modules=[]))
    assert bad.status_code == 422 and KEY not in bad.text and PASSWORD not in bad.text
    result = api.post(ROOT, json=dict(PROFILE, **AUTH))
    assert result.status_code == 200 and result.json()['modules'] == ['research']
    assert KEY not in result.text and 'api_key_encrypted' not in result.text
    assert api.post(ROOT, json=dict(PROFILE, **AUTH)).status_code == 409
    assert api.post(ROOT + '/qwen-plus/delete', json=V1).status_code == 409
    updated = api.patch(ROOT + '/second', json=dict(V1, api_key='', display_name='Edited')).json()
    assert updated['version'] == 2 and updated['api_key_tail'] == '****ture'
    assert api.patch(ROOT + '/second/enabled', json=dict(V1, enabled=False)).status_code == 409
    assert api.post(ROOT + '/second/default', json=dict(AUTH, expected_version=2)).status_code == 200
    assert api.request('DELETE', ROOT + '/qwen-plus', json=dict(AUTH, expected_version=2)).status_code == 200
    assert api.patch(ROOT + '/service', json=dict(V1, enabled=False)).status_code == 200
    assert api.patch(ROOT + '/service', json=dict(V1, enabled=True)).status_code == 409
    assert api.patch(ROOT + '/service', json=dict(expected_version=2, enabled=True)).status_code == 401
    for url in [ROOT, ROOT + '/audit?limit=5']:
        response = api.get(url)
        assert response.status_code == 200 and KEY not in response.text and PASSWORD not in response.text
    assert response.json()['items'][0]['actor'] == 'owner'


def test_admin_rejects_invalid_endpoint_default_and_stale_service_edit(admin):
    assert admin.post(ROOT, json=dict(PROFILE, **AUTH, base_url='http://example.com')).status_code == 422
    assert admin.post(ROOT, json=dict(PROFILE, **AUTH, id='default')).status_code == 422
    assert admin.post(ROOT, json=dict(PROFILE, **AUTH, enabled=False, is_default=True)).status_code == 409
    assert admin.post(ROOT, json=dict(PROFILE, **AUTH, enabled=False)).status_code == 200
    assert admin.post(ROOT + '/second/default', json=V1).status_code == 409
    assert admin.patch(ROOT + '/second', json=dict(V1, base_url='https://[::1]')).status_code == 422
    assert admin.patch(ROOT + '/second/enabled', json=dict(V1, enabled=True)).status_code == 200
    assert admin.patch(ROOT + '/second', json=dict(V1, provider='old')).status_code == 409
    assert admin.post(ROOT + '/second/delete', json=dict(AUTH, expected_version=2)).status_code == 200
    assert admin.post(ROOT, json=dict(PROFILE, **AUTH, id='service')).status_code == 200
    assert admin.patch(ROOT + '/service', json=dict(PROFILE, **V1, id='service', enabled=False)).status_code == 200
    assert admin.get(ROOT).json()['service']['enabled']


def test_pinned_probes_no_redirect_no_secret_relay(admin, monkeypatch):
    calls = []

    async def mock(self, request):
        calls.append(request)
        assert json.loads(await request.aread())['max_tokens'] == 16
        if len(calls) == 1:
            return httpx.Response(302, headers={'Location': 'http://127.0.0.1'}, text=KEY)
        return httpx.Response(200, json={'choices': [{'message': {'content': 'OK'}}]})

    monkeypatch.setattr(httpx.AsyncHTTPTransport, 'handle_async_request', mock)
    draft = dict(base_url=PROFILE['base_url'], model_name='glm', api_key=KEY)
    initial = admin.get(ROOT).json()
    result = admin.post(ROOT + '/test-draft', json=draft)
    assert result.json()['ok'] is False and len(calls) == 1 and KEY not in result.text
    assert calls[0].url.host == '8.8.8.8' and calls[0].headers['host'] == 'provider.example'
    assert calls[0].extensions['sni_hostname'] == 'provider.example'
    assert admin.get(ROOT).json() == initial
    reuse = dict(draft, api_key='', profile_id='qwen-plus')
    assert admin.post(ROOT + '/test-draft', json=reuse).status_code == 422
    reuse['base_url'] = initial['items'][0]['base_url']
    assert admin.post(ROOT + '/test-draft', json=reuse).json()['ok']
    assert admin.post(ROOT + '/qwen-plus/test').json()['last_test_status'] == 'ok'
    assert admin.get(ROOT).json()['items'][0]['last_test_at']
    dns(monkeypatch, '8.8.8.8', '169.254.169.254')
    assert admin.post(ROOT, json=dict(PROFILE, **AUTH)).status_code == 422
    assert not admin.post(ROOT + '/test-draft', json=draft).json()['ok']
    assert not admin.post(ROOT + '/qwen-plus/test').json()['ok']
    assert len(calls) == 3


@pytest.mark.parametrize('global_pause', [True, False])
async def test_live_guards_all_consumers_and_queued_worker(valid_config, global_pause, monkeypatch):
    settings = AppSettings.load(valid_config, {'GREAT_AGENT_MODEL_API_KEY': KEY})
    app = build_app(settings)
    other = CloudModelRegistry(settings.database_path, settings.model)
    monkeypatch.setattr(app.state.solver_configuration_store, 'get', lambda *args: {'revision': 1})
    async with client(app) as api:
        assert (await api.get(ROOT)).status_code == 403
        research = '/api/v1/research'
        session = (await api.post(research + '/sessions', json={})).json()
        run = (await api.post(research + '/sessions/' + session['id'] + '/runs', json={
            'message': 'test', 'request_id': str(uuid4()), 'expected_version': session['version']})).json()
        chat = (await api.post('/api/v1/conversations', json={'experiment_id': None})).json()
        if global_pause:
            other.toggle_service(False, 1, 'owner')
        else:
            other.change('qwen-plus', 'toggle', 1, 'owner', False)
        code = 'cloud_models_paused' if global_pause else 'cloud_models_unavailable'
        for module in ['conversations', 'knowledge', 'research']:
            data = (await api.get('/api/v1/' + module + '/model-profiles')).json()
            assert not data['items'] and data['service_enabled'] != global_pause
        assert (await api.get(research + '/capabilities')).json()['service_enabled'] != global_pause
        for suffix in ('', '/stream'):
            response = await api.post('/api/v1/knowledge/desktop-translate' + suffix, json={'title': 'test'})
            assert response.status_code == 503
            assert response.json()['detail']['code'] == 'cloud_models_paused'
        for path, body in [
            (f"conversations/{chat['id']}/messages", dict(message='test', client_request_id=str(uuid4()))),
            ('chat/proposals', dict(message='test', experiment_id=str(uuid4()))),
            ('solver-configurations/sample/proposals', dict(message='test', expected_revision=1)),
            (f'knowledge/conversations/{uuid4()}/messages/{uuid4()}/citations/S1/translation', dict(target_language='en')),
            ('research/sessions', {}),
        ]:
            response = await api.post('/api/v1/' + path, json=body)
            assert response.status_code == 409 and response.json()['error']['code'] == code, path
        assert await app.state.research_worker.run_once()
        failed = (await api.get(research + '/runs/' + run['id'])).json()
        assert failed['status'] == 'failed' and code in json.dumps(failed)
