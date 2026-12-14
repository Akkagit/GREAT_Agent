"""The downloaded client opens a terminal in its extracted folder, without pairing."""
from io import BytesIO
import json
import os
from pathlib import Path
import subprocess
import sys
from zipfile import ZipFile

from fastapi import FastAPI
from fastapi.testclient import TestClient
import pytest

from great_agent.api.skills import Account, identity
from great_agent.api.tool_bridge import router


@pytest.fixture
def client_zip():
    app = FastAPI()
    app.include_router(router)
    app.dependency_overrides[identity] = lambda: Account('fixture', 'Fixture', False)
    with TestClient(app) as client:
        response = client.get('/api/v1/tool-bridge/client')
    assert response.status_code == 200
    assert response.headers['content-type'] == 'application/zip'
    assert response.headers['cache-control'] == 'no-store'
    return response.content


def test_client_zip_contains_working_directory_launcher_and_existing_client(client_zip):
    with ZipFile(BytesIO(client_zip)) as archive:
        assert len(archive.namelist()) == len(set(archive.namelist()))
        assert 'open-client.cmd' in archive.namelist()
        launcher = archive.read('open-client.cmd').decode('ascii')
        assert 'setlocal DisableDelayedExpansion' in launcher
        assert 'pushd "%~dp0"' in launcher
        assert 'if not exist "great-zotero-bridge.py"' in launcher
        assert '/d /v:off /k' in launcher
        assert 'pip install' not in launcher and ' pair ' not in launcher
        assert '%1' not in launcher and '%*' not in launcher
        assert archive.read('great-zotero-bridge.py') == b'from great_agent.tools.bridge_client import main\nmain()\n'
        tools = Path(__file__).parents[1] / 'src/great_agent/tools'
        for name in ('zotero.py', 'http_logging.py', 'bridge_client.py'):
            assert archive.read('great_agent/tools/' + name) == (tools / name).read_bytes()
        assert archive.read('great_agent/__init__.py') == b''
        assert archive.read('great_agent/tools/__init__.py') == b''


def test_client_zip_readme_explains_extract_then_open_cmd_and_keep_config_private(client_zip):
    with ZipFile(BytesIO(client_zip)) as archive:
        readme = archive.read('README.txt').decode('utf-8')
    assert '解压' in readme and 'open-client.cmd' in readme
    assert 'CMD' in readme and '双击' in readme
    assert 'Python 3.11' in readme and 'httpx' in readme
    assert '配对码' in readme and '令牌' in readme


@pytest.mark.skipif(os.name != 'nt', reason='Windows CMD working-directory regression')
def test_launcher_uses_its_own_folder_even_from_another_working_directory(client_zip, tmp_path):
    # Spaces, an apostrophe, Unicode, &, and ! must survive the launcher's cd.
    folder = tmp_path / "客户端 O'Brien & Research!"
    folder.mkdir()
    with ZipFile(BytesIO(client_zip)) as archive:
        (folder / 'open-client.cmd').write_bytes(archive.read('open-client.cmd'))
    (folder / 'great-zotero-bridge.py').write_text('# Sentinel only; never executed.\n', encoding='utf-8')
    (folder / 'probe.py').write_text(
        'import json,os,sys\nfrom pathlib import Path\n'
        'Path(sys.argv[1]).write_text(json.dumps({"cwd":os.getcwd()}),encoding="utf-8")\n',
        encoding='utf-8',
    )
    output = tmp_path / 'cwd.json'
    cmd = Path(os.environ['SystemRoot']) / 'System32/cmd.exe'
    commands = f'"{sys.executable}" "probe.py" "{output}"\r\nexit\r\n'
    # CMD /s /c needs an outer pair in addition to the executable's quotes,
    # as used by the Windows batch-file association for paths containing &.
    invocation = f'"{cmd}" /d /v:off /s /c ""{folder / "open-client.cmd"}""'
    result = subprocess.run(
        invocation,
        cwd=tmp_path, input=commands.encode('utf-8'), capture_output=True, timeout=15,
        creationflags=getattr(subprocess, 'CREATE_NO_WINDOW', 0),
    )
    assert result.returncode == 0, result.stdout + result.stderr
    assert Path(json.loads(output.read_text(encoding='utf-8'))['cwd']) == folder


@pytest.mark.skipif(os.name != 'nt', reason='Windows CMD missing-client regression')
def test_launcher_stops_when_the_zip_was_not_fully_extracted(client_zip, tmp_path):
    folder = tmp_path / 'incomplete client'
    folder.mkdir()
    with ZipFile(BytesIO(client_zip)) as archive:
        launcher = folder / 'open-client.cmd'
        launcher.write_bytes(archive.read('open-client.cmd'))
    cmd = Path(os.environ['SystemRoot']) / 'System32/cmd.exe'
    invocation = f'"{cmd}" /d /v:off /s /c ""{launcher}""'
    result = subprocess.run(
        invocation, cwd=tmp_path,
        input=b'\r\n', capture_output=True, timeout=15,
        creationflags=getattr(subprocess, 'CREATE_NO_WINDOW', 0),
    )
    assert result.returncode != 0
    assert b'Extract the complete ZIP' in result.stdout
