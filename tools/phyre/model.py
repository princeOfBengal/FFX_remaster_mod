"""Model extraction from a decoded Phyre cluster: skeleton, mesh segments, vertex streams, indices, materials.
Pure Python (no numpy). See phyre.py for the container format."""
from __future__ import annotations

import struct
from dataclasses import dataclass, field

from phyre import Cluster, Fixup

# PVertexStream.m_type: (type & ~3) = base format, (type & 3) + 1 = component count
BASE_FORMATS = {  # base: (struct char, size, normalise divisor or None)
    0: ("f", 4, None), 4: ("e", 2, None), 8: ("I", 4, None), 12: ("H", 2, None), 16: ("B", 1, None),
    20: ("H", 2, 65535.0), 24: ("B", 1, 255.0), 28: ("i", 4, None), 32: ("h", 2, None), 36: ("b", 1, None),
    40: ("h", 2, 32767.0), 44: ("b", 1, 127.0),
}


@dataclass
class Stream:
    semantic: str
    type: int
    components: int
    values: list[tuple]          # one tuple per vertex


@dataclass
class Segment:
    index: int
    material_index: int
    matrix_index: int
    primitive_type: int
    cloth_model_index: int
    cloth_index: int
    vertex_count: int
    streams: dict[str, Stream]
    indices: list[int]
    index_type: int
    bone_palette: list[tuple[int, int]]   # (hierarchy matrix index, skeleton matrix index)


@dataclass
class Model:
    names: list[str]
    parents: list[int]
    default_pose: list[list[float]]       # 79 x 16 floats (local, column-major)
    skeleton_matrices: list[list[float]]  # inverse bind matrices of the skinning joints
    skin_joint_to_node: list[int]         # skinning joint -> hierarchy index
    segments: list[Segment]
    material_names: list[str] = field(default_factory=list)


class Graph:
    """Index of fixups by (list, object, byte offset in the object)."""

    def __init__(self, c: Cluster):
        self.c = c
        c.decode_fixups()
        self.ptr: dict[tuple[int, int, int], list[Fixup]] = {}
        self.arr: dict[tuple[int, int, int], list[Fixup]] = {}
        self.arr_by_obj: dict[tuple[int, int], list[Fixup]] = {}
        for f in c.fixups["pointer"]:
            self.ptr.setdefault((f.list_index, f.source_object, c.source_offset(f)), []).append(f)
        for f in c.fixups["array"]:
            self.arr.setdefault((f.list_index, f.source_object, c.source_offset(f)), []).append(f)
            self.arr_by_obj.setdefault((f.list_index, f.source_object), []).append(f)
        self.lists_by_class: dict[str, list[int]] = {}
        for l in c.lists:
            self.lists_by_class.setdefault(l.cls.name, []).append(l.index)

    def obj_addr(self, li: int, oi: int) -> int:
        l = self.c.lists[li]
        return l.start + oi * l.cls.size

    def u32(self, li: int, oi: int, off: int) -> int:
        return struct.unpack_from("<I", self.c.d, self.obj_addr(li, oi) + off)[0]

    def i32(self, li: int, oi: int, off: int) -> int:
        return struct.unpack_from("<i", self.c.d, self.obj_addr(li, oi) + off)[0]

    def u8(self, li: int, oi: int, off: int) -> int:
        return self.c.d[self.obj_addr(li, oi) + off]

    def floats(self, li: int, oi: int, off: int, n: int) -> list[float]:
        return list(struct.unpack_from(f"<{n}f", self.c.d, self.obj_addr(li, oi) + off))

    def pointer(self, li: int, oi: int, off: int) -> Fixup | None:
        fs = self.ptr.get((li, oi, off))
        return fs[0] if fs else None

    def inline_array(self, li: int, oi: int, off: int) -> tuple[int, list[int]]:
        """PArray<T> of objects at member offset `off`: returns (target list, object indices)."""
        f = self.pointer(li, oi, off + 4)
        if f is None:
            return -1, []
        return f.dest_list, list(range(f.dest_object, f.dest_object + (f.array_index or 0)))

    def pointer_slots(self, li: int, oi: int, off: int) -> list[tuple[int, int, int]]:
        """PSharray<T*> at `off`: [(slot, target list, target object)]."""
        fs = self.ptr.get((li, oi, off + 4), [])
        return sorted((f.array_index or 0, f.dest_list, f.dest_object) for f in fs)

    def primitive_array(self, li: int, oi: int, off: int, fmt: str) -> list:
        count = self.u32(li, oi, off)
        f = (self.arr.get((li, oi, off + 4)) or [None])[0]
        if f is None:
            return []
        base = self.c.lists[li].arrays_start + f.offset
        return list(struct.unpack_from(f"<{count}{fmt}", self.c.d, base))

    def string(self, li: int, oi: int) -> str:
        """PString / PChar: NUL-terminated text in the list's array region."""
        fs = self.arr_by_obj.get((li, oi))
        if not fs:
            return ""
        base = self.c.lists[li].arrays_start + fs[0].offset
        return self.c.d[base: self.c.d.index(b"\0", base)].decode("utf-8", "replace")

    def user_value(self, f: Fixup | None):
        return None if f is None or f.user_fixup is None else self.c.user_fixups[f.user_fixup].value


def _decode_stream(data: bytes, pos: int, count: int, stride: int, vtype: int) -> tuple[int, list[tuple]]:
    base, comps = vtype & ~3, (vtype & 3) + 1
    ch, size, norm = BASE_FORMATS[base]
    fmt = f"<{comps}{ch}"
    out = []
    for i in range(count):
        v = struct.unpack_from(fmt, data, pos + i * stride)
        out.append(tuple(x / norm for x in v) if norm else v)
    return comps, out


def extract(c: Cluster) -> Model:
    g = Graph(c)
    (mesh_list,) = g.lists_by_class["PMesh"]
    # PMesh layout (see `phyre.py classes`): +0 m_meshSegments, +8 m_skeletonMatrices, +0x10 m_skeletonBounds,
    # +0x18 m_defaultPose, +0x20 m_matrixNames, +0x28 m_matrixParents, +0x30 m_defaultMaterials
    seg_list, seg_ids = g.inline_array(mesh_list, 0, 0x00)
    skm_list, skm_ids = g.inline_array(mesh_list, 0, 0x08)
    bnd_list, bnd_ids = g.inline_array(mesh_list, 0, 0x10)
    pose_list, pose_ids = g.inline_array(mesh_list, 0, 0x18)
    name_list, name_ids = g.inline_array(mesh_list, 0, 0x20)
    parents = g.primitive_array(mesh_list, 0, 0x28, "i")

    model = Model(
        names=[g.string(name_list, i) for i in name_ids],
        parents=parents,
        default_pose=[g.floats(pose_list, i, 0, 16) for i in pose_ids],
        skeleton_matrices=[g.floats(skm_list, i, 0, 16) for i in skm_ids],
        skin_joint_to_node=[g.u32(bnd_list, i, 0x0C) for i in bnd_ids],
        segments=[],
    )

    for si in seg_ids:
        # PMeshSegment: +0 material, +4 matrix, +8 m_skinBones, +0x10 primitive, +0x20 cloth model, +0x24 cloth,
        # +0x28 m_vertexData, +0x30 m_indexData (PIndexDataBlockD3D11: +0 min, +4 max, +8 count, +0xC type,
        # +0x2C offset in index buffer, +0x34 data size)
        bone_list, bone_ids = g.inline_array(seg_list, si, 0x08)
        palette = [(struct.unpack_from("<HH", c.d, g.obj_addr(bone_list, b))) for b in bone_ids]
        blk_list, blk_ids = g.inline_array(seg_list, si, 0x28)
        streams: dict[str, Stream] = {}
        vcount = 0
        for b in blk_ids:
            # PDataBlock: +0 stride, +4 element count, +8 m_streams, +0x30 offset in vertex buffer, +0x38 data size
            stride, count = g.u32(blk_list, b, 0), g.u32(blk_list, b, 4)
            vb_off = g.u32(blk_list, b, 0x30)
            vcount = max(vcount, count)
            st_list, st_ids = g.inline_array(blk_list, b, 0x08)
            for s in st_ids:
                # PVertexStream: +0 offset, +4 m_renderDataType (user fixup string), +8 type
                s_off, s_type = g.u32(st_list, s, 0), g.u8(st_list, s, 8)
                semantic = g.user_value(g.pointer(st_list, s, 4)) or f"stream{s}"
                # a second set of the same kind (a second UV set and its tangents) has the same name in the file:
                # number it ST1, SkinnableTangent1, ... as tools/maps/geometry.py does, so "ST" stays the first set
                key, n = semantic, 1
                while key in streams:
                    key, n = f"{semantic}{n}", n + 1
                comps, values = _decode_stream(c.d, c.vertex_buffer + vb_off + s_off, count, stride, s_type)
                streams[key] = Stream(semantic, s_type, comps, values)
        ib = g.obj_addr(seg_list, si) + 0x30
        icount, itype = struct.unpack_from("<I", c.d, ib + 8)[0], c.d[ib + 0x0C]
        ioff, isize = struct.unpack_from("<I", c.d, ib + 0x2C)[0], struct.unpack_from("<I", c.d, ib + 0x34)[0]
        isz = isize // icount if icount else 2
        indices = list(struct.unpack_from(f"<{icount}{'H' if isz == 2 else 'I'}", c.d, c.index_buffer + ioff))
        model.segments.append(Segment(
            index=si, material_index=g.u32(seg_list, si, 0), matrix_index=g.i32(seg_list, si, 4),
            primitive_type=g.i32(seg_list, si, 0x10), cloth_model_index=g.i32(seg_list, si, 0x20),
            cloth_index=g.i32(seg_list, si, 0x24), vertex_count=vcount, streams=streams,
            indices=indices, index_type=itype, bone_palette=palette))

    # material names come from the asset reference strings ("...c001.dae#c001_hair")
    model.material_names = _material_names(c, g, mesh_list)
    return model


def _material_names(c: Cluster, g: Graph, mesh_list: int) -> list[str]:
    slots = g.pointer_slots(mesh_list, 0, 0x30)
    refs = {}
    for li in g.lists_by_class.get("PAssetReference", []):
        for oi in range(c.lists[li].count):
            # PAssetReference: +0x18 m_id (PChar), +0x1C m_asset pointer, +0x20 m_assetType
            f = g.pointer(li, oi, 0x1C)
            text = g.string(li, oi)
            if f is not None and f.dest_list is not None:
                refs[(f.dest_list, f.dest_object)] = text.split("#", 1)[-1]
    return [refs.get((tl, to), f"material{slot}") for slot, tl, to in slots]


# ---- small matrix helpers (column-major 4x4 as 16 floats, like glTF) --------------------------
def mat_mul(a: list[float], b: list[float]) -> list[float]:
    return [sum(a[k * 4 + r] * b[c * 4 + k] for k in range(4)) for c in range(4) for r in range(4)]


def mat_inv(m: list[float]) -> list[float]:
    # Gauss-Jordan on a row-major copy
    a = [[m[c * 4 + r] for c in range(4)] + [1.0 if r == k else 0.0 for k in range(4)] for r in range(4)]
    for col in range(4):
        piv = max(range(col, 4), key=lambda r: abs(a[r][col]))
        a[col], a[piv] = a[piv], a[col]
        p = a[col][col]
        if abs(p) < 1e-12:
            raise ValueError("singular matrix")
        a[col] = [x / p for x in a[col]]
        for r in range(4):
            if r != col and a[r][col]:
                f = a[r][col]
                a[r] = [x - f * y for x, y in zip(a[r], a[col])]
    return [a[r][4 + c] for c in range(4) for r in range(4)]


def world_matrices(model: Model) -> list[list[float]]:
    out: list[list[float] | None] = [None] * len(model.parents)

    def w(i: int) -> list[float]:
        if out[i] is None:
            p = model.parents[i]
            out[i] = model.default_pose[i] if p < 0 else mat_mul(w(p), model.default_pose[i])
        return out[i]

    for i in range(len(model.parents)):
        w(i)
    return out
