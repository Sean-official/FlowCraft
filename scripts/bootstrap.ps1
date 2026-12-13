param([switch]$Media)
$ErrorActionPreference = 'Stop'
Push-Location -LiteralPath (Split-Path -Parent $PSScriptRoot)
try {
    $options = @('sync', '--locked', '--extra', 'windows', '--extra', 'dev')
    if ($Media) { $options += @('--extra', 'media') }
    & uv @options
    if ($LASTEXITCODE -ne 0) { throw 'Python dependency installation failed.' }
    Write-Output 'Ready. Run .\scripts\start-ui.ps1 to build and start FlowCraft.'
} finally {
    Pop-Location
}
