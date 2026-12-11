<#
.SYNOPSIS
Creates or removes a Desktop Windows shortcut (.lnk) for GTA V AI Copilot.
Does NOT touch Windows startup / auto-run registry keys or Startup folders.
#>
[CmdletBinding()]
param(
    [string]$ShortcutHotkey = 'Ctrl+Alt+G',
    [switch]$StartHidden,
    [switch]$Remove
)

$ErrorActionPreference = 'Stop'
$Desktop = [Environment]::GetFolderPath('Desktop')
$LinkPath = Join-Path $Desktop 'GTA V AI 战术助手.lnk'

if ($Remove) {
    if (Test-Path -LiteralPath $LinkPath) {
        Remove-Item -LiteralPath $LinkPath -Force
        Write-Host "Removed Desktop shortcut: $LinkPath"
    } else {
        Write-Host "Desktop shortcut not found: $LinkPath"
    }
    exit 0
}

$RepoRoot = Split-Path -Parent $PSScriptRoot
$VenvPyw = Join-Path $RepoRoot '.venv\Scripts\pythonw.exe'
$VenvPy = Join-Path $RepoRoot '.venv\Scripts\python.exe'
$Entry = Join-Path $RepoRoot 'copilot_app\overlay_ui.py'

if (Test-Path -LiteralPath $VenvPyw) {
    $Target = $VenvPyw
    $Args = "`"$Entry`""
} elseif (Test-Path -LiteralPath $VenvPy) {
    $Target = $VenvPy
    $Args = "`"$Entry`""
} else {
    $Target = Join-Path $RepoRoot 'scripts\start_copilot.bat'
    $Args = '--windowless'
}

if ($StartHidden) {
    $Args = "$Args --hidden"
}

$WshShell = New-Object -ComObject WScript.Shell
$Shortcut = $WshShell.CreateShortcut($LinkPath)
$Shortcut.TargetPath = $Target
$Shortcut.Arguments = $Args.Trim()
$Shortcut.WorkingDirectory = $RepoRoot
$Shortcut.Description = '启动或唤醒 GTA V AI 战术助手（不影响开机自启）'
if ($ShortcutHotkey) {
    try {
        $Shortcut.Hotkey = $ShortcutHotkey
    } catch {
        Write-Warning "Could not bind shortcut hotkey '$ShortcutHotkey': $($_.Exception.Message). Shortcut will still be created without global hotkey."
        $ShortcutHotkey = ''
    }
}
$Shortcut.Save()

Write-Host "Created Desktop shortcut: $LinkPath"
Write-Host "Target: $Target $Args"
if ($ShortcutHotkey) {
    Write-Host "Windows global launch shortcut: $ShortcutHotkey (冷启动软件；若软件已运行可按 F10 显隐悬浮窗)"
}
