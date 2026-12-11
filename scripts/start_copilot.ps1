[CmdletBinding()]
param(
    [switch]$Hidden,
    [switch]$ResetPosition,
    [switch]$SelfTest,
    [switch]$Windowless
)

$ErrorActionPreference = 'Stop'
$RepoRoot = Split-Path -Parent $PSScriptRoot
$Entry = Join-Path $RepoRoot 'copilot_app\overlay_ui.py'
$VenvPy = Join-Path $RepoRoot '.venv\Scripts\python.exe'
$VenvPyw = Join-Path $RepoRoot '.venv\Scripts\pythonw.exe'

if (-not (Test-Path -LiteralPath $Entry)) {
    throw "Entry script not found: $Entry"
}

$PythonExe = $null
if ($Windowless -and (Test-Path -LiteralPath $VenvPyw)) {
    $PythonExe = $VenvPyw
} elseif (Test-Path -LiteralPath $VenvPy) {
    $PythonExe = $VenvPy
} else {
    $cmd = Get-Command python -ErrorAction SilentlyContinue
    if ($cmd) { $PythonExe = $cmd.Source }
}

if (-not $PythonExe) {
    throw "Python executable not found. Create .venv in $RepoRoot and install requirements.txt first."
}

$ArgsList = [System.Collections.Generic.List[string]]::new()
$ArgsList.Add($Entry)
if ($Hidden) { $ArgsList.Add('--hidden') }
if ($ResetPosition) { $ArgsList.Add('--reset-position') }
if ($SelfTest) { $ArgsList.Add('--self-test') }

if ($Windowless) {
    $QuotedArgs = @($ArgsList | ForEach-Object {
        if ($_ -match '\s') { '"' + $_ + '"' } else { $_ }
    })
    Start-Process -FilePath $PythonExe -ArgumentList $QuotedArgs -WorkingDirectory $RepoRoot
    Write-Host "Started GTA V AI Copilot in background mode ($PythonExe)."
} else {
    & $PythonExe @ArgsList
    exit $LASTEXITCODE
}
