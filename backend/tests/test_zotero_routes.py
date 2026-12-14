import json
import sqlite3
from uuid import uuid4

from fastapi.testclient import TestClient
import httpx
import pytest

from test_knowledge_api import knowledge_app
from test_knowledge_api import wait_job
from great_agent.api.skills import Account, identity
from great_agent.tools.zotero import ZoteroAPI


def install_mock(app, tmp_path):
    pdf = tmp_path / 'paper.pdf'; pdf.write_bytes(b'%PDF-1.7\nfixture')
    def handle(request):
        if request.url.path.endswith('/file'): return httpx.Response(302, headers={'location': pdf.as_uri()})
        if request.url.path.endswith('/items/top'): return httpx.Response(200, json=[])
        return httpx.Response(200, json={'key': 'PDF12345', 'version': 1, 'data': {
            'itemType': 'attachment', 'contentType': 'application/pdf', 'filename': 'paper.pdf'}})
    app.state.zotero_factory = lambda conn, **kwargs: ZoteroAPI(conn, transport=httpx.MockTransport(handle), **kwargs)
    return dict(name='Local papers', backend='local', library_type='users', library_id='0', roots=[str(tmp_path)])


def test_connections_owner_admin_gates_and_disabled_service(knowledge_app, tmp_path):
    body = install_mock(knowledge_app, tmp_path)
    knowledge_app.dependency_overrides[identity] = lambda: Account('alice', 'alice', True)
    with TestClient(knowledge_app) as client:
        root = '/api/v1/tool-services/zotero'
        response = client.post(root + '/connections', json=body)
        assert response.status_code == 201, response.text
        conn = response.json()['id']
        assert client.post(f'{root}/connections/{conn}/test').status_code == 200
        knowledge_app.dependency_overrides[identity] = lambda: Account('bob', 'bob', False)
        assert client.get(root + '/connections').json()['items'] == []
        assert client.post(root + '/connections', json=body).status_code == 403
        assert client.get(f'{root}/connections/{conn}/items').status_code == 404
        assert client.patch(root, json={'enabled': False}).status_code == 403
        knowledge_app.dependency_overrides[identity] = lambda: Account('alice', 'alice', True)
        assert client.patch(root, json={'enabled': False}).status_code == 200
        assert client.get(f'{root}/connections/{conn}/items').status_code == 409
        assert client.post(f'{root}/connections/{conn}/items', json={}).status_code == 405


def test_import_requires_shared_confirmation_and_atomically_records_source(knowledge_app, tmp_path):
    body = install_mock(knowledge_app, tmp_path)
    with TestClient(knowledge_app) as client:
        root = '/api/v1/tool-services/zotero/connections'
        conn = client.post(root, json=body).json()['id']
        base = client.post('/api/v1/knowledge/bases', json={'name': 'Team'}).json()['id']
        url = f'{root}/{conn}/imports'
        payload = {'base_id': base, 'attachment_key': 'PDF12345'}
        assert client.post(url, json=payload).status_code == 422
        payload['publish_to_shared_library'] = False
        assert client.post(url, json=payload).status_code == 422
        payload['publish_to_shared_library'] = True
        first = client.post(url, json=payload)
        assert first.status_code == 202, first.text
        again = client.post(url, json=payload)
        assert again.status_code == 202, again.text
        assert again.json()['duplicate'] is True
        assert again.json()['document']['id'] == first.json()['document']['id']
        with sqlite3.connect(knowledge_app.state.settings.database_path) as db:
            records = db.execute('SELECT provenance, document_id FROM tool_imports').fetchall()
        assert len(records) == 1
        assert json.loads(records[0][0])['backend'] == 'local'
        assert records[0][1] == first.json()['document']['id']


def test_validation_never_reflects_credentials(knowledge_app):
    with TestClient(knowledge_app) as client:
        response = client.post('/api/v1/tool-services/zotero/connections', json={
            'name': 'cloud', 'backend': 'web', 'library_id': '1', 'api_key': 'secret-' * 100})
        assert response.status_code == 422
        assert 'secret-' not in response.text


def test_real_pdf_import_reuses_parser_cache_and_new_bytes_preserve_history(knowledge_app, tmp_path):
    from test_knowledge_parsing import make_pdf
    body = install_mock(knowledge_app, tmp_path)
    pdf = make_pdf(tmp_path / 'paper.pdf', [[(40, 700, 'GNSS clock corrections improve positioning accuracy.')]])
    service = knowledge_app.state.services.knowledge_service
    original_parse, calls = service._parse, []
    async def counted(job):
        calls.append(job['id'])
        return await original_parse(job)
    service._parse = counted
    with TestClient(knowledge_app) as client:
        first_base = client.post('/api/v1/knowledge/bases', json={'name': 'Uploaded'}).json()['id']
        local = client.post(f'/api/v1/knowledge/bases/{first_base}/documents?filename=paper.pdf', content=pdf.read_bytes()).json()
        assert wait_job(client, local['job']['id'])['status'] in ('completed', 'completed_with_warnings')
        conn = client.post('/api/v1/tool-services/zotero/connections', json=body).json()['id']
        second_base = client.post('/api/v1/knowledge/bases', json={'name': 'Imported'}).json()['id']
        payload = {'base_id': second_base, 'attachment_key': 'PDF12345', 'publish_to_shared_library': True}
        url = f'/api/v1/tool-services/zotero/connections/{conn}/imports'
        imported = client.post(url, json=payload).json()
        assert wait_job(client, imported['job']['id'])['status'] in ('completed', 'completed_with_warnings')
        assert calls == [local['job']['id']]
        old_doc = client.get('/api/v1/knowledge/documents/' + imported['document']['id']).json()
        old_version = old_doc['active_version_id']
        assert old_version and old_doc['page_count'] == 1
        make_pdf(pdf, [[(40, 700, 'Updated GNSS clock corrections and new experimental results.')]])
        changed = client.post(url, json=payload).json()
        assert wait_job(client, changed['job']['id'])['status'] in ('completed', 'completed_with_warnings')
        assert changed['document']['id'] != old_doc['id']
        assert len(calls) == 2
        assert client.get('/api/v1/knowledge/documents/' + old_doc['id']).json()['active_version_id'] == old_version
        assert len(client.get(f'/api/v1/knowledge/bases/{second_base}/documents').json()['items']) == 2


def test_connection_revocation_rolls_back_publication(knowledge_app, tmp_path):
    body = install_mock(knowledge_app, tmp_path)
    store = knowledge_app.state.tool_store
    original_factory = knowledge_app.state.zotero_factory
    def factory(connection, **kwargs):
        api = original_factory(connection, **kwargs)
        download = api.download
        def revoke(*args):
            result = download(*args)
            store.delete(connection['id'], 'local')
            return result
        api.download = revoke
        return api
    knowledge_app.state.zotero_factory = factory
    with TestClient(knowledge_app) as client:
        root = '/api/v1/tool-services/zotero/connections'
        conn = client.post(root, json=body).json()['id']
        base = client.post('/api/v1/knowledge/bases', json={'name': 'Team'}).json()['id']
        response = client.post(f'{root}/{conn}/imports', json={
            'base_id': base, 'attachment_key': 'PDF12345', 'publish_to_shared_library': True})
        assert response.status_code == 404
        assert client.get(f'/api/v1/knowledge/bases/{base}/documents').json()['items'] == []


def test_real_auth_cookies_and_origin_protect_private_connections(knowledge_app, tmp_path):
    from great_agent.web_auth import AuthStore, COOKIE, initialize_web_auth, install_web_auth
    path = tmp_path / 'deploy/local/gateway-owner-credentials.json'
    path.parent.mkdir(parents=True, exist_ok=True)
    password = 'isolated-zotero-test-password!'
    path.write_text(json.dumps({'username': 'owner', 'password': password}))
    initialize_web_auth(tmp_path)
    auth = AuthStore(tmp_path)
    admin_token = auth.login('owner', password)
    auth.create_user(admin_token, 'member', 'isolated-member-password!', password)
    member_token = auth.login('member', 'isolated-member-password!')
    knowledge_app.state.settings.web_auth_enabled = True
    install_web_auth(knowledge_app, tmp_path)
    body = install_mock(knowledge_app, tmp_path)
    origin = 'http://127.0.0.1:8765'
    root = '/api/v1/tool-services/zotero/connections'
    with TestClient(knowledge_app, base_url=origin) as client:
        assert client.get(root).status_code == 401
        client.cookies.set(COOKIE, admin_token)
        response = client.post(root, json=body, headers={'Origin': origin})
        assert response.status_code == 201, response.text
        conn = response.json()['id']
        client.cookies.set(COOKIE, member_token)
        assert client.get(root, headers={'X-Username': 'owner', 'X-Role': 'admin'}).json()['items'] == []
        assert client.post(f'{root}/{conn}/test', headers={'Origin': origin}).status_code == 404
        assert client.post(root, json=body, headers={'Origin': origin}).status_code == 403
        assert client.post(root, json=body, headers={'Origin': 'https://evil.example'}).status_code == 403
