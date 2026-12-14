"""Offline, repeatable protocol check for a frozen GREAT Connector executable.

Only initialization, tools/list and a deliberately invalid item identifier are
sent. The invalid identifier must be rejected by the tool schema before the
Zotero adapter can perform a request. All configured directories are disposable.
Run with connector/.venv/Scripts/python.exe after building the executable.
"""
from __future__ import annotations

import argparse
import asyncio
import hashlib
import importlib.metadata
import json
from pathlib import Path
import sys
import tempfile
import time
from uuid import uuid4

REPOSITORY = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(REPOSITORY / 'connector/src'))

from mcp import Client
from mcp.shared.exceptions import MCPError as SDKError

from great_connector.mcp_runtime import managed_stdio, checked_validator
from great_connector.worker import ZOTERO_TOOLS


async def check_mode(executable: Path, root: Path, mode: str):
    directory = root / mode
    directory.mkdir()
    storage = directory / 'storage'
    staging = directory / 'staging'
    storage.mkdir()
    staging.mkdir()
    config = {'instance_id': str(uuid4()),
              'scope': {'library_type': 'users', 'library_id': '0', 'collection_key': ''},
              'roots': [str(storage.resolve())], 'staging_dir': str(staging.resolve())}
    expected = '2026-07-28' if mode == 'auto' else '2025-11-25'
    started = time.monotonic()
    async with Client(managed_stdio([str(executable), '--mcp-zotero'], config, directory.resolve()),
                      mode=mode, read_timeout_seconds=15, cache=None) as client:
        if client.protocol_version != expected:
            raise AssertionError(f'{mode}: negotiated {client.protocol_version}, expected {expected}')
        tools = []
        cursor = None
        seen = set()
        while True:
            response = await client.list_tools(cursor=cursor)
            tools.extend(response.tools)
            cursor = response.next_cursor
            if not cursor:
                break
            if cursor in seen or len(tools) > 200:
                raise AssertionError('Invalid tools/list pagination')
            seen.add(cursor)
        if {tool.name for tool in tools} != ZOTERO_TOOLS or len(tools) != len(ZOTERO_TOOLS):
            raise AssertionError('Frozen provider did not expose exactly the approved nine tools')
        for tool in tools:
            checked_validator(tool.input_schema)
            if tool.output_schema is None:
                raise AssertionError(f'{tool.name} has no structured output schema')
            checked_validator(tool.output_schema)

        # This cannot pass Key's ^[A-Z0-9]{8}$ schema. Do not substitute any valid
        # item key here: valid input could cause a real localhost Zotero read.
        rejected = False
        try:
            invalid = await client.call_tool('zotero_get_item', {'item_key': '../INVALID'})
        except SDKError as error:
            # InvalidParams is a valid protocol-level rejection. Tool execution
            # failures are not accepted as evidence of input validation.
            if error.code != -32602:
                raise
            rejected = True
        else:
            rejected = invalid.is_error
        if not rejected:
            raise AssertionError('Frozen provider accepted an invalid item identifier')
        if any(staging.iterdir()) or any(storage.iterdir()):
            raise AssertionError('Offline validation unexpectedly created an attachment')
        return {'mode': mode, 'protocol_version': client.protocol_version,
                'tools': sorted(tool.name for tool in tools), 'output_schemas': True,
                'invalid_arguments_rejected': True, 'elapsed_seconds': round(time.monotonic() - started, 3)}


async def check(executable: Path):
    with tempfile.TemporaryDirectory(prefix='great-frozen-mcp-check-') as temporary:
        root = Path(temporary).resolve()
        checks = []
        for mode in ('auto', 'legacy'):
            checks.append(await asyncio.wait_for(check_mode(executable, root, mode), timeout=45))
        return checks


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--executable', type=Path, required=True)
    parser.add_argument('--result', type=Path, required=True)
    args = parser.parse_args(argv)
    executable = args.executable.resolve(strict=True)
    if not executable.is_file() or executable.suffix.lower() != '.exe':
        parser.error('--executable must point to the built Windows executable')
    report = {'status': 'failed', 'executable': str(executable), 'mcp_sdk': importlib.metadata.version('mcp'),
              'source_access': 'none: schema-invalid tool request only', 'checks': []}
    with executable.open('rb') as stream:
        report['sha256'] = hashlib.file_digest(stream, 'sha256').hexdigest()
    try:
        report['checks'] = asyncio.run(check(executable))
        report['status'] = 'ok'
    except BaseException as error:
        # The fixture has no credentials; still avoid serializing traceback
        # locals or arbitrary provider output into release manifests.
        report['error'] = {'type': type(error).__name__, 'message': str(error)[:500]}
    args.result.parent.mkdir(parents=True, exist_ok=True)
    args.result.write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding='utf-8')
    print(json.dumps({'status': report['status'], 'checks': len(report['checks']), 'result': str(args.result)}, ensure_ascii=False))
    return 0 if report['status'] == 'ok' else 1


if __name__ == '__main__':
    raise SystemExit(main())
