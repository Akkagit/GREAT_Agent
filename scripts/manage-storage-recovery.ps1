param([ValidateSet('install','status','run','remove')][string]$Action = 'status')
$ErrorActionPreference = 'Stop'
$root = Split-Path -Parent $PSScriptRoot
if ($root -ne 'F:\GREAT_Agent') { throw 'This helper belongs to the local deployment on F:.' }
$name = 'GREATAgent-StorageRecovery'
$description = 'GREAT Agent storage recovery v1. Wait for the configured F: volume, then check the existing user supervisor.'
$sid = [Security.Principal.WindowsIdentity]::GetCurrent().User.Value
$system = [Environment]::SystemDirectory
$exe = Join-Path $system 'WindowsPowerShell\v1.0\powershell.exe'
$scheduler = New-Object -ComObject Schedule.Service
$scheduler.Connect()
$folder = $scheduler.GetFolder('\')
$existing = $null
try { $existing = $folder.GetTask($name) }
catch [IO.FileNotFoundException] {}
catch [Runtime.InteropServices.COMException] { if ($_.Exception.HResult -ne -2147024894) { throw } }

function Get-GreatOwnerSid($definition) {
    $value = $definition.Principal.UserId
    if ($value -match '^S-\d-') { return $value }
    return ([Security.Principal.NTAccount]::new($value).Translate([Security.Principal.SecurityIdentifier])).Value
}

if ($null -ne $existing) {
    $old = $existing.Definition
    if ($old.RegistrationInfo.Description -cne $description -or (Get-GreatOwnerSid $old) -ne $sid -or
        $old.Principal.LogonType -ne 3 -or $old.Principal.RunLevel -ne 0 -or
        $old.Actions.Count -ne 1 -or $old.Actions.Item(1).Path -ne $exe) {
        throw 'The existing task is not the current user storage helper.'
    }
}
if ($Action -eq 'remove') {
    if ($null -ne $existing) { $folder.DeleteTask($name, 0) }
    return
}
if ($Action -eq 'install') {
    $volume = ([string](& (Join-Path $system 'mountvol.exe') 'F:\' /L)).Trim()
    if ($LASTEXITCODE -ne 0 -or $volume -notmatch '^\\\\\?\\Volume\{([a-fA-F0-9-]{36})\}\\$') {
        throw 'Cannot identify the F: volume.'
    }
    $volumeId = [guid]$Matches[1]
    $guard = $folder.GetTask('GREATAgent-ServiceSupervisor').Definition
    if ((Get-GreatOwnerSid $guard) -ne $sid -or $guard.Actions.Item(1).WorkingDirectory -ne $root) {
        throw 'Install the current user GREAT supervisor first.'
    }
    $helper = Join-Path $PSScriptRoot 'storage-recovery.ps1'
    if (-not [IO.File]::Exists($helper)) { throw 'Missing storage recovery script.' }
    $d = $scheduler.NewTask(0)
    $d.RegistrationInfo.Description = $description
    $d.Principal.UserId = $sid
    $d.Principal.LogonType = 3
    $d.Principal.RunLevel = 0
    $run = $d.Actions.Create(0)
    $run.Path = $exe
    $run.Arguments = '-NoProfile -NonInteractive -ExecutionPolicy RemoteSigned -WindowStyle Hidden -File "' +
                     $helper + '" -VolumeId ' + $volumeId + ' -Owner ' + $sid
    $run.WorkingDirectory = $system
    $login = $d.Triggers.Create(9)
    $login.UserId = $sid
    $unlock = $d.Triggers.Create(11)
    $unlock.UserId = $sid
    $unlock.StateChange = 8
    $wake = $d.Triggers.Create(0)
    $wake.Subscription = @'
<QueryList><Query Id="0" Path="System">
<Select Path="System">*[System[Provider[@Name='Microsoft-Windows-Power-Troubleshooter'] and EventID=1]]</Select>
<Select Path="System">*[System[Provider[@Name='Microsoft-Windows-Kernel-Power'] and EventID=507]]</Select>
<Select Path="System">*[System[Provider[@Name='Microsoft-Windows-Ntfs'] and EventID=98] and EventData[Data[@Name='DriveName']='F:']]</Select>
</Query></QueryList>
'@
    $d.Settings.MultipleInstances = 2
    $d.Settings.Hidden = $true
    $d.Settings.AllowDemandStart = $true
    $d.Settings.DisallowStartIfOnBatteries = $false
    $d.Settings.StopIfGoingOnBatteries = $false
    $d.Settings.WakeToRun = $false
    $d.Settings.RestartCount = 3
    $d.Settings.RestartInterval = 'PT1M'
    $d.Settings.ExecutionTimeLimit = 'PT4M'
    $d.Settings.IdleSettings.StopOnIdleEnd = $false
    $flags = if ($null -eq $existing) { 2 } else { 52 }
    $existing = $folder.RegisterTaskDefinition($name,$d,$flags,$sid,$null,3,$null)
}
if ($null -eq $existing) { throw 'Storage recovery is not installed.' }
if ($Action -eq 'run') {
    $null = $existing.Run($null)
}
[pscustomobject]@{
    Name=$existing.Name; Enabled=$existing.Enabled; State=$existing.State
    Triggers=$existing.Definition.Triggers.Count; LastRun=$existing.LastRunTime
    Result=$existing.LastTaskResult; Action=$existing.Definition.Actions.Item(1).Path
}
