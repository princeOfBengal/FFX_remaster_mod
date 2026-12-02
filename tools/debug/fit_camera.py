"""Offline camera fit: test every (projection, nearby view, multiplication order, Y/Z flip) combination from an
ffxo.core raw dump (fahrenheit/ffxo_raw.json) against hand-labelled screen positions of known actors.

    python -I tools/debug/fit_camera.py <ffxo_raw.json> <slot:joint:x:y> [...] [--top 10]

Matrices in the dump are 16 floats as stored (column-major, translation in 12..14); loaded as row-vector matrices.
"""
import json
import sys

import numpy as np

args = [a for a in sys.argv[1:] if not a.startswith("--")]
top = int(sys.argv[sys.argv.index("--top") + 1]) if "--top" in sys.argv else 10
d = json.load(open(args[0], encoding="utf-8"))
labels = []
for spec in args[1:]:
    if ":" not in spec:
        continue
    slot, joint, x, y = spec.split(":")
    labels.append((int(slot), int(joint), float(x), float(y)))

actors = {a["slot"]: a for a in d["actors"]}
pts = np.array([actors[s]["joints"][j] + [1.0] for s, j, _, _ in labels])
target = np.array([[x, y] for _, _, x, y in labels])
FLIP = np.diag([1.0, -1.0, -1.0, 1.0])


def m4(v):
    return np.array(v, dtype=np.float64).reshape(4, 4)


results = []
for cam in d["cams"]:
    P = m4(cam["P"])
    for view in cam["views"]:
        V = m4(view["V"])
        try:
            Vi = np.linalg.inv(V)
        except np.linalg.LinAlgError:
            continue
        combos = {"V*P": V @ P, "V*Pt": V @ P.T, "inv(V)*P": Vi @ P, "inv(V)*Pt": Vi @ P.T, "Vt*P": V.T @ P, "Vt*Pt": V.T @ P.T}
        for name, M in combos.items():
            for flip in (False, True):
                MM = (FLIP @ M) if flip else M
                clip = pts @ MM
                w = clip[:, 3:4]
                if np.any(w <= 1e-6):
                    continue
                ndc = clip[:, :2] / w
                scr = np.column_stack([(ndc[:, 0] + 1) * 960, (1 - ndc[:, 1]) * 540])
                err = float(np.sqrt(((scr - target) ** 2).sum(axis=1)).mean())
                results.append((err, cam["proj"], view["addr"], name, flip, scr))

results.sort(key=lambda r: r[0])
for err, pa, va, name, flip, scr in results[:top]:
    print(f"err {err:7.1f}px  proj {pa:08X} view {va:08X} {name:10s} flip={flip}  " +
          " ".join(f"({x:.0f},{y:.0f})" for x, y in scr))
print(f"{len(results)} combinations tested; targets " + " ".join(f"({x:.0f},{y:.0f})" for x, y in target))
