# Independent of the live disk, controller and scheduler.
$ErrorActionPreference = 'Stop'
$file = Join-Path (Split-Path -Parent $PSScriptRoot) 'storage-recovery.ps1'
$body = [IO.File]::ReadAllText($file).Replace('exit (Invoke-GreatStorageRecovery)','')
if ($body -match 'Start-Process|Stop-Process|\.Stop\(|Set-Content|WriteAllText') {
    throw 'The task must only request the supervisor.'
}
. ([scriptblock]::Create($body)) -VolumeId ([guid]::Empty) -Owner 'fixture'
function Start-Sleep { param($Seconds) $script:ticks++ }
function Test-GreatStorage { return $script:ticks -ge $script:readyAt }
function Read-GreatControl { $script:reads++; return $script:reads -lt $script:stopAt }
function Get-GreatGuard { return $script:task }
function Test-GreatHealth { return $script:ticks -ge $script:healthyAt }
$script:healthyAt = 12
function Invoke-GreatCase($label,$readyAt,$stopAt,$enabled,$taskState,$expectedRuns,$expectedCode) {
    $script:readyAt = $readyAt
    $script:stopAt = $stopAt
    $script:ticks = 0
    $script:reads = 0
    $script:runs = 0
    $script:task = [pscustomobject]@{Enabled=$enabled;State=$taskState}
    $script:task | Add-Member ScriptMethod Run { param($unused) $script:runs++; $this.State=4 }
    $result = Invoke-GreatStorageRecovery
    if ($result -ne $expectedCode -or $script:runs -ne $expectedRuns) {
        throw "$label returned $result with $script:runs requests"
    }
    if ($readyAt -gt 90 -and $script:reads) { throw 'Read from unavailable storage.' }
    Write-Output "PASS $label"
}
Invoke-GreatCase 'wait for mount, request at most once' 8 1000 $true 3 1 0
Invoke-GreatCase 'running guard' 0 1000 $true 4 0 0
Invoke-GreatCase 'unavailable or wrong disk' 100 1000 $true 3 0 2
Invoke-GreatCase 'maintenance mode' 0 1 $true 3 0 0
Invoke-GreatCase 'maintenance starts while checking' 0 2 $true 3 0 0
Invoke-GreatCase 'disabled guard' 0 1000 $false 3 0 0
Invoke-GreatCase 'queued guard' 0 1000 $true 2 0 2
$script:healthyAt = 1000
Invoke-GreatCase 'stale health without killing a live guard' 0 1000 $true 4 0 2
