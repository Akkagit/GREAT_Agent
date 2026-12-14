"""Exercise the real Inno script under disposable paths and registry names.

The executable payload and Pascal callbacks are unchanged. Only application
identity, entry-point registry names and shortcut paths are isolated. No real
connector identity, protocol handler, startup entry or installation is replaced.
"""
from __future__ import annotations

import argparse
from datetime import datetime, timezone
import hashlib
import json
import os
from pathlib import Path
import subprocess
import time
from uuid import uuid4


def command(arguments, log, *, timeout=120):
    with log.open('ab') as stream:
        result = subprocess.run(arguments, stdout=stream, stderr=subprocess.STDOUT,
                                timeout=timeout, creationflags=subprocess.CREATE_NO_WINDOW)
    return result.returncode


def registry_values(key, *, missing_ok=True):
    import winreg
    result = {}
    try:
        with winreg.OpenKey(winreg.HKEY_CURRENT_USER, key, access=winreg.KEY_READ | winreg.KEY_WOW64_64KEY) as handle:
            for index in range(winreg.QueryInfoKey(handle)[1]):
                name, value, kind = winreg.EnumValue(handle, index)
                result[name] = (value, kind)
    except FileNotFoundError:
        if not missing_ok:
            raise
    return result


def protected_entries():
    return {
        'state': registry_values(r'Software\GREATAgent\Connector'),
        'protocol': registry_values(r'Software\Classes\great-assistant'),
        'command': registry_values(r'Software\Classes\great-assistant\shell\open\command'),
        'startup': {key: value for key, value in registry_values(
            r'Software\Microsoft\Windows\CurrentVersion\Run').items() if key in ('GREAT Connector', 'GREATConnector')},
    }


def delete_test_key(namespace):
    import winreg
    if not namespace.startswith('Software\\GREATAgent\\InstallerChecks\\') or len(namespace.rsplit('\\', 1)[1]) != 32:
        raise ValueError('Invalid disposable registry namespace')
    def remove(path):
        try:
            with winreg.OpenKey(winreg.HKEY_CURRENT_USER, path, access=winreg.KEY_READ | winreg.KEY_WRITE | winreg.KEY_WOW64_64KEY) as handle:
                children = [winreg.EnumKey(handle, index) for index in range(winreg.QueryInfoKey(handle)[0])]
            for child in children:
                remove(path + '\\' + child)
            winreg.DeleteKeyEx(winreg.HKEY_CURRENT_USER, path, access=winreg.KEY_WOW64_64KEY)
        except FileNotFoundError:
            pass
    remove(namespace)


def isolated_script(source, directory, namespace, app_id):
    replacements = {
        'AppId={{D38B9D14-C688-4DF0-9C82-AF8708F0454A}': 'AppId={{' + app_id + '}',
        'AppName=GREAT Connector': 'AppName=GREAT Connector Installation Check ' + app_id,
        'DefaultGroupName=GREAT Connector': 'DefaultGroupName=GREAT Connector Installation Check ' + app_id,
        "StateKey = 'Software\\GREATAgent\\Connector';": "StateKey = '" + namespace + "\\State';",
        "ProtocolKey = 'Software\\Classes\\great-assistant';": "ProtocolKey = '" + namespace + "\\Protocol';",
        "CommandKey = 'Software\\Classes\\great-assistant\\shell\\open\\command';": "CommandKey = '" + namespace + "\\Protocol\\shell\\open\\command';",
        "RunKey = 'Software\\Microsoft\\Windows\\CurrentVersion\\Run';": "RunKey = '" + namespace + "\\Run';",
    }
    for before, after in replacements.items():
        if source.count(before) != 1:
            raise ValueError('Installer isolation contract changed: ' + before.split('=')[0])
        source = source.replace(before, after)
    # Do not create or remove an actual Start menu directory during checks.
    source = source.replace('{group}', str(directory / 'shortcuts'))
    return source


def check(root, compiler, distribution, version, output):
    if os.name != 'nt':
        raise RuntimeError('Installer checks require Windows')
    root, output, distribution = root.resolve(), output.resolve(), distribution.resolve()
    if output.is_symlink() or not output.is_relative_to(root / 'outputs'):
        raise ValueError('Installer check output must stay inside workspace outputs')
    output.mkdir(parents=True, exist_ok=True)
    attempt = output / ('install-check-' + uuid4().hex)
    attempt.mkdir()
    identifier, app_id = uuid4().hex, str(uuid4()).upper()
    namespace = 'Software\\GREATAgent\\InstallerChecks\\' + identifier
    # PyInstaller's data tree contains long filenames. Keep the disposable
    # install root short even when the build/report directory is deeply nested;
    # the test still covers Unicode and spaces without hitting legacy MAX_PATH.
    install_parent = root / 'outputs' / ('ic-' + identifier[:12])
    install_parent.mkdir()
    app = install_parent / '安装检查 with spaces'
    original = (root / 'connector/installer/windows.iss').read_text('utf-8')
    script = attempt / 'isolated.iss'
    script.write_text(isolated_script(original, attempt, namespace, app_id), encoding='utf-8-sig')
    before = protected_entries()
    report = {'status': 'running', 'version': version, 'isolation': 'unique registry namespace, AppId, shortcuts and install directory',
              'installer_script_sha256': hashlib.sha256(original.encode()).hexdigest(),
              'root': str(attempt), 'install_root':str(app), 'checks': [], 'installed_real_connector': False, 'source_access': False}
    installer = attempt / 'GREAT-Connector-Setup.exe'
    uninstall = app / 'unins000.exe'
    def compile_version(value):
        code = command([str(compiler), '/Q', '/DSourceDir=' + str(distribution), '/DReleaseVersion=' + value,
                        '/O' + str(attempt), str(script)], attempt / 'compiler.log', timeout=180)
        if code:
            raise RuntimeError('Isolated installer compilation failed')
    def install(label, *, startup=False):
        logfile = attempt / (label + '.log')
        started = time.monotonic()
        code = command([str(installer), '/VERYSILENT', '/SUPPRESSMSGBOXES', '/SP-', '/NORESTART',
                        '/NOICONS', '/LOG=' + str(logfile), '/DIR=' + str(app),
                        '/TASKS=' + ('autostart' if startup else '')], attempt / 'process.log')
        report['checks'].append({'scenario': label, 'exit_code': code, 'seconds': round(time.monotonic() - started, 3)})
        return code
    def current():
        values = registry_values(namespace + '\\State', missing_ok=False)
        executable = Path(values['CurrentExecutable'][0])
        assert executable.is_file() and executable.is_relative_to(app)
        assert values['CurrentVersion'][0] == executable.parent.name
        return values
    try:
        compile_version(version)
        assert install('first-install') == 0, 'First install failed; inspect setup log'
        first = current()
        assert registry_values(namespace + '\\Run').get('GREAT Connector') is None
        assert first['PreviousCurrentVersion'][0] == ''
        assert (attempt/'shortcuts/GREAT Connector.lnk').is_file()
        assert not (app/'update-state/pending.ini').exists()
        first_executable = Path(first['CurrentExecutable'][0])
        # Same-version repair must write a new directory and preserve the old.
        assert install('same-version-repair', startup=True) == 0, 'Repair failed; inspect setup log'
        repaired = current()
        assert repaired['CurrentExecutable'] != first['CurrentExecutable']
        assert repaired['PreviousCurrentVersion'][0] == first['CurrentVersion'][0]
        assert first_executable.is_file()
        assert registry_values(namespace + '\\Run')['GREAT Connector'][0] == '"' + repaired['CurrentExecutable'][0] + '" --background'
        prior_command = registry_values(namespace + '\\Protocol\\shell\\open\\command')
        prior_startup = registry_values(namespace + '\\Run')
        prior_shortcut = (attempt/'shortcuts/GREAT Connector.lnk').read_bytes()
        # A mismatching installed runtime version exercises the real self-check
        # refusal, rather than stubbing out activation or restoration callbacks.
        compile_version('999.0.0')
        assert install('failed-health-rollback') != 0, 'Invalid runtime must not activate'
        assert current() == repaired
        assert registry_values(namespace + '\\Protocol\\shell\\open\\command') == prior_command
        assert registry_values(namespace + '\\Run') == prior_startup
        assert (attempt/'shortcuts/GREAT Connector.lnk').read_bytes() == prior_shortcut
        assert Path(repaired['CurrentExecutable'][0]).is_file()
        assert not (app/'update-state/pending.ini').exists()
        # Recover without deleting the previous installation or changing identity.
        compile_version(version)
        assert install('recover-and-disable-startup') == 0
        recovered = current()
        assert recovered['PreviousCurrentVersion'][0] == repaired['CurrentVersion'][0]
        assert not registry_values(namespace + '\\Run')
        assert protected_entries() == before, 'Real connector entry points changed during isolated check'
        report['status'] = 'ok'
    except BaseException as error:
        report.update(status='failed', error=type(error).__name__ + ': ' + str(error))
        raise
    finally:
        if uninstall.exists():
            code = command([str(uninstall), '/VERYSILENT', '/SUPPRESSMSGBOXES', '/NORESTART',
                            '/LOG=' + str(attempt/'uninstall.log')], attempt/'process.log', timeout=90)
            report['uninstall_exit_code'] = code
            if code:
                report['status'] = 'cleanup_failed'
            # Inspect the actual uninstaller result BEFORE removing our test
            # namespace. Otherwise fixture cleanup hides orphaned protocol and
            # autostart commands, particularly for Unicode installation paths.
            remnants = {name: registry_values(namespace + '\\' + name)
                        for name in ('State', 'Protocol', 'Protocol\\shell\\open\\command', 'Run')}
            report['uninstall_entry_points_removed'] = not any(remnants.values())
            report['uninstall_shortcut_removed'] = not (attempt/'shortcuts/GREAT Connector.lnk').exists()
            if not report['uninstall_entry_points_removed'] or not report['uninstall_shortcut_removed']:
                report.update(status='cleanup_failed', uninstall_remnants=remnants)
        # The script intentionally preserves empty state keys on uninstall.
        # Remove only this check's validated UUID subtree after its uninstaller.
        delete_test_key(namespace)
        report['real_entry_points_unchanged'] = protected_entries() == before
        report['finished_at'] = datetime.now(timezone.utc).isoformat()
        (attempt/'report.json').write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding='utf-8')
    if report['status'] != 'ok' or not report['real_entry_points_unchanged']:
        raise RuntimeError('Installer lifecycle verification failed; inspect isolated report')
    return report


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--compiler', type=Path, required=True)
    parser.add_argument('--distribution', type=Path, required=True)
    parser.add_argument('--version', required=True)
    parser.add_argument('--output', type=Path, required=True)
    parser.add_argument('--result', type=Path, required=True)
    args = parser.parse_args()
    result = check(Path(__file__).resolve().parents[1], args.compiler.resolve(), args.distribution, args.version, args.output)
    args.result.write_text(json.dumps(result, ensure_ascii=False, indent=2), encoding='utf-8')
    print(json.dumps(result, ensure_ascii=False, indent=2))


if __name__ == '__main__':
    main()
