#!/usr/bin/env python3
"""A character's HD model: export it to glTF for Blender, and rebuild it from an edited glTF file, skinned to the game's
skeleton (plan milestone A1, docs/re/character-assets.md "Rebuilding a model").

  python tools/phyre/character.py info <model>                     segments, palettes, what can be edited
  python tools/phyre/character.py export <model> <out.glb>
  python tools/phyre/character.py build <model> <in.glb> <out.dae.phyre>
  python tools/phyre/character.py models                           build every content/models/*.json
  python tools/phyre/character.py roundtrip [<model> ...] [--glb]  every character model when none is given

<model> is a character folder's name ("c001": ps3data/chr/<kind>/<name>/mdl/d3d11/<name>.dae.phyre), an archive path
or a .dae.phyre file.

The model (format: docs/re/character-assets.md) is one PMesh: segments of skinned vertices (SkinnableVertex,
SkinnableNormal, ST, SkinnableTangent, SkinnableBinormal, Color, SkinWeights, SkinIndices: four weights and four
indices into the segment's bone palette, PSkinBoneRemap (hierarchy index, skeleton index)), in the bind pose, in game
units (Y down, about 10 cm a unit). The rebuild is tools/maps/geometry.py's (every object kept, the vertex and index
buffers written again, the instance's bounds recomputed) plus what skinning needs:
- the weights: from the glTF file's JOINTS_n / WEIGHTS_n, matched to the game's nodes by joint name
  ("SkeletonNode_N"); a node that is no skinning joint (has no skeleton matrix) gives its weight to its nearest
  ancestor that is one; the four largest are kept and normalised;
- the palette: a joint the segment's palette lacks is appended to it (PSkinBoneRemap objects inserted, the segment's
  array grown; tools/phyre/cluster_write.py writes the cluster again), up to MAX_PALETTE;
- the joint bounds (PSkeletonJointBounds, per skinning joint: the extents of the vertices weighted to it, in its
  bind space; checked against Tidus's file to the last digit), for the joints an edit touches.
The other streams: normals and UVs from the file (else the nearest original vertex's), tangents and binormals
recomputed from the UVs, vertex colours from the nearest original vertex unless the file has COLOR_0.

Positions come back through the skin, not the mesh node: each vertex is put in the scene by its skin's bind matrix
(joint world x inverse bind matrix, the same for every joint of an unposed skin), then into game space by the
export's root transform (metres, Y up: game = (10x, -10y, -10z)), so the bone orientations Blender's importer picks
do not matter. The skeleton itself is the game's: a file whose joints were moved is reported, and the game's
skeleton is still used. Export from Blender with the armature in its rest pose.

What cannot be edited (yet): segments with PhyreEngine cloth (the hood and small flaps: the cloth data elsewhere
counts their vertices), and unskinned segments.

A glTF node is matched to its segment by its extras (ffxo_segment, kept by Blender's exporter only with "Custom
Properties" ticked) or by its name ("seg05_..." as exported; Blender's ".001" suffixes are fine). A segment the file
leaves out is left as it is; one whose triangles and weights come back the same is left as it is too.

Models of the mod (content/models/<name>.json: {"replaces": "c001", "glb": "<file>.glb"}) build into
content/models/build/<archive path>, which the mod ships under efl/x/ so Fahrenheit's file loader gives the game
our file in place of its own. Files made from the game's stay out of git (content/models/build/,
content/models/*.glb). Needs numpy (export only).
"""
from __future__ import annotations

import argparse
import json
import math
import re
import struct
import sys
from dataclasses import dataclass, field
from pathlib import Path

HERE = Path(__file__).resolve().parent
ROOT = HERE.parent.parent
sys.path.insert(0, str(HERE))
sys.path.insert(0, str(HERE.parent / "maps"))
import geometry as G  # noqa: E402
import vpa  # noqa: E402
from model import extract, mat_inv, mat_mul, world_matrices  # noqa: E402

MODELS = ROOT / "content" / "models"
CHR = "ffx_data/gamedata/ps3data/chr/"
MAX_PALETTE = 101         # the largest palette in the game's own files (c902 seg1; `roundtrip` prints it)
TO_GAME = (10.0, -10.0, -10.0)   # the export's root is diag(0.1, -0.1, -0.1): a rotation, so windings stay


# ================================================================ finding models
def model_path(name: str) -> str:
    name = name.strip("/").lower()
    hits = [e.path for e in vpa.archive().entries
            if e.path.lower().startswith(CHR) and e.path.lower().endswith(f"/mdl/d3d11/{name}.dae.phyre")]
    if len(hits) != 1:
        sys.exit(f"character: {len(hits)} models named {name}" + (f": {hits}" if hits else ""))
    return hits[0]


def load(spec: str) -> tuple[str, bytes]:
    p = Path(spec)
    if p.name.lower().endswith(".phyre") and p.exists():
        return str(p), p.read_bytes()
    path = spec.lower() if spec.lower().startswith("ffx_data/") else model_path(spec).lower()
    for e in vpa.archive().entries:
        if e.path.lower() == path:
            return e.path, vpa.archive().read(e)
    sys.exit(f"character: {path} is not in the archive")


def all_models() -> list[str]:
    return sorted(e.path.lower() for e in vpa.archive().entries
                  if e.path.lower().startswith(CHR) and e.path.lower().endswith(".dae.phyre")
                  and "/mdl/d3d11/" in e.path.lower())


# ================================================================ the model
@dataclass
class Skinned:
    """A segment's new vertices with their influences: per vertex [(hierarchy index, weight)]."""
    pos: list
    nrm: list | None
    uv: list | None
    color: list | None
    infl: list[list[tuple[int, float]]]
    indices: list[int]


class CharModel(G.MapModel):
    def __init__(self, path: str, data: bytes):
        super().__init__(path, data)
        c, g = self.c, self.g
        if c.lists[self.mesh_list].count != 1:
            raise ValueError(f"{c.lists[self.mesh_list].count} meshes (one expected)")
        self.m = m = extract(c)
        self.skin_nodes = m.skin_joint_to_node                  # skeleton index -> hierarchy index
        self.node_skin = {h: k for k, h in enumerate(self.skin_nodes)}
        self.bounds_list, self.bounds_ids = g.inline_array(self.mesh_list, 0, 0x10)
        self.remap_list = (g.lists_by_class.get("PSkinBoneRemap") or [None])[0]
        for seg, ms in zip(self.segments, m.segments):
            if not seg.editable:
                continue
            if ms.cloth_model_index >= 0 or ms.cloth_index >= 0:
                seg.editable, seg.why = False, f"PhyreEngine cloth (model {ms.cloth_model_index}, {ms.cloth_index})"
            elif seg.pos_key != "SkinnableVertex" or not {"SkinIndices", "SkinWeights"} <= set(seg.keys):
                seg.editable, seg.why = False, "not skinned"

    def palette(self, n: int) -> list[tuple[int, int]]:
        return list(self.m.segments[n].bone_palette)

    def influences(self, n: int) -> list[list[tuple[int, float]]]:
        """A segment's vertices' influences as (hierarchy index, weight), weights above zero."""
        geo = self.read(self.segments[n])
        pal = self.palette(n)
        return [[(pal[i][0], w) for i, w in zip(ix, ws) if w > 0 and i < len(pal)]
                for ix, ws in zip(geo.streams["SkinIndices"], geo.streams["SkinWeights"])]

    def skin_joint(self, h: int) -> int:
        """The hierarchy node that takes node h's weight: itself, or its nearest ancestor with a skeleton matrix."""
        k = h
        while k >= 0 and k not in self.node_skin:
            k = self.m.parents[k]
        if k < 0:
            raise ValueError(f"node {self.m.names[h]} has no ancestor that is a skinning joint")
        return k

    # ---- writing
    def build(self, edits: dict[int, Skinned]) -> bytes:
        """The file with the segments in `edits` replaced (see the module's doc)."""
        for n in edits:
            if not self.segments[n].editable:
                raise ValueError(f"segment {n} cannot be edited ({self.segments[n].why})")
        # palettes: the joints each edit needs, appended to its palette
        grow: dict[int, list[int]] = {}
        for n, sk in edits.items():
            have = {h for h, _ in self.palette(n)}
            need = []
            for vs in sk.infl:
                for h, _w in vs:
                    if h not in have and h not in need:
                        need.append(h)
            if need:
                if len(have) + len(need) > MAX_PALETTE:
                    raise ValueError(f"segment {n}: {len(have) + len(need)} joints, at most {MAX_PALETTE}")
                grow[n] = need
        data = self.d
        if grow:
            data = self._grow_palettes(grow)
        cm = CharModel(self.path, data) if grow else self
        geos = {n: cm._geo(n, sk) for n, sk in edits.items()}
        out = bytearray(cm.rebuild(geos))
        cm._write_joint_bounds(out, edits, self)
        return bytes(out)

    def _grow_palettes(self, grow: dict[int, list[int]]) -> bytes:
        import cluster_write as cw
        e = cw.Editable(self.d, self.path)
        rl = self.remap_list
        for n, need in grow.items():
            seg = self.segments[n]
            (f,) = e.find("pointer", seg.li, seg.oi, 0x08 + 4)
            count = struct.unpack_from("<I", e.obj(seg.li, seg.oi), 0x08)[0]
            at = f.dest_object + count
            e.insert_objects(rl, at, [struct.pack("<HH", h, self.node_skin[h]) for h in need])
            f.array_index = count + len(need)
            struct.pack_into("<I", e.lists[seg.li].objects, seg.oi * e.lists[seg.li].obj_size() + 0x08,
                             count + len(need))
        return e.write()

    def _geo(self, n: int, sk: Skinned) -> G.Geo:
        seg = self.segments[n]
        orig = self.read(seg)
        opos = [v[:3] for v in orig.streams[seg.pos_key]]
        nv = len(sk.pos)
        near = G._nearest(opos, sk.pos) if nv else []
        slot = {h: i for i, (h, _s) in enumerate(self.palette(n))}
        streams: dict[str, list[tuple]] = {}

        def given(vals, key):
            comps = len(orig.streams[key][0])
            return [tuple(v[:comps]) + tuple(orig.streams[key][near[i]][len(v):comps]) if v is not None
                    else orig.streams[key][near[i]] for i, v in enumerate(vals)]

        for key in seg.keys:
            ov = orig.streams[key]
            if key == "SkinnableVertex":
                streams[key] = [tuple(p) + tuple(ov[0][3:]) for p in sk.pos]
            elif key == "SkinnableNormal" and sk.nrm is not None:
                streams[key] = given(sk.nrm, key)
            elif key == "ST" and sk.uv is not None:
                streams[key] = given(sk.uv, key)
            elif key == "Color" and sk.color is not None:
                streams[key] = given([tuple(max(0.0, min(1.0, x)) for x in c) if c is not None else None
                                      for c in sk.color], key)
            elif key in ("SkinWeights", "SkinIndices"):
                continue
            elif key not in ("SkinnableTangent", "SkinnableBinormal"):
                streams[key] = [ov[near[i]] for i in range(nv)]
        nrm = streams.get("SkinnableNormal")
        uv = streams.get("ST") or [(0.0, 0.0)] * nv
        t, b = G.tangents(sk.pos, nrm, uv, sk.indices) if nv else ([], [])
        for key, src in (("SkinnableTangent", t), ("SkinnableBinormal", b)):
            if key in seg.keys:
                comps = len(orig.streams[key][0])
                streams[key] = [tuple(v) + (0.0,) * (comps - 3) for v in src]
        ws, ix = [], []
        for vs in sk.infl:
            top = sorted(vs, key=lambda x: -x[1])[:4]
            total = sum(w for _, w in top)
            if total <= 0:
                raise ValueError(f"segment {n}: a vertex with no weight")
            top = [(h, w / total) for h, w in top] + [(None, 0.0)] * (4 - len(top))
            ws.append(tuple(w for _, w in top))
            ix.append(tuple(slot[h] if h is not None else 0 for h, _ in top))
        streams["SkinWeights"], streams["SkinIndices"] = ws, ix
        return G.Geo(streams, list(sk.indices))

    def _write_joint_bounds(self, out: bytearray, edits: dict[int, Skinned], before: "CharModel") -> None:
        """PSkeletonJointBounds of every skinning joint that an edited segment weighted before or weights now."""
        touched = set()
        for n, sk in edits.items():
            touched |= {self.node_skin[h] for vs in before.influences(n) for h, _ in vs}
            touched |= {self.node_skin[h] for vs in sk.infl for h, _ in vs}
        if not touched:
            return
        pts: dict[int, list] = {k: [] for k in touched}
        for seg in self.segments:
            if seg.pos_key != "SkinnableVertex" or "SkinIndices" not in seg.keys:
                continue
            if seg.number in edits:
                pos, infl = edits[seg.number].pos, edits[seg.number].infl
            else:
                pos, infl = self.positions(seg), self.influences(seg.number)
            for p, vs in zip(pos, infl):
                for h, w in vs:
                    k = self.node_skin.get(h)
                    if k in pts and w > 0:
                        pts[k].append(p)
        for k, ps in pts.items():
            if not ps:
                continue
            M = self.m.skeleton_matrices[k]
            loc = [[M[r] * p[0] + M[4 + r] * p[1] + M[8 + r] * p[2] + M[12 + r] for r in range(3)] for p in ps]
            lo = [min(q[i] for q in loc) for i in range(3)]
            hi = [max(q[i] for q in loc) for i in range(3)]
            addr = self.g.obj_addr(self.bounds_list, self.bounds_ids[k])
            struct.pack_into("<3f", out, addr, *lo)
            struct.pack_into("<3f", out, addr + 0x10, *(h - l for h, l in zip(hi, lo)))


# ================================================================ glTF
def _accessor(js: dict, bin_: bytes, i: int) -> list:
    a = js["accessors"][i]
    v = js["bufferViews"][a["bufferView"]]
    ch, norm = G._CT[a["componentType"]]
    n = G._NC.get(a["type"], 16 if a["type"] == "MAT4" else 0)
    size = struct.calcsize(ch)
    stride = v.get("byteStride") or size * n
    base = v.get("byteOffset", 0) + a.get("byteOffset", 0)
    f = struct.Struct(f"<{n}{ch}")
    out = [f.unpack_from(bin_, base + k * stride) for k in range(a["count"])]
    if a.get("normalized") and norm:
        out = [tuple(x / norm for x in t) for t in out]
    return [t[0] for t in out] if n == 1 else out


def _parse_glb(data: bytes) -> tuple[dict, bytes]:
    magic, _ver, _total = struct.unpack_from("<4sII", data, 0)
    if magic != b"glTF":
        raise ValueError("not a glTF binary")
    p, js, bin_ = 12, None, b""
    while p < len(data):
        n, kind = struct.unpack_from("<I4s", data, p)
        if kind == b"JSON":
            js = json.loads(data[p + 8: p + 8 + n])
        elif kind == b"BIN\0":
            bin_ = data[p + 8: p + 8 + n]
        p += 8 + n
    if js is None:
        raise ValueError("no JSON chunk")
    return js, bin_


@dataclass
class Part:
    name: str
    segment: int | None
    pos: list                 # game space
    nrm: list | None
    uv: list | None
    color: list | None
    infl: list[list[tuple[str, float]]]   # per vertex (joint name, weight)
    indices: list[int]
    extras: dict = field(default_factory=dict)


def read_parts(data: bytes, log=print) -> tuple[list[Part], dict[str, tuple]]:
    """The skinned mesh nodes of a glTF binary, positions in game space, and each joint's position in game space."""
    js, bin_ = _parse_glb(data)
    nodes = js.get("nodes", [])
    world: dict[int, list[float]] = {}

    def walk(ni: int, parent: list[float]) -> None:
        world[ni] = G._mat_mul(parent, G._node_matrix(nodes[ni]))
        for k in nodes[ni].get("children", []):
            walk(k, world[ni])

    scene = js["scenes"][js.get("scene", 0)] if js.get("scenes") else {"nodes": list(range(len(nodes)))}
    for ni in scene.get("nodes", []):
        walk(ni, G._IDENT)
    to_game = lambda p: tuple(s * x for s, x in zip(TO_GAME, p))
    joints_at: dict[str, tuple] = {}
    out: list[Part] = []
    for ni, node in enumerate(nodes):
        if "mesh" not in node or ni not in world:
            continue
        name = node.get("name", "")
        extras = node.get("extras") or {}
        seg = extras.get("ffxo_segment", extras.get("segment"))
        if seg is None:
            mm = re.match(r"s(?:eg)?(\d+)", name)
            seg = int(mm.group(1)) if mm else None
        if "skin" not in node:
            log(f"  {name!r}: not skinned (parent it to the armature with weights); left out")
            continue
        skin = js["skins"][node["skin"]]
        jn = [nodes[j].get("name", f"node{j}") for j in skin["joints"]]
        ibm = _accessor(js, bin_, skin["inverseBindMatrices"]) if "inverseBindMatrices" in skin else \
            [G._IDENT] * len(jn)
        binds = [G._mat_mul(world[j], list(m)) for j, m in zip(skin["joints"], ibm)]
        bind = binds[0]
        off = max(abs(a - b) for m in binds for a, b in zip(m, bind))
        if off > 1e-3:
            raise ValueError(f"{name!r}: its skin's joints don't agree on the bind pose (by {off:.4f}); export the "
                             f"armature in its rest pose")
        for j, nm in zip(skin["joints"], jn):
            joints_at[nm] = to_game(world[j][12:15])
        nmx = G._normal_matrix(bind)
        mesh = js["meshes"][node["mesh"]]
        pos, nrm, uv, col, infl, idx = [], [], [], [], [], []
        has = {"n": True, "uv": True, "c": True}
        for prim in mesh["primitives"]:
            if prim.get("mode", 4) != 4:
                continue
            at = prim["attributes"]
            P = _accessor(js, bin_, at["POSITION"])
            base = len(pos)
            pos += [to_game(G._xform(bind, p, 1.0)) for p in P]
            if "NORMAL" in at:
                nrm += [G._unit(to_game(G._xform(nmx, v, 0.0))) for v in _accessor(js, bin_, at["NORMAL"])]
            else:
                has["n"] = False
            if "TEXCOORD_0" in at:
                uv += _accessor(js, bin_, at["TEXCOORD_0"])
            else:
                has["uv"] = False
            if "COLOR_0" in at:
                col += [tuple(c) + (1.0,) * (4 - len(c)) for c in _accessor(js, bin_, at["COLOR_0"])]
            else:
                has["c"] = False
            sets = []
            k = 0
            while f"JOINTS_{k}" in at and f"WEIGHTS_{k}" in at:
                sets.append((_accessor(js, bin_, at[f"JOINTS_{k}"]), _accessor(js, bin_, at[f"WEIGHTS_{k}"])))
                k += 1
            if not sets:
                raise ValueError(f"{name!r}: a primitive without JOINTS_0/WEIGHTS_0")
            for v in range(len(P)):
                acc: dict[str, float] = {}
                for J, W in sets:
                    for j, w in zip(J[v], W[v]):
                        if w > 0:
                            acc[jn[int(j)]] = acc.get(jn[int(j)], 0.0) + w
                infl.append(sorted(acc.items()))
            I = _accessor(js, bin_, prim["indices"]) if "indices" in prim else list(range(len(P)))
            idx += [base + i for i in I]
        out.append(Part(name, None if seg is None else int(seg), pos, nrm if has["n"] else None,
                        uv if has["uv"] else None, col if has["c"] else None, infl, idx, extras))
    return out, joints_at


def edits_from_parts(cm: CharModel, parts: list[Part], log=print, force: bool = False) -> dict[int, Skinned]:
    """The segments the parts change. `force` takes every segment the file has, changed or not (for tests)."""
    by_seg: dict[int, list[Part]] = {}
    for p in parts:
        if p.segment is None or not 0 <= p.segment < len(cm.segments):
            log(f"  {p.name!r}: no segment of the model (ffxo_segment, or a name 'seg<number>...'); left out")
            continue
        by_seg.setdefault(p.segment, []).append(p)
    index = {nm: i for i, nm in enumerate(cm.m.names)}
    edits: dict[int, Skinned] = {}
    for n, ps in sorted(by_seg.items()):
        seg = cm.segments[n]
        if not seg.editable and "SkinIndices" not in seg.keys:
            log(f"  segment {n}: cannot be edited ({seg.why}); left as it is")
            continue
        pos, nrm, uv, col, infl, idx = [], [], [], [], [], []
        keep = {"n": True, "uv": True, "c": True}
        for p in ps:
            base = len(pos)
            pos += p.pos
            for k, src, dst in (("n", p.nrm, nrm), ("uv", p.uv, uv), ("c", p.color, col)):
                if src is None:
                    keep[k] = False
                else:
                    dst += src
            for vs in p.infl:
                acc: dict[int, float] = {}
                for nm, w in vs:
                    if nm not in index:
                        raise ValueError(f"segment {n}: joint {nm!r} is not in the model's skeleton")
                    h = cm.skin_joint(index[nm])
                    acc[h] = acc.get(h, 0.0) + w
                infl.append(sorted(acc.items()))
            idx += [base + i for i in p.indices]
        sk = Skinned(pos, nrm if keep["n"] else None, uv if keep["uv"] else None, col if keep["c"] else None,
                     infl, idx)
        if not seg.editable:
            if not _unchanged(cm, n, sk):
                log(f"  segment {n}: changed, but cannot be edited ({seg.why}); left as it is")
            continue
        if not force and _unchanged(cm, n, sk):
            continue
        weightless = sum(1 for vs in cm.influences(n) if not vs)
        if weightless:
            log(f"  segment {n}: {weightless} of the game's vertices here have no weight (the game draws them "
                f"collapsed, so they are hidden); in the rebuilt segment every vertex follows the joints it is "
                f"weighted to in the glTF file")
        edits[n] = sk
    return edits


def _unchanged(cm: CharModel, n: int, sk: Skinned) -> bool:
    seg = cm.segments[n]
    orig = cm.read(seg)
    opos = [v[:3] for v in orig.streams[seg.pos_key]]
    if not G.same_surface(opos, orig.streams.get("ST"), orig.indices, sk.pos, sk.uv, sk.indices):
        return False
    oinf = cm.influences(n)
    # a seam has vertices at one place whose weights differ a little: any of them will do
    at: dict[tuple, list[int]] = {}
    for j, p in enumerate(opos):
        at.setdefault(tuple(round(x, 3) for x in p), []).append(j)
    for i, j in enumerate(G._nearest(opos, sk.pos)):
        cands = at.get(tuple(round(x, 3) for x in sk.pos[i]), [j])
        mine = sorted(sk.infl[i], key=lambda x: -x[1])[:4]
        # a vertex with no weight in the game's file goes out to glTF on the palette's first joint (glTF has no
        # weightless vertices), so any weight matches it
        if not any(not oinf[k] or _same_weights(oinf[k], mine, 2e-3) for k in cands):
            return False
    return True


def _same_weights(a: list[tuple[int, float]], b: list[tuple[int, float]], eps: float = 1e-4) -> bool:
    """The same joints with the same normalised weights (a joint listed twice counts once, summed)."""
    da: dict[int, float] = {}
    db: dict[int, float] = {}
    for d, vs in ((da, a), (db, b)):
        for h, w in vs:
            d[h] = d.get(h, 0.0) + w
    ta, tb = sum(da.values()) or 1.0, sum(db.values()) or 1.0
    return set(da) == set(db) and all(abs(da[h] / ta - db[h] / tb) <= eps for h in da)


def build_file(model_spec: str, glb: Path, log=print) -> tuple[str, bytes, dict[int, Skinned]]:
    path, data = load(model_spec)
    cm = CharModel(path, data)
    parts, joints = read_parts(glb.read_bytes(), log)
    worlds = world_matrices(cm.m)
    moved = [(nm, math.dist(joints[nm], worlds[i][12:15])) for i, nm in enumerate(cm.m.names) if nm in joints]
    far = [x for x in moved if x[1] > 0.05]
    if far:
        log(f"  {len(far)} joints are elsewhere than the game's (most: {max(far, key=lambda x: x[1])}); the game's "
            f"skeleton is used")
    edits = edits_from_parts(cm, parts, log)
    return path, cm.build(edits) if edits else data, edits


# ================================================================ commands
def cmd_info(a) -> None:
    path, data = load(a.model)
    cm = CharModel(path, data)
    print(f"{path}: {len(cm.m.names)} nodes, {len(cm.skin_nodes)} skinning joints, {len(cm.segments)} segments")
    for seg in cm.segments:
        print(f"  seg{seg.number:02d} {seg.material_name:32} {seg.vcount:6} vertices {seg.icount // 3:6} triangles  "
              f"palette {len(cm.palette(seg.number)):3}  {'editable' if seg.editable else seg.why}")


def cmd_export(a) -> None:
    import export_gltf
    path, data = load(a.model)
    cm = CharModel(path, data)
    gltf, binary = export_gltf.build(cm.m, Path(path).name.split(".")[0])
    for node in gltf["nodes"]:
        ex = node.get("extras")
        if ex and "segment" in ex:
            ex["ffxo_segment"] = ex["segment"]
            if not cm.segments[ex["segment"]].editable:
                ex["ffxo_note"] = f"cannot be edited: {cm.segments[ex['segment']].why}"
    export_gltf.write_glb(a.out_glb, gltf, binary)
    print(f"{a.out_glb}: {len(cm.m.names)} joints, {len(cm.segments)} segments "
          f"({sum(s.editable for s in cm.segments)} editable)")


def cmd_build(a) -> None:
    path, out, edits = build_file(a.model, Path(a.glb))
    Path(a.out).write_bytes(out)
    print(f"{a.out}: {len(edits)} segment(s) rebuilt: " +
          ", ".join(f"seg{n:02d} ({len(e.pos)} vertices, {len(e.indices) // 3} triangles)" for n, e in edits.items()))


def cmd_models(a) -> None:
    out_root = MODELS / "build"
    made: dict[str, str] = {}
    for f in sorted(MODELS.glob("*.json")):
        spec = json.loads(f.read_text(encoding="utf-8"))
        glb = MODELS / spec["glb"]
        if not glb.exists():
            print(f"{f.name}: no {glb.name} (made from the game's files, so not in git: see the file's note)")
            continue
        path, out, edits = build_file(spec["replaces"], glb, log=lambda s: print(f"{f.name}:{s}"))
        key = path.lower()
        if key in made:
            sys.exit(f"{f.name}: {spec['replaces']} is already replaced by {made[key]}")
        made[key] = f.name
        dest = out_root / key
        dest.parent.mkdir(parents=True, exist_ok=True)
        dest.write_bytes(out)
        print(f"{f.name}: {dest.relative_to(ROOT)} ({len(edits)} segment(s) rebuilt)")
    for old in out_root.rglob("*.phyre") if out_root.exists() else []:
        if str(old.relative_to(out_root)).replace("\\", "/").lower() not in made:
            old.unlink()
            print(f"removed {old.relative_to(ROOT)} (no model replaces it now)")


def cmd_roundtrip(a) -> None:
    import cluster_write as cw
    import export_gltf
    paths = [load(m)[0].lower() for m in a.models] if a.models else all_models()
    bad = skipped = 0
    largest = (0, "")
    n_glb = 0
    for path in paths:
        _, data = load(path)
        try:
            cm = CharModel(path, data)
        except (ValueError, KeyError) as e:
            skipped += 1
            if a.models:
                print(f"{path}: skipped ({e})")
            continue
        problems = []
        if cm.rebuild({}) != data:
            problems.append("no edits: not byte for byte")
        ed = [s.number for s in cm.segments if s.editable]
        if ed and cm.rebuild({n: cm.read(cm.segments[n]) for n in ed}) != data:
            problems.append("its own segments written again: not byte for byte")
        for s in cm.segments:
            pl = len(cm.palette(s.number))
            if pl > largest[0]:
                largest = (pl, f"{path} seg{s.number}")
        if a.glb and ed:
            n_glb += 1
            gltf, binary = export_gltf.build(cm.m, "rt")
            for node in gltf["nodes"]:
                if node.get("extras", {}).get("segment") is not None:
                    node["extras"]["ffxo_segment"] = node["extras"]["segment"]
            js = json.dumps(gltf).encode()
            js += b" " * (-len(js) % 4)
            binary += b"\0" * (-len(binary) % 4)
            glb = (struct.pack("<4sII", b"glTF", 2, 28 + len(js) + len(binary)) + struct.pack("<I4s", len(js), b"JSON")
                   + js + struct.pack("<I4s", len(binary), b"BIN\0") + binary)
            parts, _ = read_parts(glb, log=lambda s: None)
            if edits_from_parts(cm, parts, log=lambda s: None):
                problems.append("glTF: an unchanged segment seen as changed")
            forced = edits_from_parts(cm, parts, log=lambda s: None, force=True)
            out = cm.build(forced)
            cm2 = CharModel(path, out)
            for n in forced:
                o, r = cm.read(cm.segments[n]), cm2.read(cm2.segments[n])
                if len(o.indices) != len(r.indices) or o.indices != r.indices:
                    problems.append(f"glTF seg{n}: triangles differ")
                    break
                d = max((abs(x - y) for p, q in zip(o.streams["SkinnableVertex"], r.streams["SkinnableVertex"])
                         for x, y in zip(p, q)), default=0)
                if d > 1e-4:
                    problems.append(f"glTF seg{n}: positions off by {d:.6f}")
                if any(x and not _same_weights(x, y) for x, y in zip(cm.influences(n), cm2.influences(n))):
                    problems.append(f"glTF seg{n}: weights differ")
            # palette growth: a joint the first editable segment lacks
            n = ed[0]
            have = {h for h, _ in cm.palette(n)}
            extra = next((h for h in cm.skin_nodes if h not in have), None)
            if extra is not None and len(have) < MAX_PALETTE:
                sk = forced[n]
                sk.infl = [list(vs) for vs in sk.infl]
                # the new joint must be among a vertex's four largest weights to be kept
                sk.infl[0] = [(max(sk.infl[0], key=lambda x: x[1])[0], 0.6), (extra, 0.4)]
                out = cm.build({n: sk})
                if cw.check(out, path) is not None:
                    problems.append(f"palette growth: {cw.check(out, path)}")
                cm3 = CharModel(path, out)
                if cm3.palette(n) != cm.palette(n) + [(extra, cm.node_skin[extra])] or any(
                        cm3.palette(k) != cm.palette(k) for k in range(len(cm.segments)) if k != n):
                    problems.append("palette growth: palettes read back wrong")
                elif not any(h == extra for h, _ in cm3.influences(n)[0]):
                    problems.append("palette growth: the new joint's weight is lost")
        if problems:
            bad += 1
            print(f"{path}: " + "; ".join(problems))
    print(f"{len(paths) - skipped - bad} of {len(paths) - skipped} models fine ({skipped} skipped: no single mesh); "
          f"{n_glb} through glTF; largest palette {largest[0]} ({largest[1]})")


def main() -> None:
    p = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = p.add_subparsers(dest="cmd", required=True)
    s = sub.add_parser("info")
    s.add_argument("model")
    s.set_defaults(func=cmd_info)
    s = sub.add_parser("export")
    s.add_argument("model")
    s.add_argument("out_glb")
    s.set_defaults(func=cmd_export)
    s = sub.add_parser("build")
    s.add_argument("model")
    s.add_argument("glb")
    s.add_argument("out")
    s.set_defaults(func=cmd_build)
    s = sub.add_parser("models")
    s.set_defaults(func=cmd_models)
    s = sub.add_parser("roundtrip")
    s.add_argument("models", nargs="*")
    s.add_argument("--glb", action="store_true", help="also export each to glTF and rebuild every segment from it")
    s.set_defaults(func=cmd_roundtrip)
    a = p.parse_args()
    a.func(a)


if __name__ == "__main__":
    main()
