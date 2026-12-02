#!/usr/bin/env python3
"""Export a Phyre character model (.dae.phyre) to glTF binary (.glb) for inspection in Blender.

    python -I tools/phyre/export_gltf.py <model.dae.phyre> <out.glb> [--json out.json]

One skin with every hierarchy node as a joint; one mesh node per mesh segment (so hair, cloth and body
can be hidden separately). By default the root is rotated to Y-up and scaled to metres (--raw keeps game units). Segment details (material, cloth indices, bone palette) go into node extras.
Output is derived from game data: keep it outside the repo.
"""
from __future__ import annotations

import argparse
import json
import os
import struct
import sys

import numpy as np

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from phyre import Cluster  # noqa: E402
from model import Model, extract, mat_inv, world_matrices  # noqa: E402

FLOAT, USHORT, UINT = 5126, 5123, 5125
ARRAY_BUFFER, ELEMENT_ARRAY_BUFFER = 34962, 34963


def _stream(streams: dict, name: str):
    """Skinned meshes call their streams SkinnableVertex/SkinnableNormal/..., static ones Vertex/Normal/..."""
    return streams.get("Skinnable" + name) or streams.get(name)


class GlbBuilder:
    def __init__(self):
        self.bin = bytearray()
        self.views: list[dict] = []
        self.accessors: list[dict] = []

    def add(self, arr: np.ndarray, gl_type: str, component: int, target: int | None = None,
            minmax: bool = False, normalized: bool = False) -> int:
        while len(self.bin) % 4:
            self.bin.append(0)
        data = np.ascontiguousarray(arr).tobytes()
        view = {"buffer": 0, "byteOffset": len(self.bin), "byteLength": len(data)}
        if target:
            view["target"] = target
        self.bin += data
        self.views.append(view)
        acc = {"bufferView": len(self.views) - 1, "componentType": component, "count": int(arr.shape[0]), "type": gl_type}
        if normalized:
            acc["normalized"] = True
        if minmax:
            flat = arr.reshape(arr.shape[0], -1)
            acc["min"] = [float(x) for x in flat.min(axis=0)]
            acc["max"] = [float(x) for x in flat.max(axis=0)]
        self.accessors.append(acc)
        return len(self.accessors) - 1


def build(model: Model, name: str, flip: bool = True) -> tuple[dict, bytes]:
    b = GlbBuilder()
    n_joints = len(model.parents)
    worlds = world_matrices(model)
    nodes: list[dict] = []
    for i in range(n_joints):
        node = {"name": model.names[i], "matrix": [float(x) for x in model.default_pose[i]]}
        kids = [k for k, p in enumerate(model.parents) if p == i]
        if kids:
            node["children"] = kids
        nodes.append(node)
    roots = [i for i, p in enumerate(model.parents) if p < 0]

    skins = []
    if n_joints:
        ibm = np.array([mat_inv(w) for w in worlds], dtype=np.float32)
        skins.append({"joints": list(range(n_joints)), "inverseBindMatrices": b.add(ibm, "MAT4", FLOAT), "skeleton": roots[0]})

    materials = [{"name": n, "doubleSided": True, "pbrMetallicRoughness": {"metallicFactor": 0.0, "roughnessFactor": 0.8}}
                 for n in model.material_names]
    meshes: list[dict] = []
    seg_nodes: list[int] = []
    for s in model.segments:
        st = s.streams
        attrs = {}
        pos = np.array(_stream(st, "Vertex").values, dtype=np.float32)[:, :3]
        attrs["POSITION"] = b.add(pos, "VEC3", FLOAT, ARRAY_BUFFER, minmax=True)
        if _stream(st, "Normal"):
            nrm = np.array(_stream(st, "Normal").values, dtype=np.float32)[:, :3]
            ln = np.linalg.norm(nrm, axis=1, keepdims=True)
            nrm = np.where(ln > 1e-8, nrm / np.maximum(ln, 1e-8), np.array([0, 1, 0], np.float32))
            attrs["NORMAL"] = b.add(nrm.astype(np.float32), "VEC3", FLOAT, ARRAY_BUFFER)
        if "ST" in st:
            attrs["TEXCOORD_0"] = b.add(np.array(st["ST"].values, dtype=np.float32)[:, :2], "VEC2", FLOAT, ARRAY_BUFFER)
        if "Color" in st:
            col = np.clip(np.array(st["Color"].values, dtype=np.float32)[:, :4], 0.0, 1.0)
            attrs["COLOR_0"] = b.add(col, "VEC4", FLOAT, ARRAY_BUFFER)
        if skins and "SkinIndices" in st and "SkinWeights" in st:
            local = np.array(st["SkinIndices"].values, dtype=np.int64)[:, :4]
            palette = np.array([h for h, _sk in s.bone_palette] or [0], dtype=np.int64)
            local = np.clip(local, 0, len(palette) - 1)
            joints = palette[local].astype(np.uint16)
            w = np.array(st["SkinWeights"].values, dtype=np.float32)[:, :4]
            total = w.sum(axis=1, keepdims=True)
            w = np.where(total > 1e-8, w / np.maximum(total, 1e-8), np.array([1, 0, 0, 0], np.float32))
            attrs["JOINTS_0"] = b.add(joints, "VEC4", USHORT, ARRAY_BUFFER)
            attrs["WEIGHTS_0"] = b.add(w.astype(np.float32), "VEC4", FLOAT, ARRAY_BUFFER)
        idx = np.array(s.indices, dtype=np.uint32)
        prim = {"attributes": attrs, "indices": b.add(idx, "SCALAR", UINT, ELEMENT_ARRAY_BUFFER), "mode": 4}
        if s.material_index < len(materials):
            prim["material"] = s.material_index
        mat_name = model.material_names[s.material_index] if s.material_index < len(model.material_names) else "?"
        meshes.append({"name": f"seg{s.index:02d}", "primitives": [prim]})
        nodes.append({
            "name": f"seg{s.index:02d}_{mat_name.replace('-Skinned-VertexColor', '')}",
            "mesh": len(meshes) - 1, **({"skin": 0} if skins and "JOINTS_0" in attrs else {}),
            "extras": {"segment": s.index, "material": mat_name, "cloth_model_index": s.cloth_model_index,
                       "cloth_index": s.cloth_index, "matrix_index": s.matrix_index,
                       "primitive_type": s.primitive_type, "bone_palette": [list(p) for p in s.bone_palette]},
        })
        seg_nodes.append(len(nodes) - 1)

    root = {"name": name, "children": roots + seg_nodes}
    if flip:
        # the game is Y-down, about 10 cm per unit: rotate 180 degrees about X and scale to metres
        root["matrix"] = [0.1, 0, 0, 0, 0, -0.1, 0, 0, 0, 0, -0.1, 0, 0, 0, 0, 1]
    nodes.append(root)
    gltf = {
        "asset": {"version": "2.0", "generator": "FFXO tools/phyre/export_gltf.py"},
        "scene": 0, "scenes": [{"nodes": [len(nodes) - 1]}],
        "nodes": nodes, "meshes": meshes, **({"skins": skins} if skins else {}), "materials": materials,
        "accessors": b.accessors, "bufferViews": b.views, "buffers": [{"byteLength": len(b.bin)}],
    }
    return gltf, bytes(b.bin)


def write_glb(path: str, gltf: dict, binary: bytes) -> None:
    js = json.dumps(gltf, separators=(",", ":")).encode("utf-8")
    js += b" " * (-len(js) % 4)
    binary += b"\0" * (-len(binary) % 4)
    total = 12 + 8 + len(js) + 8 + len(binary)
    with open(path, "wb") as f:
        f.write(struct.pack("<4sII", b"glTF", 2, total))
        f.write(struct.pack("<I4s", len(js), b"JSON") + js)
        f.write(struct.pack("<I4s", len(binary), b"BIN\0") + binary)


def summary(model: Model) -> dict:
    return {
        "nodes": [{"index": i, "name": n, "parent": p} for i, (n, p) in enumerate(zip(model.names, model.parents))],
        "skin_joint_to_node": model.skin_joint_to_node,
        "materials": model.material_names,
        "segments": [{
            "index": s.index, "material_index": s.material_index, "vertex_count": s.vertex_count,
            "triangle_count": len(s.indices) // 3, "primitive_type": s.primitive_type,
            "cloth_model_index": s.cloth_model_index, "cloth_index": s.cloth_index,
            "streams": {k: {"type": v.type, "components": v.components} for k, v in s.streams.items()},
            "bone_palette": [list(p) for p in s.bone_palette],
            "bounds_min": [float(x) for x in np.array(_stream(s.streams, "Vertex").values)[:, :3].min(axis=0)],
            "bounds_max": [float(x) for x in np.array(_stream(s.streams, "Vertex").values)[:, :3].max(axis=0)],
        } for s in model.segments],
    }


def main() -> None:
    p = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    p.add_argument("model")
    p.add_argument("out_glb")
    p.add_argument("--json")
    p.add_argument("--raw", action="store_true", help="keep the game's Y-down axes and units (no root transform)")
    a = p.parse_args()
    cluster = Cluster(a.model)
    if not any(l.cls.name == "PMesh" for l in cluster.lists):
        sys.exit(f"{a.model}: no PMesh in this cluster ({len(cluster.lists)} instance lists)")
    model = extract(cluster)
    name = os.path.basename(a.model).split(".")[0]
    gltf, binary = build(model, name, flip=not a.raw)
    write_glb(a.out_glb, gltf, binary)
    print(f"{a.out_glb}: {len(model.parents)} joints, {len(model.segments)} segments, "
          f"{sum(s.vertex_count for s in model.segments)} vertices, {sum(len(s.indices) for s in model.segments) // 3} triangles")
    if a.json:
        with open(a.json, "w", encoding="utf-8") as f:
            json.dump(summary(model), f, indent=1)


if __name__ == "__main__":
    main()
