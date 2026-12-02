#!/usr/bin/env bash
# Debug helper: with the lab game already launched (scripts/launch.ps1), wait for the in-engine campfire opening,
# let it play DELAY ms, pause with Esc (the scene freezes behind the menu), run the ffxo.core probes (handled on a
# timer thread while paused), screenshot, and plot the camera candidates' projected skeletons over the screenshot.
# Usage: scripts/probe-paused.sh [delay_ms] [out_prefix]
set -u
DELAY="${1:-30000}"
OUT="${2:-/f/FFX_Lab/re/shots/paused}"
GAME=/f/FFX_Lab/game
LOGS="$GAME/fahrenheit/logs"
HERE="$(cd "$(dirname "$0")/.." && pwd)"
sleep 4
D="$(ls "$LOGS" | sort | tail -1)"
L="$LOGS/$D/FFXO.Core.CoreModule.log"
until grep -q "Room changed: 348 -> 349" "$L" 2>/dev/null; do sleep 2; done
rm -f "$GAME/fahrenheit/ffxo_proj.json"
um win drive --proc FFX "sleep 3000" "focus" "sleep $DELAY" "key 0x1B" "sleep 2500" >/dev/null
touch "$GAME/fahrenheit/ffxo_probe.trigger"
for _ in $(seq 1 60); do grep -q "PoseSearch: done" "$L" && break; sleep 2; done
um win shot --exe FFX.exe "$OUT.png" >/dev/null 2>&1
grep -E "Probe:|Camera #|L2W|failed" "$L" | cut -c33-260
"$HERE/.venv/Scripts/python.exe" -I "$HERE/tools/debug/plot_proj.py" "$OUT.png" "$GAME/fahrenheit/ffxo_proj.json" "${OUT}_sheet.png"
