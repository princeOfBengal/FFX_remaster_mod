"""Solve a camera pose (position, yaw, pitch, roll) from labelled actor joints and known intrinsics, by least squares,
trying both the raw game space (Y down) and the Y/Z-flipped space. Prints the solved camera and the view-matrix
candidates in the dump whose camera position is closest to it.

    python -I tools/debug/solve_camera.py <ffxo_raw.json> <xscale> <yscale> <slot:joint:x:y> [...]
"""
import json
import sys

import numpy as np
from scipy.optimize import least_squares

d = json.load(open(sys.argv[1], encoding="utf-8"))
xs, ys = float(sys.argv[2]), float(sys.argv[3])
labels = [tuple(map(float, s.split(":"))) for s in sys.argv[4:]]
actors = {a["slot"]: a for a in d["actors"]}
P3 = np.array([actors[int(s)]["joints"][int(j)] for s, j, _, _ in labels])
target = np.array([[x, y] for _, _, x, y in labels])


def rot(yaw, pitch, roll):
    cy, sy, cp, sp, cr, sr = np.cos(yaw), np.sin(yaw), np.cos(pitch), np.sin(pitch), np.cos(roll), np.sin(roll)
    Ry = np.array([[cy, 0, sy], [0, 1, 0], [-sy, 0, cy]])
    Rx = np.array([[1, 0, 0], [0, cp, -sp], [0, sp, cp]])
    Rz = np.array([[cr, -sr, 0], [sr, cr, 0], [0, 0, 1]])
    return Ry @ Rx @ Rz          # camera-to-world rotation (columns = camera axes)


def project(params, pts):
    cam, (yaw, pitch, roll) = params[:3], params[3:]
    R = rot(yaw, pitch, roll)
    v = (pts - cam) @ R          # world -> camera (row vectors): v = (p - c) R
    z = -v[:, 2]                 # GL convention: camera looks down -Z
    x = xs * v[:, 0] / z
    y = ys * v[:, 1] / z
    return np.column_stack([(x + 1) * 960, (1 - y) * 540]), z


def residual(params, pts):
    scr, z = project(params, pts)
    r = (scr - target).ravel()
    return np.concatenate([r, np.minimum(z, 0) * 1000])   # keep points in front


best = []
for flip in (False, True):
    pts = P3 * np.array([1, -1, -1]) if flip else P3
    centre = pts.mean(axis=0)
    for dist in (20, 40, 70):
        for yaw0 in np.linspace(-np.pi, np.pi, 12, endpoint=False):
            for pitch0 in (-0.4, 0.0, 0.4):
                start_dir = np.array([np.sin(yaw0), 0, np.cos(yaw0)])
                x0 = np.concatenate([centre + start_dir * dist, [yaw0, pitch0, 0.0]])
                res = least_squares(residual, x0, args=(pts,), loss="soft_l1", f_scale=50)
                scr, z = project(res.x, pts)
                err = float(np.sqrt(((scr - target) ** 2).sum(axis=1)).mean())
                if np.all(z > 0):
                    best.append((err, flip, res.x, scr))
best.sort(key=lambda b: b[0])
seen = []
for err, flip, x, scr in best:
    if any(np.allclose(x[:3], s, atol=1.0) for s in seen):
        continue
    seen.append(x[:3])
    R = rot(*x[3:])
    print(f"err {err:6.1f}px flip={flip} cam pos ({x[0]:.2f},{x[1]:.2f},{x[2]:.2f}) yaw {np.degrees(x[3]):.1f} pitch {np.degrees(x[4]):.1f} "
          f"roll {np.degrees(x[5]):.1f}; fwd {(-R[:, 2]).round(3)}; screen " + " ".join(f"({a:.0f},{b:.0f})" for a, b in scr))
    if len(seen) >= 6:
        break

# compare with view matrices in the dump: camera position = translation of the camera-to-world matrix
print("\nview matrices in the dump (unique), camera positions under both readings:")
uniq = {}
for cam in d["cams"]:
    for v in cam["views"]:
        M = np.array(v["V"]).reshape(4, 4)
        key = tuple(np.round(M[3, :3], 2))
        if key in uniq:
            continue
        try:
            inv_t = np.linalg.inv(M)[3, :3]
        except np.linalg.LinAlgError:
            continue
        uniq[key] = (v["addr"], M[3, :3], inv_t)
for addr, t, it in list(uniq.values())[:40]:
    print(f"  {addr:08X}: M translation {np.round(t, 2)}, inverse translation {np.round(it, 2)}")
