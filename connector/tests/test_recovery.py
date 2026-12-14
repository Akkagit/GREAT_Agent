"""Restart and lost-response cases, without production accounts or Zotero."""
import asyncio
import hashlib
import json
import queue
from uuid import uuid4

import httpx
import pytest

from great_connector.api import APIError, DeviceAPI
from great_connector.state import ConfigStore
from great_connector.ui import Controller
from great_connector.worker import DeviceWorker
from test_device import FakeVault, fixture_worker


@pytest.mark.parametrize('recover_committed_activation', [False, True])
async def test_real_flat_device_status_starts_worker_after_pairing(tmp_path, recover_committed_activation):
    """The production API returns device status at the top level, not nested."""
    store = ConfigStore(tmp_path / 'private', FakeVault())
    device_id = str(uuid4())
    store.update(pending={'origin': 'https://great-assistant.com', 'token': 'x' * 48,
                          'device_code': 'd' * 48, 'user_code': 'ABCD-EFGH'})
    def handle(request):
        if request.url.path.endswith('/self') and not recover_committed_activation:
            return httpx.Response(401, json={'detail': {'code': 'DEVICE_UNAUTHORIZED'}})
        if request.url.path.endswith('/status'):
            return httpx.Response(200, json={'status': 'approved'})
        return httpx.Response(200, json={'id': device_id, 'device_id': device_id,
                                        'status': 'active', 'services': []})
    api = DeviceAPI(transport=httpx.MockTransport(handle))
    controller = Controller.__new__(Controller)
    controller.store, controller.api, controller.events = store, api, queue.Queue()
    starts = []
    async def start_worker():
        starts.append(store.read()['binding']['device_id'])
    controller._start_worker = start_worker
    try:
        await asyncio.wait_for(controller._poll(), .5)
        assert starts == [device_id]
        assert controller.events.get_nowait()['status'] == 'activated'
        assert store.read()['pending'] is None
    finally:
        await api.close()


async def test_begin_response_loss_restarts_bootstrap_without_partial_record_crash(tmp_path):
    store = ConfigStore(tmp_path / 'private', FakeVault())
    commitments = []
    def handle(request):
        if request.url.path.endswith('/self'):
            return httpx.Response(401, json={'detail': {'code': 'DEVICE_UNAUTHORIZED'}})
        if request.url.path.endswith('/authorizations'):
            commitments.append(json.loads(request.content)['token_commitment'])
            if len(commitments) == 1:
                raise httpx.ReadError('lost response')
            return httpx.Response(200, json={'device_code': 'a'*48, 'user_code': 'ABCD-EFGH', 'request_id': str(uuid4())})
        return httpx.Response(200, json={'status': 'pending'})
    api = DeviceAPI(transport=httpx.MockTransport(handle))
    try:
        with pytest.raises(APIError):
            await api.begin(store)
        token = store.read()['pending']['token']
        result = await api.poll_authorization(store)
        assert result['status'] == 'pending'
        assert store.read()['pending']['user_code'] == 'ABCD-EFGH'
        assert commitments == [hashlib.sha256(token.encode()).hexdigest()] * 2
    finally:
        await api.close()


async def test_bound_controller_acknowledges_launch_request():
    calls = []
    class Store:
        def read(self, **kwargs): return {'binding': {'device_id': 'bound'}}
        def update(self, **kwargs): pass
    class API:
        async def request(self, method, path, **kwargs):
            calls.append((method, path))
            return {'device_id': 'bound'}
    controller = Controller.__new__(Controller)
    controller.store, controller.api = Store(), API()
    controller.events, controller.update_task = queue.Queue(), None
    async def start(): pass
    controller._start_worker = start
    identifier = str(uuid4())
    await controller.pair(identifier)
    assert ('POST', f'/requests/{identifier}/ack') in calls


@pytest.mark.parametrize('committed', [False, True])
async def test_lost_approval_retries_only_locally_approved_scope(tmp_path, committed):
    requests = []
    class API:
        async def request(self, method, path, **kwargs):
            if path.endswith('/approve'):
                requests.append(kwargs['body'])
                if len(requests) == 1:
                    raise APIError('network_unavailable')
                return {**service, 'grant_revision': 2}
            return {'services': [{**service, 'grant_revision': 2}]}
    worker, job = fixture_worker(tmp_path, API())
    service = worker.services[job['service_instance_id']]
    roots = worker.store.read('grant-' + service['id'])['roots']
    with pytest.raises(APIError):
        await worker.approve(service, roots)
    await worker.reconcile({'services': [{**service, 'grant_revision': 2 if committed else 1,
        'local_approval_digest': requests[0]['local_approval_digest'] if committed else None}]})
    assert worker.store.read('grant-' + service['id'])['grant_revision'] == 2
    if committed:
        assert len(requests) == 1
    else:
        assert requests[0] == requests[1]


async def test_successful_paused_heartbeat_stops_source_work(tmp_path):
    class API:
        async def request(self, *args, **kwargs):
            worker.stopping.set()
            return {'device': {'status': 'paused'}, 'services': []}
    worker = DeviceWorker(API(), ConfigStore(tmp_path / 'private', FakeVault()))
    await worker.heartbeat()
    assert worker.suspended


async def test_restart_reuses_encrypted_journal_without_executing_tool_again(tmp_path):
    from test_device import FakeAPI, FakeActor
    api = FakeAPI()
    worker, job = fixture_worker(tmp_path, api)
    actor = FakeActor()
    worker.supervisor.actors[job['service_instance_id']] = actor
    await worker.execute(job)
    restarted = DeviceWorker(api, ConfigStore(worker.store.root, FakeVault()))
    restarted.services = worker.services
    await restarted.execute({**job, 'attempt': 2, 'lease_id': 'next-lease'})
    assert actor.calls == 1
    assert restarted.journal.get(job['job_id'])['phase'] == 'delivered'
    assert b'"items"' not in restarted.journal.path.read_bytes()


def test_metadata_only_grant_never_includes_attachment_tool(tmp_path):
    from test_device import FakeAPI
    worker, job = fixture_worker(tmp_path, FakeAPI())
    service = worker.services[job['service_instance_id']]
    grant = worker.store.approve(service, service['scope'], [], service['allowed_tools'])
    assert 'zotero_prepare_attachment' not in grant['allowed_tools']
    assert 'zotero_list_items' in grant['allowed_tools']


def test_diagnostics_only_write_allowlisted_metadata(tmp_path):
    from great_connector.diagnostics import Diagnostics
    diagnostics = Diagnostics(tmp_path, 'test-build')
    diagnostics.record({'type': 'job', 'status': 'network_unavailable', 'token': 'secret',
        'message': 'private paper', 'path': 'C:/private/doc.pdf', 'stderr_bytes': 42})
    diagnostics.close()
    saved = (tmp_path / 'diagnostics/events.jsonl').read_text(encoding='utf-8')
    assert 'secret' not in saved and 'private' not in saved
    assert json.loads(saved)['stderr_bytes'] == 42
