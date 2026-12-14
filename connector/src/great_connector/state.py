"""Atomic per-user protected state. All persisted private payloads use DPAPI."""
from __future__ import annotations
import base64
import ctypes
import hashlib
import json
import os
from pathlib import Path
from threading import RLock
from uuid import uuid4


class StateError(RuntimeError):
    pass


def digest(value):
    return hashlib.sha256(json.dumps(value, sort_keys=True, ensure_ascii=False,
                                   separators=(',', ':'), allow_nan=False).encode()).hexdigest()


def check_path(path):
    path = Path(path).absolute()
    for candidate in (path, *path.parents):
        try:
            info = candidate.lstat()
        except FileNotFoundError:
            continue
        if candidate.is_symlink() or getattr(info, 'st_file_attributes', 0) & 0x400:
            raise StateError('Private state cannot use linked directories.')
    return path


def private_directory(path):
    path = check_path(path)
    path.mkdir(parents=True, exist_ok=True)
    if os.name == 'nt':
        import win32api, win32security, ntsecuritycon
        token = win32security.OpenProcessToken(win32api.GetCurrentProcess(), win32security.TOKEN_QUERY)
        try:
            sid = win32security.GetTokenInformation(token, win32security.TokenUser)[0]
        finally:
            token.Close()
        acl = win32security.ACL()
        acl.AddAccessAllowedAceEx(win32security.ACL_REVISION,
            win32security.OBJECT_INHERIT_ACE | win32security.CONTAINER_INHERIT_ACE,
            ntsecuritycon.FILE_ALL_ACCESS, sid)
        win32security.SetNamedSecurityInfo(str(path), win32security.SE_FILE_OBJECT,
            win32security.DACL_SECURITY_INFORMATION | win32security.PROTECTED_DACL_SECURITY_INFORMATION,
            None, None, acl, None)
    else:
        path.chmod(0o700)
    return path


class DPAPIVault:
    def protect(self, value: str) -> str:
        if os.name != 'nt':
            raise StateError('Windows DPAPI is required; no plaintext fallback is available.')
        import win32crypt
        return base64.b64encode(win32crypt.CryptProtectData(value.encode(), 'GREAT Connector', None, None, None, 1)).decode()

    def unprotect(self, value: str) -> str:
        if os.name != 'nt':
            raise StateError('Windows DPAPI is required.')
        import win32crypt
        return win32crypt.CryptUnprotectData(base64.b64decode(value, validate=True), None, None, None, 1)[1].decode()


def atomic_json(path, value):
    path = check_path(path)
    private_directory(path.parent)
    pending = path.with_name('.' + uuid4().hex + '.tmp')
    try:
        with pending.open('x', encoding='utf-8') as stream:
            json.dump(value, stream, ensure_ascii=False, allow_nan=False)
            stream.flush()
            os.fsync(stream.fileno())
        os.replace(pending, path)
    finally:
        pending.unlink(missing_ok=True)


def default_root():
    location = os.environ.get('LOCALAPPDATA', '')
    if os.name != 'nt' or not Path(location).is_absolute():
        raise StateError('GREAT Connector currently requires Windows.')
    return Path(location) / 'GREATAgent/Connector'


class ConfigStore:
    def __init__(self, root, vault=None):
        self.root = private_directory(root)
        self.vault = vault or DPAPIVault()
        self.lock = RLock()

    def read(self, name='identity', default=None):
        if not name.replace('-', '').replace('_', '').isalnum():
            raise StateError('Invalid state key.')
        with self.lock:
            path = check_path(self.root / (name + '.json'))
            if not path.exists():
                return default
            if path.stat().st_size > 8 * 1024 * 1024:
                raise StateError('Protected state exceeds its limit.')
            try:
                envelope = json.loads(path.read_text(encoding='utf-8'))
                if envelope.get('version') != 1:
                    raise ValueError('version')
                return json.loads(self.vault.unprotect(envelope['ciphertext']))
            except Exception:
                raise StateError('Cannot read this Windows account’s protected state.') from None

    def write(self, value, name='identity'):
        if not name.replace('-', '').replace('_', '').isalnum():
            raise StateError('Invalid state key.')
        with self.lock:
            encoded = json.dumps(value, ensure_ascii=False, allow_nan=False)
            atomic_json(self.root / (name + '.json'), {'version': 1, 'ciphertext': self.vault.protect(encoded)})

    def update(self, **changes):
        with self.lock:
            value = self.read(default={})
            value.update(changes)
            self.write(value)
            return value

    def approve(self, instance, scope, roots, tools):
        from uuid import UUID
        identifier = str(UUID(instance['id']))
        normalized = []
        for raw in roots:
            root = check_path(raw).resolve(strict=True)
            if not root.is_dir() or root == Path(root.anchor):
                raise StateError('Choose a specific existing attachment directory.')
            normalized.append(str(root))
        if len(normalized) > 10:
            raise StateError('Choose up to ten attachment directories.')
        tools = set(tools)
        if not normalized:
            tools.discard('zotero_prepare_attachment')
        grant = {'id': identifier, 'scope': scope, 'roots': normalized, 'allowed_tools': sorted(set(tools)),
                 'grant_revision': instance['grant_revision'], 'provider_id': instance['provider_id']}
        grant['local_approval_digest'] = digest({key: value for key, value in grant.items() if key != 'grant_revision'})
        self.write(grant, 'grant-' + identifier)
        return grant

