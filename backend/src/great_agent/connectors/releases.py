"""Pinned project signatures with explicit Windows publisher trust profiles."""
import base64
import hashlib
import json
from datetime import datetime
from pathlib import Path
import re


def verify_manifest(envelope, public_keys):
    from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PublicKey
    if not isinstance(envelope, dict) or set(envelope) != {'manifest', 'key_id', 'signature'}:
        raise ValueError('Invalid release envelope')
    if (not isinstance(public_keys, dict) or not isinstance(envelope['key_id'], str)
            or re.fullmatch(r'[A-Za-z0-9._-]{1,80}', envelope['key_id']) is None
            or not isinstance(envelope['signature'], str)
            or not isinstance(envelope['manifest'], dict)):
        raise ValueError('Invalid release envelope fields')
    key = public_keys.get(envelope['key_id'])
    if not isinstance(key, str) or not key:
        raise ValueError('Unknown release publisher')
    payload = json.dumps(envelope['manifest'], ensure_ascii=False, sort_keys=True,
                         separators=(',', ':'), allow_nan=False).encode()
    Ed25519PublicKey.from_public_bytes(base64.b64decode(key, validate=True)).verify(
        base64.b64decode(envelope['signature'], validate=True), payload)
    return envelope['manifest']


def installer_trust_profile(manifest):
    """Validate signed metadata, preserving legacy Authenticode-only releases.

    False alone never enables distribution: a project-key release must name its
    profile explicitly and cannot claim any Windows publisher thumbprint.
    """
    required = {'kind', 'filename', 'platform', 'version', 'sha256', 'size_bytes', 'authenticode_verified'}
    optional = {'trust_profile', 'publisher_thumbprint', 'built_at'}
    if not required <= manifest.keys() or manifest.keys() - required - optional:
        raise ValueError('Invalid installer manifest fields')
    if (manifest['kind'] != 'installer' or manifest['filename'] != 'GREAT-Connector-Setup.exe'
            or manifest['platform'] != 'windows-x64'):
        raise ValueError('Invalid installer target')
    version, checksum, size = manifest['version'], manifest['sha256'], manifest['size_bytes']
    if (not isinstance(version, str) or len(version) > 64
            or re.fullmatch(r'[0-9]+\.[0-9]+\.[0-9]+', version) is None
            or not isinstance(checksum, str) or re.fullmatch(r'[0-9a-f]{64}', checksum) is None
            or type(size) is not int or not 2 <= size <= 300 * 1024 * 1024):
        raise ValueError('Invalid installer version, hash or size')
    if 'built_at' in manifest:
        timestamp = manifest['built_at']
        if not isinstance(timestamp, str) or len(timestamp) > 64:
            raise ValueError('Invalid release timestamp')
        if datetime.fromisoformat(timestamp.replace('Z', '+00:00')).tzinfo is None:
            raise ValueError('Release timestamp needs a timezone')
    profile = manifest.get('trust_profile', 'authenticode')
    publisher = manifest.get('publisher_thumbprint')
    if profile == 'project-key':
        if manifest['authenticode_verified'] is not False or publisher is not None:
            raise ValueError('Project-key release cannot claim Windows publisher verification')
    elif profile == 'authenticode':
        if (manifest['authenticode_verified'] is not True or not isinstance(publisher, str)
                or re.fullmatch(r'[0-9a-fA-F]{40}', publisher) is None):
            raise ValueError('Authenticode release needs a verified Windows publisher')
    else:
        raise ValueError('Unknown release trust profile')
    return profile


def installer_artifact(directory, *, public_keys):
    directory = Path(directory)
    name = 'GREAT-Connector-Setup.exe'
    artifact = directory / name
    try:
        manifest_file = directory / 'installer-manifest.json'
        if any(p.is_symlink() or not p.is_file() for p in (artifact, manifest_file)):
            return None
        if manifest_file.stat().st_size > 65536:
            return None
        envelope = json.loads(manifest_file.read_text('utf-8'))
        manifest = verify_manifest(envelope, public_keys)
        profile = installer_trust_profile(manifest)
        checksum, signed_size = manifest['sha256'], manifest['size_bytes']
        size = artifact.stat().st_size
        if size != signed_size:
            return None
        digest = hashlib.sha256()
        # Return the verified bytes, not a path reopened after validation. The
        # installer is bounded and never streamed from a mutable release path.
        contents = bytearray()
        with artifact.open('rb') as stream:
            if stream.read(2) != b'MZ':
                return None
            stream.seek(0)
            for part in iter(lambda: stream.read(1024 * 1024), b''):
                contents.extend(part)
                if len(contents) > size:
                    return None
                digest.update(part)
        if len(contents) != size or digest.hexdigest() != checksum:
            return None
        return {'filename': name, 'manifest': manifest, 'envelope': envelope,
                'trust_profile': profile, 'contents': bytes(contents)}
    except (OSError, ValueError, TypeError, KeyError):
        return None
    except Exception as error:
        # InvalidSignature is deliberately not converted into a published build.
        from cryptography.exceptions import InvalidSignature
        if isinstance(error, InvalidSignature):
            return None
        raise
