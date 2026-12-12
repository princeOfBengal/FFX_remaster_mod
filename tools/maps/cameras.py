#!/usr/bin/env python3
"""A map's cameras, moved with a reshaped map (plan milestone C3, docs/maps.md "Cameras for a reshaped map").

  python tools/maps/cameras.py list <event>            what its camera calls place, and what can't be moved
  python tools/maps/cameras.py check [<event> ...]     move every event's cameras and check the result (all events
                                                        when none is given)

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
look-at point (refSetAct, camSetPolar, camSetBtlPolar, ...) need nothing.

move() moves those coordinates by (x, y, z) in game units, as the mod's `where` prints them (y points down: a map
raised 20 units is moved by (0, -20, 0)). A coordinate the script computes or reads from a variable can't be moved;
those are reported. Workers given in a location's own script listing are taken as they are.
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
import ebp  # noqa: E402

COORDS: dict[str, str] = {}          # call -> the axis of each parameter ("-": not a coordinate)
for _p in ("cam", "ref"):
    COORDS.update({f"{_p}SetPos": "xyz", f"{_p}SetFilter": "xzxz-", f"{_p}SetFilter2": "xzxz-",
                   f"{_p}SetFilterY": "yy-", f"{_p}SetFilterY2": "yy-", f"{_p}SetHypot": "xz----",
                   f"{_p}SetHypot2": "xyz---", f"{_p}SetHypot3": "xyz---"})
COORDS.update({"camSetDataPointHypot": "--xz", "camSetDataPointHypot2": "--xz"})
SPLINES = {"refSetSplineFilter", "refSetSplineFilter2", "camSetSpline2"}           # parameter 0
POINTS = {"camSetDataPoint", "camSetDataPoint2", "camSetDataPointHypot", "camSetDataPointHypot2"}   # parameter 0
AXIS = {"x": 0, "y": 1, "z": 2}
LOC_SHARED = 4


@dataclass
class Found:
    args: list[tuple[int, str, str]] = field(default_factory=list)    # (line index, axis, call)
    data: dict[int, str] = field(default_factory=dict)                # shared data offset -> "spline" / "points"
    loose: Counter = field(default_factory=Counter)                   # what can't be moved, by reason
    calls: Counter = field(default_factory=Counter)


def _call_id(target: str) -> int | None:
    if target.lower().startswith("0x"):
        return int(target, 16)
    ids = ebp.CALL_ID.get(target.lower())
    return ids[0] if ids else None


def scan(lines: list[str]) -> Found:
    """The world coordinates the camera calls in a worker's listing take, followed through the stack within
    straight-line code (as ebp.worker_refs does): only constants pushed for the call can be moved."""
    f = Found()
    stack: list[tuple] = []          # ("const", line index, value) or ("run", what)
    for i, raw in enumerate(lines):
        line = raw.split(";")[0].strip()
        if not line or line.startswith("worker"):
            continue
        if line.startswith("function") or line.endswith(":"):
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
            if name in COORDS or name in SPLINES or name in POINTS:
                f.calls[name] += 1
            for k, ax in enumerate(COORDS.get(name, "")):
                if ax == "-":
                    continue
                if inputs[k][0] == "const":
                    f.args.append((inputs[k][1], ax, name))
                else:
                    f.loose[f"{name} {ax} from {inputs[k][1]}"] += 1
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


def move_lines(lines: list[str], f: Found, d: tuple[float, float, float]) -> list[str]:
    out = list(lines)
    for i, ax, _ in f.args:
        parts = out[i].split(";")[0].split()
        v = float(parts[1]) if parts[0] == "pushf" else int(parts[1], 0)
        indent = out[i][:len(out[i]) - len(out[i].lstrip())]
        out[i] = f"{indent}pushf {f32_text(f32(v + d[AXIS[ax]]))}"      # an int argument is read as a float anyway
    return out


def shared_base(ev: ebp.Event) -> int:
    """Offset of the shared data in the script chunk (every worker's header names the same)."""
    return ebp.U32(ev.s, ev.workers[0].head + 0x30)


def data_floats(ev: ebp.Event, data: dict[int, str]) -> tuple[list[tuple[int, int]], list[str]]:
    """The coordinates in the shared data blocks: (offset in the script chunk, axis), and the blocks that don't
    look as expected (left as they are)."""
    base, out, bad = shared_base(ev), [], []
    for off, kind in sorted(data.items()):
        o = base + off
        if o + 16 > len(ev.s):
            bad.append(f"{kind} at {off:#x}: past the script")
            continue
        n = ebp.U32(ev.s, o)
        stride = 16 if kind == "spline" else 0x30
        if not 1 <= n <= 256 or o + 16 + n * stride > len(ev.s):
            bad.append(f"{kind} at {off:#x}: count {n}")
            continue
        recs = [struct.unpack_from("<12f", ev.s, o + 16 + k * stride) for k in range(n)] if kind == "points" else \
            [struct.unpack_from("<4f", ev.s, o + 16 + k * stride) for k in range(n)]
        if kind == "points" and any(r[7] != 0.0 or r[9:] != (0.0, 0.0, 0.0) for r in recs):
            bad.append(f"points at {off:#x}: a record not of the usual shape")
            continue
        if any(abs(c) > 1e5 or c != c for r in recs for c in r[:3]):
            bad.append(f"{kind} at {off:#x}: a coordinate out of range")
            continue
        out += [(o + 16 + k * stride + 4 * a, a) for k in range(n) for a in range(3)]
    return out, bad


@dataclass
class Moved:
    text: str                                   # listing of the workers with moved camera coordinates
    workers: list[int]
    args: int
    blocks: int
    points: int
    floats: list[tuple[int, int]]               # shared data coordinates: (offset in the script chunk, axis)
    loose: Counter
    bad: list[str]


def move(ev: ebp.Event, d: tuple[float, float, float], skip: set[int] = frozenset()) -> Moved:
    """The camera coordinates of the event's own workers (but those in skip) moved by d: a listing for ebp.build
    and the shared data coordinates for patch()."""
    texts, workers, args, data, loose = [], [], 0, {}, Counter()
    for w in ev.workers:
        if w.index in skip:
            continue
        lines = ebp.disasm_worker(ev, w)
        f = scan(lines)
        loose += f.loose
        data.update(f.data)
        if f.args:
            texts.append("\n".join(move_lines(lines, f, d)))
            workers.append(w.index)
            args += len(f.args)
    floats, bad = data_floats(ev, data)
    blocks = len(data) - len(bad)
    return Moved("\n\n".join(texts) + "\n" if texts else "", workers, args, blocks, len(floats) // 3, floats, loose,
                 bad)


def patch(file: bytes, m: Moved, d: tuple[float, float, float], before: ebp.Event) -> bytes:
    """The built event file with the shared data coordinates moved too. The shared data keeps its contents in a
    rebuilt script; its place is read from the built file."""
    if not m.floats:
        return file
    after = ebp.parse(before.path, file)
    shift = after.c0 + shared_base(after) - (before.c0 + shared_base(before))
    out = bytearray(file)
    for o, a in m.floats:
        p = before.c0 + o + shift
        v = struct.unpack_from("<f", out, p)[0]
        struct.pack_into("<f", out, p, v + d[a])
    return bytes(out)


def build_moved(ev: ebp.Event, d: tuple[float, float, float], listing: str = "") -> tuple[bytes, Moved, ebp.Built]:
    """The event with its cameras moved, and the workers of listing (built as they are) in it."""
    skip = {b.worker for b in ebp.parse_text(listing) if b.worker is not None}
    m = move(ev, d, skip)
    res = ebp.build(ev, listing + "\n" + m.text)
    return patch(res.data, m, d, ev), m, res


def summary(m: Moved) -> str:
    s = (f"{m.args} camera coordinates in workers {', '.join(map(str, m.workers)) or 'none'}, "
         f"{m.points} points in {m.blocks} spline/data blocks")
    if m.loose:
        s += f"; not moved (computed): {sum(m.loose.values())} ({', '.join(f'{k} x{n}' for k, n in m.loose.most_common(4))}"
        s += ", ...)" if len(m.loose) > 4 else ")"
    if m.bad:
        s += f"; blocks left as they are: {'; '.join(m.bad)}"
    return s


# ================================================================ commands
def cmd_list(a) -> None:
    path, d = ebp.load(a.event)
    ev = ebp.parse(path, d)
    total = Counter()
    for w in ev.workers:
        f = scan(ebp.disasm_worker(ev, w))
        if f.calls:
            total += f.calls
            print(f"worker {w.index}: {sum(f.calls.values())} calls ({', '.join(f'{k} x{n}' for k, n in f.calls.most_common())})"
                  f", {len(f.args)} coordinates" + (f", data {', '.join(f'{k} {o:#x}' for o, k in f.data.items())}" if f.data else ""))
    print(summary(move(ev, (0.0, 0.0, 0.0))))


def check_event(path: str, d: bytes, mv: tuple[float, float, float], st: Counter) -> list[str]:
    ev = ebp.parse(path, d)
    out, m, _ = build_moved(ev, mv)
    st["events"] += 1
    st["coordinates"] += m.args
    st["data points"] += m.points
    st["not moved"] += sum(m.loose.values())
    st["bad blocks"] += len(m.bad)
    if m.args or m.points:
        st["events with cameras"] += 1
    probs = []
    if out == d and (m.args or m.points):
        probs.append("nothing changed")
    new = ebp.parse(path, out)
    # every found coordinate moved by mv, the rest of each worker the same
    for w, nw in zip(ev.workers, new.workers):
        a, b = ebp.disasm_worker(ev, w), ebp.disasm_worker(new, nw)
        f = scan(a)
        if len(a) != len(b):
            probs.append(f"worker {w.index}: {len(a)} lines, {len(b)} after")
            continue
        moved = {i: ax for i, ax, _ in f.args}
        for i, (x, y) in enumerate(zip(a, b)):
            if i in moved:
                vx = float(x.split(";")[0].split()[1].split("@")[0])
                vy = float(y.split(";")[0].split()[1])
                want = f32(vx + mv[AXIS[moved[i]]])
                if f32(vy) != want:
                    probs.append(f"worker {w.index} line {i}: {vx} -> {vy}, not {want}")
            elif x.split(" @")[0] != y.split(" @")[0]:
                probs.append(f"worker {w.index} line {i}: {x.strip()!r} -> {y.strip()!r}")
            if len(probs) > 5:
                return probs
    # the shared data: the moved coordinates moved, the rest the same
    ob, nb = ev.c0 + shared_base(ev), new.c0 + shared_base(new)
    old_sh, new_sh = d[ob:ev.c0_end], out[nb:new.c0_end]
    want = bytearray(old_sh)
    for o, ax in m.floats:
        p = o - shared_base(ev)
        struct.pack_into("<f", want, p, struct.unpack_from("<f", want, p)[0] + mv[ax])
    if bytes(want) != new_sh[:len(want)]:
        probs.append("shared data differs from the expected move")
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
          f"{st['data points']} spline/data points moved by {mv}; {st['not moved']} computed coordinates not moved; "
          f"{st['bad blocks']} blocks left as they are; {len(bad)} with problems")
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
