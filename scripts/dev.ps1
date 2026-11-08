param(
    [ValidateSet('setup','run','demo','test','smoke','package')]
    [string]$Action = 'demo',
    [string]$Distribution = 'Ubuntu-24.04'
)
$ErrorActionPreference = 'Stop'
Push-Location -LiteralPath (Split-Path -Parent $PSScriptRoot)
try {
    & wsl.exe -d $Distribution -- bash scripts/dev.sh $Action
    $appExitCode = $LASTEXITCODE
} finally {
    Pop-Location
}
exit $appExitCode
