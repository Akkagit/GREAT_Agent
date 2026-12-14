"""Fast contract checks complement the isolated installed lifecycle build gate.

Inno compilation checks Pascal syntax separately. These static checks protect the
entry-point recovery contract. scripts/check_connector_installer.py separately
executes the same Pascal callbacks under disposable registry and path names.
"""
from pathlib import Path
import re


SOURCE = (Path(__file__).parents[1] / 'installer' / 'windows.iss').read_text(encoding='utf-8')


def procedure(name):
    start = re.search(r'(?m)^(?:function|procedure) ' + re.escape(name) + r'\(', SOURCE)
    assert start, name
    end = re.search(r'(?m)^(?:function|procedure) ', SOURCE[start.end():])
    return SOURCE[start.start(): start.end() + end.start()] if end else SOURCE[start.start():]


def test_installer_entry_points_are_committed_only_after_installed_runtime_health():
    # Declarative sections would run before the guarded activation callback.
    assert '[Registry]' not in SOURCE
    assert '[Icons]' not in SOURCE
    assert 'DestDir: "{app}\\{code:VersionDirectory}"' in SOURCE
    assert 'GetDateTimeString' in procedure('VersionDirectory')
    assert "GetDateTimeString('yyyymmddhhnnsszzz', #0, #0)" in procedure('VersionDirectory')
    install = procedure('CurStepChanged')
    assert install.index('if RuntimeHealthCheck() then begin') < install.index('ActivateNewVersion();')
    assert 'if ActivationFailed then begin' in install
    assert 'RestoreSucceeded := RestoreSnapshot();' in install
    assert 'if RestoreSucceeded then FinishRecoveryJournal();' in install
    assert 'IsOwnedExecutable(PriorExecutable)' in install
    assert "Exec(PriorExecutable, '--background'" in install
    assert 'ActivationSucceeded' in procedure('OfferFirstLaunch')
    assert 'ActivationSucceeded' in procedure('RestartNewVersion')


def test_installer_snapshot_covers_registry_preferences_and_existing_shortcut():
    capture, restore = procedure('CaptureSnapshot'), procedure('RestoreSnapshot')
    saved = set(re.findall(r"SaveRegistryValue\('([^']+)'", capture))
    restored = set(re.findall(r"RestoreRegistryValue\('([^']+)'", restore))
    assert saved == restored == {
        'CurrentVersion', 'PreviousCurrentVersion', 'CurrentExecutable',
        'ProtocolName', 'ProtocolFlag', 'ProtocolCommand', 'Startup', 'LegacyStartup',
    }
    assert 'FileCopy(Shortcut, Backup, False)' in capture
    assert 'FileCopy(Backup, Shortcut, False)' in restore
    assert 'RestartRequested()' in capture
    assert "GetIniBool('Recovery', 'Complete'" in procedure('PrepareToInstall')
    assert "not GetIniBool('Recovery', 'Committed'" in procedure('PrepareToInstall')
    commit = procedure('ActivateNewVersion')
    assert commit.index("'PreviousCurrentVersion'") < commit.index("'CurrentVersion'")
    assert commit.index("'CurrentVersion'") < commit.index("'Committed', True")
    assert commit.index("'Committed', True") < commit.index('ActivationSucceeded := True')
    assert 'WizardSelectTasks' in procedure('InitializeWizard')


def test_installer_health_command_is_fixed_bounded_offline_and_version_checked():
    health = procedure('RuntimeHealthCheck')
    assert "CreateOleObject('WScript.Shell')" in health
    assert "Shell.Exec(Quote(InstalledExecutable()) + ' --self-check --result '" in health
    assert 'for I := 1 to 450' in health
    assert 'Sleep(100)' in health
    assert 'HealthProcess.Terminate()' in health
    assert 'HealthProcess.ExitCode <> 0' in health
    assert '\"status\":\"ok\"' in health
    assert '\"frozen\":true' in health
    assert '\"version\":\"{#ReleaseVersion}\"' in health
    assert 'ExpandConstant(\'{param:' not in health
    assert 'DelTree(' not in SOURCE
    assert 'DeleteFile(InstalledExecutable' not in SOURCE
    assert 'if ActivationFailed then Result := 1' in procedure('GetCustomSetupExitCode')
