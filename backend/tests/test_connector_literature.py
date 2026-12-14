"""Real provider/queue/library contracts with synthetic local API and PDF data."""
import asyncio
from contextlib import contextmanager
import hashlib
import json
from pathlib import Path
import threading
import time
from uuid import uuid4

from fastapi.testclient import TestClient
import httpx
import pytest

from great_agent.connectors.providers import LiteratureProvider, create_server, TOOLS
from great_agent.connectors.repository import ConnectorRepository
from great_agent.tools.zotero import ZoteroAPI, ToolError
from test_connector_protocol import bind, approved_service
from test_knowledge_api import knowledge_app, wait_job
from test_knowledge_parsing import make_pdf


def fixture_provider(tmp_path, instance='instance-1'):
    tmp_path = tmp_path.resolve()
    pdf = make_pdf(tmp_path / 'paper.pdf', [[(32, 700, 'Connector research evidence from synthetic GNSS data.')]])
    state = {'version': '7', 'server': 'fixture-local', 'calls': []}
    parent = {'key': 'BOOK1234', 'version': 7, 'data': {
        'itemType': 'journalArticle', 'title': 'Synthetic positioning study',
        'abstractNote': 'Synthetic GNSS evidence', 'creators': [{'firstName': 'A', 'lastName': 'Researcher'}],
        'collections': ['COLL1234'], 'tags': []}}
    attachment = {'key': 'PDF12345', 'version': 3, 'data': {'itemType': 'attachment', 'parentItem': 'BOOK1234',
        'contentType': 'application/pdf', 'filename': 'paper.pdf'}}
    note = {'key': 'NOTE1234', 'version': 1, 'data': {'itemType': 'note', 'note': '<p>Personal interpretation</p>'}}
    def handle(request):
        state['calls'].append(str(request.url))
        headers = {'Zotero-Server-ID': state['server'], 'Last-Modified-Version': state['version']}
        path = request.url.path
        if state.get('disabled'):
            return httpx.Response(403)
        if path.endswith('/file'):
            return httpx.Response(302, headers={**headers, 'location': pdf.as_uri()})
        if path.endswith('/items/BOOK1234/children'):
            rows = [note, attachment] if request.url.params.get('start', '0') == '0' else []
            return httpx.Response(200, json=rows, headers={**headers, 'Total-Results': '2'})
        if path.endswith('/items/BOOK1234'):
            return httpx.Response(200, json=parent, headers=headers)
        if path.endswith('/items/PDF12345'):
            return httpx.Response(200, json=attachment, headers=headers)
        if path.endswith('/collections'):
            rows = [{'key': 'COLL1234', 'data': {'name': 'GNSS', 'parentCollection': False}}]
            return httpx.Response(200, json=rows, headers={**headers, 'Total-Results': '1'})
        if path.endswith('/items/top'):
            rows = [parent] if request.url.params.get('start', '0') == '0' else []
            return httpx.Response(200, json=rows, headers=headers)
        raise AssertionError(path)
    factory = lambda connection: ZoteroAPI(connection, transport=httpx.MockTransport(handle))
    config = {'instance_id': instance, 'scope': {}, 'roots': [str(tmp_path)], 'staging_dir': str(tmp_path / 'staging')}
    return config, factory, state, pdf


def test_cursor_query_source_versions_and_structured_creators(tmp_path):
    config, factory, state, _ = fixture_provider(tmp_path)
    provider = LiteratureProvider(config, api_factory=factory)
    page = provider.items(query='GNSS')
    assert page.total is None and page.total_known is False
    assert page.items[0]['creators'][0]['lastName'] == 'Researcher'
    with pytest.raises(ToolError, match='当前来源'):
        provider.items(query='different', cursor=page.next_cursor)
    state['version'] = '8'
    with pytest.raises(ToolError) as error:
        provider.items(query='GNSS', cursor=page.next_cursor)
    assert error.value.code == 'SOURCE_CHANGED'


def test_filtered_children_never_claim_unfiltered_total(tmp_path):
    config, factory, _, _ = fixture_provider(tmp_path)
    provider = LiteratureProvider(config, api_factory=factory)
    attachments = provider.children('attachments', 'BOOK1234')
    notes = provider.children('notes', 'BOOK1234')
    assert attachments.total is None and notes.total is None
    assert len(attachments.items) == len(notes.items) == 1
    assert attachments.scanned_count == notes.scanned_count == 2
    assert attachments.next_cursor is None and notes.next_cursor is None


def test_attachment_handle_no_paths_and_local_permission_code(tmp_path):
    config, factory, state, pdf = fixture_provider(tmp_path)
    provider = LiteratureProvider(config, api_factory=factory)
    value = provider.prepare('PDF12345', expected_version=3, expected_server_id='fixture-local')
    assert Path(config['staging_dir'], value['artifact_id'] + '.pdf').read_bytes() == pdf.read_bytes()
    assert str(tmp_path) not in json.dumps(value)
    assert value['sha256'] == hashlib.sha256(pdf.read_bytes()).hexdigest()
    state['disabled'] = True
    with pytest.raises(ToolError) as error:
        provider.health()
    assert error.value.code == 'ZOTERO_LOCAL_API_DISABLED'


@pytest.mark.asyncio
async def test_official_sdk_exposes_only_fixed_read_tools_with_output_schemas(tmp_path):
    config, factory, _, _ = fixture_provider(tmp_path)
    server = create_server(config, api_factory=factory)
    tools = await server.list_tools()
    assert {t.name for t in tools} == set(TOOLS)
    assert all(t.output_schema for t in tools)
    result = await server.call_tool('zotero_list_items', {})
    assert result.structured_content['items'][0]['key'] == 'BOOK1234'
    assert result.structured_content['total'] is None
    with pytest.raises(Exception):
        await server.call_tool('save_note', {})


@contextmanager
def worker(repo, device, instance, tmp_path):
    config, factory, _, _ = fixture_provider(tmp_path, instance['id'])
    server = create_server(config, api_factory=factory)
    stop, errors = threading.Event(), []
    def pump():
        while not stop.is_set():
            try:
                job = repo.claim(device)
                if job is None:
                    stop.wait(.02)
                    continue
                result = asyncio.run(server.call_tool(job['tool_name'], job['arguments'])).structured_content
                if 'artifact_id' in result:
                    file = Path(config['staging_dir']) / (result['artifact_id'] + '.pdf')
                    repo.files.mkdir(parents=True, exist_ok=True)
                    repo.publish_artifact(device, job['job_id'], job['lease_id'], job['attempt'],
                                          result['artifact_id'], file, result['sha256'], result['size_bytes'], result['filename'])
                repo.complete(device, job['job_id'], job['lease_id'], job['attempt'], result)
            except BaseException as error:
                if getattr(error, 'code', '') in ('DEVICE_REVOKED', 'DEVICE_INACTIVE'):
                    return
                if job is not None:
                    try:
                        repo.complete(device, job['job_id'], job['lease_id'], job['attempt'], None,
                                      failed=True, error_code='TEST_WORKER_FAILED')
                    except Exception:
                        pass
                errors.append(error)
                return
    thread = threading.Thread(target=pump, daemon=True)
    thread.start()
    try:
        yield
    finally:
        stop.set()
        thread.join(5)
        assert not thread.is_alive()
        assert not errors, repr(errors)


def test_browser_to_real_mcp_provider_queue_pdf_private_import_and_shared_confirmation(knowledge_app, tmp_path):
    repo = ConnectorRepository(knowledge_app.state.settings.database_path)
    device, _, _ = bind(repo, owner='local')
    instance = approved_service(repo, device)
    with TestClient(knowledge_app) as client, worker(repo, device, instance, tmp_path):
        connection = instance['legacy_connection_id']
        response = client.get(f'/api/v1/tool-services/zotero/connections/{connection}/items')
        assert response.status_code == 200, response.text
        assert response.json()['items'][0]['title'] == 'Synthetic positioning study'
        private = client.post('/api/v1/knowledge/bases', json={'name': 'Private research', 'visibility': 'private'}).json()
        conversation = client.post('/api/v1/knowledge/conversations', json={'base_id': private['id'],
            'document_ids': [], 'scope_mode': 'selected', 'model_profile_id': 'default'}).json()
        chat = client.post(f"/api/v1/knowledge/conversations/{conversation['id']}/messages",
            json={'message': '查看我的 Zotero 文献库目录结构', 'request_id': str(uuid4())})
        assert chat.status_code == 200 and chat.json()['status'] == 'completed', chat.text
        assert chat.json()['timings']['physical_model_requests'] == 0
        assert 'GNSS' in chat.json()['assistant_message']['blocks'][0]['text']
        url = f"/api/v1/sources/{instance['source_id']}/imports"
        body = {'base_id': private['id'], 'attachment_key': 'PDF12345', 'publish_to_shared_library': False, 'request_id': str(uuid4())}
        imported = client.post(url, json=body)
        assert imported.status_code == 202, imported.text
        record = wait_import(client, imported.json()['operation_id'])['result']
        assert wait_job(client, record['job']['id'])['status'] in ('completed', 'completed_with_warnings')
        again = client.post(url, json={**body, 'request_id': str(uuid4())})
        assert again.status_code == 202
        assert wait_import(client, again.json()['operation_id'])['result']['duplicate'] is True
        legacy = client.post(url, json={key: value for key, value in body.items() if key != 'request_id'})
        assert legacy.status_code == 202 and legacy.json()['duplicate'] is True
        bases = client.get('/api/v1/knowledge/bases').json()['items']
        assert next(base for base in bases if base['id'] == private['id'])['visibility'] == 'private'
        shared = client.post('/api/v1/knowledge/bases', json={'name': 'Shared', 'visibility': 'shared'}).json()
        body['base_id'] = shared['id']
        body['request_id'] = str(uuid4())
        blocked = client.post(url, json=body)
        assert blocked.status_code == 409 and blocked.json()['detail']['code'] == 'SHARING_CONFIRMATION_REQUIRED'
        body['publish_to_shared_library'] = True
        assert client.post(url, json=body).status_code == 202
        repo.update_device('local', device['device_id'], status='revoked')
        assert client.get(f'/api/v1/tool-services/zotero/connections/{connection}/items').status_code in (401, 403, 409)
        # Previously imported material stays usable after the source is disconnected.
        assert client.get('/api/v1/knowledge/documents/' + record['document']['id'] + '/original').status_code == 200


def wait_import(client, identifier):
    deadline = time.monotonic() + 15
    while time.monotonic() < deadline:
        response = client.get('/api/v1/source-imports/' + identifier)
        assert response.status_code == 200, response.text
        value = response.json()
        if value['state'] in ('succeeded', 'failed', 'cancelled'):
            assert value['state'] == 'succeeded', value
            return value
        time.sleep(.05)
    pytest.fail('import did not finish')


def test_import_returns_immediately_without_device_and_retries_or_cancels_durable_intent(knowledge_app):
    repo = knowledge_app.state.connector_repository
    device, _, _ = bind(repo, owner='local')
    instance = approved_service(repo, device)
    with TestClient(knowledge_app) as client:
        base = client.post('/api/v1/knowledge/bases', json={'name': 'Pending', 'visibility': 'private'}).json()
        body = {'base_id': base['id'], 'attachment_key': 'PDF12345', 'request_id': str(uuid4())}
        url = f"/api/v1/sources/{instance['source_id']}/imports"
        start = time.monotonic()
        first = client.post(url, json=body)
        assert first.status_code == 202, first.text
        assert time.monotonic() - start < 1
        identifier = first.json()['operation_id']
        assert client.post(url, json=body).json()['operation_id'] == identifier
        assert client.post(url, json={**body, 'attachment_key': 'PDF22222'}).status_code == 409
        assert client.post('/api/v1/source-imports/' + identifier + '/cancel').json()['state'] == 'cancelled'
        assert client.get('/api/v1/source-imports/' + identifier).json()['state'] == 'cancelled'
        assert client.get('/api/v1/knowledge/bases/' + base['id'] + '/documents').json()['items'] == []


@pytest.mark.parametrize('change', ['cancel', 'revoke', 'grant', 'wrong_hash'])
def test_import_final_publication_rechecks_cancellation_grant_and_digest(knowledge_app, tmp_path, monkeypatch, change):
    from great_agent.connectors.operations import SourceImports
    repo = knowledge_app.state.connector_repository
    device, _, _ = bind(repo, owner='local')
    instance = approved_service(repo, device)
    knowledge = knowledge_app.state.services.knowledge_service
    original = knowledge.register_staged_upload
    def interrupted(*args, **kwargs):
        operation = kwargs['source']['connector_import_operation_id']
        if change == 'cancel':
            SourceImports(repo).cancel('local', operation)
        elif change == 'revoke':
            repo.update_device('local', device['device_id'], status='revoked')
        elif change == 'grant':
            repo.approve_service(device, instance['id'], scope=instance['scope'],
                allowed_tools=instance['allowed_tools'], local_approval_digest='b'*64)
        return original(*args, **kwargs)
    monkeypatch.setattr(knowledge, 'register_staged_upload', interrupted)
    with TestClient(knowledge_app) as client, worker(repo, device, instance, tmp_path):
        base = client.post('/api/v1/knowledge/bases', json={'name': 'Fence', 'visibility': 'private'}).json()
        body = {'base_id': base['id'], 'attachment_key': 'PDF12345', 'request_id': str(uuid4())}
        if change == 'wrong_hash':
            body['expected_sha256'] = '0'*64
        created = client.post(f"/api/v1/sources/{instance['source_id']}/imports", json=body)
        identifier = created.json()['operation_id']
        deadline = time.monotonic() + 10
        while time.monotonic() < deadline:
            value = client.get('/api/v1/source-imports/' + identifier).json()
            if value['state'] in ('failed', 'cancelled'):
                break
            time.sleep(.05)
        assert value['state'] == ('cancelled' if change == 'cancel' else 'failed'), value
        assert client.get('/api/v1/knowledge/bases/' + base['id'] + '/documents').json()['items'] == []


def test_connector_validation_does_not_echo_secret_or_expose_unsigned_installer(knowledge_app):
    with TestClient(knowledge_app) as client:
        value = client.post('/api/v1/connectors/device/authorizations/activate', json={'device_code': 'bad', 'token': 'sensitive'})
        assert value.status_code == 422 and 'sensitive' not in value.text
        assert value.headers['cache-control'] == 'no-store'
        status = client.get('/api/v1/connectors/client/windows/status')
        assert status.status_code == 200 and status.json()['available'] is False
        assert client.get('/api/v1/connectors/client/windows').status_code == 503
