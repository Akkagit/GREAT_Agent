"""Product regressions from the December connector audit; synthetic stores only."""
import hashlib
from uuid import uuid4

import pytest

from test_connector_protocol import repo, bind, approved_service, enqueue, attachment_result
from great_agent.connectors.models import ConnectorError
from great_agent.tools.live_zotero import LiveZotero
from great_agent.tools.store import ToolStore
from great_agent.tools.source_gateway import SourceGateway
from great_agent.tools.zotero import ToolError


def test_chat_uses_selected_connector_instead_of_cloud(repo):
    device, _, _ = bind(repo)
    service = approved_service(repo, device)
    with LiveZotero(ToolStore(repo.path), 'alice').api(service['legacy_connection_id']) as api:
        assert type(api).__name__ == 'ConnectorZoteroAPI'
        assert api.instance['id'] == service['id']
        assert api.owner == 'alice'


def test_gateway_is_shared_by_browser_and_chat_and_rejects_unknown_or_foreign_source(repo):
    device, _, _ = bind(repo)
    service = approved_service(repo, device)
    store = ToolStore(repo.path)
    with SourceGateway(store, 'alice').open(service['legacy_connection_id']) as (api, _):
        assert api.instance['id'] == service['id']
    with pytest.raises(ToolError):
        with SourceGateway(store, 'bob').open(service['legacy_connection_id']):
            pytest.fail('foreign source opened')
    with repo.db() as db:
        db.execute("UPDATE tool_connections SET backend='unknown' WHERE id=?", (service['legacy_connection_id'],))
    with pytest.raises(ToolError) as failure:
        with LiveZotero(store, 'alice').api(service['legacy_connection_id']):
            pytest.fail('unknown source opened')
    assert failure.value.code == 'SOURCE_BACKEND_UNSUPPORTED'


def test_bound_launch_receipt_is_idempotent_and_owner_scoped(repo):
    device, _, _ = bind(repo)
    launch = repo.create_request('alice')
    repo.acknowledge_request(device, launch['request_id'], 'boot-test')
    repo.acknowledge_request(device, launch['request_id'], 'boot-test')
    result = repo.request('alice', launch['request_id'])
    assert result['status'] == 'completed'
    assert result['device_id'] == device['device_id']
    other = repo.create_request('bob')
    with pytest.raises(ConnectorError):
        repo.acknowledge_request(device, other['request_id'], 'boot-test')
    assert repo.request('bob', other['request_id'])['device_id'] is None


def test_bootstrap_retry_returns_same_codes_and_does_not_create_extra_authorization(repo):
    import secrets
    from great_agent.connectors.models import digest
    launch = repo.create_request('alice')
    args = dict(installation_id=str(uuid4()), name='Laptop', platform='windows', version='next',
                token_commitment=digest(secrets.token_urlsafe(32)), bootstrap_secret=secrets.token_urlsafe(32),
                launch_request_id=launch['request_id'])
    first = repo.begin_authorization(**args)
    second = repo.begin_authorization(**args)
    for key in ('request_id', 'device_code', 'user_code', 'expires_at'):
        assert first[key] == second[key]
    assert args['bootstrap_secret'].encode() not in repo.path.read_bytes()
    assert first['device_code'].encode() not in repo.path.read_bytes()
    with repo.db() as db:
        assert db.execute('SELECT COUNT(*) FROM connector_authorizations').fetchone()[0] == 1


def test_uploaded_file_survives_lease_retry_but_stale_lease_cannot_publish(repo):
    device, _, _ = bind(repo)
    service = approved_service(repo, device)
    enqueue(repo, device, service, 'zotero_prepare_attachment', {'attachment_key': 'PDF12345'})
    first = repo.claim(device)
    artifact = str(uuid4())
    data = b'%PDF-1.7\nsynthetic regression\n'
    sha = hashlib.sha256(data).hexdigest()
    repo.files.mkdir(exist_ok=True)
    part = repo.files / 'first.part'
    part.write_bytes(data)
    repo.publish_artifact(device, first['job_id'], first['lease_id'], 1, artifact, part, sha, len(data), 'test.pdf')
    repo.test_clock[0] += 46
    retry = repo.claim(device)
    assert retry['job_id'] == first['job_id'] and retry['attempt'] == 2
    part = repo.files / 'retry.part'
    part.write_bytes(data)
    repo.publish_artifact(device, retry['job_id'], retry['lease_id'], 2, artifact, part, sha, len(data), 'test.pdf')
    result = attachment_result(retry, artifact, sha, len(data))
    with pytest.raises(ConnectorError):
        repo.complete(device, first['job_id'], first['lease_id'], 1, result)
    repo.complete(device, retry['job_id'], retry['lease_id'], 2, result)
    assert repo.artifact('alice', artifact)['path'].read_bytes() == data
