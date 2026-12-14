"""Build/publication boundary tests with synthetic binaries and ephemeral keys."""
import base64
import hashlib
import importlib.util
import json
import os
from pathlib import Path

from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey
import pytest

from great_agent.connectors.releases import installer_artifact

spec = importlib.util.spec_from_file_location('connector_build_test_subject', Path(__file__).resolve().parents[1] / 'build_connector.py')
builder = importlib.util.module_from_spec(spec)
spec.loader.exec_module(builder)


@pytest.fixture
def publication(tmp_path):
    attempt = tmp_path / 'build'
    installer = attempt / 'installer/GREAT-Connector-Setup.exe'
    runtime = attempt / 'dist/GREAT-Connector/GREAT-Connector.exe'
    installer.parent.mkdir(parents=True)
    runtime.parent.mkdir(parents=True)
    installer.write_bytes(b'MZsigned installer fixture')
    runtime.write_bytes(b'MZsigned embedded runtime fixture')
    private = Ed25519PrivateKey.generate()
    keyfile = tmp_path / 'ephemeral-test-signing.pem'
    keyfile.write_bytes(private.private_bytes(serialization.Encoding.PEM, serialization.PrivateFormat.PKCS8, serialization.NoEncryption()))
    keys = {'test-publisher': base64.b64encode(private.public_key().public_bytes_raw()).decode()}
    keyring = tmp_path / 'public-keys.json'
    keyring.write_text(json.dumps(keys), encoding='utf-8')
    receipt = {'version': '1.2.3', 'self_check': {'version': '1.2.3'},
               'installer_check': {'status':'ok','real_entry_points_unchanged':True,'uninstall_exit_code':0,'installer_script_sha256':'1'*64},
               'installer_script_sha256':'1'*64,
               'runtime_signed_before_package': True, 'sha256': hashlib.sha256(installer.read_bytes()).hexdigest(),
               'runtime_sha256': hashlib.sha256(runtime.read_bytes()).hexdigest(), 'public_keys_embedded': list(keys),
               'public_keys_sha256': builder.public_keys_digest(keys)}
    (attempt / 'build-receipt.json').write_text(json.dumps(receipt), encoding='utf-8')
    return installer, runtime, tmp_path / 'publication', keyfile, keyring, keys, receipt


def test_authenticode_path_is_data_even_with_spaces_and_semicolons(tmp_path, monkeypatch):
    path = tmp_path / 'build folder' / 'setup; Write-Output INJECTED.exe'
    calls = []
    def command(command, **options):
        calls.append((command, options))
        assert str(path) not in command
        assert '-Command' not in command
        script = base64.b64decode(command[command.index('-EncodedCommand') + 1]).decode('utf-16le')
        assert 'INJECTED' not in script
        assert options['env']['GREAT_CONNECTOR_SIGNED_FILE'] == str(path.resolve())
        return 'A' * 40 + '\n'
    monkeypatch.setattr(builder, 'run', command)
    assert builder.authenticode(path) == 'A' * 40
    assert len(calls) == 1


def test_publish_uses_frozen_verified_bytes_if_original_changes(publication, monkeypatch):
    installer, runtime, output, keyfile, keyring, keys, _ = publication
    original = installer.read_bytes()
    calls = []
    def check(path):
        calls.append(path)
        if len(calls) == 2:
            installer.write_bytes(b'MZunverified replacement after signature check')
        return 'A' * 40
    monkeypatch.setattr(builder, 'authenticode', check)
    builder.publish(installer, runtime, output, keyfile, 'test-publisher', keyring)
    assert len(calls) == 2 and all(path != installer and path != runtime for path in calls)
    verified = installer_artifact(output, public_keys=keys)
    assert verified['contents'] == original
    assert verified['manifest']['version'] == '1.2.3'
    assert b'PRIVATE KEY' not in (output / 'installer-manifest.json').read_bytes()
    assert not (output / 'release-keys.json').exists()


def test_publish_rejects_mutation_of_the_actual_verification_snapshot(publication, monkeypatch):
    installer, runtime, output, keyfile, keyring, _, _ = publication
    def check(path):
        Path(path).write_bytes(b'MZchanged during verification')
        return 'A' * 40
    monkeypatch.setattr(builder, 'authenticode', check)
    with pytest.raises(ValueError, match='snapshot changed'):
        builder.publish(installer, runtime, output, keyfile, 'test-publisher', keyring)
    assert not output.exists()


def test_publish_rejects_different_installer_and_runtime_publishers(publication, monkeypatch):
    installer, runtime, output, keyfile, keyring, _, _ = publication
    answers = iter(['A' * 40, 'B' * 40])
    monkeypatch.setattr(builder, 'authenticode', lambda path: next(answers))
    with pytest.raises(ValueError, match='publishers differ'):
        builder.publish(installer, runtime, output, keyfile, 'test-publisher', keyring)
    assert not output.exists()


def test_project_key_release_requires_explicit_profile_and_retains_pinned_trust(publication, monkeypatch):
    installer, runtime, output, keyfile, keyring, keys, receipt = publication
    receipt['runtime_signed_before_package'] = False
    (installer.parent.parent / 'build-receipt.json').write_text(json.dumps(receipt), encoding='utf-8')
    monkeypatch.setattr(builder, 'authenticode', lambda path: pytest.fail('Project signature must not claim a Windows publisher'))
    with pytest.raises(ValueError, match='unchanged signed build'):
        builder.publish(installer, runtime, output, keyfile, 'test-publisher', keyring)
    payload = builder.publish(installer, runtime, output, keyfile, 'test-publisher', keyring, trust_profile='project-key')
    assert payload['trust_profile'] == 'project-key' and payload['authenticode_verified'] is False
    assert payload['publisher_thumbprint'] is None
    assert installer_artifact(output, public_keys=keys)['manifest'] == payload
    assert installer_artifact(output, public_keys={}) is None
    envelope = json.loads((output / 'installer-manifest.json').read_text('utf-8'))
    envelope['manifest']['trust_profile'] = 'authenticode'
    (output / 'installer-manifest.json').write_text(json.dumps(envelope), encoding='utf-8')
    assert installer_artifact(output, public_keys=keys) is None


def test_project_release_rejects_key_not_embedded_in_build(publication, monkeypatch):
    installer, runtime, output, keyfile, keyring, _, receipt = publication
    receipt.update(runtime_signed_before_package=False, public_keys_embedded=[])
    (installer.parent.parent / 'build-receipt.json').write_text(json.dumps(receipt), encoding='utf-8')
    with pytest.raises(ValueError, match='unchanged signed build'):
        builder.publish(installer, runtime, output, keyfile, 'test-publisher', keyring, trust_profile='project-key')
    assert not output.exists()


def test_same_key_id_cannot_replace_the_public_key_embedded_during_build(publication):
    installer, runtime, output, keyfile, keyring, _, receipt = publication
    receipt['runtime_signed_before_package'] = False
    (installer.parent.parent / 'build-receipt.json').write_text(json.dumps(receipt), encoding='utf-8')
    replacement = Ed25519PrivateKey.generate()
    keyring.write_text(json.dumps({'test-publisher':base64.b64encode(replacement.public_key().public_bytes_raw()).decode()}))
    with pytest.raises(ValueError, match='unchanged signed build'):
        builder.publish(installer, runtime, output, replacement, 'test-publisher', keyring, trust_profile='project-key')
    assert not output.exists()


@pytest.mark.parametrize('change', ['unsigned_runtime', 'runtime_changed', 'installer_changed', 'key_not_embedded', 'version_mismatch', 'installer_not_exercised'])
def test_publish_requires_signed_unchanged_build_receipt(publication, monkeypatch, change):
    installer, runtime, output, keyfile, keyring, _, receipt = publication
    if change == 'unsigned_runtime':
        receipt['runtime_signed_before_package'] = False
    elif change == 'runtime_changed':
        runtime.write_bytes(b'MZchanged runtime')
    elif change == 'installer_changed':
        installer.write_bytes(b'MZchanged installer')
    elif change == 'key_not_embedded':
        receipt['public_keys_embedded'] = []
    elif change == 'version_mismatch':
        receipt['version'] = '9.9.9'
    else:
        receipt['installer_check']['status'] = 'failed'
    (installer.parent.parent / 'build-receipt.json').write_text(json.dumps(receipt), encoding='utf-8')
    monkeypatch.setattr(builder, 'authenticode', lambda path: pytest.fail('Receipt must be checked before publication'))
    with pytest.raises(ValueError, match='unchanged signed build'):
        builder.publish(installer, runtime, output, keyfile, 'test-publisher', keyring)
    assert not output.exists()


@pytest.mark.skipif(os.name != 'nt', reason='Windows-only build orchestrator')
def test_build_preserves_mcp_stdio_and_signs_runtime_before_packaging(tmp_path, monkeypatch):
    root = tmp_path / 'source root'
    package = root / 'connector/src/great_connector'
    package.mkdir(parents=True)
    (package / '__init__.py').write_text('__version__="1.2.3"', encoding='utf-8')
    (root / 'connector/installer').mkdir()
    (root / 'connector/installer/windows.iss').write_text('; disposable fixture', encoding='utf-8')
    for relative in ('connector/pyproject.toml', 'connector/uv.lock', 'packages/connector-contracts/pyproject.toml',
                     'packages/connector-contracts/src/great_connector_contracts/__init__.py',
                     'scripts/build_connector.py', 'scripts/check_connector_mcp.py', 'scripts/check_connector_installer.py'):
        target = root / relative
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text('# reviewed fixture', encoding='utf-8')
    for relative in ('tools/zotero.py', 'tools/http_logging.py', 'connectors/providers.py'):
        source = root / 'backend/src/great_agent' / relative
        source.parent.mkdir(parents=True, exist_ok=True)
        source.write_text('# reviewed source fixture', encoding='utf-8')
    (root / 'great-zotero-connect.json').write_text('{"code":"DO-NOT-PACK-PAIRING"}', encoding='utf-8')
    (root / '.env').write_text('TOKEN=DO-NOT-PACK-IDENTITY', encoding='utf-8')
    keys = root / 'public-keys.json'
    keys.write_text(json.dumps({'release': base64.b64encode(b'a' * 32).decode()}), encoding='utf-8')
    commands, signed = [], []
    def sign(path, tool, thumbprint):
        signed.append(Path(path))
        Path(path).write_bytes(Path(path).read_bytes() + b'|SIGNED')
    def run(command, **options):
        commands.append(command)
        if '-c' in command:
            return json.dumps({'pyinstaller': '6.22.3', 'mcp': '2.3.0', 'httpx': '0.28.1'})
        if 'PyInstaller' in command:
            directory = Path(command[command.index('--distpath') + 1]) / builder.NAME
            directory.mkdir(parents=True)
            (directory / (builder.NAME + '.exe')).write_bytes(b'MZruntime')
        elif '--result' in command:
            result = {'status':'ok','version':'1.2.3'}
            if '--distribution' in command:
                result.update(real_entry_points_unchanged=True,uninstall_exit_code=0,
                              installer_script_sha256=hashlib.sha256((root/'connector/installer/windows.iss').read_text('utf-8').encode()).hexdigest())
            Path(command[command.index('--result') + 1]).write_text(json.dumps(result), encoding='utf-8')
            isolated = Path(options['env']['LOCALAPPDATA'])
            assert isolated.name.startswith('runtime-check-')
            assert isolated.parent.parent == tmp_path / 'output'
            if '--executable' in command:
                assert command[1] == str(root / 'scripts/check_connector_mcp.py')
                assert Path(command[command.index('--executable') + 1]) in signed
            elif '--distribution' in command:
                assert command[1] == str(root / 'scripts/check_connector_installer.py')
                assert Path(command[command.index('--distribution') + 1]) / (builder.NAME + '.exe') in signed
            else:
                assert isolated == Path(options['cwd'])
        else:
            assert '/DReleaseVersion=1.2.3' in command
            source = Path(next(arg.removeprefix('/DSourceDir=') for arg in command if arg.startswith('/DSourceDir=')))
            embedded = source / (builder.NAME + '.exe')
            assert embedded in signed and embedded.read_bytes().endswith(b'|SIGNED')
            destination = Path(next(arg[2:] for arg in command if arg.startswith('/O')))
            (destination / 'GREAT-Connector-Setup.exe').write_bytes(b'MZinstaller:' + embedded.read_bytes())
    monkeypatch.setattr(builder, 'run', run)
    monkeypatch.setattr(builder, 'sign_executable', sign)
    receipt = builder.build(root, Path('python.exe'), Path('ISCC.exe'), tmp_path / 'output', keys=keys,
                            signtool=Path('signtool.exe'), certificate='A' * 40)
    packaging = next(command for command in commands if 'PyInstaller' in command)
    assert '--console' in packaging and '--windowed' not in packaging and '--noconsole' not in packaging
    assert receipt['runtime_signed_before_package'] is True and receipt['published'] is False
    assert receipt['version'] == '1.2.3'
    assert len(receipt['build_id']) == 64
    assert 'connector/installer/windows.iss' in receipt['source_files']
    assert receipt['public_keys_sha256'] == builder.public_keys_digest(json.loads(keys.read_text('utf-8')))
    assert receipt['mcp_check']['status'] == 'ok'
    assert receipt['installer_check']['status'] == 'ok'
    handshake_index = next(index for index, command in enumerate(commands) if '--executable' in command)
    installer_index = next(index for index, command in enumerate(commands) if command[0] == 'ISCC.exe')
    assert handshake_index < installer_index
    assert next(index for index, command in enumerate(commands) if '--distribution' in command) < installer_index
    assert signed == [Path(receipt['runtime']), Path(receipt['installer'])]
    staging = Path(receipt['installer']).parent.parent / 'src'
    staged_bytes = b''.join(path.read_bytes() for path in staging.rglob('*') if path.is_file())
    assert b'DO-NOT-PACK-PAIRING' not in staged_bytes and b'DO-NOT-PACK-IDENTITY' not in staged_bytes

