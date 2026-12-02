"""Write one set of camera hypotheses for the ffxo.core bone overlay (fahrenheit/ffxo_overlay.json).
    python -I tools/debug/overlay_sets.py <set_index> <game_dir>
"""
import itertools
import json
import os
import sys

COLOURS = ["FFFF00FF", "FF00FFFF", "FF00FF00", "FF0080FF"]   # ABGR: magenta, yellow, green, orange
sets = []
signs = [list(s) for s in itertools.product((1, -1), repeat=3)]
for view in ("view", "inv"):
    for flip_y in (False, True):
        for sq in (False,):
            group = [dict(signs=s, view=view, flip_y=flip_y, square_x=sq) for s in signs]
            sets += [group[0:4], group[4:8]]
idx = int(sys.argv[1])
chosen = sets[idx % len(sets)]
out = []
for i, h in enumerate(chosen):
    h = dict(h)
    h["name"] = f"set{idx} #{i} signs{tuple(h['signs'])} {h['view']} flip_y={h['flip_y']} sq={h['square_x']}"
    h["colour"] = COLOURS[i]
    out.append(h)
path = os.path.join(sys.argv[2], "fahrenheit", "ffxo_overlay.json")
with open(path, "w", encoding="utf-8") as f:
    json.dump(out, f)
print(f"set {idx} of {len(sets)}: " + "; ".join(h["name"] for h in out))
