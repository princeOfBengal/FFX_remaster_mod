#!/usr/bin/env bash
# Debug helper: with the lab game already launched (scripts/launch.ps1), start a NEW GAME from the title screen,
# wait for the in-engine campfire opening (room 349, party on screen), drop the ffxo.core probe trigger file and
# print the probe's log lines. Needs the universal-modder `um` tool and a debug build of ffxo.core.
# Usage: scripts/probe-campfire.sh [lab_game_dir] [grep_pattern]
set -u
GAME="${1:-/f/FFX_Lab/game}"
PATTERN="${2:-PoseSearch|PoseLink|PoseProbe}"
LOGS="$GAME/fahrenheit/logs"
sleep 3
D="$(ls "$LOGS" | sort | tail -1)"
L="$LOGS/$D/FFXO.Core.CoreModule.log"
until grep -q "Room changed: 348 -> 349" "$L" 2>/dev/null; do sleep 2; done
# title attract -> Enter, Esc, Enter starts a new game; the campfire scene needs a few seconds to load models
um win drive --proc FFX "sleep 9000" "focus" "key 0x0D" "sleep 2500" "key 0x1B" "sleep 1500" "key 0x0D" "sleep 8000" >/dev/null
touch "$GAME/fahrenheit/ffxo_probe.trigger"
for _ in $(seq 1 90); do
    grep -q "PoseSearch: done" "$L" && break
    tasklist //FI "IMAGENAME eq FFX.exe" | grep -q FFX.exe || { echo "GAME EXITED"; break; }
    sleep 2
done
sleep 2
grep -E "$PATTERN" "$L" | cut -c33-1200
