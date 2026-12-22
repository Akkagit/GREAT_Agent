param([switch]$Remove)
# Compatibility entry point. The .cmd launcher also works without PowerShell.
$launcher = Join-Path $PSScriptRoot 'set-deepseek-key.cmd'
if ($Remove) {
    & $launcher --remove
} else {
    & $launcher
}
exit $LASTEXITCODE
