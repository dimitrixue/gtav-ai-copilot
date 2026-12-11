<#
.SYNOPSIS
Builds, checks status, deploys, enables, or safely rolls back GTA V telemetry mod plugins.
Read-only in Status/Build mode; modifies the game directory ONLY when Deploy, Enable, or Disable is requested.
#>
[CmdletBinding()]
param(
    [ValidateSet('Status', 'Build', 'Deploy', 'Enable', 'Disable')]
    [string]$Action = 'Status',
    [string]$GamePath,
    [switch]$UseXInputLoader,
    [switch]$CopyArgsTxt,
    [switch]$IncludeRampage
)

$ErrorActionPreference = 'Stop'
$CopilotRoot = Split-Path -Parent $PSScriptRoot
$WorkspaceRoot = Split-Path -Parent $CopilotRoot
$SourceCs = Join-Path $CopilotRoot 'gtav-telemetry-mod\GTAVTelemetryServer.cs'
$BuildDir = Join-Path $CopilotRoot 'build'
$BuiltDll = Join-Path $BuildDir 'GTAVTelemetryServer.dll'

function Safe-TestPath([string]$Path, [string]$PathType = 'Any') {
    if (-not $Path) { return $false }
    try {
        if ($PathType -eq 'Leaf') {
            if ([System.IO.File]::Exists($Path)) { return $true }
        } elseif ($PathType -eq 'Container') {
            if ([System.IO.Directory]::Exists($Path)) { return $true }
        } else {
            if ([System.IO.File]::Exists($Path) -or [System.IO.Directory]::Exists($Path)) { return $true }
        }
        if ($PathType -eq 'Any') {
            return (Test-Path -LiteralPath $Path -ErrorAction SilentlyContinue)
        }
        return (Test-Path -LiteralPath $Path -PathType $PathType -ErrorAction SilentlyContinue)
    } catch {
        return $false
    }
}

function Resolve-GtaGamePath([string]$ExplicitPath) {
    if ($ExplicitPath) {
        if (-not (Safe-TestPath $ExplicitPath 'Container')) {
            throw "Game directory not found: $ExplicitPath"
        }
        return (Resolve-Path -LiteralPath $ExplicitPath).Path
    }
    if ($env:GTAV_GAME_PATH -and (Safe-TestPath $env:GTAV_GAME_PATH 'Container')) {
        return (Resolve-Path -LiteralPath $env:GTAV_GAME_PATH).Path
    }

    $steamRoots = [System.Collections.Generic.List[string]]::new()
    $regSteam = try { Get-ItemPropertyValue -Path 'HKCU:\Software\Valve\Steam' -Name SteamPath -ErrorAction SilentlyContinue } catch { $null }
    if ($regSteam) { $steamRoots.Add($regSteam) }
    $steamRoots.Add('E:\LegionZone\zzzapp\steam\install')
    $steamRoots.Add('D:\steam')
    $steamRoots.Add('C:\Program Files (x86)\Steam')
    $steamRoots.Add('C:\Program Files\Steam')

    $libRoots = [System.Collections.Generic.List[string]]::new()
    foreach ($sr in ($steamRoots | Select-Object -Unique)) {
        if (-not $sr) { continue }
        $libRoots.Add($sr)
        $vdf = Join-Path $sr 'steamapps\libraryfolders.vdf'
        if (Safe-TestPath $vdf 'Leaf') {
            $lines = try { Get-Content -LiteralPath $vdf -ErrorAction SilentlyContinue } catch { @() }
            foreach ($line in $lines) {
                if ($line -match '"path"\s+"([^"]+)"') {
                    $libRoots.Add(($Matches[1] -replace '\\\\', '\'))
                }
            }
        }
    }

    foreach ($lib in ($libRoots | Select-Object -Unique)) {
        foreach ($sub in @('Grand Theft Auto V Enhanced', 'Grand Theft Auto V')) {
            $cand = Join-Path $lib "steamapps\common\$sub"
            if (-not (Safe-TestPath $cand 'Container')) { continue }
            $entries = try { @(Get-ChildItem -LiteralPath $cand -ErrorAction SilentlyContinue | ForEach-Object { $_.Name.ToLowerInvariant() }) } catch { @() }
            if (($entries -contains 'gta5_enhanced.exe') -or ($entries -contains 'gta5.exe') -or ($entries -contains 'scripthookv.dll') -or ($entries -contains 'dinput8.dll.disabled')) {
                return $cand
            }
        }
    }
    return $null
}

function Get-GameExeInfo([string]$Dir) {
    if (-not $Dir) { return $null }
    foreach ($exe in @('GTA5_Enhanced.exe', 'GTA5.exe')) {
        $p = Join-Path $Dir $exe
        $exists = @(Get-ChildItem -LiteralPath $Dir -Filter $exe -ErrorAction SilentlyContinue).Count -gt 0
        if ($exists) {
            $ver = 'Unknown'
            try {
                $verInfo = [System.Diagnostics.FileVersionInfo]::GetVersionInfo($p)
                if ($verInfo -and $verInfo.FileVersion) { $ver = $verInfo.FileVersion.Trim() }
            } catch {
                $ver = 'Unavailable (access restricted)'
            }
            return [pscustomobject]@{
                Edition = if ($exe -eq 'GTA5_Enhanced.exe') { 'Enhanced' } else { 'Legacy' }
                Exe = $exe
                Version = $ver
            }
        }
    }
    return $null
}

function Find-Shvdn3Dll([string]$Dir) {
    $candidates = [System.Collections.Generic.List[string]]::new()
    if ($Dir) { $candidates.Add((Join-Path $Dir 'ScriptHookVDotNet3.dll')) }
    $info = Get-GameExeInfo $Dir
    $bundledReference = if ($info -and $info.Edition -eq 'Legacy') {
        'gta-mod-downloads\shvdn-nightly.201-backup-20261108-023917037\ScriptHookVDotNet3.dll'
    } else {
        'gta-mod-downloads\enhanced-2026-12-06\prepared\shvdne\ScriptHookVDotNet3.dll'
    }
    $candidates.Add((Join-Path $WorkspaceRoot $bundledReference))
    foreach ($c in $candidates) {
        if (-not (Safe-TestPath $c 'Leaf')) { continue }
        try {
            $fs = [System.IO.File]::OpenRead($c)
            $fs.Dispose()
            return $c
        } catch {
        }
    }
    throw "Could not find a readable ScriptHookVDotNet3.dll to reference during C# compilation."
}

function Invoke-TelemetryBuild([string]$Dir) {
    if (-not (Test-Path -LiteralPath $SourceCs -PathType Leaf)) {
        throw "Telemetry source not found: $SourceCs"
    }
    $cscPath = Join-Path $env:WINDIR 'Microsoft.NET\Framework64\v4.0.30319\csc.exe'
    if (-not (Safe-TestPath $cscPath 'Leaf')) {
        $cscObj = Get-ChildItem (Join-Path $env:WINDIR 'Microsoft.NET\Framework64') -Filter 'csc.exe' -Recurse -ErrorAction SilentlyContinue |
            Sort-Object FullName -Descending |
            Select-Object -First 1
        $cscPath = if ($cscObj) { $cscObj.FullName } else { $null }
    }
    if (-not $cscPath) {
        throw "64-bit .NET Framework csc.exe not found under $env:WINDIR\Microsoft.NET\Framework64"
    }
    $refDll = Find-Shvdn3Dll $Dir
    New-Item -ItemType Directory -Path $BuildDir -Force | Out-Null
    Write-Host "Building GTAVTelemetryServer.cs using $cscPath"
    Write-Host "Reference: $refDll"
    & $cscPath /nologo /target:library "/out:$BuiltDll" "/r:$refDll" /r:System.Drawing.dll /r:System.Web.Extensions.dll $SourceCs
    if ($LASTEXITCODE -ne 0) {
        throw "C# compilation failed with exit code $LASTEXITCODE"
    }
    Write-Host "Build succeeded: $BuiltDll"
}

function Invoke-TelemetryDeploy([string]$Dir) {
    if (-not $Dir) { throw "Game directory not found. Pass -GamePath explicitly." }
    Invoke-TelemetryBuild $Dir
    $scriptsDir = Join-Path $Dir 'scripts'
    New-Item -ItemType Directory -Path $scriptsDir -Force | Out-Null
    $targetDll = Join-Path $scriptsDir 'GTAVTelemetryServer.dll'
    if ((Safe-TestPath $targetDll 'Leaf') -and -not (Safe-TestPath "$targetDll.bak" 'Leaf')) {
        Copy-Item -LiteralPath $targetDll -Destination "$targetDll.bak"
    }
    Copy-Item -LiteralPath $BuiltDll -Destination $targetDll -Force
    Write-Host "Deployed fresh telemetry DLL to: $targetDll"
}

function Enable-Pair([string]$Dir, [string]$ActiveName) {
    $activePath = Join-Path $Dir $ActiveName
    $disabledPath = Join-Path $Dir "$ActiveName.disabled"
    if (Test-Path -LiteralPath $activePath -PathType Leaf) {
        Write-Host "[OK] Already active: $ActiveName"
        return $true
    }
    if (Test-Path -LiteralPath $disabledPath -PathType Leaf) {
        Move-Item -LiteralPath $disabledPath -Destination $activePath -Force
        Write-Host "[ENABLED] $ActiveName.disabled -> $ActiveName"
        return $true
    }
    return $false
}

function Disable-Pair([string]$Dir, [string]$ActiveName) {
    $activePath = Join-Path $Dir $ActiveName
    $disabledPath = Join-Path $Dir "$ActiveName.disabled"
    if (Test-Path -LiteralPath $activePath -PathType Leaf) {
        Move-Item -LiteralPath $activePath -Destination $disabledPath -Force
        Write-Host "[DISABLED] $ActiveName -> $ActiveName.disabled"
    }
}

function Extract-FromScriptHookZip([string]$Dir, [string]$EntryName, [string]$DestName) {
    $zips = @(Get-ChildItem -LiteralPath (Join-Path $WorkspaceRoot 'gta-mod-downloads') -Filter 'ScriptHookV*.zip' -File -ErrorAction SilentlyContinue | Sort-Object LastWriteTime -Descending)
    Add-Type -AssemblyName System.IO.Compression.FileSystem
    foreach ($package in $zips) {
        $zip = [System.IO.Compression.ZipFile]::OpenRead($package.FullName)
        try {
            if (-not $zip.GetEntry('bin/ScriptHookV.dll')) { continue }
            $entry = $zip.GetEntry($EntryName)
            if (-not $entry) { continue }
            $dest = Join-Path $Dir $DestName
            [System.IO.Compression.ZipFileExtensions]::ExtractToFile($entry, $dest, $false)
            Write-Host "[EXTRACTED] $($package.Name): $EntryName -> $dest"
            return $true
        } finally {
            $zip.Dispose()
        }
    }
    Write-Warning "No Script Hook V archive under gta-mod-downloads contains $EntryName."
    return $false
}

function Show-Status([string]$Dir) {
    Write-Host "=== GTA V Telemetry Mod Status ==="
    if (-not $Dir) {
        Write-Warning "Could not locate GTA V / GTA V Enhanced installation directory automatically."
        return
    }
    $exeInfo = Get-GameExeInfo $Dir
    Write-Host "Game Dir : $Dir"
    if ($exeInfo) {
        Write-Host "Edition  : $($exeInfo.Edition) ($($exeInfo.Exe)) Version=$($exeInfo.Version)"
    }
    $dirLookup = @{}
    foreach ($sub in @($Dir, (Join-Path $Dir 'scripts'))) {
        $items = try { Get-ChildItem -LiteralPath $sub -File -ErrorAction SilentlyContinue } catch { @() }
        foreach ($it in $items) {
            $rel = if ($sub -eq $Dir) { $it.Name } else { "scripts\$($it.Name)" }
            $dirLookup[$rel.ToLowerInvariant()] = $it
        }
    }

    foreach ($f in @('ScriptHookV.dll', 'dinput8.dll', 'xinput1_4.dll', 'args.txt', 'ScriptHookVDotNet.asi', 'ScriptHookVDotNet-Loader.asi', 'ScriptHookVDotNet2.dll', 'ScriptHookVDotNet3.dll', 'MinHook.x64.dll', 'Rampage.asi', 'scripts\GTAVTelemetryServer.dll')) {
        $ap = Join-Path $Dir $f
        $dp = Join-Path $Dir "$f.disabled"
        $fk = $f.ToLowerInvariant()
        $dk = "$fk.disabled"
        if ($dirLookup.ContainsKey($fk)) {
            $item = $dirLookup[$fk]
            Write-Host ("[ACTIVE  ] {0} ({1} bytes, {2})" -f $f, $item.Length, $item.LastWriteTime)
        } elseif ($dirLookup.ContainsKey($dk)) {
            Write-Host ("[DISABLED] {0}.disabled" -f $f)
        } elseif (Safe-TestPath $ap 'Leaf') {
            $item = Get-Item -LiteralPath $ap
            Write-Host ("[ACTIVE  ] {0} ({1} bytes, {2})" -f $f, $item.Length, $item.LastWriteTime)
        } elseif (Safe-TestPath $dp 'Leaf') {
            Write-Host ("[DISABLED] {0}.disabled" -f $f)
        } else {
            Write-Host ("[MISSING ] {0}" -f $f)
        }
    }
    $tJson = Join-Path $env:TEMP 'gtav_ai_telemetry.json'
    $tLoaded = Join-Path $env:TEMP 'gtav_telemetry_mod_loaded.txt'
    $tErr = Join-Path $env:TEMP 'gtav_telemetry_mod_error.log'
    Write-Host ("Telemetry JSON : {0}" -f $(if (Safe-TestPath $tJson 'Leaf') { $tJson } else { 'NOT FOUND' }))
    Write-Host ("Mod Loaded Mark: {0}" -f $(if (Safe-TestPath $tLoaded 'Leaf') { $tLoaded } else { 'NOT FOUND' }))
    Write-Host ("Mod Error Log  : {0}" -f $(if (Safe-TestPath $tErr 'Leaf') { $tErr } else { 'NONE' }))
}

$resolvedGame = Resolve-GtaGamePath $GamePath

switch ($Action) {
    'Status' {
        Show-Status $resolvedGame
    }
    'Build' {
        Invoke-TelemetryBuild $resolvedGame
    }
    'Deploy' {
        Invoke-TelemetryDeploy $resolvedGame
    }
    'Enable' {
        if (-not $resolvedGame) { throw "Game directory not found. Pass -GamePath explicitly." }
        $info = Get-GameExeInfo $resolvedGame
        if (-not $info) { throw "No GTA V executable found in $resolvedGame." }
        if (Get-Process -Name ([IO.Path]::GetFileNameWithoutExtension($info.Exe)) -ErrorAction SilentlyContinue) {
            throw 'Quit GTA V before enabling its telemetry loader.'
        }
        $loader = if ($UseXInputLoader -or $info.Edition -eq 'Enhanced') { 'xinput1_4.dll' } else { 'dinput8.dll' }
        Invoke-TelemetryDeploy $resolvedGame
        if ($CopyArgsTxt -and -not (Safe-TestPath (Join-Path $resolvedGame 'args.txt') 'Leaf')) {
            Extract-FromScriptHookZip $resolvedGame 'bin/args.txt' 'args.txt' | Out-Null
        }
        $shvdnOk = (Enable-Pair $resolvedGame 'ScriptHookVDotNet.asi') -or (Enable-Pair $resolvedGame 'ScriptHookVDotNet-Loader.asi')
        if (-not $shvdnOk) { throw 'No ScriptHookVDotNet.asi / Loader was enabled or found.' }
        $asiOk = Enable-Pair $resolvedGame $loader
        if (-not $asiOk -and $loader -eq 'xinput1_4.dll') {
            $asiOk = Extract-FromScriptHookZip $resolvedGame 'bin/xinput1_4.dll' $loader
        }
        if (-not $asiOk) { throw "Could not enable the $loader ASI loader for $($info.Edition)." }
        if ($IncludeRampage) {
            Enable-Pair $resolvedGame 'Rampage.asi' | Out-Null
        }
        Write-Host ""
        Write-Host "Next steps:"
        Write-Host "  1. Ensure BattlEye is disabled (offline Story Mode / -nobattleye)."
        Write-Host "  2. Launch GTA V Story Mode and load into a playable character."
        Write-Host "  3. If GTA V refuses to launch cleanly, rollback immediately with:"
        Write-Host "     powershell -ExecutionPolicy Bypass -File .\scripts\manage_telemetry_mod.ps1 -Action Disable"
    }
    'Disable' {
        if (-not $resolvedGame) { throw "Game directory not found. Pass -GamePath explicitly." }
        Disable-Pair $resolvedGame 'dinput8.dll'
        Disable-Pair $resolvedGame 'xinput1_4.dll'
        Disable-Pair $resolvedGame 'ScriptHookVDotNet.asi'
        Disable-Pair $resolvedGame 'ScriptHookVDotNet-Loader.asi'
        Disable-Pair $resolvedGame 'Rampage.asi'
        Write-Host "All hook loaders disabled cleanly."
    }
}
