<#
.SYNOPSIS
  Creates (or refreshes) the clean lab copy of the game used for all mod development.

.DESCRIPTION
  Copies the Steam install to the lab folder from lab.config.json, leaving out:
  backups, the data.zip / UnX_Res.zip archives, ffgriever's dinput8 loader, UnX / Special K,
  and the existing texture/model mod folders. The real Steam install is never modified.
  Then writes steam_appid.txt so the copy runs directly (Steam must be running and own the game).
#>
param(
    [string]$SteamInstall = 'C:\Program Files (x86)\Steam\steamapps\common\FINAL FANTASY FFX&FFX-2 HD Remaster'
)
. "$PSScriptRoot\common.ps1"

$dst = $LabConfig.gameDir
New-Item -ItemType Directory -Force (Split-Path $dst -Parent) | Out-Null
$log = Join-Path (Split-Path $dst -Parent) 'robocopy.log'

robocopy $SteamInstall $dst /E /COPY:DAT /R:1 /W:1 /NP /NFL /NDL `
    /XF data.zip UnX_Res.zip *.bak *.Backup dinput8.dll hook.ini hook.log dxgi.dll dxgi.ini default_dxgi.ini `
        unx.dll UnX*.ini default_UnX.ini OUTPUT.TXT simpleLog.dll `
    /XD "$SteamInstall\modules" "$SteamInstall\UnX_Res" "$SteamInstall\logs" "$SteamInstall\Version" `
        "$SteamInstall\data\mods" "$SteamInstall\data\mods_disabled" "$SteamInstall\data\mods_disabled_x2" `
    /LOG:$log
if ($LASTEXITCODE -ge 8) { throw "robocopy failed with exit code $LASTEXITCODE (see $log)" }

Set-Content -Path (Join-Path $dst 'steam_appid.txt') -Value $LabConfig.steamAppId -NoNewline -Encoding ascii
Write-Host "Lab copy ready at $dst. Next: scripts\verify-baseline.ps1 -Record"
$global:LASTEXITCODE = 0  # robocopy returns 1 for "files copied"
