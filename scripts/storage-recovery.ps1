# Called on login, unlock, resume and F: mount. Windows retries a missing
# script if the USB volume has not mounted at the time of the first event.
param(
    [Parameter(Mandatory=$true)][guid]$VolumeId,
    [Parameter(Mandatory=$true)][string]$Owner
)
$ErrorActionPreference = 'Stop'
$expectedVolume = '\\?\Volume{' + $VolumeId.ToString('D') + '}\'
$root = 'F:\GREAT_Agent'
$state = $root + '\data\service-supervisor'

function Test-GreatStorage {
    if (-not [IO.Directory]::Exists('F:\')) { return $false }
    $name = & ($env:SystemRoot + '\System32\mountvol.exe') 'F:\' /L 2>$null
    if ($LASTEXITCODE -ne 0 -or ([string]$name).Trim() -ne $expectedVolume) { return $false }
    foreach ($file in @('\.venv\Scripts\pythonw.exe', '\scripts\service_supervisor.py',
                         '\config\local.toml', '\data\great_agent.db', '\data\web_auth.db')) {
        if (-not [IO.File]::Exists($root + $file)) { return $false }
    }
    return $true
}

function Get-GreatGuard {
    $scheduler = New-Object -ComObject Schedule.Service
    $scheduler.Connect()
    $task = $scheduler.GetFolder('\').GetTask('GREATAgent-ServiceSupervisor')
    $d = $task.Definition
    $sid = $d.Principal.UserId
    if ($sid -notmatch '^S-\d-') {
        $sid = ([Security.Principal.NTAccount]::new($sid).Translate([Security.Principal.SecurityIdentifier])).Value
    }
    $action = $d.Actions.Item(1)
    $argsExpected = '"' + $root + '\scripts\service_supervisor.py" run'
    if ($sid -ne $owner -or $d.Principal.LogonType -ne 3 -or $d.Principal.RunLevel -ne 0 -or
        $d.Actions.Count -ne 1 -or $action.Type -ne 0 -or $action.WorkingDirectory -ne $root -or
        $action.Path -ne ($root + '\.venv\Scripts\pythonw.exe') -or $action.Arguments -cne $argsExpected) {
        throw 'Unexpected GREAT supervisor task.'
    }
    return $task
}

function Read-GreatControl {
    $policy = [IO.File]::ReadAllText($state + '\control.json') | ConvertFrom-Json
    return ($policy.enabled -is [bool] -and $policy.enabled -and
            $policy.revision -is [string] -and $policy.revision.Length -gt 0)
}

function Test-GreatHealth {
    $status = [IO.File]::ReadAllText($state + '\status.json') | ConvertFrom-Json
    $age = [DateTimeOffset]::UtcNow.ToUnixTimeSeconds() - $status.heartbeat
    return ($age -ge -1 -and $age -lt 30 -and $status.components.api.healthy -eq $true)
}

function Invoke-GreatStorageRecovery {
    # One request at most. The supervisor owns the service lock, maintenance
    # bit, identity checks, launch budgets and the protection of active work.
    $requested = $false
    for ($attempt=0; $attempt -lt 91; $attempt++) {
        if ($attempt) { Start-Sleep -Seconds 2 }
        try {
            if (-not (Test-GreatStorage)) { continue }
            if (-not (Read-GreatControl)) { return 0 }
            $task = Get-GreatGuard
            if (-not $task.Enabled) { return 0 }
            if ($task.State -eq 3 -and -not $requested) {
                if (-not (Read-GreatControl)) { return 0 }
                $null = $task.Run($null)
                $requested = $true
                continue
            }
            if ($task.State -eq 4 -and (Test-GreatHealth)) { return 0 }
        } catch [IO.IOException] {
            # A volume can be visible before the deployment is readable.
            continue
        } catch [UnauthorizedAccessException] {
            continue
        }
    }
    return 2
}

exit (Invoke-GreatStorageRecovery)
