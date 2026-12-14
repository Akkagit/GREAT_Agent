"""The setup wizard observes only its own exact pairing without seeing device secrets."""
from types import SimpleNamespace
from uuid import uuid4

from fastapi import FastAPI
from fastapi.responses import JSONResponse
from fastapi.testclient import TestClient
import pytest

from great_agent.api.skills import Account, identity
from great_agent.api.tool_bridge import router
from great_agent.tools.bridge import BridgeStore
from great_agent.tools.store import ToolStore
from great_agent.tools.zotero import ToolError


def test_pairing_status_tracks_same_name_concurrent_pairings_and_hides_secrets(tmp_path):
    path = tmp_path / 'app.db'
    ToolStore(path)
    store = BridgeStore(path)
    first = store.create_pair('alice', 'My computer', 'users', '0', '')
    second = store.create_pair('alice', 'My computer', 'users', '0', '')
    assert first['pairing_id'] != second['pairing_id']
    assert first['expires_at'] > 0 and first['expires_in'] == 300
    assert store.pairing_status(first['pairing_id'], 'alice')['status'] == 'pending'
    paired = store.pair(second['code'], 'users', '0', '')
    first_state = store.pairing_status(first['pairing_id'], 'alice')
    second_state = store.pairing_status(second['pairing_id'], 'alice')
    assert first_state['status'] == 'pending' and 'connection_id' not in first_state
    assert second_state == {'status': 'paired', 'expires_at': second['expires_at'],
                            'connection_id': paired['connection_id'], 'online': True,
                            'revoked': False, 'enabled': True}
    assert all('code' not in state and 'token' not in state for state in (first_state, second_state))
    with pytest.raises(ToolError) as denied:
        store.pairing_status(second['pairing_id'], 'bob')
    assert denied.value.status == 404
    store.revoke(paired['connection_id'], 'alice')
    revoked = store.pairing_status(second['pairing_id'], 'alice')
    assert revoked['status'] == 'paired' and revoked['revoked'] and not revoked['online'] and not revoked['enabled']


def test_pairing_status_expiry_and_atomic_consume(tmp_path, monkeypatch):
    import great_agent.tools.bridge as bridge
    path = tmp_path / 'app.db'
    ToolStore(path)
    store = BridgeStore(path)
    clock = [1000.0]
    monkeypatch.setattr(bridge.time, 'time', lambda: clock[0])
    expired = store.create_pair('alice', 'Expired', 'users', '0', '')
    completed = store.create_pair('alice', 'Completed', 'users', '0', '')
    pair = store.pair(completed['code'], 'users', '0', '')
    clock[0] += 301
    assert store.pairing_status(expired['pairing_id'], 'alice') == {'status': 'expired', 'expires_at': 1300.0}
    assert store.pairing_status(completed['pairing_id'], 'alice')['connection_id'] == pair['connection_id']
    with pytest.raises(ToolError):
        store.pair(expired['code'], 'users', '0', '')
    # Removing an expired code while creating another attempt must retain status
    # long enough for the first browser tab to explain the expiry.
    store.create_pair('alice', 'New', 'users', '0', '')
    assert store.pairing_status(expired['pairing_id'], 'alice')['status'] == 'expired'
    rollback = store.create_pair('alice', 'Rollback', 'users', '0', '')
    with store.db() as db:
        db.execute("CREATE TRIGGER fail_pair_status BEFORE UPDATE ON tool_bridge_pair_status BEGIN SELECT RAISE(ABORT, 'test'); END")
    with pytest.raises(Exception):
        store.pair(rollback['code'], 'users', '0', '')
    assert store.pairing_status(rollback['pairing_id'], 'alice')['status'] == 'pending'
    with store.db() as db:
        assert db.execute('SELECT count(*) FROM tool_connections').fetchone()[0] == 1
        db.execute('DROP TRIGGER fail_pair_status')
    assert store.pair(rollback['code'], 'users', '0', '')['connection_id']


def test_pairing_status_http_scope_no_store_and_old_client_compatibility(tmp_path):
    path = tmp_path / 'app.db'
    ToolStore(path)
    store = BridgeStore(path)
    app = FastAPI()
    app.state.settings = SimpleNamespace(database_path=path, web_auth_enabled=False)
    app.include_router(router)
    actor = ['alice']
    app.dependency_overrides[identity] = lambda: Account(actor[0], actor[0], False)

    @app.exception_handler(ToolError)
    async def error(request, failure):
        return JSONResponse({'error': {'message': failure.message}}, status_code=failure.status)

    with TestClient(app) as client:
        url = '/api/v1/tool-bridge/pairings'
        creation = client.post(url, json={'name': 'Laptop'})
        assert creation.status_code == 200
        attempt = creation.json()
        state_url = url + '/' + attempt['pairing_id']
        pending = client.get(state_url)
        assert pending.headers['cache-control'] == 'no-store' and pending.json()['status'] == 'pending'
        paired = client.post('/api/v1/tool-bridge/device/pair', json={
            'code': attempt['code'], 'library_type': 'users', 'library_id': '0', 'collection_key': ''})
        assert paired.status_code == 200 and paired.json()['token']
        state = client.get(state_url)
        assert state.json()['connection_id'] == paired.json()['connection_id']
        assert 'token' not in state.text and 'code' not in state.text
        actor[0] = 'bob'
        assert client.get(state_url).status_code == 404
        assert client.get(url + '/' + str(uuid4())).status_code == 404
        actor[0] = 'alice'
        # Already-issued old pairing codes still consume after the additive upgrade.
        with store.db() as db:
            from great_agent.tools.bridge import digest
            db.execute('INSERT INTO tool_bridge_pairs VALUES (?,?,?,?,?,?,?)',
                       (digest('old-compatible-code'), 'alice', 'Old client', 'users', '0', '', 9999999999))
        old = client.post('/api/v1/tool-bridge/device/pair', json={
            'code': 'old-compatible-code', 'library_type': 'users', 'library_id': '0', 'collection_key': ''})
        assert old.status_code == 200 and old.json()['connection_id']
