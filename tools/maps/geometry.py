#!/usr/bin/env python3
"""A field map's HD geometry: read, export to glTF for Blender, and rebuild with edited segments (plan milestone C3,
docs/maps.md "Geometry of its own").

  python tools/maps/geometry.py info <map>                       its instances, meshes and segments
  python tools/maps/geometry.py export <map> <out.glb> [--raise N] [--all] [--textures]
  python tools/maps/geometry.py roundtrip [<map> ...]            every map and battle backdrop when none is given

<map> is a field ("nagi00"), a battle backdrop ("nagi00_a": ps3data/btlmap/<area>/<name>/mdl/d3d11/<name>.dae.phyre,
the same kind of cluster; tools/battle/backdrops.py), an archive path or a .dae.phyre file.

A field's HD environment is one PhyreEngine cluster, ffx_data/gamedata/ps3data/map/<area>/<map>/mdl/d3d11/<map>.dae.phyre
(format: docs/re/character-assets.md; reader: tools/phyre/phyre.py). Its meshes are made of segments, each drawn with
one material from vertex blocks (PDataBlock: a stride, a count and streams such as Vertex, Normal, ST, Tangent, Binormal,
Color) in the file's vertex buffer and 16-bit indices in its index buffer. The vertices are already in the map's space
(every instance's bounds are its vertices' extents). Map space is game space / 10, mirrored in x and with y turned
up: map (x, y, z) = game (-x / 10, -y / 10, z / 10) (fitted to the floor: every vertex of nagi00's floor within 3 game
units of the model's surface).

A rebuild keeps every object of the cluster as it is and writes the buffers again: an edited segment gets its new
vertices and triangles (its blocks keep their streams and strides; counts, offsets and sizes are rewritten), the other
segments their own bytes, and each instance of an edited mesh new bounds. With nothing edited the file comes back byte
for byte (`roundtrip`). A swaying segment (grass, foliage: a morph, see Morph) can be edited too: its morph target and
the two copies of its positions kept in the cluster are written with it (MapModel.rebuild). What cannot be edited (yet):
a segment whose blocks another segment shares, a morph target on its own, and meshes other animation modifiers drive.

The glTF file (`export`): one node per editable segment, named "s<number> <material>", with the segment's number in
its extras (ffxo_segment); positions in game units (map space x 10), so Blender's importer puts them where
tools/blender/ffxo_entities.py puts the floor and the entities; normals, UV sets and vertex colours (COLOR_0). The UV
set the texture uses is TEXCOORD_0: most segments with two sets leave the first at (0, 0) and texture with the second
(uv_attrs). `--textures` writes each segment's colour texture as a PNG beside the file and gives the materials them
(the material's textures: material_textures; the build's "textures" key: build_textures). `--all` adds the segments that cannot be edited, as reference (ffxo_segment -1). Back from Blender (glTF
export, +Y up), a node is matched to its segment by ffxo_segment or by its name; geometry.read_glb and rebuild() turn
it into the map's file (tools/maps/location.py "geometry"). A segment whose triangles come back the same (same
positions and UVs, in any order) keeps its own bytes. Tangents and binormals of an edited segment are recomputed from
its UVs; a stream the glTF file lacks (vertex colours, the second UV set) is taken from the original vertex nearest each
new one.

Output made from the game's files stays out of git (content/maps/*/*.glb, build/). Only the standard library is used.
"""
from __future__ import annotations

import argparse
import json
import math
import re
import struct
import sys
from dataclasses import dataclass, field, replace
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
sys.path.insert(0, str(HERE.parent / "phyre"))
import vpa  # noqa: E402  (archive access)
from phyre import HEADER_FIELDS, Cluster  # noqa: E402
from model import Graph  # noqa: E402

SCALE = 10.0                 # game units per map unit


def to_gltf(p) -> tuple:
    """Map space -> the glTF file's (game units, Y up, as Blender's importer turns into ffxo_entities.py's scene)."""
    return (-p[0] * SCALE, p[1] * SCALE, p[2] * SCALE)


def from_gltf(p) -> tuple:
    return (-p[0] / SCALE, p[1] / SCALE, p[2] / SCALE)


def flip_winding(idx: list[int]) -> list[int]:
    """The mirror between the two spaces turns faces inside out: each triangle's order is reversed."""
    out = list(idx)
    for k in range(0, len(out) - 2, 3):
        out[k + 1], out[k + 2] = out[k + 2], out[k + 1]
    return out
# PVertexStream.m_type: (type & ~3) = base format, (type & 3) + 1 = component count; base: (struct char, normaliser)
FORMATS = {0: ("f", None), 4: ("e", None), 8: ("I", None), 12: ("H", None), 16: ("B", None), 20: ("H", 65535.0),
           24: ("B", 255.0), 28: ("i", None), 32: ("h", None), 36: ("b", None), 40: ("h", 32767.0), 44: ("b", 127.0)}


BACKDROP_NAME = re.compile(r"^[a-z]{4}\d\d_[a-z]$")      # "nagi00_a": a battle backdrop (ps3data/btlmap)


def model_path(name: str) -> str:
    """'nagi00' or 'nagi/nagi00' -> the archive path of its HD model; 'nagi00_a' -> a battle backdrop's."""
    name = name.strip("/").lower()
    if "/" not in name:
        name = f"{name[:4]}/{name}"
    m = name.rsplit("/", 1)[1]
    kind = "btlmap" if BACKDROP_NAME.match(m) else "map"
    return f"ffx_data/gamedata/ps3data/{kind}/{name}/mdl/d3d11/{m}.dae.phyre"


def model_folder(path: str) -> str:
    """A model's archive path -> its folder under ps3data: "map/nagi/nagi00", "btlmap/nagi/nagi00_a"."""
    return path.lower().split("ps3data/", 1)[1].split("/mdl/", 1)[0]


def load(spec: str) -> tuple[str, bytes]:
    """A map name or a .dae.phyre file -> (archive path or file path, bytes)."""
    p = Path(spec)
    if p.name.lower().endswith(".phyre") and p.exists():
        return str(p), p.read_bytes()
    path = spec.lower() if spec.lower().startswith("ffx_data/") else model_path(spec)
    for e in vpa.archive().entries:
        if e.path.lower() == path:
            return e.path, vpa.archive().read(e)
    sys.exit(f"geometry: {path} is not in {vpa._vbf_path}")


def all_models() -> list[str]:
    """Archive paths of every HD map model (a map's own, the extra ones some maps keep in sub-folders, and the battle
    backdrops)."""
    return sorted(e.path.lower() for e in vpa.archive().entries
                  if e.path.lower().startswith(("ffx_data/gamedata/ps3data/map/", "ffx_data/gamedata/ps3data/btlmap/"))
                  and e.path.lower().endswith(".dae.phyre"))


# ================================================================ the model
@dataclass
class Stream:
    key: str            # semantic, numbered from the second of a kind: "ST", "ST1", "Tangent1"
    type: int
    offset: int         # in the vertex

    @property
    def comps(self) -> int:
        return (self.type & 3) + 1

    @property
    def fmt(self) -> tuple[str, float | None]:
        return FORMATS[self.type & ~3]


@dataclass
class Block:
    li: int
    oi: int
    addr: int           # file offset of the PDataBlock
    stride: int
    count: int
    vb: int             # offset in the vertex buffer
    size: int
    streams: list[Stream]


@dataclass
class Morph:
    """How the game sways a segment (grass, foliage): a PModifierNetworkDynamicMesh blends, per vertex, between two
    copies of its positions kept in the cluster (PDynamicDataBlock: stride 12, the data in the list's array region),
    by weights an animation drives. The first copy is the segment's own positions, the second those of its target:
    the segment at the same place in the next mesh, which no instance draws (same vertices and triangles). Where
    nothing sways, the two are equal. Checked in all 54 map models with such meshes (2189 segments)."""
    target: int         # the target segment's number
    base_block: int     # PDynamicDataBlock objects: the segment's positions,
    target_block: int   # and the target's
    desc: int           # its PDynamicSegmentDesc (m_elementCount at +8 = its vertex count)


@dataclass
class Segment:
    number: int         # position in the segment list
    li: int
    oi: int
    mesh: int
    material: int
    material_name: str
    blocks: list[Block]
    ib_addr: int        # file offset of its PIndexDataBlockD3D11 (inside the segment)
    icount: int
    isize: int          # bytes per index
    imin: int
    imax: int
    ioff: int
    ibytes: int
    editable: bool = True
    why: str = ""
    morph: Morph | None = None      # a swaying segment's morph (its target is rewritten with it)
    morph_of: int | None = None     # a morph target: the segment it belongs to

    @property
    def vcount(self) -> int:
        return max((b.count for b in self.blocks), default=0)

    @property
    def keys(self) -> list[str]:
        return [s.key for b in self.blocks for s in b.streams]

    @property
    def pos_key(self) -> str:
        """The positions' stream: "Vertex", or "SkinnableVertex" in a skinned segment (character models,
        tools/phyre/character.py)."""
        return "SkinnableVertex" if "SkinnableVertex" in self.keys else "Vertex"


@dataclass
class Instance:
    index: int
    mesh: int
    bounds_addr: int | None      # file offset of its PMeshInstanceBounds (min float[3] at +0, size float[3] at +0x10)
    kind: int


@dataclass
class Geo:
    """A segment's vertices (one list per stream key, tuples) and triangle-list indices."""
    streams: dict[str, list[tuple]]
    indices: list[int]


class MapModel:
    def __init__(self, path: str, data: bytes):
        self.path = path
        self.c = c = Cluster(path, data)
        self.d = data
        self.g = g = Graph(c)
        lists = g.lists_by_class
        (self.mesh_list,) = lists["PMesh"]
        self.segments: list[Segment] = []
        self.meshes: list[list[int]] = []
        self.material_names = self._material_names()
        block_users: dict[tuple[int, int], list[int]] = {}
        for mi in range(c.lists[self.mesh_list].count):
            sl, sids = g.inline_array(self.mesh_list, mi, 0)
            mats = self._mesh_materials(mi)
            nums = []
            for si in sids:
                blocks = []
                bl, bids = g.inline_array(sl, si, 0x28)
                for b in bids:
                    if c.lists[bl].cls.name != "PDataBlock":
                        raise ValueError(f"segment {si}: vertex data in a {c.lists[bl].cls.name}")
                    stl, stids = g.inline_array(bl, b, 0x08)
                    streams = []
                    for s in stids:
                        sem = g.user_value(g.pointer(stl, s, 4)) or f"stream{s}"
                        streams.append(Stream(sem, g.u8(stl, s, 8), g.u32(stl, s, 0)))
                    blocks.append(Block(bl, b, g.obj_addr(bl, b), g.u32(bl, b, 0), g.u32(bl, b, 4), g.u32(bl, b, 0x30),
                                        g.u32(bl, b, 0x38), streams))
                    block_users.setdefault((bl, b), []).append(len(self.segments))
                seen: dict[str, int] = {}
                for b in blocks:
                    for s in b.streams:
                        n = seen.get(s.key, 0)
                        seen[s.key] = n + 1
                        if n:
                            s.key = f"{s.key}{n}"
                ib = g.obj_addr(sl, si) + 0x30
                imin, imax, icount = struct.unpack_from("<3I", data, ib)
                ioff, ibytes = struct.unpack_from("<I", data, ib + 0x2C)[0], struct.unpack_from("<I", data, ib + 0x34)[0]
                mat = g.u32(sl, si, 0)
                seg = Segment(len(self.segments), sl, si, mi, mat, mats[mat] if mat < len(mats) else f"material{mat}",
                              blocks, ib, icount, ibytes // icount if icount else 2, imin, imax, ioff, ibytes)
                if g.i32(sl, si, 0x10) != 2:
                    seg.editable, seg.why = False, f"primitive type {g.i32(sl, si, 0x10)}"
                elif seg.pos_key not in seg.keys:
                    seg.editable, seg.why = False, "no positions"
                nums.append(seg.number)
                self.segments.append(seg)
            self.meshes.append(nums)
        for users in block_users.values():
            if len(users) > 1:
                for u in users:
                    self.segments[u].editable, self.segments[u].why = False, "shares a vertex block"
        # meshes an animation modifier drives: the swaying ones (Morph) can be edited, their targets go with them
        morphed = self._morphs()
        for n, mo in morphed.items():
            self.segments[n].morph = mo
            t = self.segments[mo.target]
            t.morph_of, t.editable, t.why = n, False, f"the morph target of segment {n} (rewritten with it)"
        driven = set()
        for f in c.fixups["pointer"]:
            if f.dest_list == self.mesh_list and c.lists[f.list_index].cls.name.startswith("PModifier"):
                driven.add(f.dest_object)
        for mi in driven:
            for n in self.meshes[mi]:
                if self.segments[n].editable and n not in morphed:
                    self.segments[n].editable, self.segments[n].why = False, "animated (modifier)"
        self.instances: list[Instance] = []
        il = lists.get("PMeshInstance", [None])[0]
        if il is not None:
            for ii in range(c.lists[il].count):
                m = g.pointer(il, ii, 0)
                b = g.pointer(il, ii, 0x1C)
                baddr = g.obj_addr(b.dest_list, b.dest_object) if b is not None and b.dest_list is not None else None
                self.instances.append(Instance(ii, m.dest_object if m is not None else -1, baddr, g.i32(il, ii, 0x4C)))
        drawn = {inst.mesh for inst in self.instances}
        for mi, nums in enumerate(self.meshes):
            if mi not in drawn:
                for n in nums:
                    if self.segments[n].editable:
                        self.segments[n].editable, self.segments[n].why = False, "no instance draws it (a morph target?)"

    def _morphs(self) -> dict[int, Morph]:
        """The swaying segments (see Morph), by number. A dynamic mesh that doesn't have this shape is left out (its
        segments stay not editable)."""
        g, c = self.g, self.c
        lists = g.lists_by_class
        if not all(k in lists for k in ("PModifierNetworkDynamicMesh", "PDynamicDataBlock", "PDynamicSegmentDesc")):
            return {}
        (dml,), (dbl,), (sdl,) = (lists[k] for k in ("PModifierNetworkDynamicMesh", "PDynamicDataBlock",
                                                      "PDynamicSegmentDesc"))
        out: dict[int, Morph] = {}
        for dm in range(c.lists[dml].count):
            mf = g.pointer(dml, dm, 4)
            sd = g.pointer(dml, dm, 0x10)
            ins = sorted(g.ptr.get((dml, dm, 0x1C), []), key=lambda f: f.array_index or 0)
            if mf is None or sd is None or mf.dest_list != self.mesh_list or mf.dest_object + 1 >= len(self.meshes):
                continue
            segs, tgts = self.meshes[mf.dest_object], self.meshes[mf.dest_object + 1]
            if len(ins) != 2 * len(segs) or len(tgts) != len(segs) or (sd.array_index or 0) != len(segs) \
                    or any(f.dest_list != dbl for f in ins):
                continue
            found = {}
            for k, (n, t) in enumerate(zip(segs, tgts)):
                b0, b1 = ins[2 * k].dest_object, ins[2 * k + 1].dest_object
                seg, tgt = self.segments[n], self.segments[t]
                if not (g.u32(dbl, b0, 0) == g.u32(dbl, b1, 0) == 12 and
                        g.u32(dbl, b0, 4) == g.u32(dbl, b1, 4) == seg.vcount == tgt.vcount == g.u32(sdl, sd.dest_object + k, 8)
                        and seg.icount == tgt.icount and tgt.keys == ["Vertex"]):
                    break
                found[n] = Morph(t, b0, b1, sd.dest_object + k)
            else:
                out.update(found)
        return out

    # ---- names
    def _material_names(self) -> dict[tuple[int, int], str]:
        g, c = self.g, self.c
        refs = {}
        for li in g.lists_by_class.get("PAssetReference", []):
            for oi in range(c.lists[li].count):
                f = g.pointer(li, oi, 0x1C)
                if f is not None and f.dest_list is not None:
                    refs[(f.dest_list, f.dest_object)] = g.string(li, oi).split("#", 1)[-1]
        return refs

    def _mesh_materials(self, mi: int) -> list[str]:
        slots = self.g.pointer_slots(self.mesh_list, mi, 0x30)
        out = []
        for slot, tl, to in slots:
            while len(out) < slot:
                out.append(f"material{len(out)}")
            out.append(self.material_names.get((tl, to), f"material{slot}"))
        return out

    def material_textures(self) -> dict[str, list[str]]:
        """Material name -> the textures it samples, as archive paths. A material's PParameterBuffer (PMaterial +4)
        names them through user fixups of type PAssetReferenceImport, whose value (16-bit, big-endian) indexes the
        file's import list ("PS3Data/map/<area>/<map>/tex/<page>.dds")."""
        g, c = self.g, self.c
        imp = g.lists_by_class.get("PAssetReferenceImport", [None])[0]
        if imp is None:
            return {}
        names = [g.string(imp, i) for i in range(c.lists[imp].count)]
        by_obj: dict[tuple[int, int], list[str]] = {}
        for f in c.fixups["pointer"]:
            if f.user_fixup is None:
                continue
            u = c.user_fixups[f.user_fixup]
            if c.type_name(u.type_id) != "PAssetReferenceImport":
                continue
            k = int.from_bytes(self.d[c.data_end + u.offset: c.data_end + u.offset + u.size], "big")
            if k < len(names) and ".dds" in names[k].lower():
                by_obj.setdefault((f.list_index, f.source_object), []).append(texture_archive_path(names[k]))
        out: dict[str, list[str]] = {}
        for ml in g.lists_by_class.get("PMaterial", []):
            for mo in range(c.lists[ml].count):
                pb = g.pointer(ml, mo, 4)
                if pb is None or pb.dest_list is None:
                    continue
                name = self.material_names.get((ml, mo))
                if name is not None:
                    out[name] = by_obj.get((pb.dest_list, pb.dest_object), [])
        return out


    # ---- reading
    def read(self, seg: Segment) -> Geo:
        vb = self.c.vertex_buffer
        streams: dict[str, list[tuple]] = {}
        for b in seg.blocks:
            for s in b.streams:
                ch, norm = s.fmt
                f = struct.Struct(f"<{s.comps}{ch}")
                vals = [f.unpack_from(self.d, vb + b.vb + s.offset + i * b.stride) for i in range(b.count)]
                if norm:
                    vals = [tuple(x / norm for x in v) for v in vals]
                streams[s.key] = vals
        fmt = "H" if seg.isize == 2 else "I"
        idx = list(struct.unpack_from(f"<{seg.icount}{fmt}", self.d, self.c.index_buffer + seg.ioff))
        return Geo(streams, idx)

    def positions(self, seg: Segment) -> list[tuple]:
        return [p[:3] for p in self.read(seg).streams[seg.pos_key]]

    # ---- writing
    def rebuild(self, edits: dict[int, Geo]) -> bytes:
        """The file with the segments in `edits` (by number) replaced; everything else kept. A swaying segment
        (Morph) brings its target along: each new vertex sways as the nearest old one did, once the segment's move as
        a whole is taken out (the target gets the new
        position plus that vertex's old target offset), and both copies of the positions in the cluster are written
        again (morph_blocks)."""
        if not any(self.segments[n].morph for n in edits):
            return self._rebuild(edits)
        edits = dict(edits)
        for n in [n for n in edits if self.segments[n].morph]:
            seg, mo = self.segments[n], self.segments[n].morph
            geo = edits[n]
            if not geo.streams["Vertex"]:          # emptied: as _rebuild does it, one vertex and no triangles
                geo = edits[n] = Geo({k: v[:1] for k, v in self.read(seg).streams.items()}, [])
            old = self.positions(seg)
            old_t = self.positions(self.segments[mo.target])
            new = [p[:3] for p in geo.streams["Vertex"]]
            if new == old:
                tpos = old_t
            else:
                # matched as they are, and after taking out the segment's move as a whole (_shift), the
                # nearer of the two: a raised or moved clump keeps its sway vertex for vertex, and so does what an
                # edit left in place
                d2 = lambda a, b: sum((a[k] - b[k]) ** 2 for k in range(3))
                t = _shift(old, new)
                moved = [tuple(p[k] - t[k] for k in range(3)) for p in new]
                near = [j if d2(p, old[j]) <= d2(q, old[i]) else i
                        for p, q, j, i in zip(new, moved, _nearest(old, new), _nearest(old, moved))]
                tpos = [tuple(p[k] + old_t[j][k] - old[j][k] for k in range(3)) for p, j in zip(new, near)]
            edits[mo.target] = Geo({"Vertex": tpos}, list(geo.indices))
        # (the model in between has the new morph copies but not yet the new vertices, so it doesn't see the morphs:
        # the segments were checked here)
        return MapModel(self.path, self.morph_blocks(edits))._rebuild(edits, checked=set(edits))

    def morph_blocks(self, edits: dict[int, Geo]) -> bytes:
        """The cluster with the morph copies of the edited swaying segments (and their targets, which `edits` must
        hold) written again: each PDynamicDataBlock's data (in the list's array region, so later data moves and so do
        the array records and the pointers into it), element count and byte count, and the segment's
        PDynamicSegmentDesc element count. The vertex and index buffers are _rebuild's."""
        import cluster_write as cw
        g, c = self.g, self.c
        (dbl,), (sdl,) = g.lists_by_class["PDynamicDataBlock"], g.lists_by_class["PDynamicSegmentDesc"]
        morphs = [(self.segments[n].morph, geo) for n, geo in edits.items() if self.segments[n].morph]
        if all(len(geo.streams["Vertex"]) == self.segments[n].vcount for n, geo in edits.items()
               if self.segments[n].morph):
            # the same sizes: the data in place, so the rest of the file keeps its bytes (the writer would pack
            # the fixups anew)
            out = bytearray(self.d)
            for mo, geo in morphs:
                for b, pts in ((mo.base_block, geo.streams["Vertex"]), (mo.target_block,
                                                                       edits[mo.target].streams["Vertex"])):
                    base = c.lists[dbl].arrays_start + g.arr[(dbl, b, 0x14)][0].offset
                    for i, p in enumerate(pts):
                        struct.pack_into("<3f", out, base + 12 * i, *p[:3])
            return bytes(out)
        e = cw.Editable(self.d, self.path)
        l, size = e.lists[dbl], e.lists[dbl].obj_size()

        def put(b: int, pts: list) -> None:
            (af,) = e.find("array", dbl, b, 0x14)
            off, old_len = af.offset, struct.unpack_from("<I", l.objects, b * size + 0x10)[0]
            data = b"".join(struct.pack("<3f", *p[:3]) for p in pts)
            l.arrays[off: off + old_len] = data
            delta = len(data) - old_len
            struct.pack_into("<I", l.objects, b * size + 4, len(pts))
            struct.pack_into("<I", l.objects, b * size + 0x10, len(data))
            af.count = len(data)
            if delta:
                for f in l.fixups["array"]:
                    if f.offset > off:
                        f.offset += delta
                for f in e.all_fixups("pointer"):
                    if f.dest_list == dbl and f.dest_offset is not None and f.dest_offset > off:
                        f.dest_offset += delta

        for mo, geo in morphs:
            put(mo.base_block, geo.streams["Vertex"])
            put(mo.target_block, edits[mo.target].streams["Vertex"])
            struct.pack_into("<I", e.lists[sdl].objects, mo.desc * e.lists[sdl].obj_size() + 8,
                             len(geo.streams["Vertex"]))
        return e.write()

    def _rebuild(self, edits: dict[int, Geo], checked: set[int] = frozenset()) -> bytes:
        d, c = self.d, self.c
        head = bytearray(d[:c.buffers_start])
        old_ib = d[c.index_buffer: c.index_buffer + c.h["index_buffer_size"]]
        old_vb = d[c.vertex_buffer: c.vertex_buffer + c.h["vertex_buffer_size"]]
        tail = d[c.vertex_buffer + c.h["vertex_buffer_size"]:]
        new_block: dict[int, bytes] = {}           # block file address -> its new bytes
        new_index: dict[int, tuple[bytes, int, int, int]] = {}   # segment number -> (bytes, count, min, max)
        for n, geo in edits.items():
            seg = self.segments[n]
            if not seg.editable and seg.morph_of not in edits and n not in checked:
                raise ValueError(f"segment {n} cannot be edited ({seg.why})")
            nv = len(geo.streams[seg.pos_key])
            if nv == 0:                  # emptied: one vertex and no triangles (the game has segments like that)
                geo = Geo({k: v[:1] for k, v in self.read(seg).streams.items()}, [])
                nv = 1
            if seg.isize == 2 and nv > 0xFFFF:
                raise ValueError(f"segment {n}: {nv} vertices, at most 65535 with 16-bit indices")
            if (geo.indices and max(geo.indices) >= nv) or len(geo.indices) % 3:
                raise ValueError(f"segment {n}: bad triangle list")
            for b in seg.blocks:
                buf = bytearray(b.stride * nv)
                for s in b.streams:
                    vals = geo.streams.get(s.key)
                    if vals is None or len(vals) != nv:
                        raise ValueError(f"segment {n}: stream {s.key} missing or of the wrong length")
                    ch, norm = s.fmt
                    f = struct.Struct(f"<{s.comps}{ch}")
                    for i, v in enumerate(vals):
                        v = tuple(v[:s.comps]) + (0.0,) * (s.comps - len(v))
                        if norm:
                            v = tuple(round(max(-1.0 if ch in "hb" else 0.0, min(1.0, x)) * norm) for x in v)
                        elif ch not in "fe":
                            v = tuple(int(x) for x in v)
                        f.pack_into(buf, s.offset + i * b.stride, *v)
                new_block[b.addr] = bytes(buf)
            fmt = "H" if seg.isize == 2 else "I"
            new_index[n] = (struct.pack(f"<{len(geo.indices)}{fmt}", *geo.indices), len(geo.indices),
                            min(geo.indices, default=0), max(geo.indices, default=0))
        # the index buffer, in the old order, old gaps kept
        segs = sorted(self.segments, key=lambda s: s.ioff)
        ib = bytearray()
        prev_end = 0
        for s in segs:
            gap = old_ib[prev_end:s.ioff] if s.ioff >= prev_end else b""
            prev_end = max(prev_end, s.ioff + s.ibytes)
            ib += gap
            off = len(ib)
            if s.number in new_index:
                data, cnt, mn, mx = new_index[s.number]
                if data == old_ib[s.ioff: s.ioff + s.ibytes]:
                    mn, mx = s.imin, s.imax      # the same triangles: keep the file's (a few are not the indices')
                struct.pack_into("<3I", head, s.ib_addr, mn, mx, cnt)
                struct.pack_into("<I", head, s.ib_addr + 0x34, len(data))
            else:
                data = old_ib[s.ioff: s.ioff + s.ibytes]
            struct.pack_into("<I", head, s.ib_addr + 0x2C, off)
            ib += data
        ib += old_ib[prev_end:]
        # the vertex buffer
        blocks = sorted((b for s in self.segments for b in s.blocks), key=lambda b: b.vb)
        vb = bytearray()
        prev_end = 0
        for b in blocks:
            gap = old_vb[prev_end:b.vb] if b.vb >= prev_end else b""
            prev_end = max(prev_end, b.vb + b.size)
            vb += gap
            off = len(vb)
            if b.addr in new_block:
                data = new_block[b.addr]
                struct.pack_into("<I", head, b.addr + 4, len(data) // b.stride)
                struct.pack_into("<I", head, b.addr + 0x38, len(data))
            else:
                data = old_vb[b.vb: b.vb + b.size]
            struct.pack_into("<I", head, b.addr + 0x30, off)
            vb += data
        vb += old_vb[prev_end:]
        # bounds of the instances of edited meshes
        edited_meshes = {self.segments[n].mesh for n in edits}
        for inst in self.instances:
            if inst.mesh in edited_meshes and inst.bounds_addr is not None:
                pts = []
                for n in self.meshes[inst.mesh]:
                    pts += ([p[:3] for p in edits[n].streams[self.segments[n].pos_key]] if n in edits
                            else self.positions(self.segments[n]))
                lo = [min(p[k] for p in pts) for k in range(3)]
                hi = [max(p[k] for p in pts) for k in range(3)]
                struct.pack_into("<3f", head, inst.bounds_addr, *lo)
                struct.pack_into("<3f", head, inst.bounds_addr + 0x10, *(h - l for h, l in zip(hi, lo)))
        for name, size in (("index_buffer_size", len(ib)), ("vertex_buffer_size", len(vb))):
            struct.pack_into("<I", head, 4 * HEADER_FIELDS.index(name), size)
        return bytes(head) + bytes(ib) + bytes(vb) + tail


# ================================================================ new segments and materials
@dataclass
class NewSegment:
    template: int       # the segment whose mesh, vertex layout and material settings it copies (template_problem)
    texture: str        # its texture's import name, "PS3Data/map/<area>/<map>/tex/<name>.dds"
    name: str           # added to its template material's name: "<template's>-<name>" (letters, digits, "_")


def template_problem(mm: MapModel, seg: Segment) -> str | None:
    """Why a segment cannot be a template for new ones (None: it can)."""
    if not seg.editable:
        return seg.why
    if seg.morph:
        return "it sways (a morph keeps one target per segment of its mesh)"
    insts = [i for i in mm.instances if i.mesh == seg.mesh]
    if len(insts) != 1:
        return f"its mesh is drawn by {len(insts)} instances"
    if "ST1" in seg.keys:
        return "it has two UV sets (stream bindings)"
    if not base_texture(mm.material_textures().get(seg.material_name, [])):
        return "its material samples no texture"
    return None


def add_segments(path: str, data: bytes, news: list[NewSegment]) -> bytes:
    """The model with a new segment for each NewSegment, placed after the other segments of its template's mesh, with
    a new material (a copy of the template's, with a parameter buffer of its own whose colour texture is a new import).
    The new segments start as copies of their templates' geometry; rebuild() then writes theirs. What is added:
    vertex streams and blocks (copies), the segment (inserted: later segments move up), a slot in the mesh's material
    set (a set of one becomes an array of two), a segment context in its instance (inserted), the material, its parameter buffer (a new instance list after
    the others, with its header-class layout), its asset reference (named like the template's, see NewSegment), and an
    import per new texture name."""
    import cluster_write as cw
    mm = MapModel(path, data)
    g, c = mm.g, mm.c
    e = cw.Editable(data, path)

    def lists(name: str) -> list[int]:
        return [i for i, l in enumerate(e.lists) if e.classes[l.cls].name == name]

    imp0 = lists("PAssetReferenceImport")[0]
    imp_names = [g.string(imp0, i) for i in range(c.lists[imp0].count)]
    imp_type = next(u.type_id for u in c.user_fixups if c.type_name(u.type_id) == "PAssetReferenceImport")
    mat_tex = mm.material_textures()
    textures: list[str] = []                 # new import names, in order
    for ns in news:
        if ns.texture not in textures:
            textures.append(ns.texture)
    # what each new segment copies, read before anything moves
    plan = []
    for ns in news:
        seg = mm.segments[ns.template]
        why = template_problem(mm, seg)
        if why:
            raise ValueError(f"segment {ns.template} cannot be a template: {why}")
        (slot,) = [f for f in e.find("pointer", mm.mesh_list, seg.mesh, 0x34) if (f.array_index or 0) == seg.material]
        mo = slot.dest_object
        (pbf,) = e.find("pointer", slot.dest_list, mo, 4)
        inst = next(i.index for i in mm.instances if i.mesh == seg.mesh)
        plan.append(dict(ns=ns, seg=seg, mat_list=slot.dest_list, mat=mo, pb=pbf.dest_list, inst=inst,
                         seg_bytes=bytes(e.obj(seg.li, seg.oi)),
                         seg_fix=[replace(f) for f in e.lists[seg.li].fixups["pointer"] if f.source_object == seg.oi],
                         pos_in_mesh=mm.meshes[seg.mesh].index(seg.number),
                         base=base_texture(mat_tex[seg.material_name])))
    # 1. parameter buffers (the only new lists), after the last one; their colour texture is the new import
    at = lists("PParameterBuffer")[-1] + 1
    tex_uf: dict[str, int] = {}
    for k, p in enumerate(plan):
        nl = e.copy_list(p["pb"])
        # sampler states of its own: in the game's files each belongs to one buffer
        (sst,) = lists("PSamplerState")
        own: dict[int, int] = {}
        for f in nl.fixups["pointer"]:
            if f.user_fixup is None and f.dest_list == sst:
                if f.dest_object not in own:
                    own[f.dest_object] = e.clone_object(sst, f.dest_object)
                f.dest_object = own[f.dest_object]
        # one user-fixup record per import, shared by the buffers that use it (the game's files have no two equal ones)
        if p["ns"].texture not in tex_uf:
            tex_uf[p["ns"].texture] = e.add_user_fixup(
                imp_type, (len(imp_names) + textures.index(p["ns"].texture)).to_bytes(2, "big"))
        uf = tex_uf[p["ns"].texture]
        hit = 0
        for f in nl.fixups["pointer"]:
            if f.user_fixup is None:
                continue
            u = c.user_fixups[f.user_fixup]
            if c.type_name(u.type_id) == "PAssetReferenceImport" and \
                    imp_names[u.value].lower().endswith(".dds") and \
                    texture_archive_path(imp_names[u.value]) == p["base"]:
                f.user_fixup = uf
                hit += 1
        if not hit:
            raise ValueError(f"segment {p['seg'].number}: its material's parameter buffer names no colour texture")
        e.insert_list(at + k, nl)
        p["new_pb"] = at + k
    shift = len(plan)

    def moved(li: int) -> int:               # a list index of the game's file -> after the inserts
        return li + shift if li >= at else li

    (ml,), (sl,), (bl,) = lists("PMesh"), lists("PMeshSegment"), lists("PDataBlock")
    (stl,), (il,), (cl,) = lists("PVertexStream"), lists("PMeshInstance"), lists("PMeshInstanceSegmentContext")
    imp, arl = lists("PAssetReferenceImport")[0], lists("PAssetReference")[0]
    # 2. imports of the new textures (copies of the first texture import, renamed)
    first_dds = next(i for i, n in enumerate(imp_names) if n.lower().endswith(".dds"))
    for t in textures:
        ni = e.clone_object(imp, first_dds)
        for f in e.find("array", imp, ni, 4):
            f.offset = e.add_string(imp, t)
    for p in plan:
        ns, seg = p["ns"], p["seg"]
        matl = moved(p["mat_list"])
        # 3. the material and its name
        nm = e.clone_object(matl, p["mat"])
        for f in e.find("pointer", matl, nm, 4):
            f.dest_list, f.dest_object = p["new_pb"], 0
        for ao in range(e.lists[arl].count):
            if any(f.dest_list == matl and f.dest_object == p["mat"] for f in e.find("pointer", arl, ao, 0x1C)):
                # the template's name with ours after it: the game reads the PS2 texture numbers from the part
                # after "#_collada_<map>_" (an id of another form crashes it when the map loads)
                na = e.clone_object(arl, ao)
                for f in e.find("pointer", arl, na, 0x1C):
                    f.dest_object = nm
                for f in e.find("array", arl, na, 0x18):
                    f.offset = e.add_string(arl, f"{g.string(arl, ao)}-{ns.name}")
                break
        # 4. vertex streams and blocks (copies; rebuild() writes their data)
        bfirst = e.lists[bl].count
        for b in seg.blocks:
            _, stids = g.inline_array(b.li, b.oi, 0x08)
            sfirst = e.lists[stl].count
            for sid in stids:
                e.clone_object(stl, sid)
            nb = e.clone_object(bl, b.oi)
            for f in e.find("pointer", bl, nb, 0x0C):
                f.dest_object = sfirst
        # 5. the segment, after its mesh's others
        (msf,) = e.find("pointer", ml, seg.mesh, 0x04)
        pos = msf.dest_object + msf.array_index
        nslots = struct.unpack_from("<I", e.obj(ml, seg.mesh), 0x30)[0]
        sb = bytearray(p["seg_bytes"])
        struct.pack_into("<I", sb, 0, nslots)                    # m_materialIndex: the new slot
        e.insert_objects(sl, pos, [bytes(sb)])
        for f in p["seg_fix"]:
            nf = replace(f, source_object=pos)
            if e.offset_of(nf) == 0x2C:                          # m_vertexData
                nf.dest_object = bfirst
            e.add_fixup("pointer", nf)
        msf.array_index += 1
        mo_ = e.obj(ml, seg.mesh)
        struct.pack_into("<I", mo_, 0, struct.unpack_from("<I", mo_, 0)[0] + 1)
        # 6. a slot in the mesh's material set. A set of one has no pointer-array record: the slot's pointer is the
        # material itself (+0x34). It gets one, of two, which the slot's pointer (array index 0) then fills.
        tmpl = e.find("pointer", ml, seg.mesh, 0x34)[0]
        pafs = e.find("pointer_array", ml, seg.mesh, 0x34)
        if pafs:
            pafs[0].count += 1
            e.lists[ml].pointers_in_arrays += 1
        else:
            rec = replace(tmpl, user_fixup=None, dest_list=None, dest_object=None, dest_offset=None,
                          array_index=None, count=2, offset=0)
            recs = e.lists[ml].fixups["pointer_array"]
            recs.insert(sum(1 for f in recs if f.source_object < seg.mesh), rec)
            e.lists[ml].pointers_in_arrays += 2
            tmpl.array_index = 0             # a set of one may leave the index out
        e.add_fixup("pointer", replace(tmpl, array_index=nslots, dest_list=matl, dest_object=nm))
        struct.pack_into("<I", mo_, 0x30, nslots + 1)
        # 7. a segment context in the instance
        (icf,) = e.find("pointer", il, p["inst"], 0x28)
        e.clone_object(cl, icf.dest_object + p["pos_in_mesh"], at=icf.dest_object + icf.array_index)
        icf.array_index += 1
        io = e.obj(il, p["inst"])
        struct.pack_into("<I", io, 0x24, struct.unpack_from("<I", io, 0x24)[0] + 1)
    return e.write()


def rename_texture(data: bytes, new_id: str) -> bytes:
    """A texture file whose asset reference names it `new_id` (the import name a material uses for it)."""
    import cluster_write as cw
    e = cw.Editable(data, new_id)
    (arl,) = [i for i, l in enumerate(e.lists) if e.classes[l.cls].name == "PAssetReference"]
    for f in e.find("array", arl, 0, 0x18):
        e.lists[arl].arrays = bytearray()
        f.offset = e.add_string(arl, new_id)
    return e.write()


def asset_header_with(text: bytes, new_files: list[str]) -> bytes:
    """A map's asset header (<map>.ahwin32: the files the game loads for the map, read when the map is set up) with
    `new_files` (archive paths) listed after its last texture."""
    lines = text.decode("latin-1").split("\r\n")
    last = max(i for i, ln in enumerate(lines) if "/tex/D3D11/" in ln and ln.lstrip(",").startswith('"/'))
    for k, ln in enumerate(lines):
        m = re.match(r"(const Phyre::PUInt32 g_fileNamesCount = )(\d+);", ln)
        if m:
            lines[k] = f"{m.group(1)}{int(m.group(2)) + len(new_files)};"
    add = []
    for p in new_files:
        rest = p.split("ps3data/", 1)[1]
        head, _, name = rest.rpartition("/")
        head = head.replace("/d3d11", "/D3D11")
        add.append(f',"/FFX_Data/GameData/PS3Data/{head}/{name}"')
    lines[last + 1:last + 1] = add
    return "\r\n".join(lines).encode("latin-1")


def texture_archive_path(ref: str) -> str:
    """"PS3Data/map/nagi/nagi00/tex/12544_20_000_000_4_256_256.dds" -> the D3D11 file in the archive."""
    head, _, name = ref.replace("\\", "/").rpartition("/")
    return f"ffx_data/gamedata/{head}/d3d11/{name}.phyre".lower()


def texture_stem(path: str) -> str:
    """A texture's name as locations use it: its file name without ".dds.phyre"."""
    name = path.rsplit("/", 1)[-1]
    return name[:-len(".dds.phyre")] if name.endswith(".dds.phyre") else name


def base_texture(paths: list[str]) -> str | None:
    """The colour texture among a material's textures (water and sky materials also sample normal maps, "_n", and
    reflections)."""
    seen = list(dict.fromkeys(paths))
    for p in seen:
        s = texture_stem(p)
        if not (s.endswith("_n") or "reflection" in s):
            return p
    return seen[0] if seen else None


def segment_textures(mm: MapModel) -> dict[int, str]:
    """Segment number -> the archive path of its colour texture."""
    mt = mm.material_textures()
    out = {}
    for s in mm.segments:
        t = base_texture(mt.get(s.material_name, []))
        if t is not None:
            out[s.number] = t
    return out


def export_textures(paths, outdir: Path, log=print) -> dict[str, Path]:
    """Each texture (archive paths) as <outdir>/<name>.png, its largest level; files already there are kept."""
    import texture as tx
    outdir.mkdir(parents=True, exist_ok=True)
    out = {}
    for p in sorted(set(paths)):
        png = outdir / f"{texture_stem(p)}.png"
        if not png.exists():
            _, d = load(p)
            t = tx.read(d, p)
            w, h, lv = t.level(0)
            tx.png_write(png, w, h, tx.decode(t.fmt, w, h, lv))
            log(f"{png}: {t.fmt} {w}x{h}")
        out[p] = png
    return out


def build_textures(map_spec: str, overrides: dict[str, Path]) -> list[tuple[str, bytes, str]]:
    """The map's textures named in `overrides` (texture name -> PNG) made from the PNGs, each in its own format:
    [(archive path, file, note)]."""
    import texture as tx
    path, d = load(map_spec)
    mm = MapModel(path, d)
    known = {texture_stem(p): p for ts in mm.material_textures().values() for p in ts}
    out = []
    for stem, png in overrides.items():
        stem = stem.lower().removesuffix(".dds.phyre").removesuffix(".dds")
        if stem not in known:
            raise ValueError(f"\"{stem}\" is not a texture of {map_spec}'s materials")
        tp, td = load(known[stem])
        t = tx.read(td, tp)
        w, h, rgba = tx.png_read(png)
        out.append((tp, tx.make(t, w, h, rgba), f"{png.name} ({w}x{h}) as {t.fmt}, was {t.width}x{t.height}"))
    return out



# ================================================================ tangents
def tangents(pos: list, nrm: list, uv: list, idx: list[int]) -> tuple[list, list]:
    """Per-vertex tangent and binormal (Lengyel's method, Gram-Schmidt against the normal)."""
    n = len(pos)
    t1 = [[0.0, 0.0, 0.0] for _ in range(n)]
    t2 = [[0.0, 0.0, 0.0] for _ in range(n)]
    for k in range(0, len(idx) - 2, 3):
        a, b, c = idx[k], idx[k + 1], idx[k + 2]
        e1 = [pos[b][i] - pos[a][i] for i in range(3)]
        e2 = [pos[c][i] - pos[a][i] for i in range(3)]
        du1, dv1 = uv[b][0] - uv[a][0], uv[b][1] - uv[a][1]
        du2, dv2 = uv[c][0] - uv[a][0], uv[c][1] - uv[a][1]
        r = du1 * dv2 - du2 * dv1
        if abs(r) < 1e-12:
            continue
        r = 1.0 / r
        sd = [(dv2 * e1[i] - dv1 * e2[i]) * r for i in range(3)]
        td = [(du1 * e2[i] - du2 * e1[i]) * r for i in range(3)]
        for v in (a, b, c):
            for i in range(3):
                t1[v][i] += sd[i]
                t2[v][i] += td[i]
    tan, bin_ = [], []
    for v in range(n):
        nv = _unit(nrm[v][:3]) if nrm else (0.0, 1.0, 0.0)
        t = t1[v]
        dot = sum(t[i] * nv[i] for i in range(3))
        t = _unit([t[i] - nv[i] * dot for i in range(3)])
        if t == (0.0, 0.0, 0.0):
            t = _unit(_any_perp(nv))
        b = _cross(nv, t)
        if sum(b[i] * t2[v][i] for i in range(3)) < 0:
            b = tuple(-x for x in b)
        tan.append(t)
        bin_.append(b)
    return tan, bin_


def _unit(v) -> tuple:
    ln = math.sqrt(sum(x * x for x in v))
    return tuple(x / ln for x in v) if ln > 1e-12 else (0.0, 0.0, 0.0)


def _cross(a, b) -> tuple:
    return (a[1] * b[2] - a[2] * b[1], a[2] * b[0] - a[0] * b[2], a[0] * b[1] - a[1] * b[0])


def _any_perp(n) -> tuple:
    return _cross(n, (1.0, 0.0, 0.0)) if abs(n[0]) < 0.9 else _cross(n, (0.0, 1.0, 0.0))


# ================================================================ glTF
FLOAT, UBYTE, USHORT, UINT = 5126, 5121, 5123, 5125
_CT = {5120: ("b", 127.0), 5121: ("B", 255.0), 5122: ("h", 32767.0), 5123: ("H", 65535.0), 5125: ("I", None),
       5126: ("f", None)}
_NC = {"SCALAR": 1, "VEC2": 2, "VEC3": 3, "VEC4": 4}
ATTRS = (("Vertex", "POSITION", 3), ("Normal", "NORMAL", 3), ("ST", "TEXCOORD_0", 2), ("ST1", "TEXCOORD_1", 2),
         ("Color", "COLOR_0", 4))


def uv_attrs(geo: Geo) -> dict[str, str]:
    """UV set -> glTF attribute: the sets that vary first. Most segments with two sets (23 of nagi00's 26) leave the
    first at (0, 0) and texture with the second, so the second becomes TEXCOORD_0, the set Blender shows."""
    keys = [k for k in ("ST", "ST1") if k in geo.streams]
    varies = [k for k in keys if len({tuple(v[:2]) for v in geo.streams[k]}) > 1]
    return {k: f"TEXCOORD_{i}" for i, k in enumerate(varies + [k for k in keys if k not in varies])}


def to_glb(mm: MapModel, raise_by: float = 0.0, everything: bool = False, textures: dict[int, str] | None = None) -> bytes:
    """The map's segments as a glTF binary in game units (see the module notes). `textures`: segment number -> the URI
    of its colour texture (a PNG beside the file), for a textured preview."""
    bin_ = bytearray()
    views, accessors, meshes, nodes, materials, mat_index = [], [], [], [], [], {}
    images: list[dict] = []
    image_index: dict[str, int] = {}

    def add(vals: list[tuple], gl_type: str, ct: int, target: int, minmax: bool = False) -> int:
        while len(bin_) % 4:
            bin_.append(0)
        n = _NC[gl_type]
        ch = "f" if ct == FLOAT else ("H" if ct == USHORT else "I")
        flat = [x for v in vals for x in v[:n]] if n > 1 else list(vals)
        data = struct.pack(f"<{len(flat)}{ch}", *flat)
        views.append({"buffer": 0, "byteOffset": len(bin_), "byteLength": len(data), "target": target})
        bin_.extend(data)
        acc = {"bufferView": len(views) - 1, "componentType": ct, "count": len(vals), "type": gl_type}
        if minmax:
            acc["min"] = [min(v[i] for v in vals) for i in range(n)]
            acc["max"] = [max(v[i] for v in vals) for i in range(n)]
        accessors.append(acc)
        return len(accessors) - 1

    for seg in mm.segments:
        if not seg.editable and not everything:
            continue
        geo = mm.read(seg)
        uvs = uv_attrs(geo)
        attrs = {}
        for key, name, n in ATTRS:
            if key not in geo.streams:
                continue
            name = uvs.get(key, name)
            vals = geo.streams[key]
            if key == "Vertex":
                vals = [(x, y + raise_by, z) for x, y, z in (to_gltf(p) for p in vals)]
            elif key == "Normal":
                vals = [_unit((-v[0], v[1], v[2])) if any(v[:3]) else (0.0, 1.0, 0.0) for v in vals]
            elif key == "Color":
                vals = [tuple(v[:4]) + (1.0,) * (4 - len(v)) for v in vals]
            attrs[name] = add(vals, {2: "VEC2", 3: "VEC3", 4: "VEC4"}[n], FLOAT, 34962, minmax=key == "Vertex")
        if "POSITION" not in attrs:
            continue
        if seg.material_name not in mat_index:
            mat_index[seg.material_name] = len(materials)
            mat = {"name": seg.material_name, "doubleSided": True,
                   "pbrMetallicRoughness": {"metallicFactor": 0.0, "roughnessFactor": 0.9}}
            uri = (textures or {}).get(seg.number)
            if uri is not None:
                if uri not in image_index:
                    image_index[uri] = len(images)
                    images.append({"uri": uri})
                mat["pbrMetallicRoughness"]["baseColorTexture"] = {"index": image_index[uri]}
                if "transparent" in seg.material_name:
                    mat["alphaMode"] = "BLEND"
            materials.append(mat)
        prim = {"attributes": attrs, "indices": add(flip_winding(geo.indices), "SCALAR", UINT, 34963), "mode": 4,
                "material": mat_index[seg.material_name]}
        meshes.append({"name": f"s{seg.number:03d}", "primitives": [prim]})
        nodes.append({"name": f"s{seg.number:03d} {seg.material_name}"[:63], "mesh": len(meshes) - 1,
                      "extras": {"ffxo_segment": seg.number if seg.editable else -1, "ffxo_mesh": seg.mesh,
                                 **({"ffxo_sways": True} if seg.morph else {}),
                                 **({} if seg.editable else {"ffxo_not_editable": seg.why})}})
    gltf = {"asset": {"version": "2.0", "generator": "FFXO tools/maps/geometry.py"},
            "scene": 0, "scenes": [{"nodes": list(range(len(nodes)))}], "nodes": nodes, "meshes": meshes,
            "materials": materials, "accessors": accessors, "bufferViews": views,
            "buffers": [{"byteLength": len(bin_)}]}
    if images:
        gltf["images"] = images
        gltf["textures"] = [{"source": i} for i in range(len(images))]
    js = json.dumps(gltf, separators=(",", ":")).encode()
    js += b" " * (-len(js) % 4)
    bin_ += b"\0" * (-len(bin_) % 4)
    return (struct.pack("<4sII", b"glTF", 2, 12 + 8 + len(js) + 8 + len(bin_)) + struct.pack("<I4s", len(js), b"JSON")
            + js + struct.pack("<I4s", len(bin_), b"BIN\0") + bytes(bin_))


@dataclass
class GlbMesh:
    name: str
    segment: int | None
    attrs: dict[str, list[tuple]]      # glTF attribute name -> values (world space, game units for POSITION)
    indices: list[int]
    extras: dict = field(default_factory=dict)


def read_glb(data: bytes) -> list[GlbMesh]:
    """The mesh nodes of a glTF binary (as Blender exports it), node transforms applied."""
    magic, _ver, _total = struct.unpack_from("<4sII", data, 0)
    if magic != b"glTF":
        raise ValueError("not a glTF binary")
    p, js, bin_ = 12, None, b""
    while p < len(data):
        n, kind = struct.unpack_from("<I4s", data, p)
        chunk = data[p + 8: p + 8 + n]
        if kind == b"JSON":
            js = json.loads(chunk)
        elif kind == b"BIN\0":
            bin_ = chunk
        p += 8 + n
    if js is None:
        raise ValueError("no JSON chunk")

    def accessor(i: int) -> list:
        a = js["accessors"][i]
        v = js["bufferViews"][a["bufferView"]]
        ch, norm = _CT[a["componentType"]]
        n = _NC[a["type"]]
        size = struct.calcsize(ch)
        stride = v.get("byteStride") or size * n
        base = v.get("byteOffset", 0) + a.get("byteOffset", 0)
        f = struct.Struct(f"<{n}{ch}")
        out = [f.unpack_from(bin_, base + k * stride) for k in range(a["count"])]
        if norm and (a.get("normalized") or a["componentType"] != 5126):
            if a.get("normalized") or a["type"] != "SCALAR":
                out = [tuple(x / norm for x in t) for t in out]
        return [t[0] for t in out] if n == 1 else out

    out: list[GlbMesh] = []
    nodes = js.get("nodes", [])

    def walk(ni: int, parent: list[float]) -> None:
        node = nodes[ni]
        m = _mat_mul(parent, _node_matrix(node))
        if "mesh" in node:
            mesh = js["meshes"][node["mesh"]]
            attrs: dict[str, list] = {}
            indices: list[int] = []
            for prim in mesh["primitives"]:
                if prim.get("mode", 4) != 4:
                    continue
                pa = {k: accessor(v) for k, v in prim["attributes"].items()}
                base = len(attrs.get("POSITION", []))
                count = len(pa["POSITION"])
                idx = accessor(prim["indices"]) if "indices" in prim else list(range(count))
                for k in set(attrs) | set(pa):
                    prev = attrs.setdefault(k, [None] * base)
                    prev += pa.get(k, [None] * count)
                indices += [base + i for i in idx]
            pos = [_xform(m, p, 1.0) for p in attrs.get("POSITION", [])]
            attrs["POSITION"] = pos
            if "NORMAL" in attrs:
                nm = _normal_matrix(m)
                attrs["NORMAL"] = [_unit(_xform(nm, n, 0.0)) if n is not None else None for n in attrs["NORMAL"]]
            extras = node.get("extras") or {}
            seg = extras.get("ffxo_segment")
            if seg is None:
                mm = re.match(r"s(\d+)\b", node.get("name", ""))
                seg = int(mm.group(1)) if mm else None
            out.append(GlbMesh(node.get("name", ""), seg if seg is None else int(seg), attrs, indices, extras))
        for k in node.get("children", []):
            walk(k, m)

    scene = js.get("scenes", [{}])[js.get("scene", 0)] if js.get("scenes") else {"nodes": list(range(len(nodes)))}
    for ni in scene.get("nodes", []):
        walk(ni, _IDENT)
    return out


_IDENT = [1.0, 0, 0, 0, 0, 1.0, 0, 0, 0, 0, 1.0, 0, 0, 0, 0, 1.0]


def _node_matrix(node: dict) -> list[float]:
    if "matrix" in node:
        return [float(x) for x in node["matrix"]]
    t = node.get("translation", [0, 0, 0])
    x, y, z, w = node.get("rotation", [0, 0, 0, 1])
    s = node.get("scale", [1, 1, 1])
    r = [1 - 2 * (y * y + z * z), 2 * (x * y + z * w), 2 * (x * z - y * w),
         2 * (x * y - z * w), 1 - 2 * (x * x + z * z), 2 * (y * z + x * w),
         2 * (x * z + y * w), 2 * (y * z - x * w), 1 - 2 * (x * x + y * y)]
    return [r[0] * s[0], r[1] * s[0], r[2] * s[0], 0, r[3] * s[1], r[4] * s[1], r[5] * s[1], 0,
            r[6] * s[2], r[7] * s[2], r[8] * s[2], 0, t[0], t[1], t[2], 1]


def _mat_mul(a: list[float], b: list[float]) -> list[float]:
    return [sum(a[k * 4 + r] * b[c * 4 + k] for k in range(4)) for c in range(4) for r in range(4)]


def _xform(m: list[float], p, w: float) -> tuple:
    return tuple(m[r] * p[0] + m[4 + r] * p[1] + m[8 + r] * p[2] + m[12 + r] * w for r in range(3))


def _normal_matrix(m: list[float]) -> list[float]:
    """Inverse transpose of the upper 3x3 (column-major, as a 4x4)."""
    a = [[m[c * 4 + r] for c in range(3)] for r in range(3)]
    det = (a[0][0] * (a[1][1] * a[2][2] - a[1][2] * a[2][1]) - a[0][1] * (a[1][0] * a[2][2] - a[1][2] * a[2][0])
           + a[0][2] * (a[1][0] * a[2][1] - a[1][1] * a[2][0]))
    if abs(det) < 1e-12:
        return _IDENT
    inv = [[(a[(j + 1) % 3][(i + 1) % 3] * a[(j + 2) % 3][(i + 2) % 3]
             - a[(j + 1) % 3][(i + 2) % 3] * a[(j + 2) % 3][(i + 1) % 3]) / det for j in range(3)] for i in range(3)]
    # inverse transpose: element (r, c) = inv[c][r]
    out = [0.0] * 16
    for r in range(3):
        for c in range(3):
            out[c * 4 + r] = inv[c][r]
    out[15] = 1.0
    return out


# ================================================================ glTF -> edits
def _canon(tri: tuple) -> tuple:
    i = tri.index(min(tri))
    return tri[i:] + tri[:i]


def same_surface(opos: list, ouv: list | None, oidx: list[int], pos: list, uv: list | None, idx: list[int],
                 eps: float = 1e-3) -> bool:
    """True if the triangles (pos, uv, idx) are the original's in any vertex order, to within eps (map units, UV)."""
    if len(idx) != len(oidx) or not pos:
        return len(idx) == len(oidx) == 0
    cell = max(eps * 4, 1e-6)
    grid: dict[tuple, list[int]] = {}
    for i, p in enumerate(opos):
        grid.setdefault(tuple(int(math.floor(x / cell)) for x in p[:3]), []).append(i)
    use_uv = uv is not None and ouv is not None

    def match(p, u) -> int | None:
        """The original vertex this one is (within eps; the nearest UV among those): both sides go through it, so
        the original's own near-duplicates get one label."""
        c = [int(math.floor(x / cell)) for x in p[:3]]
        cands = [i for dx in (-1, 0, 1) for dy in (-1, 0, 1) for dz in (-1, 0, 1)
                 for i in grid.get((c[0] + dx, c[1] + dy, c[2] + dz), ())
                 if sum((a - b) ** 2 for a, b in zip(p[:3], opos[i][:3])) <= eps * eps]
        if not cands:
            return None
        if use_uv and u is not None:
            best = min(cands, key=lambda i: ((ouv[i][0] - u[0]) ** 2 + (ouv[i][1] - u[1]) ** 2, i))
            if abs(ouv[best][0] - u[0]) > eps or abs(ouv[best][1] - u[1]) > eps:
                return None
            return best
        return min(cands)

    m = [match(p, uv[j] if use_uv else None) for j, p in enumerate(pos)]
    if None in m:
        return False
    rep = [match(p, ouv[i] if use_uv else None) for i, p in enumerate(opos)]
    new = sorted(_canon(tuple(m[v] for v in idx[k:k + 3])) for k in range(0, len(idx) - 2, 3))
    old = sorted(_canon(tuple(rep[v] for v in oidx[k:k + 3])) for k in range(0, len(oidx) - 2, 3))
    return new == old


def edits_from_glb(mm: MapModel, meshes: list[GlbMesh], log=print) -> dict[int, Geo]:
    """The segments that the glTF file changes, as Geo in map space. A segment the file leaves out is left as it is;
    one whose node is there with no triangles is emptied."""
    by_seg: dict[int, list[GlbMesh]] = {}
    for m in meshes:
        if m.segment is None:
            log(f"  {m.name!r}: no ffxo_segment, no s<number> name and no ffxo_texture; left out (join new geometry "
                f"into a segment's object to give it that segment's material, or give it a texture of its own)")
            continue
        if m.segment < 0:
            continue
        if not 0 <= m.segment < len(mm.segments):
            log(f"  {m.name!r}: there is no segment {m.segment}; left out")
            continue
        by_seg.setdefault(m.segment, []).append(m)
    edits: dict[int, Geo] = {}
    for n, parts in sorted(by_seg.items()):
        seg = mm.segments[n]
        if not seg.editable:
            log(f"  segment {n}: cannot be edited ({seg.why}); left as it is")
            continue
        pos, attrs, idx = _from_parts(parts)
        orig = mm.read(seg)
        opos = [v[:3] for v in orig.streams["Vertex"]]
        uvs = uv_attrs(orig)
        first = next((k for k, a in uvs.items() if a == "TEXCOORD_0"), None)
        ouv = orig.streams.get(first) if first else None
        uv = attrs.get("TEXCOORD_0")
        if same_surface(opos, ouv, orig.indices, pos, uv, idx):
            continue
        edits[n] = _geo_for(seg, orig, pos, attrs, idx)
    return edits


def _from_parts(parts: list[GlbMesh]) -> tuple[list, dict, list[int]]:
    """glTF meshes (one segment's) -> map-space positions, attributes (normals in map space) and triangles."""
    attrs: dict[str, list] = {}
    idx: list[int] = []
    for p in parts:
        base = len(attrs.get("POSITION", []))
        cnt = len(p.attrs.get("POSITION", []))
        for k in set(attrs) | set(p.attrs):
            attrs.setdefault(k, [None] * base).extend(p.attrs.get(k, [None] * cnt))
        idx += [base + i for i in p.indices]
    pos = [from_gltf(p) for p in attrs.get("POSITION", [])]
    if "NORMAL" in attrs:
        attrs["NORMAL"] = [(-v[0], v[1], v[2]) if v is not None else None for v in attrs["NORMAL"]]
    return pos, attrs, flip_winding(idx)


def _geo_for(seg: Segment, orig: Geo, pos: list, attrs: dict, idx: list[int]) -> Geo:
    nv = len(pos)
    opos = [v[:3] for v in orig.streams["Vertex"]]
    near = _nearest(opos, pos)
    streams: dict[str, list[tuple]] = {}
    gl = {"Normal": "NORMAL", "Color": "COLOR_0", **uv_attrs(orig)}
    for key in seg.keys:
        ov = orig.streams[key]
        if key == "Vertex":
            w = ov[0][3:] if len(ov[0]) > 3 else ()
            streams[key] = [tuple(p) + tuple(w) for p in pos]
        elif key in gl:
            got = attrs.get(gl[key])
            comps = len(ov[0])
            vals = []
            for i in range(nv):
                g = got[i] if got and got[i] is not None else None
                if g is None:
                    vals.append(ov[near[i]])
                else:
                    g = tuple(g[:comps]) + tuple(ov[near[i]][len(g):comps])
                    if key == "Color":         # the game's colours are 8-bit (k / 255); Blender's come back near them
                        g = tuple(round(max(0.0, min(1.0, x)) * 255) / 255 for x in g)
                    vals.append(g)
            streams[key] = vals
    for key in seg.keys:
        if key in streams:
            continue
        m = re.fullmatch(r"(Tangent|Binormal)(\d*)", key)
        if m:
            uvkey = "ST" + m.group(2)
            uvs = streams.get(uvkey) or streams.get("ST") or [(0.0, 0.0)] * nv
            t, b = tangents(pos, streams.get("Normal"), uvs, idx)
            comps = len(orig.streams[key][0])
            src = t if m.group(1) == "Tangent" else b
            streams[key] = [tuple(v) + (0.0,) * (comps - 3) for v in src]
        else:
            streams[key] = [orig.streams[key][near[i]] for i in range(nv)]
    return Geo(streams, idx)


def _shift(old: list, new: list) -> list[float]:
    """How far a set of points moved as a whole, without knowing which new point is which old one. Tries none, the
    mean's shift, and the shifts of the bounds' centre and corners (a vertex added at an edge moves only one side of
    the bounds), keeps the one whose matches lie closest (median distance), then refines it once to the median
    offset of its matches."""
    if not old or not new:
        return [0.0, 0.0, 0.0]
    lo_o, hi_o = [min(p[k] for p in old) for k in range(3)], [max(p[k] for p in old) for k in range(3)]
    lo_n, hi_n = [min(p[k] for p in new) for k in range(3)], [max(p[k] for p in new) for k in range(3)]
    cands = [[0.0] * 3,
             [sum(p[k] for p in new) / len(new) - sum(p[k] for p in old) / len(old) for k in range(3)],
             [(lo_n[k] + hi_n[k] - lo_o[k] - hi_o[k]) / 2 for k in range(3)],
             [lo_n[k] - lo_o[k] for k in range(3)], [hi_n[k] - hi_o[k] for k in range(3)]]

    def matches(t):
        moved = [tuple(p[k] - t[k] for k in range(3)) for p in new]
        pairs = list(zip(new, _nearest(old, moved)))
        ds = sorted(sum((p[k] - t[k] - old[j][k]) ** 2 for k in range(3)) for p, j in pairs)
        return ds[len(ds) // 2], pairs

    _, pairs = min((matches(t) for t in cands), key=lambda x: x[0])
    return [sorted(p[k] - old[j][k] for p, j in pairs)[len(pairs) // 2] for k in range(3)]


def _nearest(src: list, dst: list) -> list[int]:
    """For each point of dst, the index of the nearest point of src (grid search)."""
    if not src:
        return [0] * len(dst)
    lo = [min(p[k] for p in src) for k in range(3)]
    hi = [max(p[k] for p in src) for k in range(3)]
    cell = max(max(h - l for h, l in zip(hi, lo)) / max(1.0, len(src) ** (1 / 3)), 1e-6)
    grid: dict[tuple, list[int]] = {}
    for i, p in enumerate(src):
        grid.setdefault(tuple(int((p[k] - lo[k]) // cell) for k in range(3)), []).append(i)
    gmax = [max(key[k] for key in grid) for k in range(3)]          # cells run from 0 to gmax on each axis
    out = []
    for q in dst:
        c = tuple(int((q[k] - lo[k]) // cell) for k in range(3))
        best, bd = 0, float("inf")
        # shells of cells around q's, from the first that reaches the grid, each only where the grid has cells
        # (a point far outside it, such as one of a raised clump, would otherwise walk through empty shells)
        r = r0 = max(max(-c[k], c[k] - gmax[k], 0) for k in range(3))
        while True:
            rng = [range(max(-r, -c[k]), min(r, gmax[k] - c[k]) + 1) for k in range(3)]
            for dx in rng[0]:
                for dy in rng[1]:
                    for dz in rng[2]:
                        if max(abs(dx), abs(dy), abs(dz)) != r:
                            continue
                        for i in grid.get((c[0] + dx, c[1] + dy, c[2] + dz), ()):
                            p = src[i]
                            dd = (p[0] - q[0]) ** 2 + (p[1] - q[1]) ** 2 + (p[2] - q[2]) ** 2
                            if dd < bd:
                                best, bd = i, dd
            if bd < float("inf") and (r * cell) ** 2 >= bd or r > r0 + 64:
                break
            r += 1
        out.append(best)
    return out


def _safe_name(s: str) -> str:
    return re.sub(r"[^a-z0-9_]+", "_", s.lower()).strip("_") or "new"


def nearest_template(mm: MapModel, pos: list) -> int:
    """The usable template segment (template_problem) with the vertex nearest to the points' centre, opaque
    materials first."""
    cx = [sum(p[k] for p in pos) / len(pos) for k in range(3)]
    best = None
    for s in mm.segments:
        if template_problem(mm, s):
            continue
        # the nearest vertex, not the bounds: the sky dome's bounds hold the whole map
        dist = min(sum((p[k] - cx[k]) ** 2 for k in range(3)) for p in mm.positions(s))
        key = ("opaque" not in s.material_name, dist)
        if best is None or key < best[0]:
            best = (key, s.number)
    if best is None:
        raise ValueError("no segment of this map can be a template for new ones")
    return best[1]


def light_under(mm: MapModel, pos: list) -> tuple:
    """The map's baked light (vertex colour) on the surface under the points' centre: the colour inside the triangle
    straight below or above it (map y is vertical) nearest the points' height range; neutral (128/255) if none."""
    cx = sum(p[0] for p in pos) / len(pos)
    cz = sum(p[2] for p in pos) / len(pos)
    ylo, yhi = min(p[1] for p in pos), max(p[1] for p in pos)
    best = None
    for s in mm.segments:
        if not s.editable or "Color" not in s.keys:
            continue
        g = mm.read(s)
        vs, cs = g.streams["Vertex"], g.streams["Color"]
        for t in range(0, len(g.indices) - 2, 3):
            a, b, c = (vs[i] for i in g.indices[t:t + 3])
            den = (b[2] - c[2]) * (a[0] - c[0]) + (c[0] - b[0]) * (a[2] - c[2])
            if abs(den) < 1e-9:
                continue
            u = ((b[2] - c[2]) * (cx - c[0]) + (c[0] - b[0]) * (cz - c[2])) / den
            v = ((c[2] - a[2]) * (cx - c[0]) + (a[0] - c[0]) * (cz - c[2])) / den
            w = 1 - u - v
            if min(u, v, w) < 0:
                continue
            y = u * a[1] + v * b[1] + w * c[1]
            gap = max(0.0, ylo - y, y - yhi)
            if best is None or gap < best[0]:
                ca, cb, cc = (cs[i] for i in g.indices[t:t + 3])
                best = (gap, tuple(u * p + v * q + w * r for p, q, r in zip(ca, cb, cc)))
    return best[1] if best else (128 / 255, 128 / 255, 128 / 255, 1.0)


def build(map_spec: str, glb: Path, log=print) -> tuple[str, bytes, dict[int, Geo], list[tuple[str, bytes]]]:
    """(archive path, the map's model with the glTF file's edits, the edits, other files: [(archive path, bytes)]).

    An object with no segment but an `ffxo_texture` (a PNG, relative to the glTF file) becomes a new segment with a
    material and a texture of its own (add_segments). Its template is `ffxo_like` (a segment number) if given, else
    the nearest usable segment. Without vertex colours (the game's baked light) it takes the light of the surface
    under it (light_under). Its texture is listed in the map's asset header (<map>.ahwin32), which is then one of
    the other files, with the new textures (.dds.phyre, in the template texture's format)."""
    import texture as tx
    path, d = load(map_spec)
    mm = MapModel(path, d)
    meshes = read_glb(glb.read_bytes())
    new = [m for m in meshes if m.segment is None and m.extras.get("ffxo_texture")]
    edits = edits_from_glb(mm, [m for m in meshes if not any(m is n for n in new)], log)
    if not new:
        return path, mm.rebuild(edits), edits, []
    folder = model_folder(path)              # "map/nagi/nagi00", "btlmap/nagi/nagi00_a"
    specs, geos, pngs = [], [], {}
    for m in new:
        pos, attrs, idx = _from_parts([m])
        if not idx:
            log(f"  {m.name!r}: no triangles; left out")
            continue
        if not attrs.get("COLOR_0") or all(c is None for c in attrs["COLOR_0"]):
            attrs["COLOR_0"] = [light_under(mm, pos)] * len(pos)
        png = (glb.parent / m.extras["ffxo_texture"]).resolve()
        ref = f"PS3Data/{folder}/tex/ffxo_{_safe_name(png.stem)}.dds"
        pngs.setdefault(ref, png)
        like = m.extras.get("ffxo_like")
        t = int(like) if like is not None else nearest_template(mm, pos)
        specs.append(NewSegment(t, ref, f"ffxo_{_safe_name(m.name)}"))
        geos.append((pos, attrs, idx))
        log(f"  {m.name!r}: a new segment like segment {t} ({mm.segments[t].material_name}), texture {png.name}")
    if not specs:
        return path, mm.rebuild(edits), edits, []
    d2 = add_segments(path, d, specs)
    mm2 = MapModel(path, d2)
    seen: dict[int, int] = {}
    numbers = []
    for sp in specs:                         # the new segments follow their mesh's others, in order
        mesh = mm.segments[sp.template].mesh
        numbers.append(mm2.meshes[mesh][len(mm.meshes[mesh]) + seen.get(mesh, 0)])
        seen[mesh] = seen.get(mesh, 0) + 1
    edits2 = {mm2.meshes[mm.segments[n].mesh][mm.meshes[mm.segments[n].mesh].index(n)]: g for n, g in edits.items()}
    for sp, n, (pos, attrs, idx) in zip(specs, numbers, geos):
        tmpl = mm2.segments[mm2.meshes[mm.segments[sp.template].mesh][mm.meshes[mm.segments[sp.template].mesh]
                                                                       .index(sp.template)]]
        edits2[n] = _geo_for(mm2.segments[n], mm2.read(tmpl), pos, attrs, idx)
    files = []
    mat_tex = mm.material_textures()
    for ref, png in pngs.items():
        sp = next(x for x in specs if x.texture == ref)
        tp, td = load(base_texture(mat_tex[mm.segments[sp.template].material_name]))
        w, h, rgba = tx.png_read(png)
        t = tx.read(td, tp)
        files.append((texture_archive_path(ref), rename_texture(tx.make(t, w, h, rgba), ref)))
        log(f"  texture {texture_archive_path(ref).rsplit('/', 1)[1]}: {png.name} ({w}x{h}) as {t.fmt}")
    hp = f"ffx_data/gamedata/ps3data/{folder}/{folder.rsplit('/', 1)[1]}.ahwin32"
    _, hd = load(hp)
    files.append((hp, asset_header_with(hd, [texture_archive_path(r) for r in pngs])))
    return path, mm2.rebuild(edits2), edits2, files


# ================================================================ commands
def cmd_info(a) -> None:
    path, d = load(a.map)
    mm = MapModel(path, d)
    print(f"{path}: {len(d)} bytes; {len(mm.instances)} instances, {len(mm.meshes)} meshes, {len(mm.segments)} "
          f"segments ({sum(s.editable for s in mm.segments)} editable), {sum(s.vcount for s in mm.segments)} vertices, "
          f"{sum(s.icount for s in mm.segments) // 3} triangles")
    for inst in mm.instances:
        print(f"  instance {inst.index:3d}: mesh {inst.mesh:3d} kind {inst.kind}, segments {mm.meshes[inst.mesh]}")
    for s in mm.segments:
        print(f"  segment {s.number:3d}: mesh {s.mesh:3d} {s.material_name:28s} {s.vcount:6d} vertices "
              f"{s.icount // 3:6d} triangles  {' '.join(s.keys)}{'' if s.editable else '  (not editable: ' + s.why + ')'}")


def cmd_export(a) -> None:
    path, d = load(a.map)
    mm = MapModel(path, d)
    uris = None
    if a.textures:
        out = Path(a.out)
        tdir = out.parent / f"{out.stem}_textures"
        st = segment_textures(mm)
        pngs = export_textures(st.values(), tdir, log=lambda _m: None)
        uris = {n: f"{tdir.name}/{pngs[p].name}" for n, p in st.items()}
        print(f"{tdir}: {len(pngs)} textures as PNG")
    data = to_glb(mm, a.raise_by, a.all, uris)
    Path(a.out).write_bytes(data)
    n = sum(1 for s in mm.segments if s.editable or a.all)
    print(f"{a.out}: {n} segments of {path} ({len(data)} bytes), game units, Y up"
          + (f", raised {a.raise_by:g}" if a.raise_by else ""))


def cmd_roundtrip(a) -> None:
    maps = a.maps or all_models()
    bad = 0
    stats = {"maps": 0, "segments": 0, "editable": 0, "bounds_ok": 0, "bounds": 0, "no meshes": 0}
    for name in maps:
        path, d = load(name)
        try:
            mm = MapModel(path, d)
        except KeyError as e:
            if e.args == ("PMesh",):
                stats["no meshes"] += 1
                continue
            raise
        try:
            same = mm.rebuild({}) == d
            # every editable segment written again from its own data must give the same file
            full = {s.number: mm.read(s) for s in mm.segments if s.editable}
            if full:
                again = mm.rebuild(full)
                same_full = again == d
            else:
                same_full = True
            # bounds as the rebuild computes them, against the file's
            for inst in mm.instances:
                if inst.bounds_addr is None or inst.mesh < 0:
                    continue
                pts = [p for n in mm.meshes[inst.mesh] for p in mm.positions(mm.segments[n])]
                if not pts:
                    continue
                lo = [min(p[k] for p in pts) for k in range(3)]
                stored = struct.unpack_from("<3f", d, inst.bounds_addr)
                stats["bounds"] += 1
                stats["bounds_ok"] += all(abs(x - y) <= 1e-3 * max(1, abs(y)) for x, y in zip(lo, stored))
        except Exception as e:  # noqa: BLE001
            print(f"{name}: {e}")
            bad += 1
            continue
        stats["maps"] += 1
        stats["segments"] += len(mm.segments)
        stats["editable"] += sum(s.editable for s in mm.segments)
        if not (same and same_full):
            bad += 1
            print(f"{name}: differs (as is: {same}, every segment rewritten: {same_full})")
        elif a.verbose:
            print(f"{name}: same")
    print(f"{stats['maps']} models ({stats['no meshes']} more have no meshes), {stats['segments']} segments "
          f"({stats['editable']} editable); bounds equal to the "
          f"vertices' extents in {stats['bounds_ok']} of {stats['bounds']} instances; {bad} problems")
    sys.exit(1 if bad else 0)


def main() -> None:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--vbf", type=Path, default=vpa.DEFAULT_VBF)
    sub = ap.add_subparsers(dest="cmd", required=True)
    p = sub.add_parser("info")
    p.add_argument("map")
    p = sub.add_parser("export")
    p.add_argument("map")
    p.add_argument("out")
    p.add_argument("--raise", dest="raise_by", type=float, default=0.0, help="move everything up by N game units")
    p.add_argument("--all", action="store_true", help="also the segments that cannot be edited (as reference)")
    p.add_argument("--textures", action="store_true", help="write the textures as PNGs beside the file, and use them")
    p = sub.add_parser("roundtrip")
    p.add_argument("maps", nargs="*")
    p.add_argument("-v", "--verbose", action="store_true")
    a = ap.parse_args()
    vpa._vbf_path = a.vbf
    {"info": cmd_info, "export": cmd_export, "roundtrip": cmd_roundtrip}[a.cmd](a)


if __name__ == "__main__":
    main()
