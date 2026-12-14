"""Static transfer optimizations must not cache account or document data."""
import pytest
from fastapi.testclient import TestClient

from great_agent.app import create_app
from great_agent.config import AppSettings
from great_agent.web_auth import initialize_web_auth
from test_web_auth import ORIGIN, login, write_initial_credentials


@pytest.fixture
def delivery(valid_config):
    settings=AppSettings.load(valid_config,{})
    settings.web_auth_enabled=True
    write_initial_credentials(settings.project_root)
    initialize_web_auth(settings.project_root)
    dist=settings.project_root/'frontend/dist'
    (dist/'assets').mkdir(parents=True)
    (dist/'index.html').write_text('<html>app</html>',encoding='utf-8')
    (dist/'assets/app-1234ABcd.js').write_bytes(b'console.log("bundle");\n'*2000)
    (dist/'assets/plain.js').write_text('console.log("plain");',encoding='utf-8')
    (dist/'assets/paper-1234ABcd.pdf').write_bytes(b'%PDF-private')
    with TestClient(create_app(settings),base_url=ORIGIN,follow_redirects=False) as client:
        yield client


def test_hashed_bundle_is_compressed_and_revalidated_without_retransfer(delivery):
    assert login(delivery).status_code==200
    path='/assets/app-1234ABcd.js'
    response=delivery.get(path,headers={'Accept-Encoding':'gzip'})
    assert response.status_code==200
    assert response.headers.get('Content-Encoding')=='gzip'
    assert 'Accept-Encoding' in response.headers['Vary']
    assert response.headers['Cache-Control']=='private, max-age=31536000, immutable'
    assert response.content==b'console.log("bundle");\n'*2000
    assert int(response.headers['Content-Length'])<len(response.content)//2
    cached=delivery.get(path,headers={'If-None-Match':response.headers['ETag'],'Accept-Encoding':'gzip'})
    assert cached.status_code==304 and not cached.content
    assert cached.headers['Cache-Control']==response.headers['Cache-Control']


def test_static_cache_does_not_cover_html_api_or_documents(delivery):
    assert login(delivery).status_code==200
    for path in ['/','/login','/api/v1/auth/me','/assets/plain.js','/assets/paper-1234ABcd.pdf','/assets/missing-1234ABcd.js']:
        response=delivery.get(path)
        assert response.headers['Cache-Control']=='no-store',path


def test_static_requests_still_check_auth_and_support_identity_and_range(delivery):
    path='/assets/app-1234ABcd.js'
    assert delivery.get(path).status_code==401
    assert login(delivery).status_code==200
    response=delivery.get(path,headers={'Accept-Encoding':'identity'})
    assert response.status_code==200 and 'Content-Encoding' not in response.headers
    partial=delivery.get(path,headers={'Range':'bytes=0-9','Accept-Encoding':'identity'})
    assert partial.status_code==206 and len(partial.content)==10
    assert partial.headers['Content-Range'].startswith('bytes 0-9/')
    delivery.cookies.clear()
    denied=delivery.get(path,headers={'If-None-Match':response.headers['ETag']})
    assert denied.status_code==401 and denied.headers['Cache-Control']=='no-store'
