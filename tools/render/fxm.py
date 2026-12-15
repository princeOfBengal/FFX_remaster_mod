#!/usr/bin/env python3
"""Our runtime character models (.fxm) for the sidecar renderer (plan 5.2, milestones A3 and A4).

    .venv\\Scripts\\python.exe -I tools\\render\\fxm.py build             # every content/models/render/*.json
    .venv\\Scripts\\python.exe -I tools\\render\\fxm.py info <file.fxm>
    .venv\\Scripts\\python.exe -I tools\\render\\fxm.py preview <name>    # the material map over the base texture, as PNG

A spec (content/models/render/<name>.json) says which actor the model replaces, where its geometry and textures come
from, and what each part of the texture is made of:

    {"chr": 1, "source": "c001", "base_texture": "c001",
     "material_map": {"size": 512, "default": "cloth",
                      "materials": {"cloth": {"roughness": 0.75}, "skin": {"roughness": 0.5, "subsurface": 1}, ...},
                      "regions": [["skin", 420, 40, 640, 270], ...]},
     "alpha_cutoff": 0.5,
     "parts": [{"name": "hair", "segments": [0, 1, 2, 3], "two_sided": true, "strand": "v"}, ...]}

- "chr": the actor's chr_id (1 = Tidus) whose draws are hidden and replaced.
- "source": a game model name (or a .dae.phyre path). For now the geometry is the game's own model, skinned to the
  game's skeleton; models authored in glTF come later (plan 5.2, "Model format").
- "base_texture": the colour texture (sRGB, alpha = coverage). A game texture name (chr/pc/<source>/tex/d3d11/<name>
  .dds.phyre, kept in its block format with its mips), an archive path, or a PNG (stored uncompressed with mips).
  Without one, each part is drawn in its flat "colour".
- "normal_texture": optional PNG, tangent space (+Y = along the texture's v), stored uncompressed with mips.
- "material_map": what the surface is made of, per texel of the base texture: roughness, metal, subsurface (skin) and
  hair (strand highlights) in 0..1. "materials" names sets of those values (missing ones are 0, roughness 0.6);
  "regions" paint them as rectangles [material, x0, y0, x1, y1] in base-texture pixels, later ones over earlier ones;
  the rest is "default". "size" is the map's width (its height follows the base texture's aspect).
- "alpha_cutoff": texels with less alpha are not drawn (0 = no test). A part may override it.
- "parts": per group of segments: "two_sided" (light the side facing the camera; hair cards, thin cloth), "strand"
  ("v" or "u": which texture direction hair strands run along), "tint" (multiplies the base colour), "colour" (flat
  colour when there is no base texture). Segments not listed use the last part.
- "physics": hair and cloth chains with their colliders (A5; tools/render/chains.py).
- "face" (A6): the game's eye frames, so the renderer knows what the eyes it mirrors are doing and can blink them
  itself: {"segment": 9, "frames": "c001_anim_n{}_p0", "count": 23, "eye_rect": [u0, v0, u1, v1], "open": 0,
  "half": 3, "closed": 1}. "frames" names the game textures ({} = 0 .. count-1); each is stored with a hash of its
  largest level, which the renderer matches against the textures the game binds at its face draw. "eye_rect" is where
  the frames go on the base texture (its UVs) when the game binds none; "open", "half" and "closed" say which frames
  those are (a blink is half, closed, half).

The output, content/models/render/build/<name>.fxm, is made from the game's files, so it is gitignored. The core
project ships it as resources/models/<name>.fxm, next to the spec.

File layout (little-endian), all in the game's model space (Y down, game units):
    header   'FXM4', version 4, joint count, vertex count, index count, submesh count, texture count, game joint count
             (the first ones are the game's skeleton, the rest our chains)
    joints   per joint: name (32 bytes, NUL padded), parent (i32), inverse bind matrix (16 floats, the game's
             column-major layout, i.e. row-vector form when read row by row)
    submeshes per submesh (48 bytes): first index, index count, source segment, flags (u32 each; bit 0 two-sided,
             bit 1 strands along u), base, material and normal texture (i32 each, -1 = none), alpha cutoff (float),
             tint or flat colour (4 floats)
    physics  the chains and colliders (tools/render/chains.py)
    face     frame count (u32, 0 = none), face segment (i32), eye rectangle (4 floats), open, half and closed frame
             (i32 each, -1 none); per frame: name (16 bytes, NUL padded), FNV-1a hash of its largest level (u32),
             texture index (i32)
    textures per texture: DXGI format, width, height, mip levels, data bytes, 1 reserved (u32 each), then the levels
             largest first, back to back (block-compressed rows of 4x4 blocks, or 4 bytes a pixel)
    vertices per vertex (72 bytes): position (3 floats), normal (3 floats), tangent (3 floats + handedness, the sign
             of the bitangent: b = cross(n, t) * w), uv (2 floats), joints (4 x u16, hierarchy indices),
             weights (4 floats, summing to 1)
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
sys.path.insert(0, str(HERE))
sys.path.insert(0, str(ROOT / "tools" / "phyre"))
sys.path.insert(0, str(ROOT / "tools" / "maps"))
from character import load  # noqa: E402
from model import extract, mat_inv, world_matrices  # noqa: E402
from phyre import Cluster  # noqa: E402
import texture as phyre_texture  # noqa: E402
import chains  # noqa: E402

SPECS = ROOT / "content" / "models" / "render"
BUILD = SPECS / "build"
MAGIC, VERSION = b"FXM4", 4
FACE_HEAD = struct.Struct("<Ii4f3i")
FACE_FRAME = struct.Struct("<16sIi")
MAX_JOINTS = 256
HEADER = struct.Struct("<4s7I")
JOINT_BYTES = 32 + 4 + 64
SUBMESH = struct.Struct("<4I3if4f")
TEXHEAD = struct.Struct("<6I")
VERTEX = struct.Struct("<3f3f4f2f4H4f")
assert VERTEX.size == 72 and SUBMESH.size == 48

# DXGI formats (sRGB views for colour: the shader then lights in linear space)
DXGI = {"DXT1": 72, "DXT3": 75, "DXT5": 78, "ARGB8": 91, "RGBA8_SRGB": 29, "RGBA8": 28}
BLOCK_BYTES = {71: 8, 72: 8, 74: 16, 75: 16, 77: 16, 78: 16, 83: 16}
TEXTURE_KINDS = ("base", "material", "normal")
FLAG_TWO_SIDED, FLAG_STRAND_U = 1, 2
MATERIAL_KEYS = ("roughness", "metal", "subsurface", "hair")


def _stream(streams: dict, name: str):
    return streams.get("Skinnable" + name) or streams.get(name)


def level_bytes(fmt: int, w: int, h: int) -> int:
    if fmt in BLOCK_BYTES:
        return max(1, (w + 3) // 4) * max(1, (h + 3) // 4) * BLOCK_BYTES[fmt]
    return w * h * 4


def level_dims(w: int, h: int, levels: int) -> list[tuple[int, int]]:
    return [(max(1, w >> i), max(1, h >> i)) for i in range(levels)]


def mip_chain(rgba: np.ndarray) -> list[bytes]:
    """Every level of an RGBA8 image (h x w x 4), largest first, each the 2x2 average of the one before."""
    out = [rgba.astype(np.uint8).tobytes()]
    img = rgba.astype(np.float32)
    while img.shape[0] > 1 or img.shape[1] > 1:
        h, w = img.shape[:2]
        if h > 1:
            img = 0.5 * (img[0:h - h % 2:2] + img[1:h - h % 2 + 1:2])
        if w > 1:
            img = 0.5 * (img[:, 0:w - w % 2:2] + img[:, 1:w - w % 2 + 1:2])
        out.append(np.clip(img + 0.5, 0, 255).astype(np.uint8).tobytes())
    return out


class TextureData:
    def __init__(self, kind: str, fmt: int, width: int, height: int, levels: list[bytes], source: str):
        self.kind, self.fmt, self.width, self.height, self.levels, self.source = kind, fmt, width, height, levels, source

    def pack(self) -> bytes:
        data = b"".join(self.levels)
        pad = (-len(data)) % 4
        return TEXHEAD.pack(self.fmt, self.width, self.height, len(self.levels), len(data), 0) + data + b"\0" * pad


def _game_texture_path(name: str, source: str) -> str:
    if name.lower().startswith("ffx_data/") or name.lower().endswith(".phyre"):
        return name
    return f"ffx_data/gamedata/ps3data/chr/pc/{source}/tex/d3d11/{name}.dds.phyre"


def load_colour_texture(kind: str, name: str, source: str, srgb: bool) -> tuple[TextureData, np.ndarray]:
    """A texture as stored in the .fxm, plus its largest level decoded (RGBA8) for previews and checks."""
    p = Path(name)
    if not p.is_absolute():
        p = SPECS / name
    if p.suffix.lower() == ".png":
        w, h, rgba = phyre_texture.png_read(p)
        img = np.frombuffer(rgba, np.uint8).reshape(h, w, 4)
        fmt = DXGI["RGBA8_SRGB"] if srgb else DXGI["RGBA8"]
        return TextureData(kind, fmt, w, h, mip_chain(img), str(p)), img
    path, data = load(_game_texture_path(name, source))
    t = phyre_texture.read(data, path)
    levels = [t.level(i)[2] for i in range(t.levels)]
    fmt = DXGI[t.fmt]
    if not srgb:
        fmt = {72: 71, 75: 74, 78: 77, 91: 87}[fmt]
    img = np.frombuffer(bytes(phyre_texture.decode(t.fmt, t.width, t.height, levels[0])), np.uint8).reshape(t.height, t.width, 4)
    return TextureData(kind, fmt, t.width, t.height, levels, path), img


def material_map(spec: dict, base_w: int, base_h: int) -> tuple[TextureData, np.ndarray, list[str]]:
    """The material map (RGBA8: roughness, metal, subsurface, hair) painted from the spec's regions."""
    mm = spec["material_map"]
    mats = {}
    for name, v in mm.get("materials", {}).items():
        unknown = set(v) - set(MATERIAL_KEYS)
        if unknown:
            raise ValueError(f"material {name}: unknown keys {sorted(unknown)}")
        mats[name] = [float(v.get("roughness", 0.6)), float(v.get("metal", 0)), float(v.get("subsurface", 0)), float(v.get("hair", 0))]
    w = int(mm.get("size", 512))
    h = max(1, round(w * base_h / base_w))
    default = mm.get("default")
    if default is not None and default not in mats:
        raise ValueError(f"material_map default {default!r} is not among its materials")
    img = np.zeros((h, w, 4), np.float32)
    img[:] = mats[default] if default else [0.6, 0, 0, 0]
    notes = []
    sx, sy = w / base_w, h / base_h
    for r in mm.get("regions", []):
        name, x0, y0, x1, y1 = r
        if name not in mats:
            raise ValueError(f"region {r}: no material {name!r}")
        if not (0 <= x0 < x1 <= base_w and 0 <= y0 < y1 <= base_h):
            raise ValueError(f"region {r}: outside the {base_w}x{base_h} base texture")
        img[int(y0 * sy):max(int(y0 * sy) + 1, round(y1 * sy)), int(x0 * sx):max(int(x0 * sx) + 1, round(x1 * sx))] = mats[name]
    counts = {n: 0 for n in mats}
    flat = img.reshape(-1, 4)
    for n, v in mats.items():
        counts[n] = int(np.all(np.abs(flat - v) < 1e-6, axis=1).sum())
    notes.append(", ".join(f"{n} {100 * c / len(flat):.1f}%" for n, c in counts.items()))
    rgba = np.clip(img * 255 + 0.5, 0, 255).astype(np.uint8)
    return TextureData("material", DXGI["RGBA8"], w, h, mip_chain(rgba), "regions"), rgba, notes


def build_textures(spec: dict) -> tuple[list[TextureData], dict, list[str]]:
    """The model's textures and the index of each kind (-1 = none)."""
    textures: list[TextureData] = []
    index = {k: -1 for k in TEXTURE_KINDS}
    notes = []
    base_img = None
    if spec.get("base_texture"):
        t, base_img = load_colour_texture("base", spec["base_texture"], spec["source"], srgb=True)
        index["base"] = len(textures)
        textures.append(t)
        notes.append(f"base {t.width}x{t.height}, {len(t.levels)} levels, DXGI {t.fmt}, from {t.source}")
    if spec.get("material_map"):
        if base_img is None:
            raise ValueError("a material_map needs a base_texture (its regions are in base-texture pixels)")
        t, _, mnotes = material_map(spec, base_img.shape[1], base_img.shape[0])
        index["material"] = len(textures)
        textures.append(t)
        notes.append(f"material map {t.width}x{t.height}: " + "; ".join(mnotes))
    if spec.get("normal_texture"):
        t, _ = load_colour_texture("normal", spec["normal_texture"], spec["source"], srgb=False)
        index["normal"] = len(textures)
        textures.append(t)
        notes.append(f"normal map {t.width}x{t.height}")
    return textures, index, notes


def fnv1a(data: bytes) -> int:
    """FNV-1a, 32 bits: the renderer hashes the textures the game binds the same way (src/native/ffxo_render/face.h)."""
    h = 2166136261
    for b in data:
        h = ((h ^ b) * 16777619) & 0xFFFFFFFF
    return h


def build_face(spec: dict, textures: list[TextureData], segments: set[int]) -> tuple[bytes, list[str], list[str]]:
    """The face block (A6) and its frame textures (added to `textures`): notes and problems."""
    face = spec.get("face")
    if not face:
        return FACE_HEAD.pack(0, -1, 0, 0, 0, 0, -1, -1, -1), [], []
    problems = []
    count = int(face["count"])
    seg = int(face["segment"])
    rect = [float(x) for x in face["eye_rect"]]
    if seg not in segments:
        problems.append(f"face segment {seg} is not among the model's segments")
    if not (0 <= rect[0] < rect[2] <= 1 and 0 <= rect[1] < rect[3] <= 1):
        problems.append(f"face eye_rect {rect} is not a rectangle inside 0..1")
    marks = {k: int(face.get(k, -1)) for k in ("open", "half", "closed")}
    for k, v in marks.items():
        if not -1 <= v < count:
            problems.append(f"face {k} frame {v} is not one of its {count} frames")
    frames = b""
    hashes: dict[int, str] = {}
    same = []
    for i in range(count):
        name = face["frames"].format(i)
        t, _ = load_colour_texture("face", name, spec["source"], srgb=False)
        h = fnv1a(t.levels[0])
        if h in hashes:
            same.append(f"{name} = {hashes[h]}")   # the game repeats some pictures; a match is taken as the first
        else:
            hashes[h] = name
        short = name.encode("ascii")[-15:]
        frames += FACE_FRAME.pack(short, h, len(textures))
        textures.append(t)
    block = FACE_HEAD.pack(count, seg, *rect, marks["open"], marks["half"], marks["closed"]) + frames
    first = textures[-count] if count else None
    notes = [f"face: segment {seg}, {count} frames ({first.width}x{first.height}, DXGI {first.fmt})" if first else "face: no frames",
             "face: " + ", ".join(f"{k} {face['frames'].format(v)}" for k, v in marks.items() if v >= 0)]
    if same:
        notes.append("face: the same pictures: " + "; ".join(same))
    return block, notes, problems


def build_model(spec: dict) -> tuple[bytes, dict]:
    path, data = load(spec["source"])
    m = extract(Cluster(path, data))
    n_joints = len(m.parents)
    ibm = [mat_inv(w) for w in world_matrices(m)]
    textures, tex_index, tex_notes = build_textures(spec)
    parts = spec.get("parts") or [{"name": "all"}]
    part_of = {}
    for p in parts:
        for s in p.get("segments", []):
            part_of[s] = p
    default_part = parts[-1]
    cutoff = float(spec.get("alpha_cutoff", 0.0))

    indices: list[int] = []
    subs = []
    base = 0
    skipped = []
    seg_data: dict[int, tuple[int, np.ndarray, np.ndarray, np.ndarray]] = {}   # segment -> first vertex, pos, joints, weights
    vparts: list[tuple[np.ndarray, np.ndarray, np.ndarray, np.ndarray, np.ndarray, np.ndarray]] = []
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
        tan = tangents(st, pos, nrm, uv, s.indices)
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
        seg_data[s.index] = (base, pos, joints, w)
        vparts.append((pos, nrm, tan, uv, joints, w))
        first = len(indices)
        indices += [base + int(x) for x in s.indices]
        part = part_of.get(s.index, default_part)
        flags = (FLAG_TWO_SIDED if part.get("two_sided") else 0) | (FLAG_STRAND_U if part.get("strand", "v") == "u" else 0)
        if tex_index["base"] >= 0:
            col = list(part.get("tint", [1.0, 1.0, 1.0]))
        else:
            col = list(part.get("colour", [0.7, 0.7, 0.7]))
        subs.append(SUBMESH.pack(first, len(s.indices), s.index, flags, tex_index["base"], tex_index["material"],
                                 tex_index["normal"], float(part.get("alpha_cutoff", cutoff)), *(col + [1.0])[:4]))
        base += n

    # hair and cloth chains (A5): new joints after the game's, and the weights of the vertices that hang on them
    names, parents = list(m.names), list(m.parents)
    ibm_all = [list(x) for x in ibm]
    phys = chains.Built()
    if spec.get("physics"):
        bind = [np.array(x, dtype=np.float64).reshape(4, 4) for x in world_matrices(m)]
        inv = [np.array(x, dtype=np.float64).reshape(4, 4) for x in ibm]
        phys = chains.build(spec["physics"], names, bind, inv, seg_data, n_joints)
        for name, parent, p in zip(phys.joint_names, phys.joint_parents, phys.joint_positions):
            names.append(name)
            parents.append(parent)
            ibm_all.append([1, 0, 0, 0, 0, 1, 0, 0, 0, 0, 1, 0, -p[0], -p[1], -p[2], 1])   # bind: no turn, at p
    if len(names) > MAX_JOINTS:
        raise ValueError(f"{len(names)} joints: the renderer takes at most {MAX_JOINTS}")
    face_block, face_notes, face_problems = build_face(spec, textures, set(seg_data))

    verts = bytearray()
    g = 0
    for pos, nrm, tan, uv, joints, w in vparts:
        for i in range(len(pos)):
            js, ws = phys.weights.get(g, (joints[i], w[i]))
            verts += VERTEX.pack(*pos[i], *nrm[i], *tan[i], *uv[i], *(int(x) for x in js), *ws)
            g += 1

    out = bytearray(HEADER.pack(MAGIC, VERSION, len(names), base, len(indices), len(subs), len(textures), n_joints))
    for i in range(len(names)):
        name = names[i].encode("utf-8")[:31]
        out += name + b"\0" * (32 - len(name))
        out += struct.pack("<i16f", parents[i], *ibm_all[i])
    for sub in subs:
        out += sub
    out += phys.pack()
    out += face_block
    for t in textures:
        out += t.pack()
    out += verts
    out += struct.pack(f"<{len(indices)}I", *indices)
    info = {"source": path, "joints": len(names), "game_joints": n_joints, "vertices": base, "triangles": len(indices) // 3,
            "submeshes": len(subs), "skipped": skipped, "textures": tex_notes, "physics": phys.notes,
            "physics_problems": phys.problems, "strand_of": phys.strand_of, "chains": phys.chains, "colliders": phys.colliders,
            "face": face_notes, "face_problems": face_problems}
    return bytes(out), info


def tangents(st: dict, pos: np.ndarray, nrm: np.ndarray, uv: np.ndarray, tri: list[int]) -> np.ndarray:
    """Per-vertex tangent (along the texture's u) with handedness w: the game's own streams when it has them,
    else accumulated from the triangles' UV gradients."""
    n = len(pos)
    t_s, b_s = _stream(st, "Tangent"), _stream(st, "Binormal")
    if t_s is not None and b_s is not None and len(t_s.values) == n:
        t = np.array(t_s.values, dtype=np.float64)[:, :3]
        b = np.array(b_s.values, dtype=np.float64)[:, :3]
    else:
        t = np.zeros((n, 3)); b = np.zeros((n, 3))
        ix = np.array(tri, dtype=np.int64).reshape(-1, 3)
        p0, p1, p2 = pos[ix[:, 0]], pos[ix[:, 1]], pos[ix[:, 2]]
        w0, w1, w2 = uv[ix[:, 0]], uv[ix[:, 1]], uv[ix[:, 2]]
        e1, e2, d1, d2 = p1 - p0, p2 - p0, w1 - w0, w2 - w0
        r = d1[:, 0] * d2[:, 1] - d2[:, 0] * d1[:, 1]
        r = np.where(np.abs(r) > 1e-12, 1.0 / np.where(np.abs(r) > 1e-12, r, 1), 0)[:, None]
        ft = (e1 * d2[:, 1:2] - e2 * d1[:, 1:2]) * r
        fb = (e2 * d1[:, 0:1] - e1 * d2[:, 0:1]) * r
        for k in range(3):
            np.add.at(t, ix[:, k], ft)
            np.add.at(b, ix[:, k], fb)
    nn = nrm.astype(np.float64)
    t = t - nn * np.sum(t * nn, axis=1, keepdims=True)
    ln = np.linalg.norm(t, axis=1, keepdims=True)
    # no usable tangent: any direction across the normal
    alt = np.cross(nn, np.where(np.abs(nn[:, 1:2]) < 0.9, [[0.0, 1.0, 0.0]], [[1.0, 0.0, 0.0]]))
    t = np.where(ln > 1e-8, t / np.maximum(ln, 1e-8), alt / np.maximum(np.linalg.norm(alt, axis=1, keepdims=True), 1e-8))
    hand = np.where(np.sum(np.cross(nn, t) * b, axis=1) < 0, -1.0, 1.0)[:, None]
    return np.hstack([t, hand]).astype(np.float32)


def read(path: Path | bytes) -> dict:
    d = path if isinstance(path, bytes) else path.read_bytes()
    magic, ver, nj, nv, ni, ns, nt, ngame = HEADER.unpack_from(d, 0)
    if magic != MAGIC or ver != VERSION:
        raise ValueError(f"{path}: not an FXM{VERSION} file")
    o = HEADER.size
    joints = []
    for _ in range(nj):
        name = d[o:o + 32].split(b"\0")[0].decode()
        parent, *ibm = struct.unpack_from("<i16f", d, o + 32)
        joints.append((name, parent, ibm))
        o += JOINT_BYTES
    subs = []
    for _ in range(ns):
        first, count, seg, flags, base, mat, nrm, cutoff, *col = SUBMESH.unpack_from(d, o)
        subs.append({"first": first, "count": count, "segment": seg, "flags": flags, "textures": (base, mat, nrm),
                     "alpha_cutoff": cutoff, "colour": col})
        o += SUBMESH.size
    physics, o = chains.unpack(d, o)
    count, seg, *rest = FACE_HEAD.unpack_from(d, o)
    o += FACE_HEAD.size
    face = {"segment": seg, "eye_rect": rest[:4], "open": rest[4], "half": rest[5], "closed": rest[6], "frames": []}
    for _ in range(count):
        name, h, tex = FACE_FRAME.unpack_from(d, o)
        face["frames"].append({"name": name.split(b"\0")[0].decode("ascii"), "hash": h, "texture": tex})
        o += FACE_FRAME.size
    textures = []
    for _ in range(nt):
        fmt, w, h, levels, size, _ = TEXHEAD.unpack_from(d, o)
        o += TEXHEAD.size
        textures.append({"format": fmt, "width": w, "height": h, "levels": levels, "data": d[o:o + size]})
        o += size + (-size) % 4
    verts = [VERTEX.unpack_from(d, o + i * VERTEX.size) for i in range(nv)]
    o += nv * VERTEX.size
    idx = list(struct.unpack_from(f"<{ni}I", d, o))
    if o + 4 * ni != len(d):
        raise ValueError(f"{path}: {len(d) - o - 4 * ni} bytes left over")
    return {"joints": joints, "game_joints": ngame, "submeshes": subs, "physics": physics, "face": face,
            "textures": textures, "vertices": verts, "indices": idx}


def check(path: Path) -> list[str]:
    """Structural checks, plus: at the bind pose the skin gives every vertex back its own position."""
    f = read(path)
    problems = []
    nj, nv = len(f["joints"]), len(f["vertices"])
    if any(not (-1 <= p < i) for i, (_, p, _) in enumerate(f["joints"])):
        problems.append("a parent index is not before its joint")
    if any(i >= nv for i in f["indices"]):
        problems.append("an index is past the vertices")
    ng = f["game_joints"]
    if not 0 < ng <= nj:
        problems.append(f"{ng} game joints of {nj}")
    ph = f["physics"]
    owned = set()
    for c in ph["chains"]:
        js = range(c["first"], c["first"] + c["count"])
        if c["first"] < ng or c["first"] + c["count"] > nj or c["count"] < 2:
            problems.append(f"chain at joint {c['first']}: not a run of our own joints")
            continue
        if not 0 <= c["anchor"] < ng or f["joints"][c["first"]][1] != c["anchor"]:
            problems.append(f"chain at joint {c['first']}: its first joint does not hang on its anchor")
        if any(f["joints"][j][1] != j - 1 for j in js[1:]):
            problems.append(f"chain at joint {c['first']}: its joints are not each the child of the one before")
        if owned & set(js):
            problems.append(f"chain at joint {c['first']}: shares joints with another chain")
        owned |= set(js)
        if c["group"] >= len(ph["groups"]) or c["mask"] >> len(ph["colliders"]):
            problems.append(f"chain at joint {c['first']}: names a group or collider that is not there")
    if owned != set(range(ng, nj)):
        problems.append("some of our own joints are in no chain")
    if any(not 0 <= c["joint"] < nj for c in ph["colliders"]):
        problems.append("a collider is on a joint that is not there")
    fa = f["face"]
    if fa["frames"]:
        if not any(s["segment"] == fa["segment"] for s in f["submeshes"]):
            problems.append(f"the face segment {fa['segment']} has no submesh")
        for fr in fa["frames"]:
            t = f["textures"][fr["texture"]] if 0 <= fr["texture"] < len(f["textures"]) else None
            if t is None:
                problems.append(f"face frame {fr['name']} names a texture that is not there")
                continue
            first = level_bytes(t["format"], t["width"], t["height"])
            if fnv1a(t["data"][:first]) != fr["hash"]:
                problems.append(f"face frame {fr['name']}: its hash is not that of its texture")
        if any(not -1 <= fa[k] < len(fa["frames"]) for k in ("open", "half", "closed")):
            problems.append("the face's open, half or closed frame is not one of its frames")
    for s in f["submeshes"]:
        if s["first"] + s["count"] > len(f["indices"]) or s["count"] % 3:
            problems.append(f"submesh at {s['first']} has a bad range")
        if any(not (-1 <= t < len(f["textures"])) for t in s["textures"]):
            problems.append(f"submesh at {s['first']} names a texture that is not there")
    for i, t in enumerate(f["textures"]):
        want = sum(level_bytes(t["format"], w, h) for w, h in level_dims(t["width"], t["height"], t["levels"]))
        if len(t["data"]) != want:
            problems.append(f"texture {i}: {len(t['data'])} bytes, its levels need {want}")
        if t["levels"] < 1 or max(t["width"], t["height"]) >> (t["levels"] - 1) < 1:
            problems.append(f"texture {i}: {t['levels']} levels is too many for {t['width']}x{t['height']}")
    for v in f["vertices"][:: max(1, nv // 2000)]:
        if abs(float(np.linalg.norm(v[6:9])) - 1) > 1e-3 or v[9] not in (-1.0, 1.0) or abs(float(np.dot(v[3:6], v[6:9]))) > 1e-3:
            problems.append("a vertex tangent is not a unit vector across the normal with handedness +-1")
            break
    worlds = [np.linalg.inv(np.array(ibm, dtype=np.float64).reshape(4, 4)) for _, _, ibm in f["joints"]]   # row-vector form
    ibms = [np.array(ibm, dtype=np.float64).reshape(4, 4) for _, _, ibm in f["joints"]]
    worst = 0.0
    for v in f["vertices"][:: max(1, nv // 2000)]:
        p = np.array([*v[0:3], 1.0])
        js, ws = v[12:16], v[16:20]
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
              f"{info['triangles']} triangles, {info['submeshes']} submeshes, {len(data) / 1e6:.1f} MB"
              + (f"; skipped {', '.join(info['skipped'])}" if info["skipped"] else ""))
        for t in info["textures"]:
            print(f"  {t}")
        for t in info["physics"] + info["face"]:
            print(f"  {t}")
        problems += info["physics_problems"] + info["face_problems"]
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
    for i, t in enumerate(f["textures"]):
        print(f"  texture {i}: {t['width']}x{t['height']}, {t['levels']} levels, DXGI format {t['format']}, {len(t['data'])} bytes")
    for s in f["submeshes"]:
        flags = [n for bit, n in ((FLAG_TWO_SIDED, "two-sided"), (FLAG_STRAND_U, "strands along u")) if s["flags"] & bit]
        print(f"  seg{s['segment']:02d}: {s['count'] // 3} triangles from index {s['first']}, textures {s['textures']}, "
              f"alpha cutoff {s['alpha_cutoff']:g}, colour {[round(c, 2) for c in s['colour']]}" + (f", {', '.join(flags)}" if flags else ""))
    ph = f["physics"]
    for c in ph["chains"]:
        sim = ", ".join(f"{k} {v:g}" for k, v in c["sim"].items())
        cols = [i for i in range(len(ph["colliders"])) if c["mask"] >> i & 1]
        print(f"  chain {ph['groups'][c['group']]}: joints {c['first']}-{c['first'] + c['count'] - 1} on joint {c['anchor']}, "
              f"{sim}; colliders {cols}")
    for i, c in enumerate(ph["colliders"]):
        print(f"  collider {i}: joint {c['joint']}, radius {c['radius']:g}, local {[round(x, 2) for x in c['a']]} - {[round(x, 2) for x in c['b']]}")
    fa = f["face"]
    if fa["frames"]:
        marks = ", ".join(f"{k} {fa['frames'][fa[k]]['name']}" for k in ("open", "half", "closed") if fa[k] >= 0)
        print(f"  face: segment {fa['segment']}, eye rectangle {[round(x, 4) for x in fa['eye_rect']]}, {len(fa['frames'])} frames ({marks})")
    for p in check(Path(a.file)):
        print(f"  PROBLEM: {p}")


def cmd_preview(a) -> None:
    """The material map over the base texture: each material in its own colour, half blended, as a PNG."""
    spec = json.loads((SPECS / f"{a.name}.json").read_text(encoding="utf-8"))
    _, base = load_colour_texture("base", spec["base_texture"], spec["source"], srgb=True)
    _, mat, notes = material_map(spec, base.shape[1], base.shape[0])
    h, w = base.shape[:2]
    # nearest-neighbour up to the base size
    ys = (np.arange(h) * mat.shape[0] // h)[:, None]
    xs = (np.arange(w) * mat.shape[1] // w)[None, :]
    m = mat[ys, xs].astype(np.float32) / 255
    # roughness -> brightness, metal -> blue, subsurface -> red, hair -> green
    colour = np.stack([m[..., 2], m[..., 3], m[..., 1]], axis=-1)
    colour = np.where(colour.sum(-1, keepdims=True) > 0.01, colour, 1 - m[..., 0:1].repeat(3, -1))
    out = (0.5 * base[..., :3] / 255 + 0.5 * colour) * 255
    rgba = np.dstack([np.clip(out, 0, 255).astype(np.uint8), np.full((h, w), 255, np.uint8)])
    BUILD.mkdir(parents=True, exist_ok=True)
    path = BUILD / f"{a.name}_material.png"
    phyre_texture.png_write(path, w, h, rgba.tobytes())
    print(f"{path.relative_to(ROOT)}: red = subsurface, green = hair, blue = metal, grey = smoother where lighter; {notes[0]}")


def cmd_chains(a) -> None:
    """The hair and cloth chains at the bind pose, from the front and from the side, as a PNG: each chain's vertices
    in its own colour, its joints joined by white lines, colliders in red; other vertices grey."""
    from PIL import Image, ImageDraw
    spec = json.loads((SPECS / f"{a.name}.json").read_text(encoding="utf-8"))
    data, info = build_model(spec)
    f = read(data)
    pos = np.array([v[0:3] for v in f["vertices"]], dtype=np.float64)
    strand = info["strand_of"]
    joints_at = [np.linalg.inv(np.array(ibm, dtype=np.float64).reshape(4, 4))[3, :3] for _, _, ibm in f["joints"]]
    sel = np.array(sorted(strand)) if strand else np.arange(len(pos))
    if a.group:
        gi = [i for i, c in enumerate(info["chains"]) if c["name"].rsplit("_", 1)[0] == a.group]
        if not gi:
            raise SystemExit(f"no group {a.group}")
        sel = np.array([v for v in sorted(strand) if strand[v] in gi])
    lo, hi = pos[sel].min(axis=0) - 1.5, pos[sel].max(axis=0) + 1.5
    size = 640
    scale = (size - 20) / float(max(hi - lo))
    img = Image.new("RGB", (size * 2, size), (24, 24, 28))
    dr = ImageDraw.Draw(img)
    views = [(0, 1, 0, 1), (2, 1, size, 1)]   # (horizontal axis, vertical axis, x offset, sign): front x-y, side z-y
    pal = [(230, 160, 60), (90, 200, 120), (80, 150, 240), (220, 90, 200), (240, 230, 90), (90, 220, 220),
           (250, 120, 110), (160, 120, 250), (180, 220, 120), (240, 180, 200), (120, 180, 160), (200, 200, 200)]

    def to_px(p, v):
        hx, vy, ox, sg = v
        x = (p[hx] - lo[hx]) * scale + 10 if sg > 0 else (hi[hx] - p[hx]) * scale + 10
        return ox + x, (p[vy] - lo[vy]) * scale + 10   # Y down in model space: up is up on screen

    for v in views:
        for i, p in enumerate(pos):
            if not np.all((p >= lo) & (p <= hi)):
                continue
            x, y = to_px(p, v)
            c = pal[strand[i] % len(pal)] if i in strand else (70, 70, 76)
            dr.point((x, y), fill=c)
        for c in info["colliders"]:
            r = c["radius"] * scale
            pa, pb = to_px(c["a"], v), to_px(c["b"], v)
            for q in (pa, pb):
                dr.ellipse((q[0] - r, q[1] - r, q[0] + r, q[1] + r), outline=(230, 60, 60))
            dr.line((pa, pb), fill=(230, 60, 60))
        for ch in info["chains"]:
            pts = [to_px(joints_at[j], v) for j in range(ch["first"], ch["first"] + ch["count"])]
            anchor = to_px(joints_at[ch["anchor"]], v)
            dr.line([anchor, pts[0]], fill=(110, 110, 110))
            dr.line(pts, fill=(255, 255, 255), width=2)
            for q in pts:
                dr.ellipse((q[0] - 3, q[1] - 3, q[0] + 3, q[1] + 3), fill=(255, 255, 255))
    dr.line(((size, 0), (size, size)), fill=(80, 80, 80))
    dr.text((8, 4), "front (facing us)", fill=(200, 200, 200))
    dr.text((size + 8, 4), "side (he faces left)", fill=(200, 200, 200))
    BUILD.mkdir(parents=True, exist_ok=True)
    out = BUILD / (f"{a.name}_chains_{a.group}.png" if a.group else f"{a.name}_chains.png")
    img.save(out)
    print(f"{out.relative_to(ROOT)}")
    for t in info["physics"] + [f"PROBLEM: {p}" for p in info["physics_problems"]]:
        print(f"  {t}")


def main() -> None:
    p = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = p.add_subparsers(dest="cmd", required=True)
    sub.add_parser("build")
    s = sub.add_parser("info")
    s.add_argument("file")
    s = sub.add_parser("preview")
    s.add_argument("name")
    s = sub.add_parser("chains")
    s.add_argument("name")
    s.add_argument("group", nargs="?", help="zoom to one group")
    a = p.parse_args()
    {"build": cmd_build, "info": cmd_info, "preview": cmd_preview, "chains": cmd_chains}[a.cmd](a)


if __name__ == "__main__":
    main()
