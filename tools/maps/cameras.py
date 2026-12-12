#!/usr/bin/env python3
"""A map's cameras, moved with a reshaped map or placed one by one (plan milestone C3, docs/maps.md "Cameras for a
reshaped map" and "Cameras placed in Blender").

  python tools/maps/cameras.py list <event>            its camera calls (with their ids), and what can't be moved
  python tools/maps/cameras.py check [<event> ...]     move every event's cameras, and edit each one's first camera
                                                        calls, and check the result (all events when none is given)

A map's cameras are set by its event script: group 6 calls (docs/re/ffx-exe.md, "Camera"), mostly from the map's
camera worker. The calls that take world positions, from the decompiled handlers (FFX.exe VA 0x7BB2B0..0x7BB6A0,
0x7BF0B0..0x7BF940; call table at VA 0xC43998):
  camSetPos, refSetPos (x, y, z)                       the eye or the look-at point; spline points are registered
                                                        from these too (camRegSpline, refRegSpline)
  cam/refSetFilter, cam/refSetFilter2 (x1, z1, x2, z2, k)   a line on the ground the point is kept to one side of
  cam/refSetFilterY, cam/refSetFilterY2 (y1, y2, k)         a height range
  cam/refSetHypot (x, z, angle, ...)                   a point on the ground
  cam/refSetHypot2, cam/refSetHypot3 (x, y, z, ...)    a point
  camSetDataPointHypot, ...2 (data, angle, x, z)       a point on the ground, and a block of data points
  camSetDataPoint, ...2 (data, ...)                    a block of data points: u32 count, 12 bytes, then count
                                                        records of 0x30 bytes: (x, y, z, w), (a, b, c, 0), (d, 0, 0, 0)
  refSetSplineFilter, ...2, camSetSpline2 (spline, ...) a spline: u32 count, 12 bytes, then count (x, y, z, w)
                                                        (0 or 1 for a spline registered with Reg*Spline)
Data and splines sit in the script's shared data (pointer location 4). Calls relative to an actor or to the
look-at point need no move: refSetAct (follows an actor), camSetPolar (yaw and pitch in degrees, and a distance,
from the look-at point: eye = look-at + distance (cos pitch cos yaw, sin pitch, cos pitch sin yaw); absolute, by
FUN_007bf700, while camSetPolarOffset adds to the current ones), camSetBtlPolar. camSetScrDpt is the screen depth
(the projection's focal length in screen units).

A call is named "w<worker> f<function> <call> <n>" (the n-th such call in that function of that worker, in the game's
script), a data block "0x<offset in the shared data>".

move() moves the coordinates by (x, y, z) in game units, as the mod's `where` prints them (y points down: a map
raised 20 units is moved by (0, -20, 0)). Edits give a call's coordinate parameters (for camSetPolar: yaw, pitch,
distance), or a block's points, outright; the rest is moved. A coordinate the script computes or reads from a variable
can't be moved or edited; those are reported. Workers given in a location's own script listing are taken as they are.
The same pass moves the places the script gives actors by its own vector (actor_move, docs/maps.md "People and places
moved with a moved map"): the constants of setPosition, warpToPoint, setDestination, pointToYaw, pointToPitch,
setNeckFacePoint (x, y, z) and setCollisionEdgePosition (x1, y1, z1, x2, y2, z2), and the map's entrances (the script
header's table, ebp.entrances).
"""
from __future__ import annotations

import argparse
import math
import struct
import sys
from collections import Counter
from dataclasses import dataclass, field
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
import ebp  # noqa: E402

COORDS: dict[str, str] = {}          # call -> the axis of each parameter ("-": not a coordinate)
for _p in ("cam", "ref"):
    COORDS.update({f"{_p}SetPos": "xyz", f"{_p}SetFilter": "xzxz-", f"{_p}SetFilter2": "xzxz-",
                   f"{_p}SetFilterY": "yy-", f"{_p}SetFilterY2": "yy-", f"{_p}SetHypot": "xz----",
                   f"{_p}SetHypot2": "xyz---", f"{_p}SetHypot3": "xyz---"})
COORDS.update({"camSetDataPointHypot": "--xz", "camSetDataPointHypot2": "--xz"})
EDITS = dict(COORDS, camSetPolar="ppp")      # what can be given outright ("p": a value that is not moved)
SPLINES = {"refSetSplineFilter", "refSetSplineFilter2", "camSetSpline2"}           # parameter 0
POINTS = {"camSetDataPoint", "camSetDataPoint2", "camSetDataPointHypot", "camSetDataPointHypot2"}   # parameter 0
NOTED = {"camSetScrDpt", "refSetAct", "camRegSpline", "refRegSpline"}             # kept for the Blender scene
ACTORS = {"setPosition": "xyz", "setDestination": "xyz", "warpToPoint": "xyz",     # moved by actor_move
          "pointToYaw?": "xyz", "pointToPitch?": "xyz", "setNeckFacePoint": "xyz",
          "setCollisionEdgePosition": "xyzxyz"}
AXIS = {"x": 0, "y": 1, "z": 2}
LOC_SHARED = 4
Vec = tuple[float, float, float]


@dataclass
class Call:
    id: str                          # "w63 f10 camSetPos 0"
    name: str
    worker: int
    func: int
    inputs: list[tuple]              # per parameter: ("const", line index, value) or ("run", what)

    @property
    def values(self) -> list[float] | None:
        """Its coordinate parameters (for camSetPolar: yaw, pitch, distance), or None if one is not a constant."""
        ins = [self.inputs[k] for k, ax in enumerate(axes_of(self.name)) if ax != "-"]
        return [float(v[2]) for v in ins] if all(v[0] == "const" for v in ins) else None

    @property
    def axes(self) -> str:
        return axes_of(self.name).replace("-", "")


def axes_of(name: str) -> str:
    return EDITS.get(name) or ACTORS.get(name, "")


@dataclass
class Found:
    calls: list[Call] = field(default_factory=list)
    data: dict[int, str] = field(default_factory=dict)                # shared data offset -> "spline" / "points"
    loose: Counter = field(default_factory=Counter)                   # what can't be moved, by reason
    actor_loose: Counter = field(default_factory=Counter)             # the same for the actors' places

    @property
    def args(self) -> list[tuple[int, str, str]]:
        """The constant coordinates the move changes: (line index, axis, call)."""
        return [(c.inputs[k][1], ax, c.name) for c in self.calls for k, ax in enumerate(COORDS.get(c.name, ""))
                if ax != "-" and c.inputs[k][0] == "const"]


def _call_id(target: str) -> int | None:
    if target.lower().startswith("0x"):
        return int(target, 16)
    ids = ebp.CALL_ID.get(target.lower())
    return ids[0] if ids else None


def scan(lines: list[str], worker: int = -1) -> Found:
    """The camera calls in a worker's listing and where their parameters come from, followed through the stack within
    straight-line code (as ebp.worker_refs does): only constants pushed for the call can be moved."""
    f = Found()
    stack: list[tuple] = []          # ("const", line index, value) or ("run", what)
    func, seen = -1, Counter()
    for i, raw in enumerate(lines):
        line = raw.split(";")[0].strip()
        if not line or line.startswith("worker"):
            continue
        if line.startswith("function") or line.endswith(":"):
            if line.startswith("function"):
                func = int(line.split()[1])
            stack = []
            continue
        parts = line.split()
        op = ebp.OPCODES.get(parts[0])
        if op is None or parts[0] == "zeros":
            stack = []
            continue
        if op in ebp.CALL_OPS:
            cid = _call_id(parts[1])
            n = ebp.CALL_PARAMS.get(cid) if cid is not None else None
            if n is None:
                stack = []
                continue
            have = stack[len(stack) - min(n, len(stack)):] if n else []
            inputs = [("run", "unknown")] * (n - len(have)) + have
            del stack[len(stack) - len(have):]
            name = ebp.CALL_NAME.get(cid, "")
            if name in EDITS or name in SPLINES or name in POINTS or name in NOTED or name in ACTORS:
                k = seen[(func, name)]
                seen[(func, name)] += 1
                f.calls.append(Call(f"w{worker} f{func} {name} {k}", name, worker, func, inputs))
            for k, ax in enumerate(COORDS.get(name, "")):
                if ax != "-" and inputs[k][0] != "const":
                    f.loose[f"{name} {ax} from {inputs[k][1]}"] += 1
            for k, ax in enumerate(ACTORS.get(name, "")):
                if inputs[k][0] != "const":
                    f.actor_loose[f"{name} {ax} from {inputs[k][1]}"] += 1
            if name in SPLINES or name in POINTS:
                src = inputs[0]
                if src[0] != "const":
                    f.loose[f"{name} data from {src[1]}"] += 1
                elif name in SPLINES and src[2] in (0, 1):
                    pass                                    # a registered spline: its points came from SetPos
                elif (src[2] >> 25) & 7 != LOC_SHARED:
                    f.loose[f"{name} data in location {(src[2] >> 25) & 7}"] += 1
                else:
                    f.data.setdefault(src[2] & 0xFFFFFF, "spline" if name in SPLINES else "points")
            if op == 0xB5:
                stack.append(("run", name or parts[1]))
            continue
        pops, pushes = ebp.EFFECT.get(op, (None, None))
        if pops is None:
            stack = []
            continue
        have = stack[len(stack) - min(pops, len(stack)):] if pops else []
        del stack[len(stack) - len(have):]
        if op == 0x2B:                                       # repush
            stack += [have[-1] if have else ("run", "repush")] * 2
        elif op in (0xAF, 0xAE, 0xAD):                       # pushf, pushii, pushi
            v = parts[1]
            try:
                val = float(v) if op == 0xAF else int(v, 0)
            except ValueError:
                stack.append(("run", parts[0]))
                continue
            stack.append(("const", i, val))
        elif pushes:
            stack.append(("run", "a variable" if op in ebp.VAR_OPS else parts[0]))
    return f


def f32(v: float) -> float:
    return struct.unpack("<f", struct.pack("<f", v))[0]


def f32_text(v: float) -> str:
    return ebp.fmt_float(struct.unpack("<I", struct.pack("<f", v))[0])


def polar_eye(look: Vec, yaw: float, pitch: float, dist: float) -> Vec:
    """camSetPolar's eye (angles in degrees)."""
    a, b = math.radians(yaw), math.radians(pitch)
    return (look[0] + dist * math.cos(b) * math.cos(a), look[1] + dist * math.sin(b),
            look[2] + dist * math.cos(b) * math.sin(a))


def polar_of(look: Vec, eye: Vec) -> list[float]:
    """The camSetPolar (yaw, pitch, distance) that puts the eye there (FUN_007c4990's conversion)."""
    dx, dy, dz = (eye[k] - look[k] for k in range(3))
    h = math.hypot(dx, dz)
    return [math.degrees(math.atan2(dz, dx)), math.degrees(math.atan2(dy, h)), math.sqrt(h * h + dy * dy)]


def shared_base(ev: ebp.Event) -> int:
    """Offset of the shared data in the script chunk (every worker's header names the same)."""
    return ebp.U32(ev.s, ev.workers[0].head + 0x30)


def block_points(ev: ebp.Event, off: int, kind: str) -> tuple[list[int], str]:
    """The script chunk offsets of a data block's points (each x, y, z), or why it is left as it is."""
    o = shared_base(ev) + off
    if o + 16 > len(ev.s):
        return [], "past the script"
    n = ebp.U32(ev.s, o)
    stride = 16 if kind == "spline" else 0x30
    if not 1 <= n <= 256 or o + 16 + n * stride > len(ev.s):
        return [], f"count {n}"
    if kind == "points" and any(struct.unpack_from("<12f", ev.s, o + 16 + k * stride)[7] != 0.0
                                or struct.unpack_from("<12f", ev.s, o + 16 + k * stride)[9:] != (0.0, 0.0, 0.0)
                                for k in range(n)):
        return [], "a record not of the usual shape"
    pts = [o + 16 + k * stride for k in range(n)]
    if any(abs(c) > 1e5 or c != c for p in pts for c in struct.unpack_from("<3f", ev.s, p)):
        return [], "a coordinate out of range"
    return pts, ""


def read_point(ev: ebp.Event, p: int) -> Vec:
    return struct.unpack_from("<3f", ev.s, p)


@dataclass
class Moved:
    text: str                                   # listing of the workers with moved or edited camera coordinates
    workers: list[int]
    args: int                                   # coordinates moved
    edited: int                                 # calls and blocks given outright
    blocks: int
    points: int
    sets: list[tuple[int, float]]               # shared data floats: (offset in the script chunk, new value)
    loose: Counter
    bad: list[str]
    actor_args: int = 0                         # actor coordinates moved (by actor_move)
    actor_workers: list[int] = field(default_factory=list)
    actor_loose: Counter = field(default_factory=Counter)
    entrances: list[tuple[float, float, float]] = field(default_factory=list)    # moved entrances (x, y, z)


def scan_event(ev: ebp.Event, skip: set[int] = frozenset()) -> dict[int, tuple[list[str], Found]]:
    return {w.index: (lines, scan(lines, w.index)) for w in ev.workers if w.index not in skip
            for lines in [ebp.disasm_worker(ev, w)]}


def edit(ev: ebp.Event, d: Vec, calls: dict[str, list[float]] | None = None,
         data: dict[str, list[list[float]]] | None = None, skip: set[int] = frozenset(),
         da: Vec = (0.0, 0.0, 0.0)) -> Moved:
    """The camera coordinates of the event's own workers (but those in skip) moved by d, with the calls and data
    blocks given (by id) set outright, and the actors' places (ACTORS calls and the map's entrances) moved by da: a
    listing for ebp.build and the shared data and header values for patch()."""
    calls, data = dict(calls or {}), {int(k, 16): v for k, v in (data or {}).items()}
    texts, workers, args, edited, blocks, loose = [], [], 0, 0, {}, Counter()
    actor_args, actor_loose, actor_workers = 0, Counter(), []
    for w, (lines, f) in scan_event(ev, skip).items():
        loose += f.loose
        actor_loose += f.actor_loose
        blocks.update(f.data)
        out, changed, cam_changed, act_changed = list(lines), False, False, False
        for c in f.calls:
            ax = axes_of(c.name)
            if c.name in ACTORS:
                if any(da):
                    for k, a in enumerate(ax):
                        if c.inputs[k][0] == "const":
                            out[c.inputs[k][1]] = _pushf(out[c.inputs[k][1]], c.inputs[k][2] + da[AXIS[a]])
                            actor_args += 1
                            changed = act_changed = True
                continue
            if c.id in calls:
                vals = calls.pop(c.id)
                ks = [k for k, a in enumerate(ax) if a != "-"]
                if len(vals) != len(ks):
                    raise ValueError(f"{c.id}: {len(vals)} values, not {len(ks)} ({c.axes})")
                if c.values is None:
                    raise ValueError(f"{c.id}: a parameter is computed by the script, so it can't be given")
                for k, v in zip(ks, vals):
                    out[c.inputs[k][1]] = _pushf(out[c.inputs[k][1]], float(v))
                edited += 1
                changed = cam_changed = True
            elif c.name in COORDS and any(d):
                for k, a in enumerate(ax):
                    if a != "-" and c.inputs[k][0] == "const":
                        out[c.inputs[k][1]] = _pushf(out[c.inputs[k][1]], c.inputs[k][2] + d[AXIS[a]])
                        args += 1
                        changed = cam_changed = True
        if changed:
            texts.append("\n".join(out))
        if cam_changed:
            workers.append(w)
        if act_changed:
            actor_workers.append(w)
    if calls:
        raise ValueError(f"no such camera call: {', '.join(sorted(calls))} (cameras.py list <event>)")
    sets, bad, points = [], [], 0
    for off, kind in sorted(blocks.items()):
        pts, why = block_points(ev, off, kind)
        if why:
            if off in data:
                raise ValueError(f"{kind} {off:#x}: {why}, so it can't be given")
            bad.append(f"{kind} at {off:#x}: {why}")
            continue
        if off in data:
            new = data.pop(off)
            if len(new) != len(pts):
                raise ValueError(f"{kind} {off:#x}: {len(new)} points, not {len(pts)}")
            edited += 1
        elif any(d):
            new = [[read_point(ev, p)[a] + d[a] for a in range(3)] for p in pts]
        else:
            points += len(pts)
            continue
        sets += [(p + 4 * a, float(v[a])) for p, v in zip(pts, new) for a in range(3)]
        points += len(pts)
    if data:
        raise ValueError(f"no such camera data: {', '.join(f'{o:#x}' for o in data)}")
    ents = [(x + da[0], y + da[1], z + da[2]) for _, x, y, z in ebp.entrances(ev)] if any(da) else []
    return Moved("\n\n".join(texts) + "\n" if texts else "", workers, args, edited, len(blocks) - len(bad), points,
                 sets, loose, bad, actor_args, actor_workers, actor_loose, ents)


def move(ev: ebp.Event, d: Vec, skip: set[int] = frozenset()) -> Moved:
    return edit(ev, d, skip=skip)


def _pushf(line: str, v: float) -> str:
    indent = line[:len(line) - len(line.lstrip())]
    return f"{indent}pushf {f32_text(f32(v))}"      # an int argument is read as a float anyway


def patch(file: bytes, m: Moved, before: ebp.Event) -> bytes:
    """The built event file with the shared data values set. The shared data keeps its contents in a rebuilt script;
    its place is read from the built file."""
    if not m.sets and not m.entrances:
        return file
    after = ebp.parse(before.path, file)
    out = bytearray(file)
    a = ebp.U32(after.s, 4)                                   # the entrances (ebp.entrances): yaw, x, y, z at +8
    if m.entrances and len(ebp.entrances(after)) != len(m.entrances):
        raise ValueError(f"the built script has {len(ebp.entrances(after))} entrances, not {len(m.entrances)}")
    for i, p in enumerate(m.entrances):
        struct.pack_into("<3f", out, after.c0 + a + 0x20 * i + 12, *p)
    if not m.sets:
        return bytes(out)
    shift = after.c0 + shared_base(after) - (before.c0 + shared_base(before))
    for o, v in m.sets:
        struct.pack_into("<f", out, before.c0 + o + shift, v)
    return bytes(out)


def build_edited(ev: ebp.Event, d: Vec, listing: str = "", calls: dict | None = None,
                 data: dict | None = None, da: Vec = (0.0, 0.0, 0.0)) -> tuple[bytes, Moved, ebp.Built]:
    """The event with its cameras moved and edited and its actors' places moved by da, and the workers of listing
    (built as they are) in it."""
    skip = {b.worker for b in ebp.parse_text(listing) if b.worker is not None}
    m = edit(ev, d, calls, data, skip, da)
    res = ebp.build(ev, listing + "\n" + m.text)
    return patch(res.data, m, ev), m, res


def build_moved(ev: ebp.Event, d: Vec, listing: str = "") -> tuple[bytes, Moved, ebp.Built]:
    return build_edited(ev, d, listing)


def load_edits(path: Path) -> tuple[dict[str, list[float]], dict[str, list[list[float]]]]:
    """A cameras.json (written by tools/blender/ffxo_entities.py): {"calls": {id: [values]}, "data": {offset:
    [[x, y, z], ...]}}."""
    import json
    j = json.loads(path.read_text(encoding="utf-8"))
    return j.get("calls", {}), j.get("data", {})


# ================================================================ for the Blender scene
@dataclass
class Shot:
    """What one function of a worker sets up, as far as the Blender scene shows it."""
    worker: int
    func: int
    calls: list[Call]
    data: dict[int, str]


def shots(ev: ebp.Event) -> list[Shot]:
    out = []
    for w, (_, f) in scan_event(ev).items():
        by: dict[int, list[Call]] = {}
        for c in f.calls:
            by.setdefault(c.func, []).append(c)
        for func, cs in by.items():
            if any(c.name in EDITS or c.name in SPLINES or c.name in POINTS for c in cs):
                ptrs = {c.inputs[0][2] & 0xFFFFFF for c in cs if (c.name in SPLINES or c.name in POINTS)
                        and c.inputs[0][0] == "const" and (c.inputs[0][2] >> 25) & 7 == LOC_SHARED}
                out.append(Shot(w, func, cs, {o: k for o, k in f.data.items() if o in ptrs}))
    return out


def values_as_built(ev: ebp.Event, d: Vec, calls: dict | None = None, data: dict | None = None
                    ) -> tuple[dict[str, list[float]], dict[int, list[Vec]]]:
    """Every editable call's values and every data block's points as a build with this move and these edits makes
    them (what the Blender scene shows)."""
    calls = calls or {}
    data = {int(k, 16): v for k, v in (data or {}).items()}
    vals, pts = {}, {}
    for w, (_, f) in scan_event(ev).items():
        for c in f.calls:
            v = c.values
            if v is None or c.name not in EDITS:
                continue
            if c.id in calls:
                vals[c.id] = [float(x) for x in calls[c.id]]
            else:
                vals[c.id] = [x + d[AXIS[a]] if a in AXIS and c.name in COORDS else x for x, a in zip(v, c.axes)]
        for off, kind in f.data.items():
            if off in pts:
                continue
            ps, why = block_points(ev, off, kind)
            if not why:
                pts[off] = [tuple(x) for x in data[off]] if off in data else \
                    [tuple(read_point(ev, p)[a] + d[a] for a in range(3)) for p in ps]
    return vals, pts


def summary(m: Moved) -> str:
    s = (f"{m.args} camera coordinates moved in workers {', '.join(map(str, m.workers)) or 'none'}, "
         f"{m.points} points in {m.blocks} spline/data blocks")
    if m.edited:
        s += f", {m.edited} calls and blocks placed"
    if m.loose:
        s += f"; not moved (computed): {sum(m.loose.values())} ({', '.join(f'{k} x{n}' for k, n in m.loose.most_common(4))}"
        s += ", ...)" if len(m.loose) > 4 else ")"
    if m.bad:
        s += f"; blocks left as they are: {'; '.join(m.bad)}"
    return s


def actor_summary(m: Moved) -> str:
    s = (f"{m.actor_args} actor coordinates moved in {len(m.actor_workers)} workers, "
         f"{len(m.entrances)} entrances moved")
    if m.actor_loose:
        s += (f"; not moved (computed): {sum(m.actor_loose.values())} "
              f"({', '.join(f'{k} x{n}' for k, n in m.actor_loose.most_common(3))}, ...)")
    return s


# ================================================================ commands
def cmd_list(a) -> None:
    path, d = ebp.load(a.event)
    ev = ebp.parse(path, d)
    for s in shots(ev):
        print(f"worker {s.worker} function {s.func}:")
        for c in s.calls:
            v = c.values
            if c.name in EDITS:
                print(f"  {c.id}: {' '.join(f'{x:g}' for x in v) if v else 'computed'}")
            elif c.name in SPLINES or c.name in POINTS:
                src = c.inputs[0]
                print(f"  {c.id}: data {src[2] & 0xFFFFFF:#x}" if src[0] == "const" else f"  {c.id}: computed data")
            elif c.name in ("camSetScrDpt", "refSetAct"):
                print(f"  {c.id}: {' '.join(str(x[2]) if x[0] == 'const' else 'computed' for x in c.inputs)}")
    print(summary(move(ev, (0.0, 0.0, 0.0))))


def check_event(path: str, d: bytes, mv: Vec, st: Counter, da: Vec = (-3.0, 5.0, 9.5)) -> list[str]:
    ev = ebp.parse(path, d)
    found = scan_event(ev)
    # edit the first editable call of each kind and the first data block outright, move the rest
    calls, data, kinds, named = {}, {}, {}, set()
    for w, (_, f) in found.items():
        kinds.update(f.data)
        for c in f.calls:
            if c.values is not None and c.name in EDITS and c.name not in named:
                named.add(c.name)
                calls[c.id] = [x + 100.0 + i for i, x in enumerate(c.values)]
    for off, kind in sorted(kinds.items()):
        pts, why = block_points(ev, off, kind)
        if not why:
            data[f"{off:#x}"] = [[1.0 + k, 2.0, 3.0] for k in range(len(pts))]
            break
    out, m, _ = build_edited(ev, mv, "", calls, data, da)
    st["actor coordinates"] += m.actor_args
    st["entrances"] += len(m.entrances)
    st["events"] += 1
    st["coordinates"] += m.args
    st["data points"] += m.points
    st["placed"] += m.edited
    st["not moved"] += sum(m.loose.values())
    st["bad blocks"] += len(m.bad)
    if m.args or m.points or m.edited:
        st["events with cameras"] += 1
    probs = []
    new = ebp.parse(path, out)
    want_vals, want_pts = values_as_built(ev, mv, calls, data)
    # every call's values as wanted, the rest of each worker the same
    for w, nw in zip(ev.workers, new.workers):
        a, b = found[w.index][0], ebp.disasm_worker(new, nw)
        if len(a) != len(b):
            probs.append(f"worker {w.index}: {len(a)} lines, {len(b)} after")
            continue
        fa, fb = found[w.index][1], scan(b, w.index)
        touched = {c.inputs[k][1] for c in fa.calls for k, ax in enumerate(axes_of(c.name))
                   if ax != "-" and c.inputs[k][0] == "const" and (c.name in COORDS or c.name in ACTORS
                                                                     or c.id in calls)}
        for ca, cb in zip(fa.calls, fb.calls):
            if ca.name in ACTORS and ca.values is not None:
                want = [f32(x + da[AXIS[a]]) for x, a in zip(ca.values, ca.axes)]
                if cb.values is None or [f32(x) for x in cb.values] != want:
                    probs.append(f"{ca.id}: {cb.values}, not {want}")
            if ca.id in want_vals:
                got = cb.values
                if got is None or [f32(x) for x in got] != [f32(x) for x in want_vals[ca.id]]:
                    probs.append(f"{ca.id}: {got}, not {want_vals[ca.id]}")
        for i, (x, y) in enumerate(zip(a, b)):
            if i not in touched and x.split(" @")[0] != y.split(" @")[0]:
                probs.append(f"worker {w.index} line {i}: {x.strip()!r} -> {y.strip()!r}")
        if len(probs) > 5:
            return probs
    # the shared data: the points as wanted, the rest the same
    ob, nb = ev.c0 + shared_base(ev), new.c0 + shared_base(new)
    want = bytearray(d[ob:ev.c0_end])
    for o, v in m.sets:
        struct.pack_into("<f", want, o - shared_base(ev), v)
    if bytes(want) != out[nb:nb + len(want)]:
        probs.append("shared data differs from the expected")
    want_ents = [tuple(f32(c + da[k]) for k, c in enumerate(e[1:])) for e in ebp.entrances(ev)]
    if [tuple(f32(c) for c in e[1:]) for e in ebp.entrances(new)] != want_ents:
        probs.append("entrances not moved as expected")
    if [e[0] for e in ebp.entrances(new)] != [e[0] for e in ebp.entrances(ev)]:
        probs.append("entrance yaws changed")
    for off, ps in want_pts.items():
        got = [read_point(new, p) for p in block_points(new, off, kinds[off])[0]]
        if [tuple(f32(c) for c in p) for p in got] != [tuple(f32(c) for c in p) for p in ps]:
            probs.append(f"data {off:#x}: points differ")
    return probs


def cmd_check(a) -> None:
    mv = (12.5, -20.0, -7.25)
    st, bad = Counter(), {}
    events = [ebp.load(e) for e in a.events] if a.events else list(ebp.all_events())
    for path, d in events:
        try:
            probs = check_event(path, d, mv, st)
        except Exception as e:  # noqa: BLE001
            probs = [f"{type(e).__name__}: {e}"]
        if probs:
            bad[path] = probs
    print(f"{st['events']} events ({st['events with cameras']} with cameras): {st['coordinates']} coordinates and "
          f"{st['data points']} spline/data points moved by {mv} or placed, {st['placed']} calls and blocks placed; "
          f"{st['not moved']} computed coordinates not moved; {st['bad blocks']} blocks left as they are; "
          f"actors: {st['actor coordinates']} coordinates and {st['entrances']} entrances moved by (-3, 5, 9.5); "
          f"{len(bad)} with problems")
    for p, probs in list(bad.items())[:20]:
        print(f"  {p}: {'; '.join(probs[:3])}")


def main() -> None:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = ap.add_subparsers(dest="cmd", required=True)
    s = sub.add_parser("list")
    s.add_argument("event")
    s.set_defaults(fn=cmd_list)
    s = sub.add_parser("check")
    s.add_argument("events", nargs="*")
    s.set_defaults(fn=cmd_check)
    a = ap.parse_args()
    a.fn(a)


if __name__ == "__main__":
    main()
