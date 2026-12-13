param([ValidateSet(8765)][int]$Port = 8765, [string[]]$Workspace = @(), [switch]$ChooseWorkspace, [string]$ProjectsFile = '', [string]$ComputerCapabilities = '')
$ErrorActionPreference = 'Stop'
$projectRoot = Split-Path -Parent $PSScriptRoot
$Workspace = @($Workspace | Where-Object { $_ })
if ($ProjectsFile) {
    if ($Workspace.Count -or $ChooseWorkspace) { throw 'Use -ProjectsFile or choose workspace folders.' }
    $ProjectsFile = (Resolve-Path -LiteralPath $ProjectsFile).Path
}
if ($ComputerCapabilities) {
    $ComputerCapabilities = (Resolve-Path -LiteralPath $ComputerCapabilities).Path
}
if ($ChooseWorkspace) {
    if ($Workspace.Count) { throw 'Use -Workspace or -ChooseWorkspace.' }
    Add-Type -AssemblyName System.Windows.Forms
    $picker = New-Object System.Windows.Forms.FolderBrowserDialog
    try {
        $picker.Description = 'Choose the FlowCraft workspace folder.'
        $picker.ShowNewFolderButton = $false
        if ($picker.ShowDialog() -ne [System.Windows.Forms.DialogResult]::OK) { return }
        $Workspace = @($picker.SelectedPath)
    } finally { $picker.Dispose() }
}
Push-Location -LiteralPath $projectRoot
try {
    if (-not (Test-Path -LiteralPath '.venv/Scripts/python.exe')) { throw 'Run scripts/bootstrap.ps1 first.' }
    if (-not (Test-Path -LiteralPath 'frontend/node_modules')) {
        npm.cmd ci --prefix frontend --no-audit --no-fund
        if ($LASTEXITCODE -ne 0) { throw 'Frontend installation failed' }
    }
    npm.cmd run build --prefix frontend
    if ($LASTEXITCODE -ne 0) { throw 'Frontend build failed' }
    $launchArgs = @('-X', 'utf8', '-m', 'flowcraft', 'serve', '--port', $Port)
    foreach ($folder in $Workspace) { $launchArgs += @('--workspace', $folder) }
    if ($ProjectsFile) { $launchArgs += @('--projects-file', $ProjectsFile) }
    if ($ComputerCapabilities) { $launchArgs += @('--computer-capabilities', $ComputerCapabilities) }
    & .venv/Scripts/python.exe @launchArgs
    if ($LASTEXITCODE -ne 0) { throw 'Local server stopped with an error' }
} finally { Pop-Location }
