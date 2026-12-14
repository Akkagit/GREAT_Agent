import hashlib
import asyncio
import json
from pathlib import Path
import queue
from uuid import uuid4
import httpx
import pytest
from great_connector.api import DeviceAPI, APIError
from great_connector.state import ConfigStore, StateError, DPAPIVault
from great_connector.worker import DeviceWorker, ZOTERO_TOOLS


class FakeVault:
    def protect(self, value):
        return value[::-1]
    def unprotect(self, value):
        return value[::-1]


def test_state_has_no_plaintext_credentials_and_rejects_path_keys(tmp_path):
    store = ConfigStore(tmp_path / 'private', FakeVault())
    store.write({'token': 'private-token'})
    assert store.read()['token'] == 'private-token'
    assert 'private-token' not in (store.root / 'identity.json').read_text()
    with pytest.raises(StateError):
        store.read('../outside')


def test_real_dpapi_roundtrip(tmp_path):
    import os
    if os.name != 'nt':
        pytest.skip('Windows DPAPI')
    store = ConfigStore(tmp_path / 'protected')
    store.write({'secret': 'a private credential'})
    assert store.read()['secret'] == 'a private credential'
    assert b'a private credential' not in (store.root / 'identity.json').read_bytes()


async def test_pairing_activation_response_loss_recovers_without_new_request(tmp_path):
    store = ConfigStore(tmp_path / 'private', FakeVault())
    device_id, requests, activated = str(uuid4()), [], False
    def handle(request):
        nonlocal activated
        requests.append(request.url.path)
        body = json.loads(request.content) if request.content else {}
        if request.url.path.endswith('/authorizations'):
            pending = store.read()['pending']
            assert body['token_commitment'] == hashlib.sha256(pending['token'].encode()).hexdigest()
            return httpx.Response(200, json={'request_id': str(uuid4()), 'device_code': 'opaque-secret',
                'user_code': 'ABCD-EFGH', 'expires_at': 2000000000, 'interval': 5})
        if request.url.path.endswith('/self'):
            if not activated:
                return httpx.Response(401, json={'detail': {'code': 'unknown_device'}})
            return httpx.Response(200, json={'device': {'id': device_id}, 'services': []})
        if request.url.path.endswith('/status'):
            return httpx.Response(200, json={'status': 'approved'})
        if request.url.path.endswith('/activate'):
            activated = True
            raise httpx.ReadError('Response was lost')
        raise AssertionError(request.url)
    api = DeviceAPI(transport=httpx.MockTransport(handle))
    try:
        pending = await api.begin(store)
        assert '/#connector_code=' in api.verification_url(pending)
        with pytest.raises(APIError, match='network_unavailable'):
            await api.poll_authorization(store)
        result = await api.poll_authorization(store)
        assert result['status'] == 'activated'
        assert store.read()['binding']['device_id'] == device_id
        assert store.read()['pending'] is None
        assert sum(p.endswith('/authorizations') for p in requests) == 1
    finally:
        await api.close()


async def test_device_api_never_follows_redirect_or_echoes_remote_error():
    api = DeviceAPI(token='private', transport=httpx.MockTransport(lambda request:
        httpx.Response(302, json={'token': 'secret'}, headers={'Location': 'https://evil.invalid'})))
    try:
        with pytest.raises(APIError, match='redirect_refused'):
            await api.request('GET', '/self')
    finally:
        await api.close()


def fixture_worker(tmp_path, api):
    store = ConfigStore(tmp_path / 'private', FakeVault())
    device, service_id = str(uuid4()), str(uuid4())
    store.update(binding={'device_id': device})
    scope = {'library_type': 'users', 'library_id': '0', 'collection_key': ''}
    service = {'id': service_id, 'provider_id': 'great-zotero', 'scope': scope, 'enabled': True,
               'status': 'ready', 'grant_revision': 1, 'allowed_tools': sorted(ZOTERO_TOOLS)}
    roots = tmp_path / 'storage'
    roots.mkdir()
    store.approve(service, scope, [roots], sorted(ZOTERO_TOOLS))
    worker = DeviceWorker(api, store)
    worker.services[service_id] = service
    job = {'job_id': str(uuid4()), 'device_id': device, 'service_instance_id': service_id,
           'grant_revision': 1, 'kind': 'mcp.tool.call', 'tool_name': 'zotero_list_items',
           'arguments': {}, 'lease_id': 'lease-1', 'attempt': 1}
    return worker, job


class FakeAPI:
    def __init__(self):
        self.requests = []
        self.fail_result = False
    async def request(self, method, path, **kwargs):
        self.requests.append((method, path, kwargs))
        if self.fail_result and path.endswith('/result'):
            raise APIError('network_unavailable')
        return {'accepted': True}


class FakeActor:
    def __init__(self):
        self.calls = 0
    async def call(self, *args):
        self.calls += 1
        return {'structuredContent': {'items': [], 'total': 0}}


async def test_duplicate_job_reuses_result_and_lost_delivery_is_not_tool_failure(tmp_path):
    api = FakeAPI()
    worker, job = fixture_worker(tmp_path, api)
    actor = FakeActor()
    worker.supervisor.actors[job['service_instance_id']] = actor
    api.fail_result = True
    await worker.execute(job)
    assert all(not r[2].get('body', {}).get('failed') for r in api.requests)
    api.fail_result = False
    await worker.execute({**job, 'attempt': 2, 'lease_id': 'lease-2'})
    assert actor.calls == 1
    assert api.requests[-1][2]['body']['lease_id'] == 'lease-2'


async def test_changed_scope_never_starts_tool(tmp_path):
    api = FakeAPI()
    worker, job = fixture_worker(tmp_path, api)
    actor = FakeActor()
    worker.supervisor.actors[job['service_instance_id']] = actor
    worker.services[job['service_instance_id']]['scope'] = {'library_type': 'users', 'library_id': 'other', 'collection_key': ''}
    await worker.execute(job)
    assert actor.calls == 0
    assert api.requests[-1][2]['body']['error_code'] == 'local_approval_required'


async def test_attachment_digest_mismatch_is_rejected_before_upload(tmp_path):
    api = FakeAPI()
    worker, job = fixture_worker(tmp_path, api)
    staging = tmp_path / 'staging'
    staging.mkdir()
    artifact = str(uuid4())
    data = b'%PDF-1.7\nexample'
    (staging / (artifact + '.pdf')).write_bytes(data)
    with pytest.raises(RuntimeError, match='artifact_digest_mismatch'):
        await worker.upload(job, {'artifact_id': artifact, 'size_bytes': len(data), 'sha256': '0' * 64}, staging)
    assert not api.requests


class DrainAPI:
    """A server long poll can finish after the local update gate closes."""
    def __init__(self):
        self.claims = asyncio.Queue()
        self.claim_started = asyncio.Queue()
        self.claim_count = 0

    async def request(self, method, path, **kwargs):
        if path == '/work/claim':
            self.claim_count += 1
            self.claim_started.put_nowait(self.claim_count)
            return {'job': await self.claims.get()}
        return {'services': []}


def update_controller(worker):
    from great_connector.ui import Controller
    controller = Controller.__new__(Controller)
    controller.worker = worker
    controller.update_task = None
    controller.exit_event = asyncio.Event()
    controller.events = queue.Queue()
    worker.notify = controller.emit
    return controller


async def wait_until(predicate):
    async with asyncio.timeout(1):
        while not predicate():
            await asyncio.sleep(0)


async def test_update_drains_late_claim_and_active_work_before_launching(tmp_path, monkeypatch):
    from great_connector import updates
    api = DrainAPI()
    worker, job = fixture_worker(tmp_path, api)
    controller = update_controller(worker)
    started, complete = asyncio.Event(), asyncio.Event()
    completed, launched = [], []
    async def execute(value):
        started.set()
        await complete.wait()
        completed.append(value['job_id'])
    monkeypatch.setattr(worker, 'execute', execute)
    monkeypatch.setattr(updates, 'bundled_keys', lambda: {'release': 'key'})
    def launch(prepared, keys):
        assert completed == [job['job_id']]
        assert not worker.claiming and not worker.active
        assert not worker.accepting.is_set()
        launched.append((prepared, keys))
    monkeypatch.setattr(updates, 'launch_installer', launch)
    run = asyncio.create_task(worker.run())
    try:
        await asyncio.wait_for(api.claim_started.get(), 1)
        update = asyncio.create_task(controller.install_update({'verified': True}))
        await wait_until(lambda: not worker.accepting.is_set())
        assert not launched
        api.claims.put_nowait(job)
        await asyncio.wait_for(started.wait(), 1)
        assert not update.done() and not launched
        complete.set()
        await asyncio.wait_for(update, 1)
        assert launched == [({'verified': True}, {'release': 'key'})]
        assert api.claim_count == 1
        assert not worker.accepting.is_set()
        assert any(event['type'] == 'update_installed' for event in controller.events.queue)
    finally:
        run.cancel()
        await asyncio.gather(run, return_exceptions=True)


@pytest.mark.parametrize('outcome', ['cancel', 'timeout'])
async def test_update_cancel_or_timeout_resumes_claims_without_cancelling_active_work(tmp_path, monkeypatch, outcome):
    from great_connector import updates
    api = DrainAPI()
    worker, job = fixture_worker(tmp_path, api)
    controller = update_controller(worker)
    started, complete = asyncio.Event(), asyncio.Event()
    cancelled = []
    async def execute(value):
        started.set()
        try:
            await complete.wait()
        except asyncio.CancelledError:
            cancelled.append(value['job_id'])
            raise
    monkeypatch.setattr(worker, 'execute', execute)
    monkeypatch.setattr(updates, 'launch_installer', lambda *args: pytest.fail('An aborted update must never launch'))
    api.claims.put_nowait(job)
    run = asyncio.create_task(worker.run())
    try:
        await asyncio.wait_for(started.wait(), 1)
        update = asyncio.create_task(controller.install_update({}, timeout=.03 if outcome == 'timeout' else 1))
        await wait_until(lambda: not worker.accepting.is_set())
        if outcome == 'cancel':
            await controller.cancel_update()
        await asyncio.wait_for(update, 1)
        assert worker.accepting.is_set() and not cancelled
        assert job['job_id'] in worker.active and not worker.active[job['job_id']].done()
        assert controller.update_task is None
        assert any(event['type'] == 'update_cancelled' for event in controller.events.queue)
        # Finish the previously issued claim; opening the gate permits another.
        previous = api.claim_count
        api.claims.put_nowait(None)
        await wait_until(lambda: api.claim_count > previous)
        complete.set()
        await wait_until(lambda: not worker.active)
        assert not cancelled
    finally:
        run.cancel()
        await asyncio.gather(run, return_exceptions=True)


async def test_failed_final_update_verification_restores_worker_and_keeps_window_open(tmp_path, monkeypatch):
    from great_connector import updates
    worker, _ = fixture_worker(tmp_path, FakeAPI())
    controller = update_controller(worker)
    monkeypatch.setattr(updates, 'bundled_keys', lambda: {})
    def reject(*args):
        raise updates.UpdateError('Fixture package changed')
    monkeypatch.setattr(updates, 'launch_installer', reject)
    await controller.install_update({})
    assert worker.accepting.is_set() and controller.update_task is None
    events = list(controller.events.queue)
    assert any(event['type'] == 'update_error' for event in events)
    assert not any(event['type'] == 'update_installed' for event in events)


def test_update_waiting_ui_has_cancel_action_and_restores_controls():
    from great_connector.ui import ConnectorWindow
    class Button:
        def __init__(self):
            self.state, self.visible = 'normal', False
        def configure(self, **kwargs):
            self.state = kwargs['state']
        def pack(self, **kwargs):
            self.visible = True
        def pack_forget(self):
            self.visible = False
    window = ConnectorWindow.__new__(ConnectorWindow)
    for name in ('pair_button', 'approve_button', 'migrate_button', 'update_button', 'retry_button', 'cancel_update_button'):
        setattr(window, name, Button())
    window.update_controls(True)
    assert window.update_pending and window.cancel_update_button.visible
    assert window.cancel_update_button.state == 'normal' and window.update_button.state == 'disabled'
    assert window.retry_button.state == 'disabled'
    window.update_controls(False)
    assert not window.update_pending and not window.cancel_update_button.visible
    assert window.update_button.state == 'normal' and window.retry_button.state == 'normal'


async def test_retry_service_clears_failure_without_changing_grant_and_is_blocked_during_update(tmp_path):
    from types import SimpleNamespace
    worker, job = fixture_worker(tmp_path, FakeAPI())
    controller = update_controller(worker)
    retried = []
    async def retry():
        retried.append(True)
    identifier = job['service_instance_id']
    original = worker.store.read('grant-' + identifier)
    worker.supervisor.actors[identifier] = SimpleNamespace(retry=retry)
    worker.health[identifier] = 'error'
    controller.update_task = asyncio.current_task()
    await controller.retry_service(identifier)
    assert not retried
    controller.update_task = None
    await controller.retry_service(identifier)
    assert retried == [True] and identifier not in worker.health
    assert worker.store.read('grant-' + identifier) == original

