#!/usr/bin/env python3
"""Map floor (walkmesh) tool for the FFX overhaul mod: plan milestone C2, docs/maps.md.

A field map's PS2 data file, ffx_ps2/ffx/master/jppc/map/<area>/<map>/bin/mapout.vpa, holds the floor the game walks
on (docs/re/ffx-exe.md, "Walkmesh"). This tool reads that floor, writes it back, exports it to OBJ for Blender and
imports an edited OBJ.

Commands:
  info <map>                     the file's sections and the floor's size (map: "nagi00", "nagi/nagi00" or a .vpa path)
  roundtrip [<map> ...]          read and rewrite floors (every field map when none is given): the bytes must come back
                                 identical, and the neighbour links recomputed from the triangles must match the file's
  export <map> <out.obj>         the floor as OBJ (game units, Y up; one material per triangle flag value);
                                 --raise N moves it up N game units (the test location calm_raised uses 20)
  build <location>               content/maps/<location>.json with "walkmesh": the source map's mapout.vpa with that OBJ
                                 as its floor, written to content/maps/<location>/build/<archive path> (not committed:
                                 it is made from the game's own file)

The original files are read from the lab game's FFX_Data.vbf (--vbf). Only the standard library is used.

File layout (little-endian), checked on every field map by `roundtrip`:
  MAP1 header: "MAP1", then 31 u32 section offsets (0 = absent). A section runs to the next larger offset.
  Section 6, the floor (offsets inside it are relative to its start):
    +0x00 u32 0          +0x04 u16 (0x1203)   +0x06 u16 (1)    +0x08 u16 0     +0x0A u16 vertex count
    +0x0C f32 scale x 10 (a vertex divided by scale gives game units)
    +0x18 u32 vertex offset (0x20)            +0x1C u32 footer offset
    vertices: 4 x s16 (x, y, z, 0); padding to 16 bytes
    triangles: 16 bytes: u16 v0, v1, v2; u16 neighbour across edge v0-v1, v1-v2, v2-v0 (0xFFFF: none); u32 flags
    footer: u32 0, u32 0, u32 triangle count, u32 triangle offset
"""
from __future__ import annotations

import argparse
import json
import struct
import sys
from dataclasses import dataclass, field
from pathlib import Path

HERE = Path(__file__).resolve().parent
ROOT = HERE.parent.parent
CONTENT = ROOT / "content"
sys.path.insert(0, str(HERE.parent / "vbf"))
import vbf as vbf_mod  # noqa: E402  (tools/vbf/vbf.py)

DEFAULT_VBF = Path(r"F:\FFX_Lab\game\data\FFX_Data.vbf")
FLOOR = 6            # MAP1 section index of the floor
NONE = 0xFFFF        # no neighbour


# ================================================================ archive access
_vbf: vbf_mod.Vbf | None = None
_vbf_path = DEFAULT_VBF


def archive() -> vbf_mod.Vbf:
    global _vbf
    if _vbf is None:
        if not _vbf_path.exists():
            sys.exit(f"vpa: no archive at {_vbf_path} (give --vbf)")
        _vbf = vbf_mod.Vbf(str(_vbf_path))
    return _vbf


def map_path(name: str) -> str:
    """'nagi00', 'nagi/nagi00' -> the archive path of its mapout.vpa."""
    name = name.strip("/").lower()
    if "/" not in name:
        name = f"{name[:4]}/{name}"
    return f"ffx_ps2/ffx/master/jppc/map/{name}/bin/mapout.vpa"


def load(spec: str) -> tuple[str, bytes]:
    """A map name or a .vpa file -> (archive path or file path, bytes)."""
    p = Path(spec)
    if p.suffix.lower() == ".vpa" and p.exists():
        return str(p), p.read_bytes()
    path = map_path(spec)
    for e in archive().entries:
        if e.path.lower() == path:
            return e.path, archive().read(e)
    sys.exit(f"vpa: {path} is not in {_vbf_path}")


# ================================================================ format
@dataclass
class Floor:
    head: bytes                                   # the 0x20-byte header (counts and offsets rewritten on save)
    scale: float                                  # vertex units per game unit
    verts: list[tuple[int, int, int, int]]
    tris: list[tuple[int, int, int, int, int, int, int]]   # v0 v1 v2 n0 n1 n2 flags
    pad: bytes = b""                              # whatever filled the gap after the vertices (kept for round trips)
    foot: tuple[int, int] = (0, 0)                # the footer's first two words


def sections(d: bytes) -> list[tuple[int, int, int]]:
    """(index, start, end) of each present section."""
    if d[:4] != b"MAP1":
        raise ValueError("not a MAP1 file")
    offs = struct.unpack_from("<31I", d, 4)
    present = sorted((o, i + 1) for i, o in enumerate(offs) if o)
    out = []
    for k, (o, i) in enumerate(present):
        end = present[k + 1][0] if k + 1 < len(present) else len(d)
        out.append((i, o, end))
    return sorted(out)


def floor_span(d: bytes) -> tuple[int, int] | None:
    for i, s, e in sections(d):
        if i == FLOOR:
            return s, e
    return None


def read_floor(d: bytes) -> Floor | None:
    span = floor_span(d)
    if span is None:
        return None
    s, e = span
    sec = d[s:e]
    nv = struct.unpack_from("<H", sec, 0xA)[0]
    scale10 = struct.unpack_from("<f", sec, 0xC)[0]
    voff, foot = struct.unpack_from("<II", sec, 0x18)
    f0, f1, nt, toff = struct.unpack_from("<4I", sec, foot)
    verts = [struct.unpack_from("<4h", sec, voff + 8 * i) for i in range(nv)]
    tris = [struct.unpack_from("<6HI", sec, toff + 16 * i) for i in range(nt)]
    pad = sec[voff + 8 * nv: toff]
    if foot != toff + 16 * nt:
        raise ValueError(f"floor footer at {foot:#x}, expected {toff + 16 * nt:#x}")
    return Floor(sec[:0x20], scale10 / 10.0, verts, tris, pad, (f0, f1))


def write_floor(f: Floor) -> bytes:
    nv, nt = len(f.verts), len(f.tris)
    if nv > 0xFFFF or nt >= NONE:
        raise ValueError(f"floor too large: {nv} vertices, {nt} triangles (at most 65535 / 65534)")
    voff = 0x20
    vend = voff + 8 * nv
    toff = (vend + 15) & ~15
    pad = f.pad if len(f.pad) == toff - vend else bytes(toff - vend)
    foot = toff + 16 * nt
    head = bytearray(f.head)
    struct.pack_into("<H", head, 0xA, nv)
    struct.pack_into("<f", head, 0xC, f.scale * 10.0)
    struct.pack_into("<II", head, 0x18, voff, foot)
    out = bytearray(head)
    for v in f.verts:
        out += struct.pack("<4h", *v)
    out += pad
    for t in f.tris:
        out += struct.pack("<6HI", *t)
    out += struct.pack("<4I", f.foot[0], f.foot[1], nt, toff)
    return bytes(out)


def replace_floor(d: bytes, f: Floor) -> bytes:
    """The file with its floor section replaced; later sections move and the header follows them."""
    s, e = floor_span(d)
    new = write_floor(f)
    new += bytes((-len(new)) % 16)                # keep later sections 16-byte aligned
    delta = len(new) - (e - s)
    out = bytearray(d[:s] + new + d[e:])
    for i in range(1, 32):
        o = struct.unpack_from("<I", out, 4 * i)[0]
        if o > s:
            struct.pack_into("<I", out, 4 * i, o + delta)
    return bytes(out)


def link(tris: list[tuple[int, ...]]) -> list[tuple[int, int, int]]:
    """Neighbour per edge (v0-v1, v1-v2, v2-v0): the other triangle sharing that edge. An edge shared by more than two
    triangles links to the first other one found, the same as when it is shared by two."""
    edges: dict[tuple[int, int], list[int]] = {}
    for i, t in enumerate(tris):
        for a, b in ((t[0], t[1]), (t[1], t[2]), (t[2], t[0])):
            edges.setdefault((min(a, b), max(a, b)), []).append(i)
    out = []
    for i, t in enumerate(tris):
        n = []
        for a, b in ((t[0], t[1]), (t[1], t[2]), (t[2], t[0])):
            others = [j for j in edges[(min(a, b), max(a, b))] if j != i]
            n.append(others[0] if others else NONE)
        out.append(tuple(n))
    return out


# ================================================================ OBJ
# OBJ is Y up; the game's y grows downwards (confirmed in game with the calm_raised location, 2026-12-05), so
# the OBJ holds -y, and faces are written in reverse order to keep them facing up after the flip.

def to_obj(f: Floor, title: str, raise_by: float = 0.0) -> str:
    lines = [f"# {title}: {len(f.verts)} vertices, {len(f.tris)} triangles, scale {f.scale:.6g}",
             "# game units, Y up (game y negated); material f_XXXXXXXX = the triangle's flags (keep them)",
             f"# ffxo-floor scale {f.scale!r}"]
    for x, y, z, _w in f.verts:
        lines.append(f"v {x / f.scale:.6f} {-y / f.scale + raise_by:.6f} {z / f.scale:.6f}")
    current = None
    for tri in f.tris:                            # in file order, so an unedited floor comes back identical
        if tri[6] != current:
            current = tri[6]
            lines.append(f"usemtl f_{current:08X}")
        lines.append(f"f {tri[0] + 1} {tri[2] + 1} {tri[1] + 1}")
    return "\n".join(lines) + "\n"


def from_obj(text: str, like: Floor) -> Floor:
    """An OBJ floor (from to_obj, edited in Blender) as a Floor, with the header and scale of `like`. Faces with more
    than three corners are split into a fan; faces with no f_ material get the flags of the last one seen (or 0)."""
    scale = like.scale
    verts: list[tuple[int, int, int, int]] = []
    tris: list[tuple[int, ...]] = []
    flags = 0
    for no, raw in enumerate(text.splitlines(), 1):
        parts = raw.split()
        if not parts:
            continue
        if parts[0] == "v":
            x, y, z = (float(p) for p in parts[1:4])
            q = [round(x * scale), round(-y * scale), round(z * scale)]
            if any(not -32768 <= c <= 32767 for c in q):
                raise ValueError(f"line {no}: vertex {x, y, z} is outside the range the game stores "
                                 f"(+-{32767 / scale:.0f} game units at this map's scale)")
            verts.append((q[0], q[1], q[2], 0))
        elif parts[0] == "usemtl":
            name = parts[1] if len(parts) > 1 else ""
            if name.lower().startswith("f_"):
                flags = int(name[2:].split(".")[0], 16)   # Blender may add ".001"
        elif parts[0] == "f":
            idx = []
            for p in parts[1:]:
                i = int(p.split("/")[0])
                idx.append(i - 1 if i > 0 else len(verts) + i)
            for k in range(1, len(idx) - 1):
                a, b, c = idx[0], idx[k + 1], idx[k]      # back to the game's winding
                tris.append((a, b, c, 0, 0, 0, flags))
    neighbours = link(tris)
    # A few maps link triangles across seams that share no vertex (T-junctions), or pick one of three triangles on an
    # edge (4 of 327 field maps). The file's link is kept while both triangles come back unchanged (same index, same
    # corners); new geometry connects only through shared vertices.
    def corners(f_verts, t):
        return tuple(f_verts[v][:3] for v in t[:3])

    same = [i < len(like.tris) and corners(verts, t) == corners(like.verts, like.tris[i]) for i, t in enumerate(tris)]
    out = []
    for i, (t, n) in enumerate(zip(tris, neighbours)):
        n = list(n)
        if same[i]:
            for k in range(3):
                old = like.tris[i][3 + k]
                if old != NONE and old < len(tris) and same[old]:
                    n[k] = old
        out.append((t[0], t[1], t[2], *n, t[6]))
    return Floor(like.head, scale, verts, out, b"", like.foot)


# ================================================================ commands
def cmd_info(args) -> None:
    path, d = load(args.map)
    print(f"{path}: {len(d)} bytes")
    for i, s, e in sections(d):
        print(f"  section {i:2}: {s:#09x}..{e:#09x} ({e - s} bytes){'  floor' if i == FLOOR else ''}")
    f = read_floor(d)
    if f is None:
        print("  no floor")
        return
    xs, ys, zs = ([v[k] / f.scale for v in f.verts] for k in range(3))
    flags: dict[int, int] = {}
    for t in f.tris:
        flags[t[6]] = flags.get(t[6], 0) + 1
    open_edges = sum(1 for t in f.tris for n in t[3:6] if n == NONE)
    print(f"  floor: {len(f.verts)} vertices, {len(f.tris)} triangles, scale {f.scale:.4f}, {open_edges} open edges")
    print(f"  extent x {min(xs):.1f}..{max(xs):.1f}, y {min(ys):.1f}..{max(ys):.1f}, z {min(zs):.1f}..{max(zs):.1f}")
    print("  flags: " + ", ".join(f"{k:08X} x{v}" for k, v in sorted(flags.items(), key=lambda kv: -kv[1])[:8]))


def cmd_roundtrip(args) -> None:
    names = args.maps
    if names:
        jobs = [load(n) for n in names]
    else:
        v = archive()
        jobs = ((e.path, v.read(e)) for e in v.entries
                if e.path.lower().startswith("ffx_ps2/ffx/master/jppc/map/") and e.path.lower().endswith("mapout.vpa"))
    checked = same = linked = via_obj = 0
    for path, d in jobs:
        f = read_floor(d) if len(d) >= 0x80 else None
        if f is None:
            continue
        checked += 1
        if replace_floor(d, f) == d:
            same += 1
        else:
            print(f"  DIFFERS after rewrite: {path}")
        if [t[3:6] for t in f.tris] == link(f.tris):
            linked += 1
        else:
            bad = sum(1 for t, n in zip(f.tris, link(f.tris)) if t[3:6] != n)
            print(f"  {bad} of {len(f.tris)} triangles link across seams (kept on import): {path}")
        # through OBJ and back: vertices, triangles, links and flags
        g = from_obj(to_obj(f, path), f)
        if g.verts != f.verts or g.tris != f.tris:
            print(f"  OBJ round trip changed the floor: {path}")
        else:
            via_obj += 1
    print(f"{checked} floors: {same} rewrite byte-identical, {linked} with neighbour links as recomputed, "
          f"{via_obj} unchanged through OBJ")


def cmd_export(args) -> None:
    path, d = load(args.map)
    f = read_floor(d)
    if f is None:
        sys.exit(f"vpa: {path} has no floor")
    Path(args.out).parent.mkdir(parents=True, exist_ok=True)
    Path(args.out).write_text(to_obj(f, path, args.raise_by), encoding="utf-8")
    print(f"{args.out}: {len(f.verts)} vertices, {len(f.tris)} triangles")


def cmd_build(args) -> None:
    loc = args.location
    src = CONTENT / "maps" / f"{loc}.json"
    if not src.exists():
        sys.exit(f"vpa: no {src}")
    m = json.loads(src.read_text(encoding="utf-8"))
    if "walkmesh" not in m:
        sys.exit(f"vpa: {src.name} has no \"walkmesh\"")
    source = m.get("source", "")
    map_name = m.get("map") or source[:6]
    path, d = load(map_name)
    f = read_floor(d)
    if f is None:
        sys.exit(f"vpa: {path} has no floor")
    obj = CONTENT / "maps" / loc / m["walkmesh"]
    g = from_obj(obj.read_text(encoding="utf-8"), f)
    out = CONTENT / "maps" / loc / "build" / Path(path)
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_bytes(replace_floor(d, g))
    check = read_floor(out.read_bytes())
    open_edges = sum(1 for t in g.tris for n in t[3:6] if n == NONE)
    print(f"{out.relative_to(ROOT)}: floor of {map_name} replaced by {obj.name}: "
          f"{len(check.verts)} vertices, {len(check.tris)} triangles, {open_edges} open edges")


def main() -> None:
    global _vbf_path
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--vbf", type=Path, default=DEFAULT_VBF, help="the game's FFX_Data.vbf")
    sub = ap.add_subparsers(dest="cmd", required=True)
    p = sub.add_parser("info"); p.add_argument("map"); p.set_defaults(fn=cmd_info)
    p = sub.add_parser("roundtrip"); p.add_argument("maps", nargs="*"); p.set_defaults(fn=cmd_roundtrip)
    p = sub.add_parser("export"); p.add_argument("map"); p.add_argument("out")
    p.add_argument("--raise", dest="raise_by", type=float, default=0.0, help="move the whole floor up this many game units")
    p.set_defaults(fn=cmd_export)
    p = sub.add_parser("build"); p.add_argument("location"); p.set_defaults(fn=cmd_build)
    args = ap.parse_args()
    _vbf_path = args.vbf
    args.fn(args)


if __name__ == "__main__":
    main()
