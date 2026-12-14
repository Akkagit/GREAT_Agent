"""Exercise research task maintenance against an in-memory Scheduler double."""
from pathlib import Path
import re
import shutil
import subprocess

import pytest


@pytest.mark.skipif(not shutil.which('powershell.exe'), reason='Windows PowerShell required')
@pytest.mark.parametrize('mode', ['manual', 'short-principal', 'start', 'foreign-principal'])
def test_legacy_tasks_are_never_automatically_enabled(tmp_path, mode):
    script = Path(__file__).resolve().parents[2] / 'deploy/local/manage-research-tasks.ps1'
    if not script.exists():
        pytest.skip('Local deployment script is not installed')
    root = str(tmp_path).replace("'", "''")
    local_script = tmp_path / script.name
    local_script.write_text(
        re.sub(r"^\$researchRoot = .*", lambda _: f"$researchRoot = '{root}'",
               script.read_text(encoding='utf-8-sig'), count=1, flags=re.M),
        encoding='utf-8',
    )
    (tmp_path / 'data/activations/public-gateway-20261118').mkdir(parents=True)
    harness = tmp_path / 'test.ps1'
    harness.write_text(r"""
param($Mode, $Root)
$ErrorActionPreference = 'Stop'
$script:state = @{ registrations = 0; tasks = @{} }
$windowsUser = [Security.Principal.WindowsIdentity]::GetCurrent().Name
$wrapper = Join-Path $Root 'deploy\local\run-research-task.ps1'
foreach ($entry in @('Api:api', 'Worker:research-worker', 'Tunnel:research-tunnel')) {
    $suffix, $role = $entry -split ':'
    $name = 'GREATAgent-Research' + $suffix
    $principal = [PSCustomObject]@{ UserId=$windowsUser; LogonType=3; RunLevel=0 }
    if ($Mode -eq 'short-principal') { $principal.UserId = $windowsUser.Split([char]92)[-1] }
    if ($Mode -eq 'foreign-principal' -and $suffix -eq 'Tunnel') { $principal.UserId = 'S-1-5-18' }
    $action = [PSCustomObject]@{
        Type=0; Path='C:\Windows\System32\WindowsPowerShell\v1.0\powershell.exe'; WorkingDirectory=$Root
        Arguments=('-NoProfile -NonInteractive -ExecutionPolicy Bypass -WindowStyle Hidden -File "' + $wrapper + '" -Role ' + $role)
    }
    $actions = [PSCustomObject]@{ Count=1; Action=$action }
    $actions | Add-Member ScriptMethod Item { param($index) $this.Action }
    $definition = [PSCustomObject]@{
        Principal=$principal; Actions=$actions; Triggers=[PSCustomObject]@{ Count=1 }
        Settings=[PSCustomObject]@{ RestartCount=3; StartWhenAvailable=$true; Enabled=$true }
        LegacyXml='<Task xmlns="http://schemas.microsoft.com/windows/2004/02/mit/task"><Triggers/><Settings><RestartOnFailure/></Settings></Task>'
    }
    $definition | Add-Member ScriptProperty XmlText { $this.LegacyXml } {
        param($xml)
        if ($xml -match '<Triggers' -or $xml -match '<RestartOnFailure') { throw 'Legacy XML was retained' }
        $this.Triggers.Count = 0
        $this.Settings.RestartCount = 0
    }
    $task = [PSCustomObject]@{
        Definition=$definition; Enabled=($suffix -ne 'Worker'); State=4
        LastTaskResult=0; LastRunTime=[datetime]::UtcNow; NextRunTime=[datetime]::UtcNow
    }
    $task | Add-Member ScriptMethod Run { throw 'Unexpected Run call' }
    $task | Add-Member ScriptMethod Stop { throw 'Unexpected Stop call' }
    $script:state.tasks[$name] = $task
}
$folder = [PSCustomObject]@{ MockState=$script:state }
$folder | Add-Member ScriptMethod GetTask { param($Name) $this.MockState.tasks[$Name] }
$folder | Add-Member ScriptMethod RegisterTaskDefinition {
    param($Name, $Definition, $Flags, $UserId, $Password, $LogonType, $Sddl)
    if ($Flags -ne 52 -or $null -ne $Sddl -or $LogonType -ne 3) { throw 'Unexpected registration flags' }
    if ($UserId -ne $Definition.Principal.UserId -or $this.MockState.tasks[$Name].Enabled -ne $Definition.Settings.Enabled) {
        throw 'Task principal or enabled state changed'
    }
    $this.MockState.registrations++
}
$scheduler = [PSCustomObject]@{ Folder=$folder }
$scheduler | Add-Member ScriptMethod Connect { }
$scheduler | Add-Member ScriptMethod GetFolder { param($Path) $this.Folder }
function New-Object { param($ComObject) if ($ComObject -ne 'Schedule.Service') { throw 'Unexpected COM object' }; $scheduler }

$manager = Join-Path $Root 'manage-research-tasks.ps1'
$registeredAction = if ($Mode -eq 'start') { 'start' } else { 'manual' }
try {
    $null = & $manager -Action $registeredAction
    if ($Mode -notin @('manual', 'short-principal')) { throw 'Legacy action unexpectedly succeeded' }
} catch {
    if ($Mode -eq 'start' -and $_ -like '*automatic start rules*') {}
    elseif ($Mode -eq 'foreign-principal' -and $_ -like '*different user identity*') {}
    else { throw }
}
$expected = if ($Mode -in @('manual', 'short-principal')) { 3 } else { 0 }
if ($script:state.registrations -ne $expected -or $script:state.tasks['GREATAgent-ResearchWorker'].Enabled) {
    throw 'Unexpected task update or enable'
}
""", encoding='utf-8')
    result = subprocess.run(
        ['powershell.exe', '-NoProfile', '-NonInteractive', '-ExecutionPolicy', 'Bypass',
         '-File', str(harness), mode, str(tmp_path)],
        capture_output=True, text=True, timeout=20,
    )
    assert result.returncode == 0, result.stdout + result.stderr
