# Shared helpers for the lab scripts. Dot-source this file: . "$PSScriptRoot\common.ps1"
$ErrorActionPreference = 'Stop'

$script:RepoRoot = Split-Path -Parent $PSScriptRoot
$script:LabConfig = Get-Content (Join-Path $RepoRoot 'lab.config.json') -Raw | ConvertFrom-Json

function Get-LabGameDir {
    if (-not (Test-Path (Join-Path $LabConfig.gameDir 'FFX.exe'))) {
        throw "No FFX.exe in lab game folder '$($LabConfig.gameDir)'. Run scripts\setup-lab.ps1 first."
    }
    return $LabConfig.gameDir
}

function Get-FahrenheitDir {
    $dir = $LabConfig.fahrenheitDir
    if (-not (Test-Path (Join-Path $dir 'bin\fhstage0.exe'))) {
        throw "Fahrenheit is not installed at '$dir' (bin\fhstage0.exe missing). Run scripts\install-fahrenheit.ps1."
    }
    return $dir
}
