"""Exercise private uploads and administrator publication with real login cookies."""

from fastapi.testclient import TestClient

from great_agent.cli import build_app
from great_agent.config import AppSettings
from great_agent.web_auth import initialize_web_auth

from test_knowledge_api import wait_job
from test_web_auth import ORIGIN, PASSWORD, login, write_initial_credentials


def test_private_uploads_and_published_shared_originals_with_authenticated_accounts(tmp_path):
    database = tmp_path / 'test-instance' / 'app.db'
    settings = AppSettings.model_validate({
        'project_root': str(tmp_path),
        'run_root': str(tmp_path / 'runs'),
        'database_path': str(database),
        'web_auth_enabled': True,
        'conversation': {'enabled': False},
        'model': {'name': 'test-only', 'base_url': 'https://example.invalid'},
        'knowledge': {'poll_interval_seconds': 0.02, 'parser_timeout_seconds': 20},
        'pppflt': {
            'executable': str(tmp_path / 'unused.exe'),
            'template_path': str(tmp_path / 'unused.xml'),
            'observation_root': str(tmp_path / 'obs'),
            'product_root': str(tmp_path / 'products'),
        },
    })
    write_initial_credentials(tmp_path)
    initialize_web_auth(tmp_path, database_path=database.with_name('web_auth.db'))
    app = build_app(settings)
    member_password = 'member-fixture-password!'
    headers = {'Origin': ORIGIN}
    with TestClient(app, base_url=ORIGIN, headers=headers, follow_redirects=False) as admin:
        # Only one client starts the lifespan and its ingestion worker.
        member = TestClient(app, base_url=ORIGIN, headers=headers, follow_redirects=False)
        try:
            assert login(admin).status_code == 200
            from great_agent.web_auth import AuthStore, COOKIE
            auth_store = AuthStore(tmp_path, database_path=database.with_name("web_auth.db"))
            auth_store.create_user(admin.cookies.get(COOKIE), "member", member_password, PASSWORD)
            assert login(member, 'member', member_password).status_code == 200
            assert member.get('/api/v1/auth/users').status_code == 403
            assert member.get('/api/v1/auth/me').json()['role'] == 'member'

            response = admin.post('/api/v1/knowledge/bases', json={
                'name': 'Shared research', 'visibility': 'shared',
            })
            assert response.is_success, response.text
            shared_url = f"/api/v1/knowledge/bases/{response.json()['id']}"
            documents_url = shared_url + '/documents'
            source = b'# Clock\n\nSatellite clock corrections.'
            response = admin.post(documents_url, params={'filename': 'clock.md'}, content=source)
            assert response.status_code == 202, response.text
            upload = response.json()
            job = wait_job(admin, upload['job']['id'])
            assert job['status'] == 'completed', job
            original_url = f"/api/v1/knowledge/documents/{upload['document']['id']}/original"
            # A fully processed shared draft is still private to its administrators.
            assert member.get(original_url).status_code == 404
            published = admin.post(shared_url + '/publish', json={})
            assert published.status_code == 200, published.text
            for client in (admin, member):
                response = client.get(documents_url)
                assert response.status_code == 200, response.text
                assert [item['id'] for item in response.json()['items']] == [upload['document']['id']]
                original = client.get(original_url)
                assert original.status_code == 200, original.text
                assert original.content == source
            assert member.post(documents_url, params={'filename': 'orbit.md'},
                               content=b'# Orbit\n\nSatellite orbit corrections.').status_code == 403

            # Creating a personal library no longer publishes its original to other accounts.
            response = member.post('/api/v1/knowledge/bases', json={'name': 'My research'})
            assert response.status_code == 201, response.text
            assert response.json()['visibility'] == 'private'
            private_url = f"/api/v1/knowledge/bases/{response.json()['id']}/documents"
            response = member.post(private_url, params={'filename': 'orbit.md'},
                                   content=b'# Orbit\n\nSatellite orbit corrections.')
            assert response.status_code == 202, response.text
            private_upload = response.json()
            assert wait_job(member, private_upload['job']['id'])['status'] == 'completed'
            private_original = f"/api/v1/knowledge/documents/{private_upload['document']['id']}/original"
            assert member.get(private_original).status_code == 200
            assert admin.get(private_original).status_code == 404
            assert admin.get(private_url).status_code == 404
        finally:
            member.close()
