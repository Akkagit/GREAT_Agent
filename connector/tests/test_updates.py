import base64
import hashlib
import json
import os
from pathlib import Path
import zipfile
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey
from cryptography.hazmat.primitives.serialization import Encoding, PublicFormat
import pytest
from great_connector.updates import UpdateManager, UpdateError, canonical, verify_manifest


def release(tmp_path, *, name='service.exe', version='1.0.0'):
    archive = tmp_path / (version + '.zip')
    content = b'test executable placeholder'
    with zipfile.ZipFile(archive, 'w') as package:
        package.writestr(name, content)
    manifest = {'kind': 'service', 'filename': archive.name, 'platform': 'windows-x64', 'version': version,
                'sha256': hashlib.sha256(archive.read_bytes()).hexdigest(), 'size_bytes': archive.stat().st_size,
                'entry': name, 'files': [{'path': name, 'size_bytes': len(content), 'sha256': hashlib.sha256(content).hexdigest()}]}
    key = Ed25519PrivateKey.generate()
    keys = {'test': base64.b64encode(key.public_key().public_bytes(Encoding.Raw, PublicFormat.Raw)).decode()}
    envelope = {'manifest': manifest, 'key_id': 'test', 'signature': base64.b64encode(key.sign(canonical(manifest))).decode()}
    return archive, keys, envelope


def test_signed_release_activation_and_failed_next_version_keep_old_pointer(tmp_path):
    archive, keys, envelope = release(tmp_path)
    manager = UpdateManager(tmp_path / 'versions', keys)
    prepared, payload = manager.prepare(archive, envelope)
    target = manager.activate(prepared, payload, lambda entry: entry.is_file())
    assert target.name == '1.0.0'
    assert json.loads((manager.root / 'current.json').read_text())['version'] == '1.0.0'
    archive2, keys2, envelope2 = release(tmp_path, version='1.1.0')
    manager.public_keys = keys2
    prepared, payload = manager.prepare(archive2, envelope2)
    with pytest.raises(UpdateError, match='health'):
        manager.activate(prepared, payload, lambda entry: False)
    assert json.loads((manager.root / 'current.json').read_text())['version'] == '1.0.0'


def test_unknown_signing_key_and_tampered_digest_are_rejected(tmp_path):
    archive, keys, envelope = release(tmp_path)
    with pytest.raises(UpdateError, match='signature'):
        verify_manifest(envelope, {})
    archive.write_bytes(archive.read_bytes() + b'tampered')
    with pytest.raises(UpdateError, match='digest'):
        UpdateManager(tmp_path / 'versions', keys).prepare(archive, envelope)


@pytest.mark.parametrize('name', ['../escape.exe', '/escape.exe', 'C:/escape.exe', 'dir\\escape.exe'])
def test_signed_archive_still_cannot_escape_package_directory(tmp_path, name):
    archive, keys, envelope = release(tmp_path, name=name)
    with pytest.raises(UpdateError):
        UpdateManager(tmp_path / 'versions', keys).prepare(archive, envelope)
    assert not (tmp_path / 'escape.exe').exists()


async def test_installer_download_uses_fixed_device_route_and_verifies_all_bytes(tmp_path):
    import httpx
    from great_connector.api import DeviceAPI
    from great_connector.updates import download_installer
    data = b'MZ' + b'installer fixture'
    key = Ed25519PrivateKey.generate()
    keys = {'test': base64.b64encode(key.public_key().public_bytes(Encoding.Raw, PublicFormat.Raw)).decode()}
    manifest = {'kind': 'installer', 'filename': 'GREAT-Connector-Setup.exe', 'platform': 'windows-x64',
                'version': '1.0.0', 'size_bytes': len(data), 'sha256': hashlib.sha256(data).hexdigest(),
                'authenticode_verified': True, 'publisher_thumbprint': 'a' * 40}
    envelope = {'manifest': manifest, 'key_id': 'test', 'signature': base64.b64encode(key.sign(canonical(manifest))).decode()}
    calls, verified = [], []
    def handler(request):
        calls.append(request.url.path)
        assert request.headers['Authorization'] == 'Bearer device-token'
        if request.url.path.endswith('/manifest'):
            return httpx.Response(200, json=envelope)
        assert request.url.path.endswith('/updates/windows/package')
        return httpx.Response(200, content=data)
    api = DeviceAPI(token='device-token', transport=httpx.MockTransport(handler))
    try:
        result = await download_installer(api, tmp_path, keys, check_signature=lambda path: verified.append(path))
        assert Path(result['path']).name == 'GREAT-Connector-Setup.exe'
        assert Path(result['path']).is_relative_to(tmp_path)
        assert Path(result['path']).read_bytes() == data
        assert verified == [Path(result['path'])]
        assert len(calls) == 2
    finally:
        await api.close()


def test_windows_rejects_unsigned_installer_without_executing(tmp_path):
    import os
    from great_connector.updates import verify_authenticode
    if os.name != 'nt':
        pytest.skip('Windows trust API')
    path = tmp_path / 'unsigned.exe'
    path.write_bytes(b'MZnot a signed PE')
    with pytest.raises(UpdateError, match='publisher signature'):
        verify_authenticode(path)


def installer_fixture(**changes):
    data = b'MZ signed project release fixture'
    key = Ed25519PrivateKey.generate()
    keys = {'fixture-release': base64.b64encode(key.public_key().public_bytes_raw()).decode()}
    manifest = {'kind': 'installer', 'filename': 'GREAT-Connector-Setup.exe', 'platform': 'windows-x64',
                'version': '1.0.0', 'size_bytes': len(data), 'sha256': hashlib.sha256(data).hexdigest(),
                'trust_profile': 'project-key', 'authenticode_verified': False}
    manifest.update(changes)
    if manifest.get('trust_profile') == 'legacy':
        manifest.pop('trust_profile')
    envelope = {'manifest': manifest, 'key_id': 'fixture-release',
                'signature': base64.b64encode(key.sign(canonical(manifest))).decode()}
    return data, keys, envelope


async def download_fixture(tmp_path, keys, envelope, data, **kwargs):
    import httpx
    from great_connector.api import DeviceAPI
    from great_connector.updates import download_installer
    def handler(request):
        if request.url.path.endswith('/manifest'):
            return httpx.Response(200, json=envelope)
        assert request.url.path.endswith('/updates/windows/package')
        return httpx.Response(200, content=data)
    api = DeviceAPI(token='fixture-token', transport=httpx.MockTransport(handler))
    try:
        return await download_installer(api, tmp_path, keys, **kwargs)
    finally:
        await api.close()


@pytest.mark.parametrize('profile', ['project-key', 'authenticode', 'legacy'])
async def test_signed_profile_controls_both_download_and_launch_validation(tmp_path, monkeypatch, profile):
    from great_connector import updates
    trusted = profile != 'project-key'
    data, keys, envelope = installer_fixture(trust_profile=profile, authenticode_verified=trusted,
        publisher_thumbprint='a' * 40 if trusted else None)
    checks, launches = [], []
    prepared = await download_fixture(tmp_path, keys, envelope, data,
        check_signature=lambda path: checks.append(('download', path)))
    monkeypatch.setattr(updates, 'verify_authenticode', lambda path: checks.append(('launch', path)))
    monkeypatch.setattr(updates, '_launch_windows_installer', lambda path: launches.append(path))
    updates.launch_installer(prepared, keys)
    path = Path(prepared['path'])
    assert launches == [path]
    assert checks == ([('download', path), ('launch', path)] if trusted else [])
    if os.name == 'nt':
        assert 'ZoneId=3' in Path(str(path) + ':Zone.Identifier').read_text()


@pytest.mark.parametrize('changes', [
    {'trust_profile': 'legacy'},  # A false flag alone never enables project trust.
    {'trust_profile': 'authenticode'},
    {'trust_profile': 'trusted-authenticode'},
    {'trust_profile': None},
    {'authenticode_verified': True},
    {'authenticode_verified': 0},
    {'publisher_thumbprint': ''},
    {'publisher_thumbprint': 'a' * 40},
    {'filename': '../../other.exe'},
    {'sha256': 'not-a-sha256'},
    {'size_bytes': True},
    {'size_bytes': 300 * 1024 * 1024 + 1},
    {'built_at': '2026-12-09T10:00:00'},
    {'package_url': 'https://untrusted.invalid/installer.exe'},
])
def test_signed_but_inconsistent_installer_trust_metadata_is_rejected(changes):
    _, keys, envelope = installer_fixture(**changes)
    with pytest.raises(UpdateError, match='manifest'):
        verify_manifest(envelope, keys)


def test_network_cannot_change_signed_trust_profile_or_supply_its_own_release_key():
    _, keys, envelope = installer_fixture(trust_profile='authenticode',
        authenticode_verified=True, publisher_thumbprint='a' * 40)
    envelope['manifest'].update(trust_profile='project-key', authenticode_verified=False, publisher_thumbprint=None)
    with pytest.raises(UpdateError, match='signature'):
        verify_manifest(envelope, keys)
    _, _, substituted = installer_fixture()
    substituted['public_keys'] = {'fixture-release': 'untrusted network key'}
    with pytest.raises(UpdateError, match='signature'):
        verify_manifest(substituted, keys)


async def test_project_key_download_rejects_changed_file_bytes(tmp_path):
    data, keys, envelope = installer_fixture()
    with pytest.raises(UpdateError, match='signed manifest'):
        await download_fixture(tmp_path, keys, envelope, data[:-1] + b'X',
            check_signature=lambda path: pytest.fail('Project trust must not claim Windows verification'))
    assert not list(tmp_path.rglob('*.exe'))


@pytest.mark.parametrize('tamper', ['file', 'saved_manifest', 'prepared_manifest', 'pinned_key'])
async def test_installer_launch_reverifies_saved_signature_and_bytes(tmp_path, monkeypatch, tamper):
    from great_connector import updates
    data, keys, envelope = installer_fixture()
    prepared = await download_fixture(tmp_path, keys, envelope, data)
    path = Path(prepared['path'])
    monkeypatch.setattr(updates, '_launch_windows_installer', lambda path: pytest.fail('Tampered package launched'))
    if tamper == 'file':
        path.write_bytes(data[:-1] + b'X')
    elif tamper == 'saved_manifest':
        envelope['manifest']['version'] = '9.0.0'
        (path.parent / 'verified-release.json').write_text(json.dumps(envelope))
    elif tamper == 'prepared_manifest':
        prepared['manifest']['trust_profile'] = 'authenticode'
    else:
        keys = {}
    with pytest.raises(UpdateError):
        updates.launch_installer(prepared, keys)


@pytest.mark.skipif(os.name != 'nt', reason='Windows shell error contract')
async def test_windows_launch_refusal_does_not_execute_fallback_or_remove_current_files(tmp_path, monkeypatch):
    from great_connector import updates
    data, keys, envelope = installer_fixture()
    prepared = await download_fixture(tmp_path, keys, envelope, data)
    shell_calls = []
    def refuse(path):
        shell_calls.append(path)
        return 5  # SE_ERR_ACCESSDENIED, including a Windows policy refusal.
    monkeypatch.setattr(updates, '_shell_execute', refuse)
    with pytest.raises(UpdateError, match='current connector is retained'):
        updates.launch_installer(prepared, keys)
    assert shell_calls == [Path(prepared['path'])]
    assert Path(prepared['path']).read_bytes() == data


@pytest.mark.skipif(os.name != 'nt', reason='Windows Internet-zone metadata')
def test_download_origin_marker_never_reduces_restricted_zone(tmp_path):
    from great_connector.updates import _mark_download_origin
    path = tmp_path / 'fixture.exe'
    path.write_bytes(b'MZnot executable')
    marker = Path(str(path) + ':Zone.Identifier')
    marker.write_text('[ZoneTransfer]\nZoneId=4\n')
    _mark_download_origin(path)
    assert 'ZoneId=4' in marker.read_text()


def test_project_update_confirmation_does_not_claim_windows_publisher_verification():
    from great_connector.ui import update_confirmation
    _, _, envelope = installer_fixture()
    text = update_confirmation(envelope['manifest'])
    assert 'Windows 发布者身份未经验证' in text
    assert '系统提示需要你确认' in text
    _, _, trusted = installer_fixture(trust_profile='legacy', authenticode_verified=True,
        publisher_thumbprint='a' * 40)
    assert 'Windows 发布者校验' in update_confirmation(trusted['manifest'])


@pytest.mark.skipif(os.name != 'nt', reason='Windows shell API adapter')
def test_shell_launch_uses_only_fixed_arguments_and_preserves_normal_windows_prompts(tmp_path, monkeypatch):
    import ctypes
    import pythoncom
    from types import SimpleNamespace
    from great_connector.updates import _shell_execute
    path = tmp_path / 'GREAT-Connector-Setup.exe'
    calls, apartment = [], []
    class FakeShellExecute:
        def __call__(self, *args):
            calls.append(args)
            return 33
    def fake_library(name, **kwargs):
        assert name == 'shell32'
        return SimpleNamespace(ShellExecuteW=FakeShellExecute())
    monkeypatch.setattr(ctypes, 'WinDLL', fake_library)
    monkeypatch.setattr(pythoncom, 'CoInitialize', lambda: apartment.append('initialize'))
    monkeypatch.setattr(pythoncom, 'CoUninitialize', lambda: apartment.append('uninitialize'))
    assert _shell_execute(path) == 33
    assert calls == [(None, 'open', str(path), '/NORESTART /RESTARTCONNECTOR=1', str(path.parent), 1)]
    assert apartment == ['initialize', 'uninitialize']


async def test_origin_marker_failure_refuses_download_without_leaving_executable(tmp_path, monkeypatch):
    from great_connector import updates
    data, keys, envelope = installer_fixture()
    def refuse(path):
        raise UpdateError('Windows download origin protection could not be preserved.')
    monkeypatch.setattr(updates, '_mark_download_origin', refuse)
    with pytest.raises(UpdateError, match='origin protection'):
        await download_fixture(tmp_path, keys, envelope, data)
    assert not list(tmp_path.rglob('*.exe'))

