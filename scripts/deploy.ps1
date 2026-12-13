<#
.SYNOPSIS
  Builds the FFXO mods and copies them into the lab's Fahrenheit mods folder.

.DESCRIPTION
  Each mod is published by the Fahrenheit SDK to artifacts\deploy\<dbg|rel>\mods\<id>\.
  This script mirrors those folders into <fahrenheitDir>\mods\ and makes sure every mod id
  is listed in mods\loadorder (appended at the end, keeping any existing order).
#>
param([ValidateSet('Debug', 'Release')][string]$Configuration = 'Debug', [switch]$NoBuild)
. "$PSScriptRoot\common.ps1"

$fh = Get-FahrenheitDir
if (-not $NoBuild) {
    # native ffxo_render.dll (Win32) first: the C# build copies it into the mod folder
    $vswhere = Join-Path ${env:ProgramFiles(x86)} 'Microsoft Visual Studio\Installer\vswhere.exe'
    $msbuild = if (Test-Path $vswhere) {
        # -all: an install the installer marks incomplete can still have working C++ tools (seen with Build Tools 2026)
        & $vswhere -all -sort -products * -requires Microsoft.VisualStudio.Component.VC.Tools.x86.x64 -find 'MSBuild\**\Bin\MSBuild.exe' | Select-Object -First 1
    }
    if (-not $msbuild) { throw "Visual Studio's C++ build tools (MSBuild with the VC tools) not found: needed for src\native\ffxo_render." }
    & $msbuild (Join-Path $RepoRoot 'src\native\ffxo_render\ffxo_render.vcxproj') /p:Configuration=$Configuration /p:Platform=Win32 /nologo /v:minimal
    if ($LASTEXITCODE -ne 0) { throw "Native build failed." }
    dotnet build (Join-Path $RepoRoot 'FFXO.slnx') -c $Configuration
    if ($LASTEXITCODE -ne 0) { throw "Build failed." }
}

$cfgDir = if ($Configuration -eq 'Release') { 'rel' } else { 'dbg' }
$outMods = Join-Path $RepoRoot "artifacts\deploy\$cfgDir\mods"
if (-not (Test-Path $outMods)) { throw "No build output at $outMods." }

$labMods = Join-Path $fh 'mods'
$loadorderPath = Join-Path $labMods 'loadorder'
$loadorder = [System.Collections.Generic.List[string]]::new()
if (Test-Path $loadorderPath) { Get-Content $loadorderPath | Where-Object { $_.Trim() } | ForEach-Object { $loadorder.Add($_.Trim()) } }

foreach ($mod in Get-ChildItem $outMods -Directory) {
    $dest = Join-Path $labMods $mod.Name
    robocopy $mod.FullName $dest /MIR /NJH /NJS /NFL /NDL /NP | Out-Null
    if ($LASTEXITCODE -ge 8) { throw "Copy of $($mod.Name) failed (robocopy $LASTEXITCODE)." }
    if (-not $loadorder.Contains($mod.Name)) { $loadorder.Add($mod.Name) }
    Write-Host "Deployed $($mod.Name)"
}
Set-Content $loadorderPath -Value $loadorder -Encoding utf8

# Debug: cutscenes load from (and the in-game editor saves to) the repo's content folder, not the deployed copy
$contentPointer = Join-Path $fh 'ffxo_content_dir.txt'
if ($Configuration -eq 'Debug') { Set-Content $contentPointer -Value (Join-Path $RepoRoot 'content') -Encoding utf8 -NoNewline }
elseif (Test-Path $contentPointer) { Remove-Item $contentPointer }
Write-Host "loadorder: $($loadorder -join ', ')"
$global:LASTEXITCODE = 0  # robocopy returns 1 for "files copied"; don't leak it to callers
