<#
.SYNOPSIS
  Records or checks the hashes of the game binaries in the lab copy.

.DESCRIPTION
  Our address-dependent code only works against one exact game build. -Record writes
  docs\baseline-hashes.json; without it, the script compares the lab copy to that file and
  fails if anything differs. Executables are always SHA-256 hashed. The VBF archives (~38 GB)
  are compared by size only unless -Full is given (full hashing takes several minutes).
#>
param([switch]$Record, [switch]$Full)
. "$PSScriptRoot\common.ps1"

$game = Get-LabGameDir
$baselinePath = Join-Path $RepoRoot 'docs\baseline-hashes.json'
$exes = 'FFX.exe', 'FFX-2.exe', 'FFX&X-2_Will.exe', 'FFX&X-2_LAUNCHER.exe', 'steam_api.dll', 'fmodex.dll', 'fmod_event.dll', 'iggy_w32.dll'
$vbfs = 'data\FFX_Data.vbf', 'data\FFX2_Data.vbf', 'data\metamenu.vbf'

$current = [ordered]@{}
foreach ($f in $exes) {
    $current[$f] = [ordered]@{ size = (Get-Item (Join-Path $game $f)).Length; sha256 = (Get-FileHash (Join-Path $game $f) -Algorithm SHA256).Hash }
}
foreach ($f in $vbfs) {
    $entry = [ordered]@{ size = (Get-Item (Join-Path $game $f)).Length }
    if ($Full) { Write-Host "Hashing $f ..."; $entry.sha256 = (Get-FileHash (Join-Path $game $f) -Algorithm SHA256).Hash }
    $current[$f] = $entry
}

if ($Record) {
    $doc = [ordered]@{ depotManifest = $LabConfig.expectedDepotManifest; recorded = (Get-Date -Format 'yyyy-MM-dd'); files = $current }
    $doc | ConvertTo-Json -Depth 5 | Set-Content $baselinePath -Encoding utf8
    Write-Host "Baseline written to $baselinePath"
    return
}

if (-not (Test-Path $baselinePath)) { throw "No baseline yet. Run with -Record first." }
$baseline = (Get-Content $baselinePath -Raw | ConvertFrom-Json).files
$bad = @()
foreach ($f in $current.Keys) {
    $b = $baseline.$f
    if (-not $b) { $bad += "$f (not in baseline)"; continue }
    if ($b.size -ne $current[$f].size) { $bad += "$f (size $($current[$f].size) vs $($b.size))"; continue }
    if ($current[$f].sha256 -and $b.sha256 -and $b.sha256 -ne $current[$f].sha256) { $bad += "$f (hash differs)" }
}
if ($bad) { Write-Error ("Lab copy does not match baseline:`n  " + ($bad -join "`n  ")) }
Write-Host 'Lab copy matches the baseline.'
