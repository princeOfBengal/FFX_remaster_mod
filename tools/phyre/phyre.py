#!/usr/bin/env python3
"""Read-only reader for PhyreEngine D3D11 cluster files (.phyre, magic "RYHP", platform "11XD") as used by the
FFX/X-2 HD Remaster. Written from the files themselves plus the format description in
docs/re/character-assets.md (fixup encoding learned from uyjulian/ed8pkg2glb, MIT).

Usage:
    phyre.py info    <file.phyre>                 header, instance lists, user fixups
    phyre.py classes <file.phyre> [name ...]      class layouts with inherited members
    phyre.py fixups  <file.phyre>                 decode the fixup streams and check they are consumed exactly
    phyre.py dump    <file.phyre> <class> [max]   objects of one class with resolved pointers/arrays
"""
from __future__ import annotations

import struct
import sys
from dataclasses import dataclass, field

HEADER_FIELDS = (
    "marker", "size", "packed_namespace_size", "platform", "instance_list_count",
    "array_fixup_size", "array_fixup_count", "pointer_fixup_size", "pointer_fixup_count",
    "pointer_array_fixup_size", "pointer_array_fixup_count", "pointers_in_arrays_count",
    "user_fixup_count", "user_fixup_data_size", "total_data_size",
    "header_class_instance_count", "header_class_child_count", "physical_size",
    "index_buffer_size", "vertex_buffer_size", "max_texture_buffer_size",
)


@dataclass
class Member:
    index: int          # global member index
    name: str
    type_id: int
    offset: int
    size: int
    flags: int
    fixed_array: int
    owner: int          # class index


@dataclass
class ClassDesc:
    index: int
    name: str
    super_index: int    # -1 = none
    size: int
    align: int
    own_members: list[Member] = field(default_factory=list)
    raw: tuple = ()


@dataclass
class InstanceList:
    index: int
    cls: ClassDesc
    count: int
    size: int
    objects_size: int
    arrays_size: int
    pointers_in_arrays: int
    array_fixups: int
    pointer_fixups: int
    pointer_array_fixups: int
    start: int = 0      # file offset of the objects

    @property
    def arrays_start(self) -> int:
        return self.start + self.objects_size


@dataclass
class UserFixup:
    type_id: int
    size: int
    offset: int
    value: object = None


@dataclass
class Fixup:
    list_index: int
    source_object: int
    source: int                 # member index (if is_member) or byte offset in the object
    is_member: bool
    # pointer fields
    user_fixup: int | None = None
    dest_list: int | None = None
    dest_object: int | None = None
    dest_offset: int | None = None
    array_index: int | None = None
    # array fields
    count: int | None = None
    offset: int | None = None


class Reader:
    def __init__(self, data: bytes, pos: int, end: int):
        self.d, self.pos, self.end = data, pos, end

    def byte(self) -> int:
        if self.pos >= self.end:
            raise ValueError(f"fixup stream overrun at {self.pos:#x}")
        b = self.d[self.pos]
        self.pos += 1
        return b

    def varint(self) -> int:
        result = shift = 0
        while True:
            b = self.byte()
            result |= (b & 0x7F) << shift
            shift += 7
            if not b & 0x80:
                return result


class Cluster:
    def __init__(self, path: str, data: bytes | None = None):
        """The cluster in the file at `path`, or in `data` (then `path` only names it)."""
        self.path = path
        d = self.d = data if data is not None else open(path, "rb").read()
        if d[:4] != b"RYHP":
            raise ValueError(f"{path}: not a little-endian Phyre cluster (magic {d[:4]!r})")
        self.h = dict(zip(HEADER_FIELDS, struct.unpack_from("<21I", d, 0)))
        if d[12:16] != b"11XD":
            raise ValueError(f"{path}: platform {d[12:16]!r}, expected 11XD")
        self._read_namespace()
        self._read_instance_lists()
        self._read_tail()

    # ---- namespace -------------------------------------------------------------------------
    def _read_namespace(self) -> None:
        d, ns = self.d, self.h["size"]
        (_marker, ns_size, ntypes, nclasses, nmembers, str_size, _ndef, _defsize) = struct.unpack_from("<8I", d, ns)
        self.namespace_end = ns + ns_size
        st = self.namespace_end - str_size

        def s(o: int) -> str:
            return d[st + o: d.index(b"\0", st + o)].decode("utf-8")

        p = ns + 32
        self.types = [s(o) for o in struct.unpack_from(f"<{ntypes}I", d, p)]
        p += 4 * ntypes
        raw_classes = [struct.unpack_from("<9I", d, p + 36 * i) for i in range(nclasses)]
        p += 36 * nclasses
        self.members: list[Member] = []
        self.classes: list[ClassDesc] = []
        mi = 0
        for ci, r in enumerate(raw_classes):
            c = ClassDesc(ci, s(r[2]), r[0] - 1, r[1] & 0x0FFFFFFF, 1 << ((r[1] >> 28) & 0xF), raw=r)
            for _ in range(r[3]):
                name, type_id, off, size, flags, fixed = struct.unpack_from("<6I", d, p + 24 * mi)
                m = Member(mi, s(name), type_id, off, size, flags, fixed, ci)
                self.members.append(m)
                c.own_members.append(m)
                mi += 1
            self.classes.append(c)
        if mi != nmembers or p + 24 * mi != st:
            raise ValueError("namespace layout mismatch")
        self.class_by_name = {c.name: c for c in self.classes}

    def type_name(self, type_id: int) -> str:
        if type_id < len(self.types):
            return self.types[type_id]
        c = self.type_class(type_id)
        return c.name if c is not None else f"type#{type_id}"

    def type_class(self, type_id: int) -> ClassDesc | None:
        """Ids after the primitive types are classes, counted from one past them (15 primitive types in the
        character models: class = id - 16; 19 in the map models: id - 20)."""
        ci = type_id - len(self.types) - 1
        return self.classes[ci] if type_id > len(self.types) and 0 <= ci < len(self.classes) else None

    def all_members(self, c: ClassDesc) -> list[Member]:
        chain = []
        while c is not None:
            chain.append(c)
            c = self.classes[c.super_index] if c.super_index >= 0 else None
        out: list[Member] = []
        for k in reversed(chain):
            out += k.own_members
        return out

    def is_a(self, c: ClassDesc, name: str) -> bool:
        while c is not None:
            if c.name == name:
                return True
            c = self.classes[c.super_index] if c.super_index >= 0 else None
        return False

    # ---- instance lists and tail -----------------------------------------------------------
    def _read_instance_lists(self) -> None:
        p = self.namespace_end
        self.lists: list[InstanceList] = []
        for i in range(self.h["instance_list_count"]):
            r = struct.unpack_from("<9I", self.d, p + 36 * i)
            self.lists.append(InstanceList(i, self.classes[r[0] - 1], *r[1:]))
        o = self.data_start = p + 36 * len(self.lists)
        for l in self.lists:
            l.start = o
            o += l.size
        self.data_end = o
        if o - self.data_start != self.h["total_data_size"]:
            raise ValueError("instance list sizes do not add up to total_data_size")

    def _read_tail(self) -> None:
        d, h = self.d, self.h
        ufd = self.data_end
        p = ufd + h["user_fixup_data_size"]
        self.user_fixups: list[UserFixup] = []
        for i in range(h["user_fixup_count"]):
            t, size, off = struct.unpack_from("<3I", d, p + 12 * i)
            uf = UserFixup(t, size, off)
            c = self.type_class(t)
            if c is not None and c.name == "PAssetReferenceImport":
                uf.value = int.from_bytes(d[ufd + off: ufd + off + size], "big")
            else:
                uf.value = d[ufd + off: d.index(b"\0", ufd + off)].decode("utf-8", "replace")
            self.user_fixups.append(uf)
        p += 12 * h["user_fixup_count"]
        self.header_class_ids = list(struct.unpack_from(f"<{h['header_class_instance_count']}i", d, p))
        p += 4 * h["header_class_instance_count"]
        self.header_class_children = [struct.unpack_from("<4I", d, p + 16 * i) for i in range(h["header_class_child_count"])]
        p += 16 * h["header_class_child_count"]
        self.pointer_array_stream = p
        self.pointer_stream = p + h["pointer_array_fixup_size"]
        self.array_stream = self.pointer_stream + h["pointer_fixup_size"]
        self.buffers_start = self.array_stream + h["array_fixup_size"]
        self.index_buffer = self.buffers_start
        self.vertex_buffer = self.buffers_start + h["index_buffer_size"]

    # ---- fixups ----------------------------------------------------------------------------
    def decode_fixups(self) -> None:
        h = self.h
        specs = (
            ("pointer_array", self.pointer_array_stream, h["pointer_array_fixup_size"], "pointer_array_fixups", False),
            ("pointer", self.pointer_stream, h["pointer_fixup_size"], "pointer_fixups", True),
            ("array", self.array_stream, h["array_fixup_size"], "array_fixups", False),
        )
        self.fixups: dict[str, list[Fixup]] = {}
        self.fixup_stream_used: dict[str, tuple[int, int]] = {}
        for kind, start, size, count_attr, is_pointer in specs:
            r = Reader(self.d, start, start + size)
            out: list[Fixup] = []
            for l in self.lists:
                n = getattr(l, count_attr)
                if n:
                    out += _decompress(r, l, n, is_pointer)
            self.fixups[kind] = out
            self.fixup_stream_used[kind] = (r.pos - start, size)

    def source_member(self, f: Fixup) -> Member | None:
        if f.is_member:
            return self.members[f.source] if f.source < len(self.members) else None
        best = None
        for m in self.all_members(self.lists[f.list_index].cls):
            if m.offset <= f.source and (best is None or m.offset >= best.offset):
                best = m
        return best

    def source_offset(self, f: Fixup) -> int:
        return self.members[f.source].offset if f.is_member else f.source


def _read_id(r: Reader, object_count: int) -> int:
    return r.byte() if object_count < 256 else r.varint()


def _read_fields(r: Reader, f: Fixup, mask: int, is_pointer: bool) -> None:
    if is_pointer:
        u = 0 if mask & 0x10 else r.varint()
        if u:
            f.user_fixup = u - 1
        else:
            f.dest_object = r.varint()
            if not mask & 0x20:
                f.dest_list = r.varint()
            if not mask & 0x40:
                f.dest_offset = r.varint()
        if not mask & 0x08:
            f.array_index = r.varint()
    else:
        if not mask & 0x08:
            f.count = r.varint()
        f.offset = r.varint()


def _decompress(r: Reader, l: InstanceList, count: int, is_pointer: bool) -> list[Fixup]:
    out: list[Fixup] = []
    n = l.count
    while len(out) < count:
        head = r.byte()
        pack, mask = head & 7, head & 0xF8
        mask |= 1
        if n == 1:
            mask |= 2
        s = r.varint()
        tmpl = dict(list_index=l.index, source=s >> 1, is_member=not (s & 1))
        shared_list = r.varint() if is_pointer and mask & 0x20 else None

        def new(obj: int) -> Fixup:
            f = Fixup(source_object=obj, **tmpl)
            if shared_list is not None:
                f.dest_list = shared_list
            return f

        def emit(f: Fixup) -> None:
            _read_fields(r, f, mask, is_pointer)
            out.append(f)

        if pack == 0:
            for i in range(n):
                emit(new(i))
        elif pack in (2, 3):
            k = r.varint()
            ids = [_read_id(r, n) for _ in range(k)]
            if pack == 3:
                excluded, ids = set(ids), [i for i in range(n) if i not in set(ids)]
            for i in ids:
                emit(new(i))
        elif pack == 4:
            bits = [r.byte() for _ in range((n + 7) // 8)]
            for i in range(n):
                if bits[i >> 3] >> (i & 7) & 1:
                    emit(new(i))
        elif pack == 5:
            for _ in range(r.varint()):
                emit(new(0 if mask & 2 else r.varint()))
        elif pack == 6:
            start, stride, length = r.varint(), r.varint(), r.varint()
            for i in range(length):
                emit(new(start + i * stride))
        elif pack == 1:
            # nested: shared target fields, then a list of sources that all use them. The loop is bounded by
            # the list's object count (as in ed8pkg2glb), not by the remaining record count.
            group_start = len(out)
            while len(out) < group_start + n:
                t = r.byte()
                proto = new(0)
                _read_fields(r, proto, mask, is_pointer)
                if t in (2, 3):
                    k = r.varint()
                    ids = [_read_id(r, n) for _ in range(k)]
                    if t == 3:
                        ids = [i for i in range(n) if i not in set(ids)]
                elif t == 4:
                    bits = [r.byte() for _ in range((n + 7) // 8)]
                    ids = [i for i in range(n) if bits[i >> 3] >> (i & 7) & 1]
                elif t == 6:
                    start, stride, length = r.varint(), r.varint(), r.varint()
                    ids = [start + i * stride for i in range(length)]
                else:
                    raise ValueError(f"nested fixup sub-type {t} at {r.pos:#x}")
                for i in ids:
                    f = Fixup(**{**proto.__dict__, "source_object": i})
                    out.append(f)
        else:
            raise ValueError(f"unknown fixup pack type {pack} at {r.pos - 1:#x}")
    if len(out) != count:
        raise ValueError(f"list {l.index} ({l.cls.name}): decoded {len(out)} fixups, expected {count}")
    return out


# ---- commands --------------------------------------------------------------------------------
def cmd_info(c: Cluster, args: list[str]) -> None:
    for k, v in c.h.items():
        print(f"{k:28s} {v:#x}" if k not in ("marker", "platform") else f"{k:28s} {struct.pack('<I', v)!r}")
    print(f"\nnamespace end {c.namespace_end:#x}, data {c.data_start:#x}..{c.data_end:#x}, "
          f"streams ptr-array {c.pointer_array_stream:#x} ptr {c.pointer_stream:#x} array {c.array_stream:#x}, "
          f"buffers {c.buffers_start:#x} (file ends {len(c.d):#x}, expected buffers end "
          f"{c.buffers_start + c.h['index_buffer_size'] + c.h['vertex_buffer_size']:#x})")
    print("\nlist  class                          count   objects  arrays  ptrfix arrfix")
    for l in c.lists:
        print(f"{l.index:4d}  {l.cls.name:30s} {l.count:5d}  {l.objects_size:7x} {l.arrays_size:7x}  "
              f"{l.pointer_fixups:6d} {l.array_fixups:6d}")
    print("\nuser fixups:")
    for i, u in enumerate(c.user_fixups):
        print(f"  {i:3d} {c.type_name(u.type_id):24s} {u.value!r}")


def cmd_classes(c: Cluster, args: list[str]) -> None:
    names = set(args)
    for k in c.classes:
        if names and k.name not in names:
            continue
        sup = c.classes[k.super_index].name if k.super_index >= 0 else "-"
        print(f"{k.name} : {sup}  size {k.size:#x} align {k.align}")
        for m in c.all_members(k):
            arr = f"[{m.fixed_array}]" if m.fixed_array else ""
            print(f"    +{m.offset:#05x} {c.type_name(m.type_id)}{arr} {m.name}  (size {m.size}, flags {m.flags:#x}, id {m.index})")


def cmd_fixups(c: Cluster, args: list[str]) -> None:
    c.decode_fixups()
    for kind, (used, size) in c.fixup_stream_used.items():
        print(f"{kind:14s} {len(c.fixups[kind]):6d} fixups, stream bytes used {used}/{size}")
    print(f"buffers start {c.buffers_start:#x}; file size {len(c.d):#x}; "
          f"IB+VB end {c.buffers_start + c.h['index_buffer_size'] + c.h['vertex_buffer_size']:#x}")


def main() -> None:
    if len(sys.argv) < 3:
        print(__doc__)
        sys.exit(1)
    cmd, path, rest = sys.argv[1], sys.argv[2], sys.argv[3:]
    c = Cluster(path)
    {"info": cmd_info, "classes": cmd_classes, "fixups": cmd_fixups}[cmd](c, rest)


if __name__ == "__main__":
    main()
