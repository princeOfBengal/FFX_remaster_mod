<#
.SYNOPSIS
  Builds and runs the offline checks of the hair and cloth solver (src\native\ffxo_render\physics.h).

.DESCRIPTION
  Compiles src\native\ffxo_render\tests\physics_test.cpp (32-bit, as the game) with Visual Studio's C++ tools into
  src\native\ffxo_render\bin\tests\ and runs it, with content\models\render\build\tidus.fxm when that has been built
  (tools\render\fxm.py build). Exits with the test's exit code.
#>
. "$PSScriptRoot\common.ps1"

$vswhere = Join-Path ${env:ProgramFiles(x86)} 'Microsoft Visual Studio\Installer\vswhere.exe'
$vcvars = if (Test-Path $vswhere) {
    & $vswhere -all -sort -products * -requires Microsoft.VisualStudio.Component.VC.Tools.x86.x64 -find 'VC\Auxiliary\Build\vcvars32.bat' | Select-Object -First 1
}
if (-not $vcvars) { throw "Visual Studio's C++ build tools (vcvars32.bat) not found." }

$src = Join-Path $RepoRoot 'src\native\ffxo_render\tests\physics_test.cpp'
$out = Join-Path $RepoRoot 'src\native\ffxo_render\bin\tests'
New-Item -ItemType Directory -Force $out | Out-Null
$exe = Join-Path $out 'physics_test.exe'
cmd /c "`"$vcvars`" >nul 2>nul && cl /nologo /std:c++20 /EHsc /O2 /W4 /WX /Fo`"$out\\`" /Fe`"$exe`" `"$src`""
if ($LASTEXITCODE -ne 0) { throw "physics_test did not build." }

$model = Join-Path $RepoRoot 'content\models\render\build\tidus.fxm'
if (Test-Path $model) { & $exe $model } else { & $exe }
exit $LASTEXITCODE
