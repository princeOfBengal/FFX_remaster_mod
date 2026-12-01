<#
.SYNOPSIS
  Launches the lab copy of FFX through Fahrenheit.

.PARAMETER Wait
  Pass --wait to Stage 0 so a debugger can be attached before the game starts.
.PARAMETER ExtDbg
  Pass --extdbg (needed for RenderDoc / Special K style injectors).
.PARAMETER GameArgs
  Extra arguments passed to FFX.exe after '--'.
#>
param([switch]$Wait, [switch]$ExtDbg, [string[]]$GameArgs = @())
. "$PSScriptRoot\common.ps1"

$game = Get-LabGameDir
$fh = Get-FahrenheitDir
& "$PSScriptRoot\verify-baseline.ps1"

$argsList = @('..\..\FFX.exe')
if ($Wait) { $argsList += '--wait' }
if ($ExtDbg) { $argsList += '--extdbg' }
if ($GameArgs) { $argsList += '--'; $argsList += $GameArgs }

Push-Location (Join-Path $fh 'bin')
try { & .\fhstage0.exe @argsList } finally { Pop-Location }
