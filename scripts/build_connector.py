"""Build the isolated, single-install Windows connector, never a pairing ZIP.

Output stays in a build directory. Publication always requires a pinned Ed25519
release key. Windows Authenticode is an optional, separately reported identity
profile; the explicit project-key profile does not claim Windows publisher trust.
"""
from __future__ import annotations
import argparse
import ast
import base64
from datetime import datetime, timezone
import hashlib
import json
import os
from pathlib import Path
import shutil
import subprocess
import tempfile
import re
from uuid import uuid4

ROOT = Path(__file__).resolve().parents[1]
NAME = 'GREAT-Connector'


def public_keys_digest(keys):
    return hashlib.sha256(json.dumps(keys, sort_keys=True, separators=(',', ':'), allow_nan=False).encode()).hexdigest()


def package_version(package):
    tree = ast.parse((package / '__init__.py').read_text('utf-8'))
    values = [ast.literal_eval(node.value) for node in tree.body
              if isinstance(node, ast.Assign) and any(isinstance(target, ast.Name)
                 and target.id == '__version__' for target in node.targets)]
    if len(values) != 1 or not isinstance(values[0], str) or not re.fullmatch(r'\d+\.\d+\.\d+', values[0]):
        raise ValueError('The connector must declare one numeric release version')
    return values[0]


def run(command, *, cwd, env=None, log=None, timeout=300):
    options = dict(cwd=cwd, env=env, check=True, timeout=timeout)
    if os.name == 'nt':
        options['creationflags'] = subprocess.CREATE_NO_WINDOW
    if log:
        with Path(log).open('wb') as output:
            subprocess.run(command, stdout=output, stderr=subprocess.STDOUT, **options)
    else:
        return subprocess.run(command, capture_output=True, text=True, **options).stdout


def authenticode(executable):
    # Windows PowerShell -Command reparses trailing argv as script text. Keep
    # the fixed script separate from the literal path, including spaces/';'.
    script = "$s=Get-AuthenticodeSignature -LiteralPath $env:GREAT_CONNECTOR_SIGNED_FILE; if($s.Status -ne 'Valid'){exit 1}; $s.SignerCertificate.Thumbprint"
    encoded = base64.b64encode(script.encode('utf-16le')).decode('ascii')
    environment = {**os.environ, 'GREAT_CONNECTOR_SIGNED_FILE': str(Path(executable).resolve())}
    return run(['powershell.exe', '-NoProfile', '-NonInteractive', '-EncodedCommand', encoded],
               cwd=ROOT, env=environment).strip()


def sign_executable(path, signtool, certificate):
    if not re.fullmatch(r'[a-fA-F0-9]{40}', certificate):
        raise ValueError('A certificate thumbprint is required')
    run([str(signtool), 'sign', '/sha1', certificate, '/fd', 'SHA256', '/tr',
         'https://timestamp.digicert.com', '/td', 'SHA256', str(path)], cwd=ROOT)
    if authenticode(path).upper() != certificate.upper():
        raise RuntimeError('The executable has an unexpected signer')


def build(root, python, compiler, output, *, keys=None, signtool=None, certificate=None):
    if os.name != 'nt':
        raise RuntimeError('Windows build required')
    root, output = root.resolve(), output.resolve()
    output.mkdir(parents=True, exist_ok=True)
    attempt = output / ('build-' + datetime.now(timezone.utc).strftime('%Y%m%dT%H%M%SZ') + '-' + uuid4().hex[:8])
    attempt.mkdir()
    source = attempt / 'src'
    source.mkdir()
    reviewed = []
    for directory in ('connector/src', 'connector/installer', 'packages/connector-contracts/src'):
        reviewed.extend(p for p in (root / directory).rglob('*') if p.is_file() and '__pycache__' not in p.parts)
    reviewed.extend(root / relative for relative in ('connector/uv.lock', 'connector/pyproject.toml',
        'packages/connector-contracts/pyproject.toml', 'scripts/build_connector.py', 'scripts/check_connector_mcp.py',
        'scripts/check_connector_installer.py', 'backend/src/great_agent/tools/zotero.py',
        'backend/src/great_agent/tools/http_logging.py', 'backend/src/great_agent/connectors/providers.py'))
    fingerprint = {p.relative_to(root).as_posix(): hashlib.sha256(p.read_bytes()).hexdigest() for p in sorted(reviewed)}
    build_id = hashlib.sha256(json.dumps(fingerprint, sort_keys=True).encode()).hexdigest()
    installer_source = root / 'connector/installer/windows.iss'
    installer_source_sha256 = hashlib.sha256(installer_source.read_text('utf-8').encode()).hexdigest()
    shutil.copytree(root / 'connector/src/great_connector', source / 'great_connector',
                    ignore=shutil.ignore_patterns('__pycache__', '*.pyc'))
    shutil.copytree(root / 'packages/connector-contracts/src/great_connector_contracts', source / 'great_connector_contracts',
                    ignore=shutil.ignore_patterns('__pycache__', '*.pyc'))
    build_metadata = source / 'great_connector/build.json'
    build_metadata.write_text(json.dumps({'build_id': build_id}), encoding='utf-8')
    version = package_version(source / 'great_connector')
    for package in ('great_agent', 'great_agent/tools', 'great_agent/connectors'):
        path = source / package
        path.mkdir(exist_ok=True, parents=True)
        (path / '__init__.py').write_text('', encoding='utf-8')
    for relative in ('tools/zotero.py', 'tools/http_logging.py', 'connectors/providers.py'):
        shutil.copy2(root / 'backend/src/great_agent' / relative, source / 'great_agent' / relative)
    entry = source / 'entry.py'
    entry.write_text('from great_connector.__main__ import main\nraise SystemExit(main())\n', encoding='utf-8')
    release_keys = source / 'release-keys.json'
    release_keys.write_text(Path(keys).read_text('utf-8') if keys else '{}', encoding='utf-8')
    public = json.loads(release_keys.read_text('utf-8'))
    if not isinstance(public, dict):
        raise ValueError('Public key file must be an object')
    environment = os.environ.copy()
    environment.pop('PYTHONPATH', None)
    environment.pop('__PYVENV_LAUNCHER__', None)
    versions = json.loads(run([str(python), '-c',
        "import importlib.metadata as m,json;print(json.dumps({k:m.version(k) for k in ['pyinstaller','mcp','httpx']}))"],
        cwd=root, env=environment))
    if versions != {'pyinstaller': '6.22.3', 'mcp': '2.3.0', 'httpx': '0.28.1'}:
        raise RuntimeError('Build dependency versions differ from the locked environment')
    command = [str(python), '-m', 'PyInstaller', '--noconfirm', '--onedir', '--console',
               '--hide-console', 'hide-early', '--noupx', '--clean', '--name', NAME,
               '--distpath', str(attempt / 'dist'), '--workpath', str(attempt / 'work'),
               '--specpath', str(attempt), '--paths', str(source),
               '--copy-metadata', 'mcp', '--copy-metadata', 'mcp-types',
               '--add-data', str(release_keys) + ';.', '--add-data', str(build_metadata) + ';great_connector',
               '--hidden-import', 'great_agent.connectors.providers',
               '--hidden-import', 'pystray._win32', str(entry)]
    run(command, cwd=root, env=environment, log=attempt / 'pyinstaller.log', timeout=600)
    distribution = attempt / 'dist' / NAME
    executable = distribution / (NAME + '.exe')
    if bool(signtool) != bool(certificate):
        raise ValueError('Both signtool and the certificate thumbprint are required')
    if signtool:
        # Sign the embedded runtime BEFORE the installer captures its bytes.
        sign_executable(executable, signtool, certificate)
    clean = environment.copy()
    clean['PATH'] = str(Path(os.environ['SystemRoot']) / 'System32')
    with tempfile.TemporaryDirectory(prefix='runtime-check-', dir=attempt) as isolated:
        clean.update(LOCALAPPDATA=isolated, APPDATA=isolated)
        for mode in ('self-check', 'ui-smoke'):
            result_path = attempt / (mode + '.json')
            run([str(executable), '--' + mode, '--result', str(result_path)], cwd=isolated, env=clean, timeout=90)
            result = json.loads(result_path.read_text('utf-8'))
            if result.get('status') != 'ok':
                raise RuntimeError(mode + ' failed')
            if mode == 'self-check' and result.get('version') != version:
                raise RuntimeError('Frozen runtime version differs from the release source')
        run([str(python), str(root / 'scripts/check_connector_mcp.py'), '--executable', str(executable),
             '--result', str(attempt / 'mcp-check.json')], cwd=root, env=clean, timeout=90)
        run([str(python), str(root / 'scripts/check_connector_installer.py'), '--compiler', str(compiler),
             '--distribution', str(distribution), '--version', version,
             '--output', str(attempt / 'installer-checks'), '--result', str(attempt / 'installer-check.json')],
            cwd=root, env=clean, timeout=600)
        installed_check = json.loads((attempt / 'installer-check.json').read_text('utf-8'))
        if (installed_check.get('status') != 'ok' or installed_check.get('real_entry_points_unchanged') is not True
                or installed_check.get('uninstall_exit_code') != 0
                or installed_check.get('installer_script_sha256') != installer_source_sha256):
            raise RuntimeError('Installer lifecycle verification failed')
    if hashlib.sha256(installer_source.read_text('utf-8').encode()).hexdigest() != installer_source_sha256:
        raise RuntimeError('Installer source changed during verification')
    installer = attempt / 'installer'
    installer.mkdir()
    run([str(compiler), '/Q', '/DSourceDir=' + str(distribution), '/DReleaseVersion=' + version,
         '/O' + str(installer), str(root / 'connector/installer/windows.iss')],
        cwd=root, log=attempt / 'inno.log', timeout=600)
    package = installer / 'GREAT-Connector-Setup.exe'
    if signtool:
        sign_executable(package, signtool, certificate)
    receipt = {'version': version, 'build_id': build_id, 'source_files': fingerprint,
               'installer': str(package), 'runtime': str(executable), 'dependencies': versions,
               'self_check': json.loads((attempt / 'self-check.json').read_text()),
               'ui_smoke': json.loads((attempt / 'ui-smoke.json').read_text()),
               'mcp_check': json.loads((attempt / 'mcp-check.json').read_text()),
               'installer_check': installed_check, 'installer_script_sha256': installer_source_sha256,
               'sha256': hashlib.sha256(package.read_bytes()).hexdigest(), 'size_bytes': package.stat().st_size,
               'published': False, 'public_keys_embedded': sorted(public),
               'public_keys_sha256': public_keys_digest(public),
               'runtime_signed_before_package': bool(signtool),
               'runtime_sha256': hashlib.sha256(executable.read_bytes()).hexdigest()}
    (attempt / 'build-receipt.json').write_text(json.dumps(receipt, ensure_ascii=False, indent=2), encoding='utf-8')
    return receipt


def publish(installer, runtime, destination, signing_key, key_id, keys, *, trust_profile='authenticode'):
    from cryptography.hazmat.primitives import serialization
    from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey
    if trust_profile not in ('authenticode', 'project-key'):
        raise ValueError('An explicit supported release trust profile is required')
    installer, runtime = Path(installer), Path(runtime)
    original = installer.read_bytes()
    runtime_bytes = runtime.read_bytes()
    receipt_file = installer.parent.parent / 'build-receipt.json'
    receipt = json.loads(receipt_file.read_text('utf-8'))
    public_keys = json.loads(keys.read_text('utf-8'))
    version = receipt.get('version')
    if (not isinstance(version, str) or not re.fullmatch(r'\d+\.\d+\.\d+', version)
            or receipt.get('self_check', {}).get('version') != version
            or receipt.get('installer_check', {}).get('status') != 'ok'
            or receipt.get('installer_check', {}).get('real_entry_points_unchanged') is not True
            or receipt.get('installer_check', {}).get('uninstall_exit_code') != 0
            or not receipt.get('installer_script_sha256')
            or receipt.get('installer_check', {}).get('installer_script_sha256') != receipt.get('installer_script_sha256')
            or (trust_profile == 'authenticode' and receipt.get('runtime_signed_before_package') is not True)
            or (trust_profile == 'project-key' and receipt.get('runtime_signed_before_package') is not False)
            or receipt.get('sha256') != hashlib.sha256(original).hexdigest()
            or receipt.get('runtime_sha256') != hashlib.sha256(runtime_bytes).hexdigest()
            or receipt.get('public_keys_sha256') != public_keys_digest(public_keys)
            or key_id not in receipt.get('public_keys_embedded', [])):
        raise ValueError('Publish requires an unchanged signed build with this key embedded')
    # Never verify one path and later sign bytes re-read from that mutable path.
    # Frozen copies are independently checked, and the original in-memory bytes
    # are used for the final hash and publication.
    with tempfile.TemporaryDirectory(prefix='great-release-verification-') as temporary:
        frozen = Path(temporary) / 'installer.exe'
        frozen_runtime = Path(temporary) / 'runtime.exe'
        frozen.write_bytes(original)
        frozen_runtime.write_bytes(runtime_bytes)
        publisher = None
        if trust_profile == 'authenticode':
            publisher = authenticode(frozen)
            if authenticode(frozen_runtime) != publisher:
                raise ValueError('Installer and runtime publishers differ')
        if frozen.read_bytes() != original or frozen_runtime.read_bytes() != runtime_bytes:
            raise ValueError('Release snapshot changed during signature verification')
    # A protected release vault may pass an in-memory key. Test/legacy callers
    # may still use a PEM path; private key material is never staged or logged.
    private = signing_key if isinstance(signing_key, Ed25519PrivateKey) else serialization.load_pem_private_key(signing_key.read_bytes(), password=None)
    if not isinstance(private, Ed25519PrivateKey):
        raise ValueError('An Ed25519 release key is required')
    if base64.b64encode(private.public_key().public_bytes_raw()).decode() != public_keys.get(key_id):
        raise ValueError('Signing key is not among the pinned public keys')
    payload = {'kind': 'installer', 'filename': 'GREAT-Connector-Setup.exe', 'version': version,
               'platform': 'windows-x64', 'sha256': hashlib.sha256(original).hexdigest(),
               'size_bytes': len(original), 'trust_profile': trust_profile,
               'authenticode_verified': trust_profile == 'authenticode',
               'publisher_thumbprint': publisher, 'built_at': datetime.now(timezone.utc).isoformat()}
    canonical = json.dumps(payload, ensure_ascii=False, sort_keys=True, separators=(',', ':'), allow_nan=False).encode()
    envelope = {'manifest': payload, 'key_id': key_id, 'signature': base64.b64encode(private.sign(canonical)).decode()}
    destination.mkdir(parents=True, exist_ok=True)
    # Deploy the manifest last. Readers reject an in-progress hash mismatch.
    for filename, data in ((payload['filename'], original),
                           ('installer-manifest.json', json.dumps(envelope, ensure_ascii=False).encode())):
        temporary = destination / ('.' + uuid4().hex + '.tmp')
        temporary.write_bytes(data)
        os.replace(temporary, destination / filename)
    return payload


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--python', type=Path, default=ROOT / 'connector/.venv/Scripts/python.exe')
    parser.add_argument('--compiler', type=Path, required=True)
    parser.add_argument('--output', type=Path, default=ROOT / 'outputs/connector-builds')
    parser.add_argument('--public-keys', type=Path)
    parser.add_argument('--signtool', type=Path)
    parser.add_argument('--certificate-thumbprint')
    args = parser.parse_args()
    print(json.dumps(build(ROOT, args.python.resolve(), args.compiler.resolve(), args.output,
                           keys=args.public_keys, signtool=args.signtool,
                           certificate=args.certificate_thumbprint), ensure_ascii=False, indent=2))


if __name__ == '__main__':
    main()
