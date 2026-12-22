"""B landing page, login boundaries and the pinned Windows download."""
import hashlib
import json

import pytest
from fastapi.testclient import TestClient

from great_agent.app import create_app
from great_agent.config import AppSettings
from great_agent.public_site import VERSIONED_HOME_IMAGES
from great_agent.web_auth import initialize_web_auth
from test_web_auth import ORIGIN, login, write_initial_credentials

NAME = 'GREAT-Assistant-Setup-0.3.0-x64.exe'
EXE = '/downloads/' + NAME
MIRROR = 'https://github.com/Akkagit/GREAT-Assistant-Releases/releases/download/v0.3.0/' + NAME
PAYLOAD = b'MZ-test-installer'
DIGEST = hashlib.sha256(PAYLOAD).hexdigest()


@pytest.fixture
def site(valid_config):
    settings = AppSettings.load(valid_config, {})
    settings.web_auth_enabled = True
    root = settings.project_root
    write_initial_credentials(root)
    initialize_web_auth(root)
    dist = root / 'frontend/dist'
    (dist / 'home').mkdir(parents=True)
    for name in ('index.html', 'home.html', 'home/site.css', 'home/gnss.png', 'home/private.pdf'):
        (dist / name).write_text(name, encoding='utf-8')
    (dist / 'home/release.json').write_text(json.dumps({
        'version': '0.3.0', 'bytes': len(PAYLOAD), 'sha256': DIGEST,
    }), encoding='utf-8')
    (root / 'data/releases').mkdir()
    return settings


def client_for(settings):
    return TestClient(create_app(settings), base_url=ORIGIN, follow_redirects=False)


def test_versioned_home_images_cache_only_public_files(site):
    dist = site.project_root / 'frontend/dist/home'
    for name in VERSIONED_HOME_IMAGES:
        (dist / name).write_bytes(b'image')
    (dist / 'gnss-960-aaaaaaaa.avif').write_bytes(b'private')
    with client_for(site) as client:
        for name, media in VERSIONED_HOME_IMAGES.items():
            path = '/home/' + name
            response = client.get(path)
            assert response.status_code == 200
            assert response.headers['content-type'] == media
            assert response.headers['cache-control'] == 'public, max-age=31536000, immutable'
            cached = client.get(path, headers={'If-None-Match': response.headers['etag']})
            assert cached.status_code == 304
            assert cached.headers['cache-control'] == response.headers['cache-control']
            (dist / name).unlink()
            missing = client.get(path)
            assert missing.status_code == 404
            assert missing.headers['cache-control'] == 'no-store'
        denied = client.get('/home/gnss-960-aaaaaaaa.avif')
        assert denied.status_code == 401
        assert denied.headers['cache-control'] == 'no-store'


def test_home_is_public_but_application_and_unlisted_files_stay_private(site):
    with client_for(site) as client:
        for path in ('/', '/?utm_source=github', '/home/site.css', '/home/gnss.png'):
            response = client.get(path)
            assert response.status_code == 200
            assert response.headers['x-content-type-options'] == 'nosniff'
            assert response.headers['cache-control'] == 'no-store'
            assert client.head(path).status_code == 200
        assert client.get('/').text == 'home.html'
        assert client.get('/', headers={'Host': 'bad.example'}).status_code == 400
        assert client.get(EXE, headers={'Host': 'bad.example'}).status_code == 400
        for path in ('/index.html', '/home/private.pdf', '/home/release.json', '/home.html',
                     '/downloads/private.exe', '/api/v1/experiments', '/api/v1/auth/me'):
            assert client.get(path).status_code == 401
        assert client.post(EXE, headers={'Origin': ORIGIN}).status_code == 401
        assert client.post('/').status_code == 403
        assert login(client).status_code == 200
        assert client.get('/').text == 'home.html'
        assert client.get('/?workspace=research').text == 'index.html'
        assert client.get('/?experiment=old-1').text == 'index.html'
        assert client.get('/login?workspace=knowledge').headers['location'] == '/?workspace=knowledge'


@pytest.mark.parametrize(('incoming', 'target'), [
    ('workspace=knowledge&knowledge_base=kb-1&knowledge_chat=chat_1&next=https://other.test/',
     'workspace=knowledge&knowledge_base=kb-1&knowledge_chat=chat_1'),
    ('workspace=research&research_session=topic-1', 'workspace=research&research_session=topic-1'),
    ('experiment=exp-1&view=run&preview=old', 'experiment=exp-1'),
    ('configuration=new', 'configuration=new'),
    ('admin=usage', 'admin=usage'),
    ('workspace=connectors&request_id=pair-1', 'workspace=connectors&request_id=pair-1'),
    ('workspace=research&connector_code=ABCD-1234', 'workspace=research'),
])
def test_workspace_login_continuation(site, incoming, target):
    with client_for(site) as client:
        response = client.get('/?' + incoming)
        assert response.status_code == 303
        assert response.headers['location'] == '/login?' + target


def test_verified_installer_supports_range_and_plain_checksum(site):
    installer = site.project_root / 'data/releases' / NAME
    installer.write_bytes(PAYLOAD)
    with client_for(site) as client:
        assert client.get(EXE).content == PAYLOAD
        assert client.head(EXE).headers['content-length'] == str(len(PAYLOAD))
        partial = client.get(EXE, headers={'Range': 'bytes=0-1'})
        assert partial.status_code == 206 and partial.content == b'MZ'
        assert NAME in partial.headers['content-disposition']
        assert client.get('/downloads/SHA256SUMS.txt').text == f'{DIGEST}  {NAME}\n'
        installer.write_bytes(b'replaced')
        assert client.get(EXE).headers['location'] == MIRROR


@pytest.mark.parametrize('bad', [None, b'X' * len(PAYLOAD)])
def test_missing_or_unverified_installer_falls_back_to_same_github_release(site, bad):
    if bad:
        (site.project_root / 'data/releases' / NAME).write_bytes(bad)
    with client_for(site) as client:
        response = client.get(EXE)
        assert response.status_code == 307
        assert response.headers['location'] == MIRROR


def test_desktop_updates_verify_signature_pin_installer_and_allow_live_withdrawal(site, monkeypatch):
    from base64 import b64encode
    from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey
    from cryptography.hazmat.primitives.serialization import Encoding, PublicFormat
    from great_agent import public_site

    key = Ed25519PrivateKey.generate()
    pin = key.public_key().public_bytes(Encoding.DER, PublicFormat.SubjectPublicKeyInfo)
    monkeypatch.setattr(public_site, '_UPDATE_KEYS', {'test': b64encode(pin).decode()})
    directory = site.project_root / 'data/releases'
    target = directory / public_site.UPDATE_FILE
    url = '/downloads/' + target.name
    release = dict(version='0.3.0', bytes=len(PAYLOAD), sha256=DIGEST, prerelease=False)
    (site.project_root / 'frontend/dist/home/release.json').write_text(json.dumps(release))

    def signed(**changes):
        info = {**release, 'schema': 1, 'appId': 'com.greatassistant.desktop',
                'arch': 'x64', 'platform': 'win32', 'channel': 'stable', 'notes': [{'area': 'A', 'text': 'B'}],
                'publishedAt': '2026-12-22T00:00:00Z', **changes}
        raw = json.dumps(info).encode()
        return json.dumps(dict(keyId='test', payload=b64encode(raw).decode(),
                               signature=b64encode(key.sign(raw)).decode())).encode()

    good = signed()
    target.write_bytes(good)
    with client_for(site) as client:
        assert client.get(url).status_code == 503
    (directory / NAME).write_bytes(PAYLOAD)
    with client_for(site) as client:
        response = client.get(url)
        assert response.content == good and response.headers['cache-control'] == 'no-store'
        assert response.headers['content-type'] == 'application/json'
        assert client.head(url).status_code == 200 and not client.head(url).content
        assert client.post(url, headers={'Origin': ORIGIN}).status_code == 401
        assert client.get('/home/release.json').status_code == 401
        assert client.get(url + '.bak').status_code == 401
        target.unlink()
        assert client.get(url).status_code == 503
        for data in (b'{}', b'x'*65537, signed(version='0.4.0'), signed(prerelease=True),
                     signed(channel='store'), signed(sha256='a'*64), good.replace(b'test', b'other'),
                     json.dumps({**json.loads(good), 'signature': 'AA=='}).encode()):
            target.write_bytes(data)
            assert client.get(url).status_code == 503
        target.write_bytes(good)
        assert client.get(url).status_code == 200
        (directory / NAME).write_bytes(b'bad')
        assert client.get(url).status_code == 503
