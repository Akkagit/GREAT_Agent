"""Desktop bootstrap downloads retain the authenticated pairing's owner and scope."""
from io import BytesIO
import hashlib
import json
from types import SimpleNamespace
from zipfile import ZipFile

from fastapi import FastAPI
from fastapi.responses import JSONResponse
from fastapi.testclient import TestClient
import pytest

from great_agent.api.skills import Account, identity
from great_agent.api.tool_bridge import router
from great_agent.tools.bridge import BridgeStore
from great_agent.tools.store import ToolStore
from great_agent.tools.zotero import ToolError

BASE = '/api/v1/tool-bridge'
NAME = 'GREAT-Zotero-Connector.exe'


@pytest.fixture
def desktop(tmp_path):
    database = tmp_path / 'data/app.db'; database.parent.mkdir()
    ToolStore(database); store = BridgeStore(database)
    artifact = tmp_path / 'data/distributions/zotero-connector'
    artifact.mkdir(parents=True)
    binary = b'MZ' + b'synthetic executable for HTTP tests'
    (artifact / NAME).write_bytes(binary)
    manifest = {'filename': NAME, 'sha256': hashlib.sha256(binary).hexdigest(), 'size_bytes': len(binary), 'version': '1'}
    (artifact / 'manifest.json').write_text(json.dumps(manifest), encoding='utf-8')
    app = FastAPI(); app.include_router(router)
    app.state.settings = SimpleNamespace(project_root=tmp_path, database_path=database, web_auth_enabled=True, port=8765)
    actor = ['alice']
    app.dependency_overrides[identity] = lambda: Account(actor[0], actor[0], False)

    @app.exception_handler(ToolError)
    async def error(request, value):
        return JSONResponse({'error': {'message': value.message}}, status_code=value.status)

    with TestClient(app, base_url='http://127.0.0.1:8765', headers={'Origin': 'http://127.0.0.1:8765'}) as client:
        yield client, store, actor, artifact, binary


def test_desktop_status_requires_matching_executable_and_manifest(desktop):
    client, _, _, artifact, binary = desktop
    response = client.get(BASE + '/client/windows/status')
    assert response.status_code == 200
    assert response.json() == {'available': True, 'platform': 'windows', 'sha256': hashlib.sha256(binary).hexdigest(), 'size_bytes': len(binary)}
    assert response.headers['cache-control'] == 'no-store'
    (artifact / NAME).write_bytes(binary + b'changed')
    assert client.get(BASE + '/client/windows/status').json() == {'available': False, 'platform': 'windows'}


def test_download_bundles_only_exact_pending_scope_without_device_token(desktop):
    client, store, _, _, binary = desktop
    pair = store.create_pair('alice', 'Desktop', 'groups', '42', 'ABCD1234')
    response = client.post(BASE + '/client/windows', json={'pairing_id': pair['pairing_id'], 'code': pair['code']})
    assert response.status_code == 200, response.text
    assert response.headers['cache-control'] == 'no-store'
    with ZipFile(BytesIO(response.content)) as archive:
        assert set(archive.namelist()) == {NAME, 'great-zotero-connect.json', 'README.txt'}
        assert archive.read(NAME) == binary
        config = json.loads(archive.read('great-zotero-connect.json'))
        assert config == {'version': 1, 'server': 'http://127.0.0.1:8765', 'code': pair['code'],
            'pairing_id': pair['pairing_id'], 'expires_at': pair['expires_at'], 'library_type': 'groups', 'library_id': '42', 'collection_key': 'ABCD1234', 'allow_loopback_http': True}
        assert 'token' not in config
        assert '双击' in archive.read('README.txt').decode('utf-8')
    assert store.pairing_status(pair['pairing_id'], 'alice')['status'] == 'pending'
    repeat = client.post(BASE + '/client/windows', json={'pairing_id': pair['pairing_id'], 'code': pair['code']})
    assert repeat.status_code == 200
    assert pair['code'] not in response.headers.get('content-disposition', '')


def test_desktop_download_rejects_foreign_wrong_expired_or_consumed_attempts(desktop):
    client, store, actor, _, _ = desktop
    pair = store.create_pair('alice', 'Desktop', 'users', '0', '')
    payload = {'pairing_id': pair['pairing_id'], 'code': pair['code']}
    actor[0] = 'bob'
    assert client.post(BASE + '/client/windows', json=payload).status_code == 404
    actor[0] = 'alice'
    assert client.post(BASE + '/client/windows', json={**payload, 'code': 'wrong-but-long-enough'}).status_code == 403
    store.pair(pair['code'], 'users', '0', '')
    assert client.post(BASE + '/client/windows', json=payload).status_code == 409
    expired = store.create_pair('alice', 'Expired', 'users', '0', '')
    with store.db() as db:
        db.execute('UPDATE tool_bridge_pair_status SET expires=0 WHERE pairing_id=?', (expired['pairing_id'],))
    assert client.post(BASE + '/client/windows', json={'pairing_id': expired['pairing_id'], 'code': expired['code']}).status_code == 410


def test_download_rejects_origin_host_mismatch_and_accepts_the_configured_public_origin(desktop):
    client, store, _, _, _ = desktop
    pair = store.create_pair('alice', 'Desktop', 'users', '0', '')
    payload = {'pairing_id': pair['pairing_id'], 'code': pair['code']}
    for origin in ['https://evil.example', 'https://great-assistant.com', 'http://localhost:8765']:
        assert client.post(BASE + '/client/windows', json=payload, headers={'Origin': origin}).status_code == 403
    public = client.post(BASE + '/client/windows', json=payload, headers={'Host': 'great-assistant.com', 'Origin': 'https://great-assistant.com'})
    assert public.status_code == 200
    with ZipFile(BytesIO(public.content)) as archive:
        config = json.loads(archive.read('great-zotero-connect.json'))
        assert config['server'] == 'https://great-assistant.com' and 'allow_loopback_http' not in config


def test_desktop_download_refuses_corrupt_artifact_without_consuming_pair(desktop):
    client, store, _, artifact, _ = desktop
    pair = store.create_pair('alice', 'Desktop', 'users', '0', '')
    (artifact / 'manifest.json').write_text('{}', encoding='utf-8')
    response = client.post(BASE + '/client/windows', json={'pairing_id': pair['pairing_id'], 'code': pair['code']})
    assert response.status_code == 503
    assert store.pairing_status(pair['pairing_id'], 'alice')['status'] == 'pending'
    (artifact / 'manifest.json').write_text('[]', encoding='utf-8')
    assert client.get(BASE + '/client/windows/status').json()['available'] is False
    assert client.post(BASE + '/client/windows', json={'pairing_id': pair['pairing_id'], 'code': pair['code']}).status_code == 503

