"""Read-only discovery of old DPAPI records; migration always requires consent."""
from __future__ import annotations
import json
from pathlib import Path
from uuid import UUID
from .state import check_path, StateError
from .api import TRUSTED_ORIGINS


def discover_legacy(root, vault):
    folder = check_path(Path(root) / 'configs')
    if not folder.is_dir():
        return []
    records = []
    for path in sorted(folder.glob('*.json'))[:100]:
        try:
            check_path(path)
            if path.stat().st_size > 65536:
                continue
            identifier = str(UUID(path.stem))
            envelope = json.loads(path.read_text(encoding='utf-8'))
            if envelope.get('version') != 1:
                continue
            value = json.loads(vault.unprotect(envelope['ciphertext']))
            if value.get('connection_id') != identifier or value.get('server') not in TRUSTED_ORIGINS:
                continue
            if not isinstance(value.get('token'), str) or not value.get('roots'):
                continue
            records.append(value)
        except Exception:
            continue  # Another Windows user's records cannot grant permissions.
    return records


async def migrate(api, store, record, *, approved=False):
    if approved is not True:
        raise StateError('Migration requires explicit user confirmation.')
    if record['server'] != api.origin:
        raise StateError('Migration belongs to a different site.')
    response = await api.request('POST', '/migrations', body={'legacy_token': record['token']})
    identifier = response.get('service', response).get('id')
    if not identifier:
        raise StateError('Invalid migration response.')
    store.write({'legacy_connection_id': record['connection_id'], 'service_id': identifier,
                 'roots': record['roots'], 'status': 'prepared'}, 'migration-' + identifier)
    return response

