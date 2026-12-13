#!/usr/bin/env python3
"""Our runtime character models (.fxm) for the sidecar renderer (plan 5.2, milestone A3).

    .venv\\Scripts\\python.exe -I tools\\render\\fxm.py build          # every content/models/render/*.json
    .venv\\Scripts\\python.exe -I tools\\render\\fxm.py info <file.fxm>

A spec (content/models/render/<name>.json) says which actor the model replaces and where its geometry comes from:

    {"chr": 1, "source": "c001", "parts": [{"name": "hair", "segments": [0, 1, 2, 3], "colour": [0.86, 0.72, 0.38]}, ...]}

- "chr": the actor's chr_id (1 = Tidus) whose draws are hidden and replaced.
- "source": a game model name (or a .dae.phyre path). For now the geometry is the game's own model, skinned to the
  game's skeleton; models authored in glTF come later (plan 5.2, "Model format").
- "parts": a flat colour per group of segments (no textures until A4); segments not listed get the last part's colour.

The output, content/models/render/build/<name>.fxm, is made from the game's files, so it is gitignored. The core
project ships it as resources/models/<name>.fxm, next to the spec.

File layout (little-endian), all in the game's model space (Y down, game units):
    header   'FXM1', version 1, joint count, vertex count, index count, submesh count, 2 reserved u32
    joints   per joint: name (32 bytes, NUL padded), parent (i32), inverse bind matrix (16 floats, the game's
             column-major layout, i.e. row-vector form when read row by row)
    submeshes per submesh: first index, index count, source segment (u32 each), colour (4 floats)
    vertices per vertex (56 bytes): position (3 floats), normal (3 floats), uv (2 floats),
             joints (4 x u16, hierarchy indices), weights (4 floats, summing to 1)
    indices  u32 each, relative to the start of the vertex array
"""
from __future__ import annotations

import argparse
import json
import struct
import sys
from pathlib import Path

import numpy as np

HERE = Path(__file__).resolve().parent
ROOT = HERE.parent.parent
sys.path.insert(0, str(ROOT / "tools" / "phyre"))
sys.path.insert(0, str(ROOT / "tools" / "maps"))
from character import load  # noqa: E402
from model import extract, mat_inv, world_matrices  # noqa: E402
from phyre import Cluster  # noqa: E402

SPECS = ROOT / "content" / "models" / "render"
BUILD = SPECS / "build"
MAGIC, VERSION = b"FXM1", 1
VERTEX = struct.Struct("<3f3f2f4H4f")
assert VERTEX.size == 56


def _stream(streams: dict, name: str):
    return streams.get("Skinnable" + name) or streams.get(name)


def build_model(spec: dict) -> tuple[bytes, dict]:
    path, data = load(spec["source"])
    m = extract(Cluster(path, data))
    n_joints = len(m.parents)
    ibm = [mat_inv(w) for w in world_matrices(m)]
    parts = spec.get("parts") or [{"name": "all", "colour": [0.7, 0.7, 0.7]}]
    colour_of = {}
    for p in parts:
        for s in p.get("segments", []):
            colour_of[s] = p["colour"]
    default = parts[-1]["colour"]

    verts = bytearray()
    indices: list[int] = []
    subs = []
    base = 0
    skipped = []
    for s in m.segments:
        st = s.streams
        pos_s = _stream(st, "Vertex")
        if pos_s is None or s.primitive_type != 2:
            skipped.append(f"seg{s.index:02d} (no positions or not a triangle list)")
            continue
        pos = np.array(pos_s.values, dtype=np.float32)[:, :3]
        n = len(pos)
        nrm_s = _stream(st, "Normal")
        nrm = np.array(nrm_s.values, dtype=np.float32)[:, :3] if nrm_s else np.tile([0, -1, 0], (n, 1)).astype(np.float32)
        ln = np.linalg.norm(nrm, axis=1, keepdims=True)
        nrm = np.where(ln > 1e-8, nrm / np.maximum(ln, 1e-8), np.array([0, -1, 0], np.float32))
        uv = np.array(st["ST"].values, dtype=np.float32)[:, :2] if "ST" in st else np.zeros((n, 2), np.float32)
        if "SkinIndices" in st and "SkinWeights" in st and s.bone_palette:
            palette = np.array([h for h, _ in s.bone_palette], dtype=np.int64)
            local = np.clip(np.array(st["SkinIndices"].values, dtype=np.int64)[:, :4], 0, len(palette) - 1)
            joints = palette[local]
            w = np.array(st["SkinWeights"].values, dtype=np.float32)[:, :4]
        else:
            # rigid: the segment's own matrix (or the root)
            j = s.matrix_index if 0 <= s.matrix_index < n_joints else 0
            joints = np.tile([j, 0, 0, 0], (n, 1))
            w = np.tile([1, 0, 0, 0], (n, 1)).astype(np.float32)
        total = w.sum(axis=1, keepdims=True)
        # weightless vertices (the game draws them collapsed): keep them on the first palette joint
        w = np.where(total > 1e-8, w / np.maximum(total, 1e-8), np.array([1, 0, 0, 0], np.float32))
        for i in range(n):
            verts += VERTEX.pack(*pos[i], *nrm[i], *uv[i], *(int(x) for x in joints[i]), *w[i])
        first = len(indices)
        indices += [base + int(x) for x in s.indices]
        col = list(colour_of.get(s.index, default))
        subs.append((first, len(s.indices), s.index, (col + [1.0])[:4]))
        base += n

    out = bytearray(struct.pack("<4s7I", MAGIC, VERSION, n_joints, base, len(indices), len(subs), 0, 0))
    for i in range(n_joints):
        name = m.names[i].encode("utf-8")[:31]
        out += name + b"\0" * (32 - len(name))
        out += struct.pack("<i16f", m.parents[i], *ibm[i])
    for first, count, seg, col in subs:
        out += struct.pack("<3I4f", first, count, seg, *col[:4])
    out += verts
    out += struct.pack(f"<{len(indices)}I", *indices)
    info = {"source": path, "joints": n_joints, "vertices": base, "triangles": len(indices) // 3,
            "submeshes": len(subs), "skipped": skipped}
    return bytes(out), info


def read(path: Path) -> dict:
    d = path.read_bytes()
    magic, ver, nj, nv, ni, ns, _r0, _r1 = struct.unpack_from("<4s7I", d, 0)
    if magic != MAGIC or ver != VERSION:
        raise ValueError(f"{path}: not an FXM{VERSION} file")
    o = 32
    joints = []
    for _ in range(nj):
        name = d[o:o + 32].split(b"\0")[0].decode()
        parent, *ibm = struct.unpack_from("<i16f", d, o + 32)
        joints.append((name, parent, ibm))
        o += 32 + 68
    subs = []
    for _ in range(ns):
        first, count, seg, *col = struct.unpack_from("<3I4f", d, o)
        subs.append((first, count, seg, col))
        o += 28
    verts = [VERTEX.unpack_from(d, o + i * VERTEX.size) for i in range(nv)]
    o += nv * VERTEX.size
    idx = list(struct.unpack_from(f"<{ni}I", d, o))
    if o + 4 * ni != len(d):
        raise ValueError(f"{path}: {len(d) - o - 4 * ni} bytes left over")
    return {"joints": joints, "submeshes": subs, "vertices": verts, "indices": idx}


def check(path: Path) -> list[str]:
    """Structural checks, plus: at the bind pose the skin gives every vertex back its own position."""
    f = read(path)
    problems = []
    nj, nv = len(f["joints"]), len(f["vertices"])
    if any(not (-1 <= p < i) for i, (_, p, _) in enumerate(f["joints"])):
        problems.append("a parent index is not before its joint")
    if any(i >= nv for i in f["indices"]):
        problems.append("an index is past the vertices")
    for first, count, _seg, _col in f["submeshes"]:
        if first + count > len(f["indices"]) or count % 3:
            problems.append(f"submesh at {first} has a bad range")
    worlds = [np.linalg.inv(np.array(ibm, dtype=np.float64).reshape(4, 4)) for _, _, ibm in f["joints"]]   # row-vector form
    ibms = [np.array(ibm, dtype=np.float64).reshape(4, 4) for _, _, ibm in f["joints"]]
    worst = 0.0
    for v in f["vertices"][:: max(1, nv // 2000)]:
        p = np.array([*v[0:3], 1.0])
        js, ws = v[8:12], v[12:16]
        if any(j >= nj for j in js):
            problems.append("a vertex joint is past the skeleton")
            break
        if abs(sum(ws) - 1) > 1e-3:
            problems.append("a vertex's weights do not sum to 1")
            break
        q = sum(w * (p @ ibms[j] @ worlds[j]) for j, w in zip(js, ws))
        worst = max(worst, float(np.abs(q[:3] - p[:3]).max()))
    if worst > 1e-3:
        problems.append(f"bind-pose skinning moves a vertex by {worst:.4f}")
    return problems


def cmd_build(_a) -> None:
    BUILD.mkdir(parents=True, exist_ok=True)
    made = set()
    for f in sorted(SPECS.glob("*.json")):
        spec = json.loads(f.read_text(encoding="utf-8"))
        data, info = build_model(spec)
        out = BUILD / f"{f.stem}.fxm"
        out.write_bytes(data)
        made.add(out.name)
        problems = check(out)
        print(f"{f.name}: {out.relative_to(ROOT)} from {info['source']}: {info['joints']} joints, {info['vertices']} vertices, "
              f"{info['triangles']} triangles, {info['submeshes']} submeshes" + (f"; skipped {', '.join(info['skipped'])}" if info["skipped"] else ""))
        for p in problems:
            print(f"  PROBLEM: {p}")
        if problems:
            sys.exit(1)
    for old in BUILD.glob("*.fxm"):
        if old.name not in made:
            old.unlink()
            print(f"removed {old.relative_to(ROOT)} (no spec makes it now)")


def cmd_info(a) -> None:
    f = read(Path(a.file))
    print(f"{a.file}: {len(f['joints'])} joints, {len(f['vertices'])} vertices, {len(f['indices']) // 3} triangles")
    for first, count, seg, col in f["submeshes"]:
        print(f"  seg{seg:02d}: {count // 3} triangles from index {first}, colour {[round(c, 2) for c in col]}")
    for p in check(Path(a.file)):
        print(f"  PROBLEM: {p}")


def main() -> None:
    p = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = p.add_subparsers(dest="cmd", required=True)
    sub.add_parser("build")
    s = sub.add_parser("info")
    s.add_argument("file")
    a = p.parse_args()
    {"build": cmd_build, "info": cmd_info}[a.cmd](a)


if __name__ == "__main__":
    main()
