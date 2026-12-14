import asyncio
import json
import os
from pathlib import Path
import sys
from uuid import uuid4
import pytest
from great_connector.mcp_runtime import ServiceActor, MCPError
from great_connector.platform import minimal_environment, parse_activation


def test_uri_does_not_accept_commands_or_origins():
    identifier = str(uuid4())
    assert parse_activation('great-assistant://connector/open?request_id=' + identifier) == identifier
    for value in ('great-assistant://connector/open?command=calc',
                  'great-assistant://evil/open', 'https://great-assistant.com/',
                  'great-assistant://connector/open?request_id=../secret'):
        with pytest.raises(ValueError):
            parse_activation(value)


def test_environment_does_not_inherit_credentials(monkeypatch):
    monkeypatch.setenv('OPENAI_API_KEY', 'private')
    monkeypatch.setenv('GREAT_DEVICE_TOKEN', 'secret')
    monkeypatch.setenv('PYTHONPATH', 'untrusted')
    result = minimal_environment({'scope': {'library_id': '0'}})
    assert not {'OPENAI_API_KEY', 'GREAT_DEVICE_TOKEN', 'PYTHONPATH'} & set(result)


@pytest.mark.parametrize('mode,expected', [('auto', '2026-07-28'), ('legacy', '2025-11-25')])
async def test_real_sdk_subprocess_and_structured_output(tmp_path, mode, expected):
    fixture = tmp_path / 'service.py'
    fixture.write_text('''from mcp.server import MCPServer
server = MCPServer("fixture", subscriptions=False)
@server.tool()
def echo(value: str) -> dict[str, str]:
    return {"value": value}
server.run(transport="stdio")
''', encoding='utf-8')
    actor = ServiceActor([sys.executable, str(fixture)], {}, tmp_path, mode=mode)
    try:
        result = await asyncio.wait_for(actor.call('echo', {'value': '独立服务'}, ['echo']), 20)
        assert result['structuredContent'] == {'value': '独立服务'}
        assert actor.version == expected
        with pytest.raises(MCPError, match='tool_not_allowed'):
            await actor.call('echo', {}, [])
    finally:
        await actor.close()
    assert actor.status == 'stopped'


async def test_two_instances_do_not_share_configuration(tmp_path):
    fixture = tmp_path / 'service.py'
    fixture.write_text('''import os,json
from mcp.server import MCPServer
config=json.loads(os.environ["GREAT_CONNECTOR_PROVIDER_CONFIG_JSON"])
server=MCPServer("fixture", subscriptions=False)
@server.tool()
def identity() -> dict[str, str]:
    return config
server.run(transport="stdio")
''', encoding='utf-8')
    actors = [ServiceActor([sys.executable, str(fixture)], {'instance_id': str(i)}, tmp_path) for i in range(2)]
    try:
        results = await asyncio.wait_for(asyncio.gather(*(a.call('identity', {}, ['identity']) for a in actors)), 20)
        assert [r['structuredContent']['instance_id'] for r in results] == ['0', '1']
    finally:
        await asyncio.gather(*(a.close() for a in actors))


async def test_stdout_pollution_fails_bounded(tmp_path):
    fixture = tmp_path / 'bad.py'
    fixture.write_text('print("not JSON", flush=True)\n')
    actor = ServiceActor([sys.executable, str(fixture)], {}, tmp_path)
    try:
        with pytest.raises(MCPError, match='service_unavailable'):
            await asyncio.wait_for(actor.call('echo', {}, ['echo']), 20)
    finally:
        await actor.close()


async def test_stderr_flood_does_not_block_tool_or_leak_into_result(tmp_path):
    fixture = tmp_path / 'stderr.py'
    fixture.write_text('''import sys
from mcp.server import MCPServer
sys.stderr.write("private-content"*200000)
sys.stderr.flush()
server=MCPServer("fixture", subscriptions=False)
@server.tool()
def echo() -> dict[str, str]:
    return {"status":"ok"}
server.run(transport="stdio")
''', encoding='utf-8')
    actor = ServiceActor([sys.executable, str(fixture)], {}, tmp_path)
    try:
        result = await asyncio.wait_for(actor.call('echo', {}, ['echo']), 15)
        assert result['structuredContent'] == {'status': 'ok'}
        assert 'private-content' not in json.dumps(result)
    finally:
        await actor.close()


@pytest.mark.parametrize('version', ['2025-06-18', '2025-03-26'])
async def test_older_stdio_protocol_negotiation_is_explicit(tmp_path, version):
    fixture = tmp_path / 'legacy.py'
    fixture.write_text('''import json,sys
version=''' + repr(version) + '''
for line in sys.stdin:
    request=json.loads(line)
    if "id" not in request: continue
    method=request["method"]
    response={"jsonrpc":"2.0","id":request["id"]}
    if method=="server/discover":
        response["error"]={"code":-32601,"message":"Not supported"}
    elif method=="initialize":
        response["result"]={"protocolVersion":version,"capabilities":{"tools":{}},"serverInfo":{"name":"legacy","version":"1"}}
    elif method=="tools/list":
        response["result"]={"tools":[{"name":"echo","inputSchema":{"type":"object"}}]}
    elif method=="tools/call":
        response["result"]={"content":[{"type":"text","text":"legacy result"}],"isError":False}
    print(json.dumps(response),flush=True)
''', encoding='utf-8')
    actor = ServiceActor([sys.executable, str(fixture)], {}, tmp_path)
    try:
        result = await asyncio.wait_for(actor.call('echo', {}, ['echo']), 15)
        assert actor.version == version
        assert result['content'][0]['text'] == 'legacy result'
        assert 'structuredContent' not in result
    finally:
        await actor.close()


@pytest.mark.parametrize('failure', ['handshake_exit', 'stdout_pollution', 'tool_exit'])
async def test_three_real_process_failures_pause_health_restarts_until_local_retry(tmp_path, failure):
    fixture = tmp_path / 'crashing.py'
    launches = tmp_path / 'launches.txt'
    code = '''import os
from pathlib import Path
with Path('launches.txt').open('a') as stream: stream.write('start\\n')
'''
    if failure == 'handshake_exit':
        code += 'os._exit(17)\n'
    elif failure == 'stdout_pollution':
        code += 'print("not-json-rpc", flush=True)\n'
    else:
        code += '''from mcp.server import MCPServer
server = MCPServer('crashing', subscriptions=False)
@server.tool()
def health() -> dict[str, str]:
    os._exit(17)
server.run(transport='stdio')
'''
    fixture.write_text(code, encoding='utf-8')
    actor = ServiceActor([sys.executable, str(fixture)], {}, tmp_path)
    try:
        for _ in range(3):
            with pytest.raises(MCPError):
                await asyncio.wait_for(actor.call('health', {}, ['health']), 20)
            await asyncio.wait_for(asyncio.shield(actor.task), 5)
        assert actor.restart_paused
        assert actor.status == 'crash_paused'
        assert len(actor._crashes) == 3
        assert launches.read_text().splitlines() == ['start'] * 3
        # Repeated background health requests cannot restart a quarantined child.
        for _ in range(4):
            with pytest.raises(MCPError, match='service_crash_paused'):
                await actor.call('health', {}, ['health'])
        assert launches.read_text().splitlines() == ['start'] * 3
        await actor.retry()
        assert not actor.restart_paused
        with pytest.raises(MCPError):
            await asyncio.wait_for(actor.call('health', {}, ['health']), 20)
        await asyncio.wait_for(asyncio.shield(actor.task), 5)
        assert launches.read_text().splitlines() == ['start'] * 4
        assert actor.status == 'failed'
        assert len(actor._crashes) == 1
    finally:
        await actor.close()


async def test_repeated_domain_errors_and_bad_arguments_do_not_consume_crash_budget(tmp_path):
    fixture = tmp_path / 'unavailable.py'
    fixture.write_text('''from mcp.server import MCPServer
from mcp.shared.exceptions import MCPError
server = MCPServer('unavailable', subscriptions=False)
@server.tool()
def health(value: str) -> dict[str, str]:
    raise MCPError(code=-32010, message='Zotero unavailable', data={'code':'ZOTERO_UNAVAILABLE'})
server.run(transport='stdio')
''', encoding='utf-8')
    actor = ServiceActor([sys.executable, str(fixture)], {}, tmp_path)
    try:
        for _ in range(4):
            with pytest.raises(MCPError, match='ZOTERO_UNAVAILABLE'):
                await asyncio.wait_for(actor.call('health', {'value': 'test'}, ['health']), 20)
            with pytest.raises(MCPError, match='tool_call_failed'):
                await actor.call('health', {}, ['health'])
        assert actor.status == 'ready'
        assert not actor.restart_paused
        assert not actor._crashes
    finally:
        await actor.close()


def test_crash_budget_counts_only_failures_in_five_minute_window(tmp_path, monkeypatch):
    actor = ServiceActor(['unused'], {}, tmp_path)
    ticks = iter([0, 100, 301, 302])
    monkeypatch.setattr('great_connector.mcp_runtime.time.monotonic', lambda: next(ticks))
    for _ in range(3):
        actor._record_crash()
    assert not actor.restart_paused
    assert list(actor._crashes) == [100, 301]
    actor._record_crash()
    assert actor.restart_paused


