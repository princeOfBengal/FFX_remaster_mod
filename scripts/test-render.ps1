<#
.SYNOPSIS
  Builds and runs the offline checks of the renderer's game-free parts: the hair and cloth solver (physics.h, plan A5)
  and the face (face.h, plan A6).

.DESCRIPTION
  Compiles each src\native\ffxo_render\tests\*_test.cpp (32-bit, as the game) with Visual Studio's C++ tools into
  src\native\ffxo_render\bin\tests\ and runs it, with content\models\render\build\tidus.fxm when that has been built
  (tools\render\fxm.py build). Exits with 1 if any test fails.
#>
. "$PSScriptRoot\common.ps1"

$vswhere = Join-Path ${env:ProgramFiles(x86)} 'Microsoft Visual Studio\Installer\vswhere.exe'
$vcvars = if (Test-Path $vswhere) {
    & $vswhere -all -sort -products * -requires Microsoft.VisualStudio.Component.VC.Tools.x86.x64 -find 'VC\Auxiliary\Build\vcvars32.bat' | Select-Object -First 1
}
if (-not $vcvars) { throw "Visual Studio's C++ build tools (vcvars32.bat) not found." }

$out = Join-Path $RepoRoot 'src\native\ffxo_render\bin\tests'
New-Item -ItemType Directory -Force $out | Out-Null
$model = Join-Path $RepoRoot 'content\models\render\build\tidus.fxm'
$failed = 0
foreach ($src in Get-ChildItem (Join-Path $RepoRoot 'src\native\ffxo_render\tests\*_test.cpp')) {
    $exe = Join-Path $out ($src.BaseName + '.exe')
    Write-Host "== $($src.BaseName)"
    cmd /c "`"$vcvars`" >nul 2>nul && cl /nologo /std:c++20 /EHsc /O2 /W4 /WX /Fo`"$out\\`" /Fe`"$exe`" `"$($src.FullName)`""
    if ($LASTEXITCODE -ne 0) { throw "$($src.BaseName) did not build." }
    if (Test-Path $model) { & $exe $model } else { & $exe }
    if ($LASTEXITCODE -ne 0) { $failed++ }
}
if ($failed) { Write-Host "$failed test program(s) failed"; exit 1 }
exit 0
