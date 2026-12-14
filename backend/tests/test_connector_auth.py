"""Real middleware integration: device credentials never inherit website cookies."""
import secrets
from types import SimpleNamespace
from uuid import uuid4

from fastapi import FastAPI
from fastapi.responses import JSONResponse
from fastapi.testclient import TestClient
import pytest

from test_web_auth import auth_root, ORIGIN, PASSWORD, login
from great_agent.api.connectors import router
from great_agent.api.service_instances import router as services_router
from great_agent.api.tool_bridge import router as legacy_router
from great_agent.connectors.models import digest
from great_agent.connectors.repository import ConnectorRepository
from great_agent.tools.bridge import BridgeStore
from great_agent.tools.zotero import ToolError
from great_agent.web_auth import AuthStore, install_web_auth


def bind(repo, owner):
    token = secrets.token_urlsafe(32)
    auth = repo.begin_authorization(installation_id=str(uuid4()), name='Device', platform='windows-x64',
                                    version='1.0.0', token_commitment=digest(token))
    repo.lookup_authorization(owner, auth['user_code'])
    repo.approve_authorization(owner, auth['request_id'])
    repo.activate(auth['device_code'], token)
    return token


@pytest.fixture
def connector_auth(auth_root):
    path = auth_root / 'data/app.db'
    repo = ConnectorRepository(path)
    token = bind(repo, 'account:1')
    bridge = BridgeStore(path)
    old = bridge.pair(bridge.create_pair('account:1', 'Legacy', 'users', '0', '')['code'], 'users', '0', '')
    app = FastAPI()
    app.state.settings = SimpleNamespace(database_path=path, project_root=auth_root, web_auth_enabled=True)
    app.include_router(router)
    app.include_router(services_router)
    app.include_router(legacy_router)
    @app.exception_handler(ToolError)
    async def tool_error(request, error):
        return JSONResponse({'error': error.message}, status_code=error.status)
    install_web_auth(app, auth_root)
    with TestClient(app, base_url=ORIGIN, follow_redirects=False) as client:
        yield client, repo, token, old['token'], AuthStore(auth_root)


def test_both_device_protocols_use_bearer_without_cookie_or_origin(connector_auth):
    client, _, token, old, _ = connector_auth
    assert client.get('/api/v1/connectors/device/self', headers={'Authorization': 'Bearer ' + token}).status_code == 200
    assert client.post('/api/v1/connectors/device/work/claim', json={'wait_seconds': 0}, headers={'Authorization': 'Bearer ' + token}).json() == {'job': None}
    assert client.post('/api/v1/tool-bridge/device/claim', headers={'Authorization': 'Bearer ' + old}).json() == {'job': None}
    assert client.get('/api/v1/connectors/device/self', headers={'Authorization': 'Bearer ' + old}).status_code == 401
    assert client.post('/api/v1/tool-bridge/device/claim', headers={'Authorization': 'Bearer ' + token}).status_code == 401
    assert login(client).status_code == 200
    # An authenticated browser is not a device, including for the legacy channel.
    assert client.get('/api/v1/connectors/device/self').status_code == 401
    assert client.post('/api/v1/connectors/device/work/claim', json={'wait_seconds': 0}, headers={'Origin': ORIGIN}).status_code == 401
    assert client.post('/api/v1/tool-bridge/device/claim', headers={'Origin': ORIGIN}).status_code == 401


def test_host_validation_precedes_both_device_bypasses(connector_auth):
    client, _, token, old, _ = connector_auth
    requests = [('/api/v1/connectors/device/work/claim', token, {'wait_seconds': 0}),
                ('/api/v1/tool-bridge/device/claim', old, {})]
    for path, bearer, body in requests:
        assert client.post(path, json=body, headers={'Authorization': 'Bearer ' + bearer, 'Host': 'evil.example'}).status_code == 400
        assert client.post(path, json=body, headers=[('Authorization', 'Bearer ' + bearer),
                           ('Host', 'localhost:8765'), ('Host', '127.0.0.1:8765')]).status_code == 400
    assert client.post('/api/v1/connectors/device/authorizations', json={}, headers={'Host': 'evil.example'}).status_code == 400


def test_device_bypass_does_not_extend_to_browser_management(connector_auth):
    client, repo, token, _, _ = connector_auth
    device_id = repo.authenticate(token)['device_id']
    bearer = {'Authorization': 'Bearer ' + token}
    assert client.get('/api/v1/connectors/devices', headers=bearer).status_code == 401
    assert client.post('/api/v1/connectors/requests', json={}, headers=bearer).status_code == 403
    assert client.post('/api/v1/connectors/requests', json={}, headers={**bearer, 'Origin': ORIGIN}).status_code == 401
    assert login(client).status_code == 200
    for origin in (None, 'https://evil.example', 'null'):
        headers = {} if origin is None else {'Origin': origin}
        assert client.patch('/api/v1/connectors/devices/' + device_id, json={'status': 'paused'}, headers=headers).status_code == 403
    assert client.patch('/api/v1/connectors/devices/' + device_id, json={'status': 'paused'}, headers={'Origin': ORIGIN}).status_code == 200


def test_initial_authorization_can_be_requested_without_login_but_approval_cannot(connector_auth):
    client, _, _, _, _ = connector_auth
    token = secrets.token_urlsafe(32)
    response = client.post('/api/v1/connectors/device/authorizations', json={
        'installation_id': str(uuid4()), 'name': 'New device', 'platform': 'windows-x64',
        'version': '1.0.0', 'token_commitment': digest(token)})
    assert response.status_code == 201
    auth = response.json()
    assert auth['verification_uri'].startswith('/#connector_code=')
    approve = '/api/v1/connectors/authorizations/' + auth['request_id'] + '/approve'
    assert client.post(approve, headers={'Origin': ORIGIN}).status_code == 401
    assert client.post('/api/v1/connectors/authorizations/lookup', json={'user_code': auth['user_code']}, headers={'Origin': ORIGIN}).status_code == 401
    assert login(client).status_code == 200
    assert client.post('/api/v1/connectors/authorizations/lookup', json={'user_code': auth['user_code']}, headers={'Origin': ORIGIN}).status_code == 200
    assert client.get(approve).status_code == 405  # Opening a URL never approves.
    assert client.post(approve, headers={'Origin': ORIGIN}).status_code == 200
    client.cookies.clear()
    activated = client.post('/api/v1/connectors/device/authorizations/activate', json={'device_code': auth['device_code'], 'token': token})
    assert activated.status_code == 200 and 'token' not in activated.json()


def test_multi_account_device_listing_and_disabled_account_reject_both_protocols(connector_auth):
    client, repo, owner_token, _, auth = connector_auth
    admin = auth.login('owner', PASSWORD)
    member = auth.create_user(admin, 'member', 'member-password-2026!', PASSWORD)
    owner = 'account:' + str(member['id'])
    token = bind(repo, owner)
    bridge = BridgeStore(repo.path)
    old = bridge.pair(bridge.create_pair(owner, 'Member old', 'users', '0', '')['code'], 'users', '0', '')
    assert login(client, username='member', password='member-password-2026!').status_code == 200
    devices = client.get('/api/v1/connectors/devices').json()['items']
    assert [device['owner'] for device in devices] == [owner]
    owner_device = repo.authenticate(owner_token)['device_id']
    assert client.patch('/api/v1/connectors/devices/' + owner_device, json={'status': 'paused'}, headers={'Origin': ORIGIN}).status_code == 404
    client.cookies.clear()
    assert client.get('/api/v1/connectors/device/self', headers={'Authorization': 'Bearer ' + token}).status_code == 200
    auth.update_user(admin, member['id'], 'member', '', False, PASSWORD)
    assert client.get('/api/v1/connectors/device/self', headers={'Authorization': 'Bearer ' + token}).status_code == 401
    assert client.post('/api/v1/tool-bridge/device/claim', headers={'Authorization': 'Bearer ' + old['token']}).status_code == 401
    assert client.get('/api/v1/connectors/device/self', headers={'Authorization': 'Bearer ' + owner_token}).status_code == 200
