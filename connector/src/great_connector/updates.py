"""Signed package verification and transactional version activation.

Public keys are supplied by the packaged release configuration, never fetched
from the update response. An empty key ring deliberately disables updates.
"""
from __future__ import annotations
import base64
from datetime import datetime
import hashlib
import json
import os
from pathlib import Path, PurePosixPath
import re
import shutil
import stat
from uuid import uuid4
import zipfile
import sys
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PublicKey
from .state import check_path, private_directory, atomic_json


class UpdateError(RuntimeError):
    pass


INSTALLER_FILENAME = 'GREAT-Connector-Setup.exe'
MAX_INSTALLER_BYTES = 300 * 1024 * 1024
INSTALLER_REQUIRED = {'kind', 'filename', 'platform', 'version', 'sha256',
                      'size_bytes', 'authenticode_verified'}
INSTALLER_OPTIONAL = {'trust_profile', 'publisher_thumbprint', 'built_at'}


def installer_trust_profile(manifest):
    """Only call on a manifest whose pinned Ed25519 signature was verified.

    Missing profile retains the previous Windows publisher requirement. Neither
    an unsigned response field nor a false legacy flag can opt into project trust.
    """
    profile = manifest.get('trust_profile', 'authenticode')
    publisher = manifest.get('publisher_thumbprint')
    if profile == 'project-key':
        if manifest.get('authenticode_verified') is not False or publisher is not None:
            raise UpdateError('Invalid project-key trust declaration.')
    elif profile == 'authenticode':
        if (manifest.get('authenticode_verified') is not True or not isinstance(publisher, str)
                or not re.fullmatch(r'[a-fA-F0-9]{40}', publisher)):
            raise UpdateError('Invalid Windows publisher trust declaration.')
    else:
        raise UpdateError('Unknown installer trust profile.')
    return profile


def bundled_keys():
    root = Path(getattr(sys, '_MEIPASS', Path(__file__).parent))
    path = root / 'release-keys.json'
    if not path.is_file():
        return {}
    if path.stat().st_size > 65536:
        raise UpdateError('Invalid release key configuration.')
    value = json.loads(path.read_text(encoding='utf-8'))
    if not isinstance(value, dict):
        raise UpdateError('Invalid release key configuration.')
    return value


def verify_authenticode(path):
    """Use the Windows trust API; neither execute the file nor invoke a shell."""
    if os.name != 'nt':
        raise UpdateError('Windows signature verification requires Windows.')
    import ctypes
    from ctypes import wintypes
    from uuid import UUID
    class FileInfo(ctypes.Structure):
        _fields_ = [('cbStruct', wintypes.DWORD), ('pcwszFilePath', wintypes.LPCWSTR),
                    ('hFile', wintypes.HANDLE), ('pgKnownSubject', ctypes.c_void_p)]
    class TrustData(ctypes.Structure):
        _fields_ = [('cbStruct', wintypes.DWORD), ('pPolicyCallbackData', ctypes.c_void_p),
            ('pSIPClientData', ctypes.c_void_p), ('dwUIChoice', wintypes.DWORD),
            ('fdwRevocationChecks', wintypes.DWORD), ('dwUnionChoice', wintypes.DWORD),
            ('pFile', ctypes.POINTER(FileInfo)), ('dwStateAction', wintypes.DWORD),
            ('hWVTStateData', wintypes.HANDLE), ('pwszURLReference', wintypes.LPCWSTR),
            ('dwProvFlags', wintypes.DWORD), ('dwUIContext', wintypes.DWORD), ('pSignatureSettings', ctypes.c_void_p)]
    info = FileInfo(ctypes.sizeof(FileInfo), str(Path(path).resolve()), None, None)
    data = TrustData()
    data.cbStruct = ctypes.sizeof(TrustData)
    data.dwUIChoice, data.dwUnionChoice, data.dwStateAction = 2, 1, 1
    data.pFile = ctypes.pointer(info)
    data.dwProvFlags = 0x1000  # Cache-only verification; downloading occurs over the authenticated channel.
    action = (ctypes.c_ubyte * 16).from_buffer_copy(UUID('00aac56b-cd44-11d0-8cc2-00c04fc295ee').bytes_le)
    verify = ctypes.WinDLL('wintrust').WinVerifyTrust
    verify.argtypes = [wintypes.HWND, ctypes.c_void_p, ctypes.POINTER(TrustData)]
    verify.restype = wintypes.LONG
    try:
        status = verify(None, ctypes.byref(action), ctypes.byref(data))
        if status != 0:
            raise UpdateError('Windows could not verify the installer publisher signature.')
    finally:
        data.dwStateAction = 2
        verify(None, ctypes.byref(action), ctypes.byref(data))


def _mark_download_origin(path):
    """Keep Windows Internet-zone protection for our HTTPS download too."""
    if os.name != 'nt':
        return
    marker = Path(str(path) + ':Zone.Identifier')
    try:
        if marker.exists():
            if marker.stat().st_size > 16384:
                raise UpdateError('Invalid installer download origin marker.')
            existing = marker.read_text(encoding='utf-8-sig')
            # Never downgrade an existing Internet or Restricted-zone marker.
            if re.search(r'(?mi)^ZoneId\s*=\s*[34]\s*$', existing):
                return
        marker.write_text('[ZoneTransfer]\r\nZoneId=3\r\n', encoding='utf-8')
    except (OSError, UnicodeError) as error:
        raise UpdateError('Windows download origin protection could not be preserved.') from error


def _shell_execute(path):
    """Normal Windows shell launch; no elevation or security-bypass flags."""
    import ctypes
    from ctypes import wintypes
    import pythoncom
    pythoncom.CoInitialize()
    try:
        execute = ctypes.WinDLL('shell32', use_last_error=True).ShellExecuteW
        execute.argtypes = [wintypes.HWND, wintypes.LPCWSTR, wintypes.LPCWSTR,
                            wintypes.LPCWSTR, wintypes.LPCWSTR, ctypes.c_int]
        execute.restype = ctypes.c_void_p
        return int(execute(None, 'open', str(path), '/NORESTART /RESTARTCONNECTOR=1',
                           str(path.parent), 1) or 0)  # SW_SHOWNORMAL
    finally:
        pythoncom.CoUninitialize()


def _launch_windows_installer(path):
    if os.name != 'nt':
        raise UpdateError('Installing the connector requires Windows.')
    if _shell_execute(path) <= 32:
        raise UpdateError('Windows did not allow the installer to start. The current connector is retained.')


async def download_installer(api, root, public_keys, *, check_signature=verify_authenticode):
    if not public_keys:
        raise UpdateError('No production update signing key is configured.')
    envelope = await api.request('GET', '/updates/windows/manifest')
    manifest = verify_manifest(envelope, public_keys)
    if manifest['kind'] != 'installer':
        raise UpdateError('Invalid installer manifest.')
    from . import __version__
    if tuple(map(int, manifest['version'].split('.'))) <= tuple(map(int, __version__.split('.'))):
        return None
    directory = private_directory(Path(root) / ('installer-' + uuid4().hex))
    path = directory / INSTALLER_FILENAME
    sha, size = hashlib.sha256(), 0
    try:
        from .api import PREFIX
        async with api.client.stream('GET', api.origin + PREFIX + '/updates/windows/package',
                headers={'Authorization': 'Bearer ' + api.token}, timeout=180) as response:
            if response.status_code != 200:
                raise UpdateError('Installer download failed.')
            with path.open('xb') as stream:
                async for part in response.aiter_bytes(65536):
                    size += len(part)
                    if size > manifest['size_bytes']:
                        raise UpdateError('Installer exceeds its signed size.')
                    sha.update(part)
                    stream.write(part)
        if size != manifest['size_bytes'] or sha.hexdigest() != manifest['sha256']:
            raise UpdateError('Installer differs from its signed manifest.')
        if installer_trust_profile(manifest) == 'authenticode':
            check_signature(path)
        _mark_download_origin(path)
        atomic_json(directory / 'verified-release.json', envelope)
        return {'path': str(path), 'manifest': manifest}
    except BaseException:
        path.unlink(missing_ok=True)
        raise


def launch_installer(prepared, public_keys):
    path = check_path(prepared['path']).resolve(strict=True)
    envelope = json.loads((path.parent / 'verified-release.json').read_text())
    manifest = verify_manifest(envelope, public_keys)
    if manifest['kind'] != 'installer' or path.name != INSTALLER_FILENAME:
        raise UpdateError('Invalid prepared installer.')
    with path.open('rb') as stream:
        sha = hashlib.file_digest(stream, 'sha256').hexdigest()
    if manifest != prepared['manifest'] or sha != manifest['sha256'] or path.stat().st_size != manifest['size_bytes']:
        raise UpdateError('The prepared installer has changed.')
    if installer_trust_profile(manifest) == 'authenticode':
        verify_authenticode(path)
    # Reapply the Internet marker if it was lost between download and launch.
    _mark_download_origin(path)
    _launch_windows_installer(path)


def canonical(payload):
    return json.dumps(payload, sort_keys=True, ensure_ascii=False, separators=(',', ':'), allow_nan=False).encode()


def verify_manifest(envelope, public_keys):
    try:
        if (not isinstance(envelope, dict) or set(envelope) != {'manifest', 'key_id', 'signature'}
                or not isinstance(envelope['key_id'], str)
                or not re.fullmatch(r'[A-Za-z0-9._-]{1,80}', envelope['key_id'])
                or not isinstance(envelope['signature'], str)
                or not isinstance(envelope['manifest'], dict)):
            raise ValueError('envelope')
        public = public_keys[envelope['key_id']]
        key = Ed25519PublicKey.from_public_bytes(base64.b64decode(public, validate=True))
        payload = envelope['manifest']
        key.verify(base64.b64decode(envelope['signature'], validate=True), canonical(payload))
        if (not isinstance(payload['version'], str) or len(payload['version']) > 64
                or not re.fullmatch(r'[0-9]+\.[0-9]+\.[0-9]+', payload['version'])):
            raise ValueError('version')
        if payload.get('kind') not in ('connector', 'service', 'installer'):
            raise ValueError('kind')
        if payload.get('platform') != 'windows-x64':
            raise ValueError('platform')
        if (not isinstance(payload.get('sha256'), str)
                or not re.fullmatch(r'[a-f0-9]{64}', payload['sha256'])
                or type(payload.get('size_bytes')) is not int
                or not 0 < payload['size_bytes'] <= 512 * 1024 * 1024):
            raise ValueError('package digest or size')
        if payload['kind'] == 'installer':
            if not INSTALLER_REQUIRED <= payload.keys() or payload.keys() - INSTALLER_REQUIRED - INSTALLER_OPTIONAL:
                raise ValueError('installer fields')
            if payload['filename'] != INSTALLER_FILENAME:
                raise ValueError('installer filename')
            if not 2 <= payload['size_bytes'] <= MAX_INSTALLER_BYTES:
                raise ValueError('installer size')
            if 'built_at' in payload:
                timestamp = payload['built_at']
                if (not isinstance(timestamp, str) or len(timestamp) > 64
                        or datetime.fromisoformat(timestamp.replace('Z', '+00:00')).tzinfo is None):
                    raise ValueError('build timestamp')
            installer_trust_profile(payload)
        if payload['kind'] != 'installer' and (not isinstance(payload['files'], list) or not 0 < len(payload['files']) <= 10000):
            raise ValueError('files')
        return payload
    except Exception:
        raise UpdateError('Release signature or manifest is invalid.') from None


def _relative(value):
    if not isinstance(value, str) or '\\' in value or ':' in value:
        raise UpdateError('Invalid package path.')
    path = PurePosixPath(value)
    if path.is_absolute() or any(part in ('', '.', '..') or part.endswith(('.', ' ')) for part in path.parts):
        raise UpdateError('Package path escapes its version directory.')
    if not path.parts:
        raise UpdateError('Empty package path.')
    return path


class UpdateManager:
    def __init__(self, root, public_keys):
        self.root = private_directory(root).resolve()
        self.public_keys = dict(public_keys)

    def prepare(self, archive, envelope):
        payload = verify_manifest(envelope, self.public_keys)
        if payload['kind'] == 'installer':
            raise UpdateError('Installers must be launched through the verified installer flow.')
        archive = Path(archive)
        if archive.stat().st_size > 512 * 1024 * 1024:
            raise UpdateError('Release exceeds download limit.')
        with archive.open('rb') as stream:
            sha = hashlib.file_digest(stream, 'sha256').hexdigest()
        if sha != payload['sha256']:
            raise UpdateError('Package digest does not match its signature.')
        files = {}
        names = set()
        for row in payload['files']:
            name = str(_relative(row['path']))
            if name.casefold() in names or not isinstance(row['size_bytes'], int) or not 0 <= row['size_bytes'] <= 512 * 1024 * 1024:
                raise UpdateError('Duplicate or invalid package member.')
            names.add(name.casefold())
            files[name] = row
        if sum(row['size_bytes'] for row in files.values()) > 1024 * 1024 * 1024:
            raise UpdateError('Expanded package exceeds limit.')
        staging = private_directory(self.root / ('.staging-' + uuid4().hex))
        try:
            with zipfile.ZipFile(archive) as package:
                actual = set()
                for member in package.infolist():
                    name = str(_relative(member.filename.rstrip('/')))
                    if member.is_dir():
                        continue
                    if name not in files or name in actual or stat.S_ISLNK(member.external_attr >> 16):
                        raise UpdateError('Unexpected package member.')
                    expected = files[name]
                    if member.file_size != expected['size_bytes']:
                        raise UpdateError('Package member size differs.')
                    target = check_path(staging.joinpath(*PurePosixPath(name).parts))
                    target.parent.mkdir(parents=True, exist_ok=True)
                    sha = hashlib.sha256()
                    written = 0
                    with package.open(member) as source, target.open('xb') as output:
                        while part := source.read(65536):
                            written += len(part)
                            if written > expected['size_bytes']:
                                raise UpdateError('Expanded member exceeds limit.')
                            sha.update(part)
                            output.write(part)
                    if sha.hexdigest() != expected['sha256']:
                        raise UpdateError('Package member digest differs.')
                    actual.add(name)
                if actual != set(files):
                    raise UpdateError('Package is incomplete.')
            entry = str(_relative(payload['entry']))
            if entry not in files:
                raise UpdateError('Package entry is missing.')
            atomic_json(staging / 'verified-release.json', envelope)
            return staging, payload
        except BaseException:
            self._remove_staging(staging)
            raise

    def _remove_staging(self, path):
        path = Path(path).resolve()
        if path.parent != self.root or not path.name.startswith('.staging-'):
            raise UpdateError('Invalid staging cleanup target.')
        shutil.rmtree(path)

    def activate(self, staging, payload, health_check):
        staging = check_path(staging).resolve()
        if staging.parent != self.root or not staging.name.startswith('.staging-'):
            raise UpdateError('Invalid activation directory.')
        # Re-read the verified signed envelope; caller-provided metadata cannot
        # replace entry paths or package versions after verification.
        verified = verify_manifest(json.loads((staging / 'verified-release.json').read_text()), self.public_keys)
        if verified != payload:
            raise UpdateError('Activation metadata changed.')
        current_path = self.root / 'current.json'
        old = json.loads(current_path.read_text()) if current_path.exists() else None
        if old and tuple(map(int, payload['version'].split('.'))) < tuple(map(int, old['version'].split('.'))):
            raise UpdateError('Unsolicited version downgrade refused.')
        target = self.root / payload['version']
        if target.exists():
            raise UpdateError('A version directory cannot be overwritten.')
        os.replace(staging, target)
        try:
            if not health_check(target / payload['entry']):
                raise UpdateError('New release failed its health check.')
            atomic_json(current_path, {'version': payload['version'], 'previous': old['version'] if old else None})
            return target
        except BaseException:
            # Current pointer was not changed, identity is outside this tree.
            # Retain the failed signed version for bounded diagnostics.
            raise

