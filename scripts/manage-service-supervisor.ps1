param([ValidateSet('enable','start','stop','restart','status','notify-test','reload')][string]$Action = 'status')
$ErrorActionPreference = 'Stop'
$guardRoot = Split-Path -Parent $PSScriptRoot
$guardName = 'GREATAgent-ServiceSupervisor'
$guardPython = Join-Path $guardRoot '.venv\Scripts\pythonw.exe'
$guardScript = Join-Path $guardRoot 'scripts\service_supervisor.py'
$guardArguments = '"' + $guardScript + '" run'
$guardSid = [Security.Principal.WindowsIdentity]::GetCurrent().User.Value
$env:__PYVENV_LAUNCHER__ = Join-Path $guardRoot '.venv\Scripts\python.exe'

function Invoke-GuardControl([string]$Control) {
    & 'D:\Python311\python.exe' $guardScript $Control
    if ($LASTEXITCODE -ne 0) { throw "Supervisor $Control failed; maintenance state is preserved." }
}
function Assert-GuardTask($Task) {
    $d = $Task.Definition
    $sid = if ($d.Principal.UserId -match '^S-\d-') { $d.Principal.UserId } else {
        ([Security.Principal.NTAccount]::new($d.Principal.UserId).Translate([Security.Principal.SecurityIdentifier])).Value
    }
    if ($sid -ne $guardSid -or $d.Principal.LogonType -ne 3 -or $d.Principal.RunLevel -ne 0 -or $d.Actions.Count -ne 1) {
        throw 'Supervisor task has an unexpected owner or privilege level.'
    }
    $a = $d.Actions.Item(1)
    if ($a.Type -ne 0 -or $a.Path -ne $guardPython -or $a.Arguments -cne $guardArguments -or $a.WorkingDirectory -ne $guardRoot) {
        throw 'Supervisor task has an unexpected executable action.'
    }
}

if ($Action -in @('status','notify-test')) { Invoke-GuardControl $Action; exit 0 }
if ($Action -eq 'stop') { Invoke-GuardControl 'stop'; exit 0 }
$guardScheduler = New-Object -ComObject 'Schedule.Service'
$guardScheduler.Connect()
$guardFolder = $guardScheduler.GetFolder('\')
$guardTask = $null
try { $guardTask = $guardFolder.GetTask($guardName) }
catch [System.IO.FileNotFoundException] {}
catch [Runtime.InteropServices.COMException] { if ($_.Exception.HResult -ne -2147024894) { throw } }
if ($null -ne $guardTask) { Assert-GuardTask $guardTask }
if ($Action -eq 'enable') {
    # Validate existing service definitions and retain manual per-role scheduling.
    & (Join-Path $guardRoot 'deploy\local\manage-research-tasks.ps1') -Action manual | Out-Null
    if ($LASTEXITCODE -ne 0) { throw 'Could not prepare the three service tasks.' }
    $d = $guardScheduler.NewTask(0)
    $d.RegistrationInfo.Description = 'GREAT Agent service recovery and desktop alerts. Maintenance is stored in data/service-supervisor/control.json.'
    $d.Principal.UserId = $guardSid
    $d.Principal.LogonType = 3
    $d.Principal.RunLevel = 0
    $a = $d.Actions.Create(0)
    $a.Path = $guardPython
    $a.Arguments = $guardArguments
    $a.WorkingDirectory = $guardRoot
    $login = $d.Triggers.Create(9)
    $login.UserId = $guardSid
    $login.Delay = 'PT15S'
    # A periodic trigger also recovers a supervisor that exhausted crash retries.
    # IgnoreNew and a separate process lock guarantee one live instance.
    $timer = $d.Triggers.Create(1)
    $timer.StartBoundary = [DateTime]::Now.AddMinutes(1).ToString('s')
    $timer.Repetition.Interval = 'PT1M'
    $d.Settings.MultipleInstances = 2
    $d.Settings.Hidden = $true
    $d.Settings.Enabled = $true
    $d.Settings.AllowDemandStart = $true
    $d.Settings.StartWhenAvailable = $true
    $d.Settings.DisallowStartIfOnBatteries = $false
    $d.Settings.StopIfGoingOnBatteries = $false
    $d.Settings.ExecutionTimeLimit = 'PT0S'
    $d.Settings.IdleSettings.StopOnIdleEnd = $false
    $d.Settings.RestartCount = 3
    $d.Settings.RestartInterval = 'PT1M'
    $flags = if ($null -eq $guardTask) { 2 } else { 52 }
    $guardTask = $guardFolder.RegisterTaskDefinition($guardName, $d, $flags, $guardSid, $null, 3, $null)
}
if ($null -eq $guardTask) { throw 'Supervisor is not installed. Run -Action enable first.' }
if ($Action -eq 'reload') {
    # Reload guardian code without touching application tasks or desired state.
    if ($guardTask.State -eq 4) { $guardTask.Stop(0) }
    $guardTask.Enabled = $true
    $null = $guardTask.Run($null)
    Write-Output 'Supervisor reloaded; application services and maintenance state preserved.'
    exit 0
}
Invoke-GuardControl $(if ($Action -eq 'restart') { 'restart' } else { 'start' })
$guardTask.Enabled = $true
if ($guardTask.State -ne 4) { $null = $guardTask.Run($null) }
Write-Output 'Supervisor enabled. Status: http://127.0.0.1:8767/ (services may still be starting).'
exit 0
