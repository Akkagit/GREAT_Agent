"""Project release keys protected by current-user DPAPI, never Windows root trust."""
from __future__ import annotations
import argparse
import base64
import hashlib
import json
import re
from pathlib import Path
import sys

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / 'connector/src'))
from great_connector.state import ConfigStore, check_path
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey
from scripts.build_connector import publish


def keypair(vault_root, public_keys, key_id, *, create=False):
    if not isinstance(key_id, str) or re.fullmatch(r'[A-Za-z0-9._-]{1,80}', key_id) is None:
        raise ValueError('Invalid release key identity')
    vault = ConfigStore(vault_root)
    record = vault.read('release-key')
    if record is None:
        if not create:
            raise ValueError('Release key is not provisioned for this Windows user')
        private = Ed25519PrivateKey.generate()
        record = {'key_id': key_id, 'private_key': base64.b64encode(private.private_bytes_raw()).decode()}
        vault.write(record, 'release-key')
    if record['key_id'] != key_id:
        raise ValueError('Existing release key has a different identity; explicit rotation is required')
    private = Ed25519PrivateKey.from_private_bytes(base64.b64decode(record['private_key'], validate=True))
    encoded = base64.b64encode(private.public_key().public_bytes_raw()).decode()
    public_keys = check_path(public_keys)
    if public_keys.exists():
        public = json.loads(public_keys.read_text('utf-8'))
        if not isinstance(public, dict) or public.get(key_id) != encoded:
            raise ValueError('Pinned public keys differ; do not replace existing trust implicitly')
    elif create:
        public_keys.parent.mkdir(parents=True, exist_ok=True)
        with public_keys.open('x', encoding='utf-8') as stream:
            json.dump({key_id: encoded}, stream, indent=2)
    else:
        raise ValueError('Pinned public keys are missing')
    return private, hashlib.sha256(private.public_key().public_bytes_raw()).hexdigest()


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('action', choices=('init-key', 'publish'))
    parser.add_argument('--vault-root', type=Path, required=True)
    parser.add_argument('--public-keys', type=Path, required=True)
    parser.add_argument('--key-id', required=True)
    parser.add_argument('--build-receipt', type=Path)
    parser.add_argument('--destination', type=Path)
    args = parser.parse_args()
    private, fingerprint = keypair(args.vault_root, args.public_keys, args.key_id, create=args.action == 'init-key')
    if args.action == 'init-key':
        print(json.dumps({'key_id':args.key_id, 'public_key_sha256':fingerprint, 'private_key_storage':'current-user DPAPI + ACL', 'windows_publisher_trust':False}))
        return
    if args.build_receipt is None or args.destination is None:
        parser.error('publish requires --build-receipt and --destination')
    receipt = json.loads(args.build_receipt.read_text('utf-8'))
    result = publish(receipt['installer'], receipt['runtime'], args.destination, private,
                     args.key_id, args.public_keys, trust_profile='project-key')
    print(json.dumps(result, indent=2))


if __name__ == '__main__':
    main()
