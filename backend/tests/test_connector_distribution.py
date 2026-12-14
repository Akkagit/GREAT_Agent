"""Synthetic signed-release tests; no executable or real user library is read."""
import base64
import hashlib
import json
from types import SimpleNamespace

from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey
from fastapi import FastAPI
from fastapi.testclient import TestClient
import pytest

from great_agent.api import connector_distribution as distribution
from great_agent.api.connectors import device, repository
from great_agent.api.skills import identity
from great_agent.connectors.releases import installer_artifact


def canonical(value):
    return json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(',', ':'), allow_nan=False).encode()


@pytest.fixture
def release(tmp_path):
    directory = tmp_path / 'data/distributions/great-connector'
    directory.mkdir(parents=True)
    private = Ed25519PrivateKey.generate()
    keys = {'production': base64.b64encode(private.public_key().public_bytes_raw()).decode()}
    contents = b'MZsynthetic account-independent installer; no authorization data'
    manifest = {'kind': 'installer', 'filename': 'GREAT-Connector-Setup.exe', 'platform': 'windows-x64',
                'version': '0.1.0', 'sha256': hashlib.sha256(contents).hexdigest(), 'size_bytes': len(contents),
                'authenticode_verified': True, 'publisher_thumbprint': 'a' * 40}
    envelope = {'manifest': manifest, 'key_id': 'production',
                'signature': base64.b64encode(private.sign(canonical(manifest))).decode()}
    artifact = directory / manifest['filename']
    artifact.write_bytes(contents)
    manifest_file = directory / 'installer-manifest.json'
    manifest_file.write_text(json.dumps(envelope), encoding='utf-8')
    (tmp_path / 'config').mkdir()
    trust = tmp_path / 'config/connector-release-keys.json'
    trust.write_text(json.dumps(keys), encoding='utf-8')
    return SimpleNamespace(root=tmp_path, directory=directory, contents=contents, artifact=artifact,
                           manifest=manifest, envelope=envelope, manifest_file=manifest_file,
                           private=private, keys=keys, trust=trust)


def client_for(root):
    app = FastAPI()
    app.state.settings = SimpleNamespace(project_root=root)
    app.include_router(distribution.router)
    app.include_router(distribution.device_router)
    app.dependency_overrides[identity] = lambda: SimpleNamespace(key='alice')
    app.dependency_overrides[device] = lambda: {'device_id': 'device-a', 'owner': 'alice'}
    return TestClient(app)


def test_valid_release_returns_exact_verified_bytes(release):
    value = installer_artifact(release.directory, public_keys=release.keys)
    assert value['contents'] == release.contents
    assert value['envelope'] == release.envelope
    assert value['manifest'] == release.manifest
    with client_for(release.root) as client:
        response = client.get('/api/v1/connectors/client/windows/status')
        assert response.json()['available'] is True
        assert response.json()['trust_profile'] == 'authenticode'
        assert response.json()['authenticode_verified'] is True
        assert response.json()['sha256'] == release.manifest['sha256']
        assert response.headers['cache-control'] == 'no-store'
        download = client.get('/api/v1/connectors/client/windows')
        assert download.content == release.contents
        assert download.headers['content-disposition'] == 'attachment; filename="GREAT-Connector-Setup.exe"'


DOWNLOAD_ROUTES = ['/api/v1/connectors/client/windows', '/api/v1/connectors/device/updates/windows/package']


@pytest.mark.parametrize('route', DOWNLOAD_ROUTES)
def test_interrupted_download_resumes_the_same_verified_release(release, route):
    with client_for(release.root) as client:
        head = client.head(route)
        assert head.status_code == 200 and head.content == b''
        assert int(head.headers['content-length']) == len(release.contents)
        assert head.headers['accept-ranges'] == 'bytes'
        etag = head.headers['etag']
        assert etag == '"' + release.manifest['sha256'] + '"'
        first = client.get(route, headers={'Range': 'bytes=0-11', 'If-Range': etag})
        rest = client.get(route, headers={'Range': 'bytes=12-', 'If-Range': etag})
        assert first.status_code == rest.status_code == 206
        assert first.headers['content-range'] == f'bytes 0-11/{len(release.contents)}'
        assert int(first.headers['content-length']) == 12
        assert first.headers['etag'] == rest.headers['etag'] == etag
        assert first.headers['cache-control'] == rest.headers['cache-control'] == 'no-store'
        assert first.content + rest.content == release.contents


@pytest.mark.parametrize('range_header, expected', [
    ('bytes=-9', slice(-9, None)), ('bytes=-999', slice(None)),
    ('bytes=4-999', slice(4, None)), ('bytes=0-0', slice(0, 1)),
])
def test_range_suffix_and_clipped_end(release, range_header, expected):
    with client_for(release.root) as client:
        response = client.get(DOWNLOAD_ROUTES[0], headers={'Range': range_header})
        assert response.status_code == 206 and response.content == release.contents[expected]
        assert int(response.headers['content-length']) == len(response.content)


@pytest.mark.parametrize('route', DOWNLOAD_ROUTES)
@pytest.mark.parametrize('range_header', ['bytes=999-', 'bytes=-0', 'bytes=9-4'])
def test_unsatisfiable_range_does_not_resend_the_installer(release, route, range_header):
    with client_for(release.root) as client:
        response = client.get(route, headers={'Range': range_header})
        assert response.status_code == 416 and response.content == b''
        assert response.headers['content-range'] == f'bytes */{len(release.contents)}'


@pytest.mark.parametrize('validator', ['"old-release"', 'W/"weak-validator"', 'Wed, 21 Oct 2015 07:28:00 GMT'])
def test_if_range_mismatch_restarts_instead_of_mixing_release_bytes(release, validator):
    with client_for(release.root) as client:
        response = client.get(DOWNLOAD_ROUTES[0], headers={'Range': 'bytes=12-', 'If-Range': validator})
        assert response.status_code == 200 and response.content == release.contents
        assert 'content-range' not in response.headers


@pytest.mark.parametrize('range_header', ['items=0-4', 'bytes=0-1,4-5', 'bytes=-', 'bytes=x-y', 'bytes=' + '9' * 200 + '-'])
def test_unsupported_range_is_ignored_safely(release, range_header):
    with client_for(release.root) as client:
        response = client.get(DOWNLOAD_ROUTES[0], headers={'Range': range_header})
        assert response.status_code == 200 and response.content == release.contents


def test_head_ignores_range_and_download_never_reopens_unverified_file(release, monkeypatch):
    original = distribution.artifact
    def swap_after_verification(request):
        value = original(request)
        release.artifact.write_bytes(b'MZunverified replacement')
        return value
    with client_for(release.root) as client:
        head = client.head(DOWNLOAD_ROUTES[0], headers={'Range': 'bytes=2-7'})
        assert head.status_code == 200 and head.content == b''
        assert int(head.headers['content-length']) == len(release.contents)
        monkeypatch.setattr(distribution, 'artifact', swap_after_verification)
        part = client.get(DOWNLOAD_ROUTES[0], headers={'Range': 'bytes=2-7'})
        assert part.status_code == 206 and part.content == release.contents[2:8]


@pytest.mark.parametrize('method', ['GET', 'HEAD'])
@pytest.mark.parametrize('route, authority', [(DOWNLOAD_ROUTES[0], identity), (DOWNLOAD_ROUTES[1], device)])
def test_resume_and_metadata_still_require_the_route_authority(release, method, route, authority):
    from fastapi import HTTPException
    def unauthorized():
        raise HTTPException(401, 'Authentication required')
    with client_for(release.root) as client:
        client.app.dependency_overrides[authority] = unauthorized
        response = client.request(method, route, headers={'Range': 'bytes=0-5'})
        assert response.status_code == 401 and 'content-range' not in response.headers


def write_signed(release, manifest):
    envelope = {'manifest': manifest, 'key_id': 'production',
                'signature': base64.b64encode(release.private.sign(canonical(manifest))).decode()}
    release.manifest_file.write_text(json.dumps(envelope), encoding='utf-8')
    return envelope


@pytest.mark.parametrize('publisher_field', ['missing', 'null'])
def test_explicit_project_key_release_is_published_with_honest_publisher_status(release, publisher_field):
    manifest = {**release.manifest, 'trust_profile': 'project-key', 'authenticode_verified': False}
    if publisher_field == 'missing':
        manifest.pop('publisher_thumbprint')
    else:
        manifest['publisher_thumbprint'] = None
    envelope = write_signed(release, manifest)
    value = installer_artifact(release.directory, public_keys=release.keys)
    assert value['trust_profile'] == 'project-key' and value['contents'] == release.contents
    assert value['envelope'] == envelope  # Never normalize fields in a signed payload.
    with client_for(release.root) as client:
        status = client.get('/api/v1/connectors/client/windows/status').json()
        assert status['available'] is True and status['trust_profile'] == 'project-key'
        assert status['authenticode_verified'] is False and status['sha256'] == manifest['sha256']
        assert 'Windows 发布者身份未验证' in status['publisher_notice']
        assert client.get('/api/v1/connectors/client/windows').content == release.contents
        assert client.get('/api/v1/connectors/device/updates/windows/package').content == release.contents
        assert client.get('/api/v1/connectors/device/updates/windows/manifest').json() == envelope


def test_explicit_authenticode_profile_remains_compatible(release):
    manifest = {**release.manifest, 'trust_profile': 'authenticode', 'built_at': '2026-12-09T11:22:33+00:00'}
    envelope = write_signed(release, manifest)
    value = installer_artifact(release.directory, public_keys=release.keys)
    assert value['trust_profile'] == 'authenticode' and value['envelope'] == envelope


@pytest.mark.parametrize('fields', [
    {'trust_profile': 'project-key', 'authenticode_verified': True, 'publisher_thumbprint': None},
    {'trust_profile': 'project-key', 'authenticode_verified': False, 'publisher_thumbprint': 'a' * 40},
    {'trust_profile': 'project-key', 'authenticode_verified': False, 'publisher_thumbprint': ''},
    {'trust_profile': 'project-key', 'authenticode_verified': 0, 'publisher_thumbprint': None},
    {'trust_profile': 'project-key', 'authenticode_verified': 'false', 'publisher_thumbprint': None},
    {'trust_profile': 'authenticode', 'authenticode_verified': False, 'publisher_thumbprint': None},
    {'trust_profile': 'authenticode', 'authenticode_verified': 1},
    {'trust_profile': None}, {'trust_profile': []}, {'trust_profile': 'unsigned'},
    {'trust_profile': 'PROJECT-KEY'}, {'extra_unreviewed_field': True},
    {'built_at': None}, {'built_at': []}, {'built_at': '2026-12-09T11:22:33'},
])
def test_signed_ambiguous_or_misleading_trust_profiles_fail_closed(release, fields):
    write_signed(release, {**release.manifest, **fields})
    assert installer_artifact(release.directory, public_keys=release.keys) is None
    with client_for(release.root) as client:
        status = client.get('/api/v1/connectors/client/windows/status').json()
        assert status['available'] is False and 'publisher_notice' not in status
        assert client.get('/api/v1/connectors/client/windows').status_code == 503
        assert client.get('/api/v1/connectors/device/updates/windows/manifest').status_code == 503


@pytest.mark.parametrize('failure', ['empty_keyring', 'wrong_key', 'unsigned_profile_change', 'changed_binary'])
def test_project_key_release_still_requires_pinned_signature_and_matching_bytes(release, failure):
    manifest = {**release.manifest, 'trust_profile': 'project-key',
                'authenticode_verified': False, 'publisher_thumbprint': None}
    envelope = write_signed(release, manifest)
    keys = release.keys
    if failure == 'empty_keyring':
        keys = {}
    elif failure == 'wrong_key':
        keys = {'production': base64.b64encode(Ed25519PrivateKey.generate().public_key().public_bytes_raw()).decode()}
    elif failure == 'unsigned_profile_change':
        # Even otherwise-valid metadata cannot be changed without re-signing.
        envelope['manifest'].update(trust_profile='authenticode', authenticode_verified=True,
                                    publisher_thumbprint='a' * 40)
        release.manifest_file.write_text(json.dumps(envelope), encoding='utf-8')
    else:
        release.artifact.write_bytes(b'MZ' + b'x' * (len(release.contents) - 2))
    assert installer_artifact(release.directory, public_keys=keys) is None


@pytest.mark.parametrize('change', ['payload', 'manifest', 'signature', 'publisher', 'missing', 'missing_trust'])
def test_tampered_or_unpublished_release_is_unavailable(release, change):
    if change == 'payload':
        release.artifact.write_bytes(b'MZ' + b'x' * (len(release.contents) - 2))
    elif change == 'missing':
        release.artifact.unlink()
    elif change == 'missing_trust':
        release.trust.unlink()
    else:
        value = release.envelope
        if change == 'manifest':
            value['manifest']['version'] = '9.9.9'
        elif change == 'signature':
            value['signature'] = base64.b64encode(b'x' * 64).decode()
        else:
            value['manifest']['authenticode_verified'] = False
            value['signature'] = base64.b64encode(release.private.sign(canonical(value['manifest']))).decode()
        release.manifest_file.write_text(json.dumps(value), encoding='utf-8')
    with client_for(release.root) as client:
        assert client.get('/api/v1/connectors/client/windows/status').json()['available'] is False
        failed = client.get('/api/v1/connectors/client/windows')
        assert failed.status_code == 503
        assert failed.json()['detail']['code'] == 'INSTALLER_UNAVAILABLE'
        assert failed.headers['cache-control'] == 'no-store'


def test_colocated_key_file_cannot_introduce_a_new_publisher(release):
    attacker = Ed25519PrivateKey.generate()
    (release.directory / 'release-keys.json').write_text(json.dumps({
        'production': base64.b64encode(attacker.public_key().public_bytes_raw()).decode(),
    }), encoding='utf-8')
    release.envelope['signature'] = base64.b64encode(attacker.sign(canonical(release.manifest))).decode()
    release.manifest_file.write_text(json.dumps(release.envelope), encoding='utf-8')
    with client_for(release.root) as client:
        assert client.get('/api/v1/connectors/client/windows/status').json()['available'] is False


def test_download_uses_verified_bytes_even_if_distribution_changes_after_check(release, monkeypatch):
    original = distribution.artifact
    def swap_after_verification(request):
        value = original(request)
        release.artifact.write_bytes(b'MZunverified replacement')
        release.manifest_file.write_text('{}', encoding='utf-8')
        return value
    monkeypatch.setattr(distribution, 'artifact', swap_after_verification)
    with client_for(release.root) as client:
        assert client.get('/api/v1/connectors/client/windows').content == release.contents


def test_device_manifest_uses_the_already_verified_envelope(release, monkeypatch):
    original = distribution.artifact
    def swap_after_verification(request):
        value = original(request)
        release.manifest_file.write_text('{"unverified":true}', encoding='utf-8')
        return value
    monkeypatch.setattr(distribution, 'artifact', swap_after_verification)
    with client_for(release.root) as client:
        assert client.get('/api/v1/connectors/device/updates/windows/manifest').json() == release.envelope


def test_browser_and_device_downloads_are_the_same_account_independent_installer(release):
    with client_for(release.root) as client:
        first = client.get('/api/v1/connectors/client/windows?pairing_id=not-used&code=not-embedded')
        client.app.dependency_overrides[identity] = lambda: SimpleNamespace(key='bob')
        second = client.get('/api/v1/connectors/client/windows')
        device_response = client.get('/api/v1/connectors/device/updates/windows/package')
        assert first.content == second.content == device_response.content == release.contents
        assert b'not-embedded' not in first.content and b'not-used' not in first.content
        assert first.content[:2] == b'MZ'


def test_browser_cookie_does_not_authorize_device_update_route(release):
    with client_for(release.root) as client:
        client.app.dependency_overrides.pop(device)
        client.app.dependency_overrides[repository] = lambda: SimpleNamespace()
        client.cookies.set('great_session', 'browser-cookie')
        response = client.get('/api/v1/connectors/device/updates/windows/package')
        assert response.status_code == 401


def test_empty_keyring_cannot_publish_even_an_otherwise_valid_release(release):
    assert installer_artifact(release.directory, public_keys={}) is None


@pytest.mark.parametrize('change', [
    'null_manifest', 'array_manifest', 'string_manifest', 'number_manifest',
    'missing_kind', 'missing_filename', 'missing_platform', 'missing_version',
    'missing_sha256', 'missing_size_bytes', 'missing_authenticode_verified', 'missing_publisher_thumbprint',
    'empty_version', 'non_string_version', 'invalid_version', 'oversized_version',
    'float_size', 'boolean_size', 'non_string_sha256', 'invalid_sha256', 'invalid_publisher',
])
def test_signed_malformed_manifest_fails_closed_on_every_distribution_route(release, change):
    manifest = dict(release.manifest)
    malformed = {'null_manifest': None, 'array_manifest': [], 'string_manifest': 'installer', 'number_manifest': 42}
    if change in malformed:
        manifest = malformed[change]
    elif change.startswith('missing_'):
        manifest.pop(change.removeprefix('missing_'))
    else:
        field, value = {
            'empty_version': ('version', ''),
            'non_string_version': ('version', [0, 1, 0]),
            'invalid_version': ('version', '0.1.0-preview'),
            'oversized_version': ('version', '1' * 100 + '.0.0'),
            'float_size': ('size_bytes', float(len(release.contents))),
            'boolean_size': ('size_bytes', True),
            'non_string_sha256': ('sha256', None),
            'invalid_sha256': ('sha256', 'not-a-digest'),
            'invalid_publisher': ('publisher_thumbprint', ''),
        }[change]
        manifest[field] = value
    envelope = {'manifest': manifest, 'key_id': 'production',
                'signature': base64.b64encode(release.private.sign(canonical(manifest))).decode()}
    release.manifest_file.write_text(json.dumps(envelope), encoding='utf-8')

    # The signature is authentic: trust alone must not admit unusable metadata.
    assert installer_artifact(release.directory, public_keys=release.keys) is None
    with client_for(release.root) as client:
        status = client.get('/api/v1/connectors/client/windows/status')
        assert status.status_code == 200 and status.json()['available'] is False
        for route, error in (
            ('/api/v1/connectors/client/windows', 'INSTALLER_UNAVAILABLE'),
            ('/api/v1/connectors/device/updates/windows/manifest', 'UPDATE_UNAVAILABLE'),
            ('/api/v1/connectors/device/updates/windows/package', 'INSTALLER_UNAVAILABLE'),
        ):
            response = client.get(route)
            assert response.status_code == 503
            assert response.json()['detail']['code'] == error
            assert response.headers['cache-control'] == 'no-store'

