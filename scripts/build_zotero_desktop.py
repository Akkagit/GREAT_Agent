"""Build the minimal Windows connector in an isolated PyInstaller environment.

Build dependency versions are explicit and never installed into the API runtime.
The caller supplies a build Python containing PyInstaller 6.22.3 and httpx 0.28.1.
"""
from __future__ import annotations
import argparse
from datetime import datetime, timezone
import hashlib
import json
import os
from pathlib import Path
import shutil
import subprocess
import tempfile
from uuid import uuid4

NAME = 'GREAT-Zotero-Connector'
PYINSTALLER = '6.22.3'
HTTPX = '0.28.1'


def build(root: Path, output: Path, work: Path, *, python: Path):
    if os.name != 'nt':
        raise RuntimeError('The Windows executable must be built on Windows.')
    root, output, work = root.resolve(), output.resolve(), work.resolve()
    source = root / 'backend/src'
    entry = source / 'great_agent/tools/desktop_connector_entry.py'
    if not entry.is_file():
        raise RuntimeError('Desktop connector entry source is missing.')
    if any(work == value or work in value.parents for value in (source, output)):
        raise RuntimeError('Build work directory must not contain source or output.')
    output.mkdir(parents=True, exist_ok=True)
    work.mkdir(parents=True, exist_ok=True)
    stamp = datetime.now(timezone.utc).strftime('%Y%m%dT%H%M%SZ') + '-' + uuid4().hex[:8]
    attempt = work / stamp
    attempt.mkdir()
    # Copy only the desktop module closure. Excluding the full package avoids
    # accidental import hooks collecting models, vectors, servers or solvers.
    minimal = attempt / 'src/great_agent/tools'
    minimal.mkdir(parents=True)
    (minimal.parent / '__init__.py').write_text('', encoding='utf-8')
    (minimal / '__init__.py').write_text('', encoding='utf-8')
    names = ('desktop_connector.py', 'desktop_connector_entry.py', 'bridge_client.py',
             'zotero.py', 'http_logging.py', 'credentials.py')
    hashes = {}
    for name in names:
        original = source / 'great_agent/tools' / name
        hashes[name] = hashlib.sha256(original.read_bytes()).hexdigest()
        shutil.copy2(original, minimal / name)
    environment = os.environ.copy()
    environment.pop('__PYVENV_LAUNCHER__', None)
    environment.pop('PYTHONPATH', None)
    # Probe the selected build environment; never accept whatever happens to
    # be installed in a different Python interpreter on PATH.
    check = subprocess.run([str(python), '-c',
        "import importlib.metadata,json;print(json.dumps({k:importlib.metadata.version(k) for k in ['pyinstaller','httpx']}))"],
        cwd=root, env=environment, capture_output=True, text=True, check=True,
        creationflags=subprocess.CREATE_NO_WINDOW)
    versions = json.loads(check.stdout)
    if versions != {'pyinstaller': PYINSTALLER, 'httpx': HTTPX}:
        raise RuntimeError('Build environment dependency versions do not match the pinned versions.')
    command = [str(python), '-m', 'PyInstaller', '--noconfirm', '--onefile', '--windowed', '--noupx',
               '--clean', '--name', NAME, '--distpath', str(attempt / 'dist'),
               '--workpath', str(attempt / 'build'), '--specpath', str(attempt),
               '--paths', str(minimal.parents[1])]
    for module in ('great_agent.tools.desktop_connector', 'great_agent.tools.bridge_client',
                   'great_agent.tools.zotero', 'great_agent.tools.http_logging', 'great_agent.tools.credentials'):
        command += ['--hidden-import', module]
    command.append(str(minimal / 'desktop_connector_entry.py'))
    with (attempt / 'build.log').open('wb') as stream:
        subprocess.run(command, cwd=root, env=environment, stdout=stream, stderr=subprocess.STDOUT,
                       check=True, creationflags=subprocess.CREATE_NO_WINDOW)
    executable = attempt / 'dist' / (NAME + '.exe')
    self_check = attempt / 'self-check.json'
    ui_check = attempt / 'ui-check.json'
    clean = environment.copy()
    clean['PATH'] = str(Path(os.environ['SystemRoot']) / 'System32')
    with tempfile.TemporaryDirectory(prefix='great-connector-check-') as sandbox:
        clean['LOCALAPPDATA'] = sandbox
        clean['APPDATA'] = sandbox
        subprocess.run([str(executable), '--self-check', '--result', str(self_check)],
                       cwd=sandbox, env=clean, check=True, timeout=60,
                       creationflags=subprocess.CREATE_NO_WINDOW)
        # Importing tkinter alone does not validate bundled Tcl/Tk resources.
        # This branch opens a simulated window, makes no requests, then exits.
        subprocess.run([str(executable), '--ui-smoke', '--result', str(ui_check)],
                       cwd=sandbox, env=clean, check=True, timeout=60,
                       creationflags=subprocess.CREATE_NO_WINDOW)
    result = json.loads(self_check.read_text(encoding='utf-8'))
    gui = json.loads(ui_check.read_text(encoding='utf-8'))
    if result.get('status')!='ok' or result.get('frozen') is not True or gui.get('status')!='ok' or gui.get('gui') is not True:
        raise RuntimeError('The frozen executable failed its runtime or GUI smoke check.')
    manifest = {'filename': executable.name, 'version': '1',
                'sha256': hashlib.sha256(executable.read_bytes()).hexdigest(),
                'size_bytes': executable.stat().st_size,
                'built_at': datetime.now(timezone.utc).isoformat(), 'dependencies': versions,
                'source_hashes': hashes, 'self_check': result, 'ui_check': gui}
    pending = output / (NAME + '.' + uuid4().hex + '.tmp')
    shutil.copy2(executable, pending)
    os.replace(pending, output / executable.name)
    pending_manifest = output / ('manifest.' + uuid4().hex + '.tmp')
    pending_manifest.write_text(json.dumps(manifest, ensure_ascii=False, indent=2), encoding='utf-8')
    os.replace(pending_manifest, output / 'manifest.json')
    (attempt / 'manifest.json').write_text(json.dumps(manifest, ensure_ascii=False, indent=2), encoding='utf-8')
    print(json.dumps({'executable': str(output / executable.name), 'sha256': manifest['sha256'],
                      'size_bytes': manifest['size_bytes'], 'self_check': result, 'ui_check': gui,
                      'build_log': str(attempt / 'build.log')}, ensure_ascii=False, indent=2))
    return manifest


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--root', type=Path, default=Path(__file__).resolve().parents[1])
    parser.add_argument('--python', required=True, type=Path)
    parser.add_argument('--output', type=Path)
    parser.add_argument('--work', type=Path)
    args = parser.parse_args()
    root = args.root.resolve()
    build(root, args.output or root / 'data/distributions/zotero-connector',
          args.work or root / 'outputs/zotero-simple-20261207/pyinstaller', python=args.python.resolve())


if __name__ == '__main__':
    main()
