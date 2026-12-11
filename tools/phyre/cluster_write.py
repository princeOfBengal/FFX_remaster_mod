#!/usr/bin/env python3
"""Writes PhyreEngine D3D11 clusters (.phyre): a cluster read into editable parts, objects and instance lists added or
inserted (every reference renumbered), and the file written again with its fixup streams packed anew (plan milestone
C3, docs/maps.md "New materials and segments").

    cluster_write.py check <file.phyre | map name | --maps | --chr> ...   read, write, read again: same content?

What the writer keeps and what it computes (format: docs/re/character-assets.md):
- Kept as bytes: the header's other fields, the namespace (classes are not added), the user fixup data and records
  (new ones are appended), the index and vertex buffers (geometry.py rewrites those).
- Per instance list: its class, objects and array region (bytes), the pointer slots in its arrays, and the layout of
  its objects for classes that have one (the header-class table: one entry per such list, in list order, of (type,
  offset, 0, count) members; classes with bit 2 of descriptor word 7 set: PParameterBuffer, PModifierNetworkInfoPacket,
  PAnimationClipBinding; 196 entries in nagi00).
- The three fixup streams (pointer-array, pointer, array), decoded into records and written again list by list, each
  record on its own in the simple "listed objects" packing (type 5), with every field written. The game's files use
  six packings; the loader reads them all (the decoder in phyre.py follows it), so the result means the same.

A record names its source by list and object, and pointers name their target by list and object; array offsets are
relative to the list's array region. Inserting objects or lists therefore only shifts those indices.
"""
from __future__ import annotations

import struct
import sys
from collections import Counter
from dataclasses import dataclass, field, replace
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from phyre import HEADER_FIELDS, Cluster, Fixup  # noqa: E402

KINDS = ("pointer_array", "pointer", "array")

# The game places each instance list at its own position rounded up to its class's alignment, counted from the
# start of the data block (it doesn't read the positions from the file). Its class descriptors give the alignment
# (word 8): 4 for nearly all classes, and 16 or 8 for those below. A list of such a class that the file doesn't put on
# that boundary is read from the wrong place, and so is every list after it: an 8-byte shift before the
# PModifierNetworkInfoPacket lists makes every PParameterBuffer pointer land 8 bytes late, and the game crashes while
# the map loads (docs/maps.md). In the game's 8072 clusters, lists have no gaps between them and all 982
# PModifierNetworkInfoPacket lists are 16-aligned, so the writer pads the list before with zero bytes at the end of its
# array region when needed.
ALIGN = {n: 16 for n in (
    "PAnimationBlenderController", "PAnimationDataSource", "PAnimationHierarchyNode", "PCameraProjection",
    "PDynamicMesh", "PModifierNetworkInfoPacket", "PModifierNetworkInfoPacket_ModifierCode",
    "PModifierNetworkInfoPacket_ModifierInstance", "PParameterBufferBase", "PRenderTargetBase",
    "PScriptableComponent", "PUInt128")}
ALIGN.update({n: 8 for n in ("PInt64", "PUInt64", "PSpriteAnimationInfoInstance")})


@dataclass
class ListData:
    cls: int                    # class index (0-based)
    count: int
    objects: bytearray
    arrays: bytearray
    pointers_in_arrays: int
    layout: list[tuple] | None = None   # header-class members when objects are bigger than their class
    fixups: dict[str, list[Fixup]] = field(default_factory=lambda: {k: [] for k in KINDS})

    def obj_size(self) -> int:
        return len(self.objects) // self.count if self.count else 0


class Editable:
    """A cluster in parts that can be changed and written."""

    def __init__(self, data: bytes, name: str = "<cluster>"):
        c = self.c = Cluster(name, data)
        c.decode_fixups()
        for kind, (used, size) in c.fixup_stream_used.items():
            if used != size:
                raise ValueError(f"{name}: {kind} fixup stream: {used} of {size} bytes read")
        self.h = dict(c.h)
        self.namespace = data[c.h["size"]: c.namespace_end]
        self.classes = c.classes
        # header-class entries belong to the lists whose objects are bigger than count x class size
        layouts, p = [], 0
        for n in c.header_class_ids:
            layouts.append((n, [tuple(x) for x in c.header_class_children[p: p + n]]))
            p += n
        # (classes flagged with bit 2 of descriptor word 7: parameter buffers, modifier info packets, clip bindings)
        odd = [l.index for l in c.lists if l.cls.raw[7] & 4]
        if len(odd) != len(layouts) or any(l.objects_size != l.count * l.cls.size for l in c.lists
                                           if not l.cls.raw[7] & 4):
            raise ValueError(f"{name}: {len(layouts)} header classes for {len(odd)} lists of classes with layouts")
        lay_of = dict(zip(odd, layouts))
        self.lists: list[ListData] = []
        for l in c.lists:
            lay = lay_of.get(l.index)
            self.lists.append(ListData(
                l.cls.index, l.count, bytearray(data[l.start: l.start + l.objects_size]),
                bytearray(data[l.arrays_start: l.arrays_start + l.arrays_size]), l.pointers_in_arrays,
                lay[1] if lay else None))
            if lay and lay[0] != len(lay[1]):
                raise ValueError("header class member count")
        for kind in KINDS:
            for f in c.fixups[kind]:
                self.lists[f.list_index].fixups[kind].append(f)
        ufd = c.data_end
        self.user_data = bytearray(data[ufd: ufd + c.h["user_fixup_data_size"]])
        self.user_records = [(u.type_id, u.size, u.offset) for u in c.user_fixups]
        self.buffers = data[c.buffers_start:]

    # ---- reading parts
    def obj(self, li: int, oi: int) -> memoryview:
        l = self.lists[li]
        s = l.obj_size()
        return memoryview(l.objects)[oi * s: (oi + 1) * s]

    def all_fixups(self, kind: str | None = None):
        for l in self.lists:
            for k in (KINDS if kind is None else (kind,)):
                yield from l.fixups[k]

    # ---- changing
    def insert_objects(self, li: int, at: int, objs: list[bytes]) -> None:
        """Insert objects into list li before object `at` (at == count appends). Fixups from or to objects from `at`
        on move with them. A PArray of objects that should grow by the new ones is the caller's to extend."""
        l, k = self.lists[li], len(objs)
        s = l.obj_size() or len(objs[0])
        if any(len(o) != s for o in objs):
            raise ValueError("object size")
        l.objects[at * s: at * s] = b"".join(objs)
        l.count += k
        for f in self.all_fixups():
            if f.list_index == li and f.source_object >= at:
                f.source_object += k
            if f.dest_list == li and f.dest_object is not None and f.dest_object >= at:
                f.dest_object += k

    def insert_list(self, at: int, new: ListData) -> None:
        """Insert an instance list at index `at`; lists from `at` on (and references to them) move up by one. The new
        list's own fixups name lists as they were before the insert."""
        for f in list(self.all_fixups()) + [f for k in KINDS for f in new.fixups[k]]:
            if f.list_index >= at:
                f.list_index += 1
            if f.dest_list is not None and f.dest_list >= at:
                f.dest_list += 1
        for k in KINDS:
            for f in new.fixups[k]:
                f.list_index = at
        self.lists.insert(at, new)

    def copy_list(self, li: int) -> ListData:
        """A copy of list li (objects, arrays, layout and fixups), to be inserted."""
        l = self.lists[li]
        return ListData(l.cls, l.count, bytearray(l.objects), bytearray(l.arrays), l.pointers_in_arrays,
                        [tuple(x) for x in l.layout] if l.layout is not None else None,
                        {k: [replace(f) for f in l.fixups[k]] for k in KINDS})

    def add_fixup(self, kind: str, f: Fixup) -> None:
        self.lists[f.list_index].fixups[kind].append(f)

    def offset_of(self, f: Fixup) -> int:
        return self.c.source_offset(f)

    def find(self, kind: str, li: int, oi: int, off: int) -> list[Fixup]:
        """The fixups of one kind whose source is object oi of list li at byte offset `off`."""
        return [f for f in self.lists[li].fixups[kind] if f.source_object == oi and self.offset_of(f) == off]

    def clone_object(self, li: int, oi: int, at: int | None = None, data: bytes | None = None) -> int:
        """A copy of object oi of list li (and its fixups) inserted at `at` (default: appended). Returns its index."""
        src = bytes(data if data is not None else self.obj(li, oi))
        copies = {k: [replace(f) for f in self.lists[li].fixups[k] if f.source_object == oi] for k in KINDS}
        at = self.lists[li].count if at is None else at
        self.insert_objects(li, at, [src])
        for k in KINDS:
            for f in copies[k]:
                f.source_object = at
                if f.dest_list == li and f.dest_object is not None and f.dest_object >= at:
                    f.dest_object += 1
                self.lists[li].fixups[k].append(f)
        return at

    def add_string(self, li: int, text: str) -> int:
        """`text` (NUL-terminated) appended to list li's array region; its offset there."""
        a = self.lists[li].arrays
        off = len(a)
        a += text.encode("utf-8") + b"\0"
        a += b"\0" * (-len(a) % 4)
        return off

    def add_user_fixup(self, type_id: int, value: bytes) -> int:
        off = len(self.user_data)
        self.user_data += value
        self.user_records.append((type_id, len(value), off))
        return len(self.user_records) - 1

    # ---- writing
    def align_lists(self) -> int:
        """Pad so that each list starts on its class's alignment (see ALIGN); the number of bytes added."""
        pos = added = 0
        for i, l in enumerate(self.lists):
            pad = -pos % ALIGN.get(self.classes[l.cls].name, 4)
            if i and pad:
                self.lists[i - 1].arrays += b"\0" * pad
                pos += pad
                added += pad
            pos += len(l.objects) + len(l.arrays)
        return added

    def write(self) -> bytes:
        self.align_lists()
        streams = {k: bytearray() for k in KINDS}
        counts = {k: 0 for k in KINDS}
        for li, l in enumerate(self.lists):
            for k in KINDS:
                fs = l.fixups[k]
                for f in fs:
                    if f.list_index != li:
                        raise ValueError(f"a {k} fixup of list {li} names list {f.list_index}")
                _pack(streams[k], fs, l.count, k == "pointer")
                counts[k] += len(fs)
        heads = bytearray()
        data = bytearray()
        for l in self.lists:
            heads += struct.pack("<9I", l.cls + 1, l.count, len(l.objects) + len(l.arrays), len(l.objects),
                                 len(l.arrays), l.pointers_in_arrays, len(l.fixups["array"]),
                                 len(l.fixups["pointer"]), len(l.fixups["pointer_array"]))
            data += l.objects + l.arrays
        lays = [l.layout for l in self.lists if l.layout is not None]
        h = dict(self.h)
        h.update(instance_list_count=len(self.lists),
                 array_fixup_size=len(streams["array"]), array_fixup_count=counts["array"],
                 pointer_fixup_size=len(streams["pointer"]), pointer_fixup_count=counts["pointer"],
                 pointer_array_fixup_size=len(streams["pointer_array"]),
                 pointer_array_fixup_count=counts["pointer_array"],
                 pointers_in_arrays_count=sum(l.pointers_in_arrays for l in self.lists),
                 user_fixup_count=len(self.user_records), user_fixup_data_size=len(self.user_data),
                 total_data_size=len(data), header_class_instance_count=len(lays),
                 header_class_child_count=sum(len(x) for x in lays))
        out = bytearray(struct.pack("<21I", *(h[k] for k in HEADER_FIELDS)))
        out += self.namespace + heads + data + self.user_data
        for r in self.user_records:
            out += struct.pack("<3I", *r)
        out += struct.pack(f"<{len(lays)}i", *(len(x) for x in lays))
        for x in lays:
            for ch in x:
                out += struct.pack("<4I", *ch)
        out += streams["pointer_array"] + streams["pointer"] + streams["array"] + self.buffers
        return bytes(out)


def _varint(out: bytearray, v: int) -> None:
    if v < 0:
        raise ValueError(f"negative fixup value {v}")
    while True:
        b = v & 0x7F
        v >>= 7
        if v:
            out.append(b | 0x80)
        else:
            out.append(b)
            return


def _pack(out: bytearray, fs: list[Fixup], n: int, is_pointer: bool) -> None:
    """Each record alone, packing 5 (listed objects): head, source, count 1, [object], fields."""
    for f in fs:
        if is_pointer:
            mask = (0x08 if f.array_index is None else 0) | (0x40 if f.user_fixup is None and f.dest_offset is None else 0)
        else:
            mask = 0x08 if f.count is None else 0
        out.append(5 | mask)
        _varint(out, (f.source << 1) | (0 if f.is_member else 1))
        _varint(out, 1)
        if n != 1:
            _varint(out, f.source_object)
        if is_pointer:
            if f.user_fixup is not None:
                _varint(out, f.user_fixup + 1)
            else:
                _varint(out, 0)
                _varint(out, f.dest_object)
                _varint(out, f.dest_list)
                if not mask & 0x40:
                    _varint(out, f.dest_offset)
            if not mask & 0x08:
                _varint(out, f.array_index)
        else:
            if not mask & 0x08:
                _varint(out, f.count)
            _varint(out, f.offset)


# ================================================================ checking
def content(data: bytes, name: str) -> dict:
    """What a cluster means, independent of how its fixups are packed."""
    c = Cluster(name, data)
    c.decode_fixups()
    def key(f: Fixup) -> tuple:
        d = dict(f.__dict__)
        if d["user_fixup"] is not None:
            d["dest_list"] = None      # a shared target list in the game's packing also lands on user-fixup records
        return tuple(sorted(d.items()))
    fx = {k: Counter(key(f) for f in c.fixups[k]) for k in KINDS}
    lists = [(l.cls.index, l.count, data[l.start: l.start + l.size], l.pointers_in_arrays) for l in c.lists]
    users = [(u.type_id, u.size, data[c.data_end + u.offset: c.data_end + u.offset + u.size]) for u in c.user_fixups]
    h = {k: v for k, v in c.h.items() if not k.endswith("_fixup_size")}
    return {"header": h, "namespace": data[c.h["size"]: c.namespace_end], "lists": lists, "fixups": fx,
            "users": users, "hclass": (c.header_class_ids, c.header_class_children),
            "buffers": data[c.buffers_start:]}


def check(data: bytes, name: str) -> str | None:
    e = Editable(data, name)
    out = e.write()
    a, b = content(data, name), content(out, name)
    bad = [k for k in a if a[k] != b[k]]
    return ", ".join(bad) if bad else None


def main() -> None:
    if len(sys.argv) < 3 or sys.argv[1] != "check":
        print(__doc__)
        sys.exit(1)
    sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "maps"))
    import vpa
    specs = sys.argv[2:]
    items: list[tuple[str, bytes]] = []
    if "--maps" in specs or "--chr" in specs:
        pre = "ffx_data/gamedata/ps3data/map/" if "--maps" in specs else "ffx_data/gamedata/ps3data/chr/"
        for e in vpa.archive().entries:
            p = e.path.lower()
            if p.startswith(pre) and p.endswith(".dae.phyre"):
                items.append((p, vpa.archive().read(e)))
    for s in specs:
        if s.startswith("--"):
            continue
        p = Path(s)
        if p.exists():
            items.append((s, p.read_bytes()))
        else:
            import geometry
            items.append(geometry.load(s))
    bad = 0
    sizes = [0, 0]
    for name, d in items:
        try:
            r = check(d, name)
        except ValueError as ex:
            r = f"error: {ex}"
        if r:
            bad += 1
            print(f"{name}: {r}")
        sizes[0] += len(d)
    print(f"{len(items)} clusters, {bad} differ")
    sys.exit(1 if bad else 0)


if __name__ == "__main__":
    main()
