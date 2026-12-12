#!/usr/bin/env python3
"""A map's effect emitters, moved with a moved map or placed one by one (plan milestone C3, docs/maps.md "Effects
for a reshaped map").

  python tools/maps/effects.py list <map>              its emitters: place, effect number, and whether a script binds it
  python tools/maps/effects.py check [<map> ...]       move every map's emitters and place each one's first free
                                                        emitter, and check the result (all field maps when none given)

A field map's effects (the PS2 "ppp" particle system: glows, smoke, sparkles, a save sphere's orb) are a section of its
mapout.vpa: the MAP1 header's 14th offset (+0x38; FUN_00907f00(map, 10) in FFX.exe, read by FUN_0072a7f0 into the
list at VA 0xD2C258). Its layout (little-endian):
  +0x01 u8   buffers of 8 KB for the particles      +0x02 u8  packet memory size (0: 768 KB, 1: 1 MB, 2: 1.25 MB)
  +0x04 u16  emitter count                          +0x10..   offsets of the particle programs and their data
  +0x20      emitters, 0x50 bytes each:
    +0x00 f32 x, y, z, 1   the emitter's place, in game units as `where` prints them (y down)
    +0x10 4 x s32          its rotation               +0x20 f32 scale x, y, z, 1
    +0x30 s32  start (0: running from the start; -4096: stopped until the script starts it)
    +0x34 u32  its particle program               +0x38 3 x f32  the distances it is drawn within (effect 0)
    +0x44 u16  effect number (0: always running, never named by the script)
    +0x4A u8   mode            +0x4B u8  rotation order
FUN_0072a2e0 makes the emitter's matrix from its place, rotation and scale. A script call can bind an emitter (the
first one with that effect number) to an actor or to a part of the map (bindGfxToTarget, bindGfxToSelf,
bindGfxToMapGroup; setGfxPosition and bindGfxPosition then set offsets): its place is then an offset from what it
follows (FUN_00728ac0), so it isn't moved. The effect numbers a map's scripts bind are read from every event of that
map (nagi00: nagi0000...); an emitter bound from a variable can't be told and is reported.

The map's lights have no place to move: characters are lit by setActorLight (a colour and two angles, from the event
script), and the map's own light is baked into its vertex colours.

An emitter is named by its index in the list ("6"). move() moves the free emitters by (x, y, z); places give an
emitter's place outright (written by tools/blender/ffxo_entities.py export from the effects placed in Blender).
"""
from __future__ import annotations

import argparse
import re
import struct
import sys
from collections import Counter
from dataclasses import dataclass, field
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
import cameras  # noqa: E402
import ebp  # noqa: E402
import vpa  # noqa: E402

SECTION = 13                 # index of the effects in the MAP1 header's offsets (+0x38)
FIRST, SIZE = 0x20, 0x50     # the first emitter and an emitter's size
BINDS = ("bindGfxToTarget", "bindGfxToSelf", "bindGfxToMapGroup", "setGfxPosition", "bindGfxPosition")
Vec = tuple[float, float, float]


@dataclass
class Emitter:
    index: int
    at: int                  # offset in the file
    pos: Vec
    scale: Vec
    effect: int
    start: int
    program: int
    bound: bool = False      # a script binds its effect number: its place is an offset


@dataclass
class Moved:
    data: bytes
    moved: list[int] = field(default_factory=list)
    placed: list[int] = field(default_factory=list)
    bound: list[int] = field(default_factory=list)
    loose: Counter = field(default_factory=Counter)


def section(d: bytes) -> tuple[int, int] | None:
    """The effects' (start, end) in a mapout.vpa, or None."""
    if len(d) < 0x80 or d[:4] != b"MAP1":
        return None
    offs = struct.unpack_from("<31I", d, 4)
    s = offs[SECTION]
    if not s:
        return None
    later = [o for o in offs if o > s]
    return s, min(later) if later else len(d)


def emitters(d: bytes, bound: set[int] = frozenset()) -> list[Emitter]:
    sec = section(d)
    if sec is None:
        return []
    s, e = sec
    n = struct.unpack_from("<H", d, s + 4)[0]
    if s + FIRST + n * SIZE > e:
        raise ValueError(f"{n} emitters don't fit in the effects section ({e - s} bytes)")
    out = []
    for i in range(n):
        r = s + FIRST + i * SIZE
        num = struct.unpack_from("<H", d, r + 0x44)[0]
        out.append(Emitter(i, r, struct.unpack_from("<3f", d, r), struct.unpack_from("<3f", d, r + 0x20), num,
                           struct.unpack_from("<i", d, r + 0x30)[0], struct.unpack_from("<I", d, r + 0x34)[0],
                           num != 0 and num in bound))
    return out


def map_events(map_name: str, extra: list[str] = ()) -> list[str]:
    """The events of a map (nagi00 -> nagi0000, ...), and any others given."""
    root = ebp.EVENT_ROOT
    pat = re.compile(rf"{re.escape(root)}../({re.escape(map_name.split('/')[-1].lower())}\d\d)/\1\.ebp$")
    names = sorted({m.group(1) for e in ebp.archive().entries if (m := pat.match(e.path.lower()))})
    return names + [x for x in extra if x and x not in names]


def bound_effects(events: list[str]) -> tuple[set[int], Counter]:
    """The effect numbers these events' scripts bind, and the binds whose number is computed."""
    for n in BINDS:
        cameras.EDITS.setdefault(n, "p" * ebp.CALL_PARAMS[ebp.CALL_ID[n.lower()][0]])
    nums: set[int] = set()
    loose: Counter = Counter()
    try:
        for name in events:
            path, d = ebp.load(name)
            ev = ebp.parse(path, d)
            for w, wk in enumerate(ev.workers):
                for c in cameras.scan(ebp.disasm_worker(ev, wk), w).calls:
                    if c.name in BINDS:
                        if c.inputs[0][0] == "const":
                            nums.add(int(c.inputs[0][2]))
                        else:
                            loose[f"{c.name} from {c.inputs[0][1]} in {name}"] += 1
    finally:
        for n in BINDS:
            cameras.EDITS.pop(n, None)
    return nums, loose


def edit(d: bytes, mv: Vec, places: dict[str, list[float]] | None = None, bound: set[int] = frozenset()) -> Moved:
    """The file with its free emitters moved by mv, and the emitters named in places put there outright (a bound one
    too: its offset). Raises ValueError for an emitter that isn't there or a place that isn't three numbers."""
    places = places or {}
    ems = emitters(d, bound)
    by_index = {str(e.index): e for e in ems}
    for k, v in places.items():
        if k not in by_index:
            raise ValueError(f"no emitter {k} (the map has {len(ems)})")
        if not (isinstance(v, list) and len(v) == 3 and all(isinstance(x, (int, float)) for x in v)):
            raise ValueError(f"emitter {k}: a place is [x, y, z], not {v!r}")
    out = bytearray(d)
    m = Moved(b"")
    for e in ems:
        if str(e.index) in places:
            struct.pack_into("<3f", out, e.at, *(float(x) for x in places[str(e.index)]))
            m.placed.append(e.index)
        elif e.bound:
            m.bound.append(e.index)
        elif any(mv):
            struct.pack_into("<3f", out, e.at, *(e.pos[a] + mv[a] for a in range(3)))
            m.moved.append(e.index)
    m.data = bytes(out)
    return m


def build(map_name: str, d: bytes, mv: Vec, places: dict | None, events: list[str]) -> Moved:
    nums, loose = bound_effects(events)
    m = edit(d, mv, places, nums)
    m.loose = loose
    return m


def summary(m: Moved) -> str:
    parts = [f"{len(m.moved)} emitters moved"]
    if m.placed:
        parts.append(f"{len(m.placed)} placed ({', '.join(map(str, m.placed))})")
    if m.bound:
        parts.append(f"{len(m.bound)} bound by the script left as they are ({', '.join(map(str, m.bound))})")
    if m.loose:
        parts.append(f"{sum(m.loose.values())} binds with a computed effect number")
    return ", ".join(parts)


def load_places(path: Path) -> dict[str, list[float]]:
    import json
    j = json.loads(path.read_text(encoding="utf-8"))
    p = j.get("emitters", {})
    if not isinstance(p, dict):
        raise ValueError(f"{path.name}: \"emitters\" must be {{index: [x, y, z]}}")
    return p


def cmd_list(a) -> None:
    path, d = vpa.load(a.map)
    name = Path(path).parent.parent.name          # .../nagi/nagi00/bin/mapout.vpa -> nagi00
    evs = map_events(name)
    nums, loose = bound_effects(evs)
    ems = emitters(d, nums)
    print(f"{path}: {len(ems)} emitters; events {', '.join(evs) or 'none'} bind effects "
          f"{', '.join(map(str, sorted(nums))) or 'none'}")
    for e in ems:
        state = "bound (offset)" if e.bound else ("always running" if e.effect == 0 else "free")
        print(f"  {e.index:3}: effect {e.effect:3}  at {e.pos[0]:9.2f} {e.pos[1]:8.2f} {e.pos[2]:9.2f}  "
              f"scale {e.scale[0]:.2f}  {'stopped' if e.start < 0 else 'running'}, {state}")
    for k, n in loose.items():
        print(f"  computed: {k} x{n}")


def check_map(path: str, d: bytes, mv: Vec, st: Counter) -> list[str]:
    ems = emitters(d)
    if not ems:
        return []
    st["maps"] += 1
    bound = {ems[0].effect} if ems[0].effect else set()          # pretend the first one is bound
    ems = emitters(d, bound)
    free = [e for e in ems if not e.bound]
    places = {str(free[-1].index): [free[-1].pos[0] + 100, 2.5, -3.25]} if free else {}
    m = edit(d, mv, places, bound)
    bad = []
    if len(m.data) != len(d):
        bad.append("size changed")
    after = {e.index: e for e in emitters(m.data, bound)}
    rest = bytearray(m.data)
    for e in ems:
        rest[e.at:e.at + 12] = d[e.at:e.at + 12]
        want = e.pos
        if str(e.index) in places:
            want = tuple(cameras.f32(v) for v in places[str(e.index)])
        elif not e.bound:
            want = tuple(cameras.f32(e.pos[k] + mv[k]) for k in range(3))
        if after[e.index].pos != want:
            bad.append(f"emitter {e.index} at {after[e.index].pos}, not {want}")
    if bytes(rest) != d:
        first = next(i for i in range(len(d)) if rest[i] != d[i])
        bad.append(f"other bytes changed (first at {first:#x})")
    st["emitters"] += len(ems)
    st["moved"] += len(m.moved)
    st["placed"] += len(m.placed)
    st["bound"] += len(m.bound)
    return bad


def cmd_check(a) -> None:
    mv = (12.5, -20.0, -7.25)
    st: Counter = Counter()
    if a.maps:
        files = [vpa.load(x) for x in a.maps]
    else:
        arc = ebp.archive()
        files = [(e.path, arc.read(e)) for e in arc.entries if re.search(r"jppc/map/.*/bin/mapout\.vpa$", e.path)]
    probs = 0
    for path, d in files:
        bad = check_map(path, d, mv, st)
        if bad:
            probs += 1
            print(f"{path}: {'; '.join(bad[:4])}")
    print(f"{len(files)} files, {st['maps']} with effects: {st['emitters']} emitters, {st['moved']} moved by {mv}, "
          f"{st['placed']} placed, {st['bound']} bound left as they are; {probs} with problems")
    if probs:
        sys.exit(1)


def main() -> None:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--vbf", type=Path, default=vpa.DEFAULT_VBF, help="the game's FFX_Data.vbf")
    sub = ap.add_subparsers(dest="cmd", required=True)
    p = sub.add_parser("list")
    p.add_argument("map")
    p = sub.add_parser("check")
    p.add_argument("maps", nargs="*")
    a = ap.parse_args()
    vpa._vbf_path = ebp._vbf_path = a.vbf
    {"list": cmd_list, "check": cmd_check}[a.cmd](a)


if __name__ == "__main__":
    main()
