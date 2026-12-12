#!/usr/bin/env python3
"""Event script (ATEL) tool for the FFX overhaul mod: plan milestone C2, docs/maps.md.

An event's script is ffx_ps2/ffx/master/jppc/event/obj/<xx>/<event>/<event>.ebp in FFX_Data.vbf. This tool lists the
script's code as text and assembles edited text back into the game's file (docs/re/ffx-exe.md, "Event scripts").

Commands:
  info <event>                    the file's chunks and the script's workers
  disasm <event> <out.atel>       the code as text (--workers 3,7 for only those workers)
  asm <event> <in.atel> <out.ebp> the game's file with the workers in the text rebuilt (workers not in it are kept)
  roundtrip [<event> ...]         list and assemble every worker (every event when none is given): the bytes must come
                                  back identical
  calls <name or hex>             look up call targets by name or ID

<event> is an event name ("nagi0000") or an .ebp path. The original files are read from the lab game's FFX_Data.vbf
(--vbf). Only the standard library is used. The call names come from tools/maps/atel_calls.txt (FFXDataParser, MIT).

The text: one block per worker ("worker 12"), in which "function 3" marks where function 3 starts and "j5:" where
jump 5 of the worker lands. "worker new kind 1" starts a worker to add (1: a person or object; 2: an edge
trigger, such as a map exit; other kinds not yet).
Instructions are indented. Operands:
  pushii -5            16-bit immediate                 pushi 100000      a 32-bit constant (pooled; "@7" pins the slot)
  pushf 1.5            a float constant (pooled)         pushv v12         variable 12 of the script (also popv, ...)
  jmp j5 / cjmp name   a jump label (new names are fine) callpopa setPosition  a call target, by name or "0x0013"
  jsr 4, system 0x12   plain numbers                     op_XX [n]         any opcode by number
  zeros 7              that many 0x00 bytes (padding)
Lines starting with ";" are comments. Variables, the map's entrances and the other tables are kept as in the game file.
Worker numbers in the text (blocks, jsr) are always the game file's own.

Layout when assembling: a worker whose new code fits in its old place is written there (the rest padded with zeros);
otherwise its code goes to the end of the script chunk. Function and jump tables, and the shared int and float
constant tables, are rewritten in place when they do not grow and moved to the end of the chunk when they do. Nothing
else moves (later structures hold offsets that are not all understood), and the chunks after the script shift.
New workers (kind 1) are numbered right after the last kind-1 worker: the game lays out its per-worker structures by
number in kind groups (1, 4, 2/3, 5/6, 0), so each later group starts that many places further on. In each later group
only its first workers move, to the group's end; every reference to a moved worker is renumbered: the header's main
worker, jsr operands, and worker arguments of req-family opcodes, reqwait and calls whose parameter is a worker, when
the value is a constant (found by following the stack; see worker_refs). References computed at run time are left as
they are and reported. The worker table grows over the first worker headers, which move to the end of the chunk; the
worker and actor counts grow. A new worker shares worker 0's variable, constant and shared-data tables; it has private
data (zeros) only if its header asks for it: "worker new kind 1 private 16".
"""
from __future__ import annotations

import argparse
import math
import re
import struct
import sys
from dataclasses import dataclass, field
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE.parent / "vbf"))
import vbf as vbf_mod  # noqa: E402  (tools/vbf/vbf.py)

DEFAULT_VBF = Path(r"F:\FFX_Lab\game\data\FFX_Data.vbf")
EVENT_ROOT = "ffx_ps2/ffx/master/jppc/event/obj/"


# ================================================================ archive access
_vbf: vbf_mod.Vbf | None = None
_vbf_path = DEFAULT_VBF


def archive() -> vbf_mod.Vbf:
    global _vbf
    if _vbf is None:
        if not _vbf_path.exists():
            sys.exit(f"ebp: no archive at {_vbf_path} (give --vbf)")
        _vbf = vbf_mod.Vbf(str(_vbf_path))
    return _vbf


def event_path(name: str) -> str:
    """'nagi0000' -> ffx_ps2/ffx/master/jppc/event/obj/na/nagi0000/nagi0000.ebp"""
    name = name.lower()
    return f"{EVENT_ROOT}{name[:2]}/{name}/{name}.ebp"


def load(spec: str) -> tuple[str, bytes]:
    p = Path(spec)
    if p.suffix.lower() == ".ebp" and p.exists():
        return str(p), p.read_bytes()
    path = event_path(spec)
    for e in archive().entries:
        if e.path.lower() == path:
            return e.path, archive().read(e)
    sys.exit(f"ebp: {path} is not in {_vbf_path}")


def all_events():
    v = archive()
    for e in v.entries:
        low = e.path.lower()
        if low.startswith(EVENT_ROOT) and low.endswith(".ebp") and not low.rsplit("/", 1)[1].startswith("dbg_"):
            yield e.path, v.read(e)


EVENT_IDS = "ffx_ps2/ffx/proj/event/header/eventid.bin"
_event_ids: dict[str, int] | None = None


def event_ids() -> dict[str, int]:
    """Event names to ids (an event's id is also its room's: the room a map exit's 0x0011 takes). eventid.bin holds
    402 entries of (u32 offset, u32 length) of the names (docs/re/ffx-exe.md, "Rooms and events")."""
    global _event_ids
    if _event_ids is None:
        v = archive()
        e = next(e for e in v.entries if e.path.lower() == EVENT_IDS)
        b = v.read(e)
        _event_ids = {}
        for i in range(U32(b, 0) // 8):
            o, n = U32(b, 8 * i), U32(b, 8 * i + 4)
            name = b[o:o + n].split(bytes(1))[0].decode("ascii", "replace") if n else ""
            if name:
                _event_ids.setdefault(name, i)
    return _event_ids


def entrances(ev: "Event") -> list[tuple[float, float, float, float]]:
    """The map's entrances (where another map's exit brings the player): yaw, x, y, z. Script header +0x04 .. +0x08,
    0x20 bytes each: u32, u16, u16, then f32 yaw, x, y, z."""
    a, b = U32(ev.s, 4), U32(ev.s, 8)
    if not a or b < a:               # no entrances (test11, sysfp, ...: the offset is 0)
        return []
    return [struct.unpack_from("<4f", ev.s, a + 0x20 * i + 8) for i in range((b - a) // 0x20)]


# ================================================================ opcodes
NAMES = {
    0x00: "nop", 0x01: "lor", 0x02: "land", 0x03: "or", 0x04: "xor", 0x05: "and", 0x06: "eq", 0x07: "ne",
    0x08: "gtu", 0x09: "ltu", 0x0A: "gt", 0x0B: "lt", 0x0C: "geu", 0x0D: "leu", 0x0E: "ge", 0x0F: "le",
    0x10: "bon", 0x11: "boff", 0x12: "shl", 0x13: "shr", 0x14: "add", 0x15: "sub", 0x16: "mul", 0x17: "div",
    0x18: "mod", 0x19: "not", 0x1A: "neg", 0x1B: "opfixadrs", 0x1C: "bnot", 0x1D: "label", 0x1E: "tag",
    0x25: "popa", 0x26: "pusha", 0x28: "pushx", 0x29: "pushy", 0x2A: "popx", 0x2B: "repush", 0x2C: "popy",
    0x34: "rts", 0x36: "req", 0x37: "reqsw", 0x38: "reqew", 0x3C: "ret", 0x3D: "retn", 0x3E: "rett", 0x3F: "rettn",
    0x40: "halt", 0x41: "pushn", 0x42: "pusht", 0x43: "pushvp", 0x44: "pushfix", 0x54: "dret",
    0x75: "pushainter", 0x77: "reqwait", 0x78: "preqwait", 0x79: "reqchg", 0x7A: "actreq",
    0x9F: "pushv", 0xA0: "popv", 0xA1: "popvl", 0xA2: "pushar", 0xA3: "popar", 0xA4: "poparl", 0xA7: "pusharp",
    0xAD: "pushi", 0xAE: "pushii", 0xAF: "pushf", 0xB0: "jmp", 0xB1: "cjmp", 0xB2: "ncjmp", 0xB3: "jsr",
    0xB5: "call", 0xD5: "popxjmp", 0xD6: "popxcjmp", 0xD7: "popxncjmp", 0xD8: "callpopa", 0xF6: "system",
}
for _i in range(4):
    NAMES[0x59 + _i] = f"popi{_i}"
    NAMES[0x67 + _i] = f"pushi{_i}"
for _i in range(10):
    NAMES[0x5D + _i] = f"popf{_i}"
    NAMES[0x6B + _i] = f"pushf{_i}"
for _i, _n in enumerate(["preq", "preqsw", "preqew"]):
    NAMES[0x39 + _i] = _n
for _i, _n in enumerate(f"{a}{b}" for b in ("", "sw", "ew") for a in ("freq", "treq", "breq", "bfreq", "btreq")):
    NAMES[0x45 + _i] = _n
OPCODES = {v: k for k, v in NAMES.items()}
VAR_OPS = {0x9F, 0xA0, 0xA1, 0xA2, 0xA3, 0xA4, 0xA7}
JUMP_OPS = {0xB0, 0xB1, 0xB2, 0xD5, 0xD6, 0xD7}
CALL_OPS = {0xB5, 0xD8}


def has_arg(op: int) -> bool:
    return op >= 0x80 and op != 0xFF


def load_calls() -> tuple[dict[int, str], dict[str, list[int]]]:
    by_id: dict[int, str] = {}
    by_name: dict[str, list[int]] = {}
    f = HERE / "atel_calls.txt"
    if f.exists():
        for line in f.read_text(encoding="utf-8").splitlines():
            if not line or line.startswith("#"):
                continue
            parts = line.split()
            idx, name = int(parts[0], 16), parts[1] if len(parts) > 1 else "-"
            if name != "-":
                by_id[idx] = name
                by_name.setdefault(name.lower(), []).append(idx)
    return by_id, by_name


CALL_NAME, CALL_ID = load_calls()


# ================================================================ stack effects and worker references
# Values each opcode pops and pushes (FFXDataParser's ScriptOpcode.java, MIT): calls pop their target's parameters.
EFFECT: dict[int, tuple[int, int]] = {
    0x00: (0, 0), 0x19: (1, 1), 0x1A: (1, 1), 0x1B: (0, 0), 0x1C: (1, 1), 0x1D: (0, 0), 0x1E: (0, 0),
    0x25: (1, 0), 0x26: (0, 1), 0x28: (0, 1), 0x29: (0, 1), 0x2A: (1, 0), 0x2B: (1, 2), 0x2C: (1, 0),
    0x34: (0, 0), 0x3C: (0, 0), 0x3D: (1, 0), 0x3E: (0, 0), 0x3F: (1, 0), 0x40: (0, 0), 0x54: (0, 0),
    0x77: (2, 0), 0x78: (2, 0), 0x79: (3, 0), 0x9F: (0, 1), 0xA0: (1, 0), 0xA1: (1, 0), 0xA2: (1, 1),
    0xA3: (2, 0), 0xA4: (2, 0), 0xA7: (1, 1), 0xAD: (0, 1), 0xAE: (0, 1), 0xAF: (0, 1), 0xB0: (0, 0),
    0xB1: (1, 0), 0xB2: (1, 0), 0xB3: (0, 0), 0xD5: (1, 0), 0xD6: (1, 0), 0xD7: (1, 0), 0xF6: (0, 0)}
for _o in range(0x01, 0x19):
    EFFECT[_o] = (2, 1)
for _o in list(range(0x36, 0x3C)) + list(range(0x45, 0x54)):
    EFFECT[_o] = (3, 1)
for _o in range(0x59, 0x67):
    EFFECT[_o] = (1, 0)
for _o in range(0x67, 0x75):
    EFFECT[_o] = (0, 1)
REQ_OPS = set(range(0x36, 0x39)) | set(range(0x45, 0x54))   # (level, worker, function); 0x39..0x3B name party members


def load_params() -> tuple[dict[int, int], dict[int, list[int]]]:
    """Each call target's parameter count, and which parameters are worker numbers (atel_calls.txt)."""
    count: dict[int, int] = {}
    worker: dict[int, list[int]] = {}
    f = HERE / "atel_calls.txt"
    if f.exists():
        for line in f.read_text(encoding="utf-8").splitlines():
            if not line or line.startswith("#"):
                continue
            parts = line.split()
            ps = parts[3].split(",") if len(parts) > 3 else []
            cid = int(parts[0], 16)
            count[cid] = len(ps)
            ws = [i for i, x in enumerate(ps)
                  if x.partition(":")[2] == "worker" or x.lower().startswith("worker") or x.lower().startswith("targetworker")]
            if ws:
                worker[cid] = ws
    return count, worker


CALL_PARAMS, CALL_WORKER_PARAMS = load_params()


def worker_refs(code: bytes, start: int, end: int, targets: set[int]) -> list[tuple[int, str, tuple]]:
    """The worker-number arguments in code[start:end]: (address of the instruction that takes it, what takes it,
    where the value comes from). The source is ("const", address of its pushii, value) or ("run", how it is
    computed at run time). Values are followed through the stack within straight-line code; at a jump target, or after
    an instruction of unknown effect, the stack is forgotten (a value from before is "run")."""
    out = []
    stack: list[tuple] = []
    p = start
    while p < end:
        if p in targets:
            stack = []
        op = code[p]
        arg = U16(code, p + 1) if has_arg(op) else None
        if op in CALL_OPS:
            n = CALL_PARAMS.get(arg)
            pops, pushes = (None, None) if n is None else (n, 1 if op == 0xB5 else 0)
        else:
            pops, pushes = EFFECT.get(op, (None, None))
        if pops is None:
            stack = []
        else:
            have = stack[len(stack) - min(pops, len(stack)):] if pops else []
            inputs = [("run", "unknown")] * (pops - len(have)) + have
            del stack[len(stack) - len(have):]
            takes: list[tuple[int, str]] = []
            if op in REQ_OPS:
                takes = [(1, NAMES[op])]
            elif op == 0x77:
                takes = [(0, "reqwait")]
            elif op in CALL_OPS and arg in CALL_WORKER_PARAMS:
                takes = [(i, CALL_NAME.get(arg, f"{arg:#06x}")) for i in CALL_WORKER_PARAMS[arg]]
            for i, what in takes:
                out.append((p, what, inputs[i]))
            if op == 0x2B:
                stack += [inputs[0], inputs[0]]
            elif op == 0xAE:
                stack.append(("const", p, arg - 0x10000 if arg & 0x8000 else arg))
            elif pushes:
                stack.append(("run", CALL_NAME.get(arg, f"call {arg:#06x}") if op == 0xB5 else NAMES.get(op, f"op_{op:02X}")))
        p += 3 if has_arg(op) else 1
    return out


def remap_workers(code: bytearray, start: int, end: int, targets: set[int], new_of: dict[int, int]) -> list[tuple]:
    """Renumbers the workers named in code[start:end] (constant worker arguments and jsr) by new_of; the worker
    references computed at run time, which are left as they are."""
    run = []
    done: set[int] = set()
    for at, what, src in worker_refs(bytes(code), start, end, targets):
        if src[0] == "const":
            v = src[2]
            if v in new_of and src[1] not in done:
                struct.pack_into("<H", code, src[1] + 1, new_of[v])
                done.add(src[1])
        elif src[1] != "getWorkerIndex":   # getWorkerIndex gives the number the game uses, so it stays right
            run.append((at, what, src[1]))
    p = start
    while p < end:
        op = code[p]
        if op == 0xB3 and U16(code, p + 1) in new_of:
            struct.pack_into("<H", code, p + 1, new_of[U16(code, p + 1)])
        p += 3 if has_arg(op) else 1
    return run


# ================================================================ format
U32 = lambda d, o: struct.unpack_from("<I", d, o)[0]   # noqa: E731
U16 = lambda d, o: struct.unpack_from("<H", d, o)[0]   # noqa: E731

# worker header (0x34 bytes): u16 type, vars, ints, floats, functions, jumps; u32 0, private length, offsets of the
# variable, int, float, function and jump tables, 0, private data, shared data
W_COUNT_INTS, W_COUNT_FLOATS, W_COUNT_FUNCS, W_COUNT_JUMPS = 0x04, 0x06, 0x08, 0x0A
W_OFF_INTS, W_OFF_FLOATS, W_OFF_FUNCS, W_OFF_JUMPS = 0x18, 0x1C, 0x20, 0x24
LOCATIONS = ["save", "battle", "data", "private", "shared", "rI", "event"]
FORMATS = ["u8", "i8", "u16", "i16", "u32", "i32", "f32"]


@dataclass
class Worker:
    index: int
    head: int                 # offset of its header in the script chunk
    type: int
    funcs: list[int]          # code addresses (relative to the code start)
    jumps: list[int]
    start: int = 0            # its code: [start, end) in the code area
    end: int = 0


@dataclass
class Event:
    path: str
    data: bytes               # the whole file
    chunks: list[int]         # the file's chunk table (offsets; 0 = empty), without the end marker
    c0: int                   # script chunk start and end in the file
    c0_end: int
    s: bytes = b""            # the script chunk
    code_start: int = 0
    code_len: int = 0
    workers: list[Worker] = field(default_factory=list)
    ints: list[int] = field(default_factory=list)
    floats: list[int] = field(default_factory=list)     # raw bits
    vars: list[tuple[int, int]] = field(default_factory=list)

    @property
    def code(self) -> bytes:
        """From the code start to the end of the chunk (a rebuilt script may have code after its tables)."""
        return self.s[self.code_start:]


def parse(path: str, d: bytes) -> Event:
    if d[:4] != b"EV01":
        raise ValueError(f"{path}: not an EV01 file")
    chunks = []
    for i in range(15):
        o = U32(d, 4 + 4 * i)
        if o == 0xFFFFFFFF:
            break
        chunks.append(o)
    c0 = chunks[0]
    c0_end = min([o for o in chunks[1:] if o > c0] + [len(d)])
    ev = Event(path, d, chunks, c0, c0_end)
    s = ev.s = d[c0:c0_end]
    ev.code_len, ev.code_start = U32(s, 0), U32(s, 0x30)
    nw = U16(s, 0x34)
    for w in range(nw):
        h = U32(s, 0x38 + 4 * w)
        typ, nvar, nint, nflt, nfun, njmp = struct.unpack_from("<6H", s, h)
        fo, jo = U32(s, h + W_OFF_FUNCS), U32(s, h + W_OFF_JUMPS)
        ev.workers.append(Worker(w, h, typ, [U32(s, fo + 4 * i) for i in range(nfun)],
                                 [U32(s, jo + 4 * i) for i in range(njmp)]))
        if w == 0:
            vo, io, flo = U32(s, h + 0x14), U32(s, h + W_OFF_INTS), U32(s, h + W_OFF_FLOATS)
            ev.ints = [U32(s, io + 4 * i) for i in range(nint)]
            ev.floats = [U32(s, flo + 4 * i) for i in range(nflt)]
            ev.vars = [struct.unpack_from("<II", s, vo + 8 * i) for i in range(nvar)]
    # each worker's code runs from its first entry point to the next worker's (code is laid out in worker order), the
    # last one's to the end of the code; in a rebuilt script, code after that ends where the next table starts
    starts = sorted((min(w.funcs + w.jumps), w.index) for w in ev.workers if w.funcs or w.jumps)
    tables = sorted({U32(s, w.head + o) - ev.code_start for w in ev.workers for o in (W_OFF_FUNCS, W_OFF_JUMPS)}
                    | {len(s) - ev.code_start, ev.code_len})
    for k, (a, wi) in enumerate(starts):
        w = ev.workers[wi]
        w.start = 0 if k == 0 else a
        nxt = starts[k + 1][0] if k + 1 < len(starts) else len(s) - ev.code_start
        w.end = min([nxt] + [t for t in tables if t > a])
    return ev


# ================================================================ text out
def fmt_float(bits: int) -> str:
    f = struct.unpack("<f", struct.pack("<I", bits))[0]
    if math.isnan(f) or math.isinf(f):
        return f"bits:{bits:08X}"
    for n in range(1, 10):
        t = f"{f:.{n}g}"
        if struct.unpack("<I", struct.pack("<f", float(t)))[0] == bits:
            return t if any(c in t for c in ".en") else t + ".0"
    return f"bits:{bits:08X}"


def var_desc(lo: int, hi: int) -> str:
    fmt, loc = (lo >> 28) & 0xF, (lo >> 25) & 0x7
    f = FORMATS[fmt] if fmt < len(FORMATS) else f"fmt{fmt}"
    l = LOCATIONS[loc] if loc < len(LOCATIONS) else f"loc{loc}"
    return f"{l} {f} x{hi & 0xFFFF} at {lo & 0xFFFFFF:#x}" + (" (bit 24)" if lo & 0x01000000 else "")


def disasm_worker(ev: Event, w: Worker) -> list[str]:
    code = ev.code
    first_int: dict[int, int] = {}
    for i, v in enumerate(ev.ints):
        first_int.setdefault(v, i)
    first_flt: dict[int, int] = {}
    for i, v in enumerate(ev.floats):
        first_flt.setdefault(v, i)
    marks: dict[int, list[str]] = {}
    for i, a in enumerate(w.funcs):
        marks.setdefault(a, []).append(f"function {i}")
    for i, a in enumerate(w.jumps):
        marks.setdefault(a, []).append(f"j{i}:")
    for a in marks:
        if not w.start <= a < w.end:
            raise ValueError(f"worker {w.index}: entry {a:#x} outside its code {w.start:#x}..{w.end:#x}")
    out = [f"worker {w.index}  ; type {w.type}, {len(w.funcs)} functions, {len(w.jumps)} jumps"]
    p = w.start
    while p < w.end:
        for m in sorted(marks.get(p, []), key=lambda m: (not m.startswith("function"), m)):
            out.append(m)
        op = code[p]
        if op == 0:      # a run of zeros, up to the next mark
            q = p
            while q < w.end and code[q] == 0 and (q == p or q not in marks):
                q += 1
            out.append(f"    zeros {q - p}")
            p = q
            continue
        name = NAMES.get(op, f"op_{op:02X}")
        if not has_arg(op):
            out.append(f"    {name}")
            p += 1
            continue
        arg = U16(code, p + 1)
        p += 3
        if op == 0xAE:
            out.append(f"    {name} {arg - 0x10000 if arg & 0x8000 else arg}")
        elif op == 0xAD:
            v = ev.ints[arg]
            sv = v - 0x100000000 if v & 0x80000000 else v
            out.append(f"    {name} {sv}" + ("" if first_int[v] == arg else f" @{arg}"))
        elif op == 0xAF:
            v = ev.floats[arg]
            out.append(f"    {name} {fmt_float(v)}" + ("" if first_flt[v] == arg else f" @{arg}"))
        elif op in VAR_OPS:
            out.append(f"    {name} v{arg}")
        elif op in JUMP_OPS:
            out.append(f"    {name} j{arg}")
        elif op in CALL_OPS:
            cname = CALL_NAME.get(arg)
            uniq = cname is not None and len(CALL_ID.get(cname.lower(), [])) == 1 and re.fullmatch(r"[A-Za-z_]\w*", cname)
            out.append(f"    {name} {cname}" if uniq else f"    {name} {arg:#06x}" + (f"  ; {cname}" if cname else ""))
        else:
            out.append(f"    {name} {arg:#x}")
    return out


def disasm(ev: Event, only: set[int] | None = None) -> str:
    name = Path(ev.path).stem
    lines = [f"; {name}: {ev.path}",
             "; Made by tools/maps/ebp.py from the game's own file: keep it out of git (docs/maps.md).",
             f"; {len(ev.workers)} workers, {ev.code_len} bytes of code, {len(ev.ints)} int and {len(ev.floats)} float "
             f"constants, {len(ev.vars)} variables",
             "; variables (kept as in the game file):"]
    lines += [f";   v{i}: {var_desc(lo, hi)}" for i, (lo, hi) in enumerate(ev.vars)]
    for w in ev.workers:
        if only is None or w.index in only:
            lines.append("")
            lines += disasm_worker(ev, w)
    return "\n".join(lines) + "\n"


# ================================================================ text in
@dataclass
class Assembled:
    code: bytes
    funcs: dict[int, int]     # function index -> offset in code
    labels: dict[str, int]    # label -> offset in code
    slots: dict[str, int]     # label -> its slot in the worker's jump table
    nslots: int


@dataclass
class Block:
    worker: int | None        # its number in the game's file; None for a new worker
    kind: int                 # for a new worker
    lines: list[tuple[int, str]]
    name: str = ""            # how messages name it
    private: int = 0          # for a new worker: bytes of private data (zeros), for its private variables

NEW_KINDS = {1, 2}            # kinds that can be added so far (docs/maps.md, "New workers")


def parse_text(text: str) -> list[Block]:
    blocks: list[Block] = []
    seen: set[int] = set()
    cur = None
    new = 0
    for no, raw in enumerate(text.splitlines(), 1):
        line = raw.split(";", 1)[0].strip()
        if not line:
            continue
        m = re.fullmatch(r"worker\s+(\d+)", line)
        if m:
            wi = int(m.group(1))
            if wi in seen:
                raise ValueError(f"line {no}: worker {wi} appears twice")
            seen.add(wi)
            cur = Block(wi, -1, [], f"worker {wi}")
            blocks.append(cur)
            continue
        m = re.fullmatch(r"worker\s+new\s+kind\s+(\d+)(?:\s+private\s+(\d+))?", line)
        if m:
            kind = int(m.group(1))
            if kind not in NEW_KINDS:
                raise ValueError(f"line {no}: only workers of kind {sorted(NEW_KINDS)} can be added so far")
            new += 1
            cur = Block(None, kind, [], f"new worker {new} (line {no})", int(m.group(2) or 0))
            blocks.append(cur)
            continue
        if re.match(r"worker\b", line):
            raise ValueError(f"line {no}: expected 'worker N' or 'worker new kind K [private N]'")
        if cur is None:
            raise ValueError(f"line {no}: code before the first 'worker' line")
        cur.lines.append((no, line))
    return blocks


# The game lays out its per-worker structures by number, in groups: people and objects (kind 1), the scenario
# (kind 4), the player's triggers (2, 3), the other triggers (5, 6), then the subroutines (kind 0) (FUN_0086a830).
GROUPS = [(1,), (4,), (2, 3), (5, 6), (0,)]


def group_of(kind: int) -> int:
    return next(g for g, ks in enumerate(GROUPS) if kind in ks)


def numbering(kinds: list[int], new_kinds: list[int]) -> tuple[dict[int, int], list[int]]:
    """Where each worker goes when workers of new_kinds are added, each after the last worker of its group: each later
    group starts as many places further on as were added before it, and in it only the workers whose places are
    taken move (to the group's end); the others keep their numbers, so as few references as possible change. Also
    the new workers' numbers, in the order of new_kinds."""
    new_of = {i: i for i in range(len(kinds))}
    adds = [sum(1 for k in new_kinds if group_of(k) == g) for g in range(len(GROUPS))]
    first_new = []
    s = shift = 0
    for g in range(len(GROUPS)):
        m = sum(1 for k in kinds if group_of(k) == g)
        if shift:
            places = range(s + shift, s + shift + m)
            stay = {i for i in range(s, s + m) if i in places}
            free = [i for i in places if i not in stay]
            movers = [i for i in range(s, s + m) if i not in stay]
            for old, new in zip(movers, free):
                new_of[old] = new
        first_new.append(s + shift + m)
        shift += adds[g]
        s += m
    added = []
    for k in new_kinds:
        g = group_of(k)
        added.append(first_new[g])
        first_new[g] += 1
    return new_of, added


# header counts by group (all 396 events agree with their workers): +0x14 kinds 2/3, +0x16 kind 4, +0x1C kinds 5/6,
# +0x36 every worker but the subroutines (the "actors"); the kind-1 count is the actors less the three others
HEADER_COUNTS = [(0x14, (2, 3)), (0x16, (4,)), (0x1C, (5, 6)), (0x36, (1, 2, 3, 4, 5, 6))]


def num(s: str) -> int:
    return int(s, 0)


def assemble_worker(ev: Event, w: Worker, lines: list[tuple[int, str]], ints: list[int], floats: list[int]) -> Assembled:
    out = bytearray()
    funcs: dict[int, int] = {}
    labels: dict[str, int] = {}
    refs: list[tuple[int, str]] = []

    def pool(table: list[int], value: int, pin: str | None, no: int, what: str) -> int:
        if pin is not None:
            i = int(pin)
            if i >= len(table) or table[i] != value:
                raise ValueError(f"line {no}: {what} slot @{i} does not hold that value")
            return i
        if value in table:
            return table.index(value)
        table.append(value)
        return len(table) - 1

    for no, line in lines:
        m = re.fullmatch(r"function\s+(\d+)", line)
        if m:
            funcs[int(m.group(1))] = len(out)
            continue
        if line.endswith(":"):
            labels[line[:-1].strip()] = len(out)
            continue
        parts = line.split()
        mn, args = parts[0].lower(), parts[1:]
        if mn == "zeros":
            out += bytes(num(args[0]))
            continue
        if mn.startswith("op_"):
            op = int(mn[3:], 16)
        elif mn in OPCODES:
            op = OPCODES[mn]
        else:
            raise ValueError(f"line {no}: unknown instruction '{parts[0]}'")
        if not has_arg(op):
            if args:
                raise ValueError(f"line {no}: '{mn}' takes no operand")
            out.append(op)
            continue
        if not args:
            raise ValueError(f"line {no}: '{mn}' needs an operand")
        a = args[0]
        pin = args[1][1:] if len(args) > 1 and args[1].startswith("@") else None
        try:
            if op == 0xAE:
                v = num(a)
                if not -0x8000 <= v <= 0xFFFF:
                    raise ValueError(f"line {no}: pushii takes -32768..65535; use pushi")
                arg = v & 0xFFFF
            elif op == 0xAD:
                arg = pool(ints, num(a) & 0xFFFFFFFF, pin, no, "int")
            elif op == 0xAF:
                bits = int(a[5:], 16) if a.startswith("bits:") else struct.unpack("<I", struct.pack("<f", float(a)))[0]
                arg = pool(floats, bits, pin, no, "float")
            elif op in VAR_OPS:
                arg = num(a[1:]) if a.lower().startswith("v") else num(a)
            elif op in JUMP_OPS:
                refs.append((len(out) + 1, a))
                arg = 0
            elif op in CALL_OPS:
                if re.fullmatch(r"(0x)?[0-9A-Fa-f]+", a) and (a.startswith("0x") or a.isdigit()):
                    arg = num(a)
                else:
                    ids = CALL_ID.get(a.lower(), [])
                    if len(ids) != 1:
                        raise ValueError(f"line {no}: call target '{a}' is {'unknown' if not ids else 'ambiguous'}; give its ID")
                    arg = ids[0]
            else:
                arg = num(a)
        except ValueError as e:
            raise ValueError(str(e) if str(e).startswith("line") else f"line {no}: {e}") from None
        if not 0 <= arg <= 0xFFFF:
            raise ValueError(f"line {no}: operand {arg} does not fit 16 bits")
        out += bytes([op]) + struct.pack("<H", arg)
    # jump labels: jN keeps its slot, other names get new slots after the existing ones
    slots: dict[str, int] = {}
    nslots = len(w.jumps)
    for name in list(labels) + [r[1] for r in refs]:
        if name in slots:
            continue
        m = re.fullmatch(r"j(\d+)", name)
        if m and int(m.group(1)) < len(w.jumps):
            slots[name] = int(m.group(1))
        else:
            slots[name] = nslots
            nslots += 1
    for at, name in refs:
        if name not in labels:
            raise ValueError(f"jump to '{name}', which is not defined")
        struct.pack_into("<H", out, at, slots[name])
    return Assembled(bytes(out), funcs, labels, slots, nslots)


W_SIZE = 0x34                 # a worker header
W_PRIVATE_LEN, W_PRIVATE = 0x10, 0x2C
SHARED = [(0x02, 6), (0x14, 12), (0x30, 4)]   # counts and offsets of the variable, int and float tables; shared data


@dataclass
class Built:
    data: bytes
    new_of: dict[int, int]            # each game worker's number in the new file
    added: list[int]                  # the new workers' numbers
    run_refs: list[tuple[int, int, str, str]]   # worker references computed at run time: worker, address, what, how


def targets_of(w: Worker) -> set[int]:
    return set(w.funcs) | set(w.jumps)


def assemble(ev: Event, text: str) -> bytes:
    return build(ev, text).data


def build(ev: Event, text: str) -> Built:
    blocks = parse_text(text)
    ints, floats = list(ev.ints), list(ev.floats)
    s = bytearray(ev.s)
    nw = U16(s, 0x34)
    kinds = [w.type for w in ev.workers]
    if [group_of(k) for k in kinds] != sorted(group_of(k) for k in kinds):
        raise ValueError("the workers are not in the game's kind order (1, 4, 2/3, 5/6, 0)")
    new = [b for b in blocks if b.worker is None]
    k = len(new)
    new_of, added = numbering(kinds, [b.kind for b in new])
    for b in blocks:
        if b.worker is not None and b.worker >= nw:
            raise ValueError(f"worker {b.worker}: the script has {nw} workers (add one with 'worker new kind 1')")
    built: list[tuple[Block, int, Worker, Assembled]] = []   # block, number in the new file, worker it replaces, code
    run_refs: list[tuple[int, int, str, str]] = []
    nxt = iter(added)
    for b in blocks:
        if b.worker is None:
            wi = next(nxt)
            w = Worker(wi, -1, b.kind, [], [])
        else:
            wi, w = new_of[b.worker], ev.workers[b.worker]
        try:
            a = assemble_worker(ev, w, b.lines, ints, floats)
        except ValueError as e:
            raise ValueError(f"{b.name}: {e}") from None
        code = bytearray(a.code)
        run = remap_workers(code, 0, len(code), set(a.funcs.values()) | set(a.labels.values()), new_of) if k else []
        run_refs += [(wi, at, what, how) for at, what, how in run]
        a.code = bytes(code)
        built.append((b, wi, w, a))

    def put_tail(b: bytes) -> int:
        """Appends b (16-aligned) to the chunk; its chunk offset."""
        s.extend(bytes((-len(s)) % 16))
        at = len(s)
        s.extend(b)
        return at

    heads = [w.head for w in ev.workers]
    if k:
        # the worker table (inline at 0x38) grows: the headers in the way move to the end of the chunk
        need = 0x38 + 4 * (nw + k)
        for i in sorted(range(nw), key=lambda i: heads[i]):
            if heads[i] >= need:
                break
            if heads[i] < 0x38 + 4 * nw:
                raise ValueError(f"worker {i}'s header overlaps the worker table")
            heads[i] = put_tail(bytes(s[heads[i]:heads[i] + W_SIZE]))
        gap = [w.head for w in ev.workers if 0x38 + 4 * nw <= w.head < need]
        if gap and min(gap) - (0x38 + 4 * nw) >= 16:
            raise ValueError("something other than worker headers follows the worker table")
        # renumber the references in the workers kept as they are
        edited = {b.worker for b in blocks if b.worker is not None}
        for w in ev.workers:
            if w.index not in edited:
                run = remap_workers(s, ev.code_start + w.start, ev.code_start + w.end,
                                    {ev.code_start + t for t in targets_of(w)}, new_of)
                run_refs += [(new_of[w.index], at - ev.code_start, what, how) for at, what, how in run]
        # new headers: the shared tables of worker 0, private data only if asked for (zeros); functions and jumps
        # filled in below
        tmpl = bytes(s[heads[0]:heads[0] + W_SIZE])
        table = [0] * (nw + k)
        for i in range(nw):
            table[new_of[i]] = heads[i]
        for wi, b in zip(added, new):
            h = bytearray(tmpl)
            struct.pack_into("<H", h, 0, b.kind)
            struct.pack_into("<2H", h, W_COUNT_FUNCS, 0, 0)
            struct.pack_into("<I", h, W_PRIVATE_LEN, b.private)
            struct.pack_into("<I", h, W_PRIVATE, put_tail(bytes(b.private)) if b.private else 0)
            table[wi] = put_tail(bytes(h))
        heads = table
        struct.pack_into(f"<{len(heads)}I", s, 0x38, *heads)
        struct.pack_into("<H", s, 0x34, nw + k)
        for off, ks in HEADER_COUNTS:
            struct.pack_into("<H", s, off, U16(s, off) + sum(1 for b in new if b.kind in ks))
        if U16(s, 0x18) < nw:   # the main worker (0xFFFF: none)
            struct.pack_into("<H", s, 0x18, new_of[U16(s, 0x18)])

    placed: dict[int, tuple[int, bytes, list[int], list[int]]] = {}   # worker -> code address, code, functions, jumps
    for b, wi, w, a in built:
        code = a.code
        nfun = max([len(w.funcs)] + [i + 1 for i in a.funcs])
        missing = [i for i in range(nfun) if i not in a.funcs]
        if missing:
            raise ValueError(f"{b.name}: functions {missing} are missing (every function needs its 'function N' line)")
        # place the code
        if w.head >= 0 and len(code) <= w.end - w.start:
            at_code = w.start
            pad = bytes(w.end - w.start - len(code))
            s[ev.code_start + w.start: ev.code_start + w.end] = bytes(code) + pad
        else:
            at_code = put_tail(bytes(code)) - ev.code_start
        funcs = [at_code + a.funcs[i] for i in range(nfun)]
        jumps = [at_code] * a.nslots   # a slot no label claims points at the worker's first instruction
        for name, i in a.slots.items():
            if name in a.labels:
                jumps[i] = at_code + a.labels[name]
        placed[wi] = (at_code, code, funcs, jumps)
        h = heads[wi]
        for (count_off, table_off, old, tab) in ((W_COUNT_FUNCS, W_OFF_FUNCS, w.funcs, funcs),
                                                 (W_COUNT_JUMPS, W_OFF_JUMPS, w.jumps, jumps)):
            if w.head >= 0 and len(tab) <= len(old):
                struct.pack_into(f"<{len(tab)}I", s, U32(s, h + table_off), *tab)
            else:
                struct.pack_into("<I", s, h + table_off, put_tail(struct.pack(f"<{len(tab)}I", *tab)))
                struct.pack_into("<H", s, h + count_off, len(tab))

    for tab, old, count_off, table_off in ((ints, ev.ints, W_COUNT_INTS, W_OFF_INTS),
                                           (floats, ev.floats, W_COUNT_FLOATS, W_OFF_FLOATS)):
        if len(tab) > len(old):
            at = put_tail(struct.pack(f"<{len(tab)}I", *tab))
            for h in heads:
                struct.pack_into("<I", s, h + table_off, at)
                struct.pack_into("<H", s, h + count_off, len(tab))

    if len(s) > len(ev.s):
        s.extend(bytes((-len(s)) % 16))
    out = rebuild_file(ev, bytes(s))
    check(out, ev, placed, ints, floats, new_of, added, [b.kind for b in new],
          {b.worker for b in blocks if b.worker is not None})
    return Built(out, new_of, added, sorted(run_refs))


def check(out: bytes, ev: Event, placed: dict[int, tuple[int, bytes, list[int], list[int]]], ints: list[int],
          floats: list[int], new_of: dict[int, int], added: list[int], new_kinds: list[int],
          edited: set[int]) -> None:
    """Reads the new file back: every rebuilt worker's tables and code, the constants and the worker counts must be
    as intended, the kinds in the game's order, and every other worker as in the game's file (apart from renumbered
    worker references)."""
    ev2 = parse(ev.path, out)
    k = len(added)
    kinds2 = [w.type for w in ev2.workers]
    if len(ev2.workers) != len(ev.workers) + k or any(U16(ev2.s, off) != sum(1 for x in kinds2 if x in ks)
                                                     for off, ks in HEADER_COUNTS):
        raise ValueError("the written worker counts do not read back as intended")
    if [group_of(x) for x in kinds2] != sorted(group_of(x) for x in kinds2):
        raise ValueError("the written workers are not in the game's kind order")
    if any(kinds2[i] != kind for i, kind in zip(added, new_kinds)):
        raise ValueError("the new workers are not where intended")
    for wi, (at, code, funcs, jumps) in placed.items():
        w = ev2.workers[wi]
        if w.funcs != funcs or w.jumps[:len(jumps)] != jumps or ev2.code[at:at + len(code)] != code:
            raise ValueError(f"worker {wi}: the written file does not read back as assembled")
    for w in ev.workers:
        if w.index in edited:
            continue
        w2 = ev2.workers[new_of[w.index]]
        old = bytearray(ev.code[w.start:w.end])
        if k:
            remap_workers(old, 0, len(old), {t - w.start for t in targets_of(w)}, new_of)
        if (w2.type, w2.funcs, w2.jumps) != (w.type, w.funcs, w.jumps) or ev2.code[w.start:w.end] != old:
            raise ValueError(f"worker {w.index} (now {new_of[w.index]}): changed in the written file")
    if ev2.ints != ints or ev2.floats != floats:
        raise ValueError("the written constant tables do not read back as assembled")
    h0 = ev2.workers[0].head
    for w in ev2.workers:
        if any(ev2.s[w.head + o: w.head + o + n] != ev2.s[h0 + o: h0 + o + n] for o, n in SHARED):
            raise ValueError(f"worker {w.index}: its shared tables differ from worker 0's")
    main = U16(ev.s, 0x18)
    if U16(ev2.s, 0x18) != new_of.get(main, main):
        raise ValueError("the main worker was not renumbered")


def rebuild_file(ev: Event, s: bytes) -> bytes:
    """The file with its script chunk replaced; the chunks after it shift."""
    old_len = ev.c0_end - ev.c0
    new = s + bytes((-len(s)) % 16) if len(s) != old_len else s
    delta = len(new) - old_len
    d = bytearray(ev.data[:ev.c0] + new + ev.data[ev.c0_end:])
    if delta:
        for i in range(15):
            o = U32(d, 4 + 4 * i)
            if o == 0xFFFFFFFF:
                break
            if o > ev.c0:
                struct.pack_into("<I", d, 4 + 4 * i, o + delta)
    return bytes(d)


# ================================================================ commands
def cmd_info(args) -> None:
    path, d = load(args.event)
    ev = parse(path, d)
    print(f"{path}: {len(d)} bytes, chunks at " + ", ".join(f"{o:#x}" for o in ev.chunks))
    print(f"  script chunk {ev.c0:#x}..{ev.c0_end:#x}: {len(ev.workers)} workers, code {ev.code_len} bytes at "
          f"{ev.code_start:#x}, {len(ev.ints)} ints, {len(ev.floats)} floats, {len(ev.vars)} variables")
    for w in ev.workers:
        calls = []
        code = ev.code
        p = w.start
        while p < w.end:
            op = code[p]
            if op in CALL_OPS and has_arg(op):
                cid = U16(code, p + 1)
                if cid in (0x0001, 0x0013) and len(calls) < 2:
                    calls.append(CALL_NAME.get(cid, f"{cid:#06x}"))
            p += 3 if has_arg(op) else 1
        print(f"  worker {w.index:3}: type {w.type}, {len(w.funcs):3} functions, {len(w.jumps):4} jumps, "
              f"code {w.start:#07x}..{w.end:#07x}" + (f"  ({', '.join(calls)})" if calls else ""))


def cmd_disasm(args) -> None:
    path, d = load(args.event)
    ev = parse(path, d)
    only = {int(x) for x in args.workers.split(",")} if args.workers else None
    Path(args.out).parent.mkdir(parents=True, exist_ok=True)
    Path(args.out).write_text(disasm(ev, only), encoding="utf-8")
    print(f"{args.out}: {len(ev.workers) if only is None else len(only)} workers of {Path(path).stem}")


def cmd_asm(args) -> None:
    path, d = load(args.event)
    ev = parse(path, d)
    try:
        out = assemble(ev, Path(args.text).read_text(encoding="utf-8"))
    except ValueError as e:
        sys.exit(f"ebp: {args.text}: {e}")
    Path(args.out).parent.mkdir(parents=True, exist_ok=True)
    Path(args.out).write_bytes(out)
    print(f"{args.out}: {len(out)} bytes ({len(out) - len(d):+} against the game's file)")


def cmd_roundtrip(args) -> None:
    jobs = [load(n) for n in args.events] if args.events else all_events()
    n = same = workers = 0
    for path, d in jobs:
        n += 1
        try:
            ev = parse(path, d)
            text = disasm(ev)
            workers += len(ev.workers)
            out = assemble(ev, text)
            # assemble() only writes what changed; check each worker's code and tables too
            ints, floats = list(ev.ints), list(ev.floats)
            for b in parse_text(text):
                wi = b.worker
                a = assemble_worker(ev, w := ev.workers[wi], b.lines, ints, floats)
                if a.code != ev.code[w.start:w.end]:
                    raise ValueError(f"worker {wi}: code differs")
                if [w.start + a.funcs[i] for i in range(len(w.funcs))] != w.funcs:
                    raise ValueError(f"worker {wi}: function addresses differ")
                if any(w.start + a.labels[f"j{i}"] != addr for i, addr in enumerate(w.jumps)):
                    raise ValueError(f"worker {wi}: jump addresses differ")
            if ints != ev.ints or floats != ev.floats:
                raise ValueError("constant tables differ")
            if out != d:
                raise ValueError("file differs")
            same += 1
        except (ValueError, KeyError, IndexError) as e:
            print(f"  {path}: {e}")
    print(f"{n} events, {workers} workers: {same} list and assemble back byte-identical")


def cmd_calls(args) -> None:
    q = args.query.lower()
    for idx, name in sorted(CALL_NAME.items()):
        if q in name.lower() or q.lstrip("0x") == f"{idx:x}".lstrip("0") or q == f"{idx:04x}":
            print(f"{idx:#06x} {name}")


def main() -> None:
    global _vbf_path
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--vbf", type=Path, default=DEFAULT_VBF, help="the game's FFX_Data.vbf")
    sub = ap.add_subparsers(dest="cmd", required=True)
    p = sub.add_parser("info"); p.add_argument("event"); p.set_defaults(fn=cmd_info)
    p = sub.add_parser("disasm"); p.add_argument("event"); p.add_argument("out")
    p.add_argument("--workers", help="comma-separated worker numbers"); p.set_defaults(fn=cmd_disasm)
    p = sub.add_parser("asm"); p.add_argument("event"); p.add_argument("text"); p.add_argument("out")
    p.set_defaults(fn=cmd_asm)
    p = sub.add_parser("roundtrip"); p.add_argument("events", nargs="*"); p.set_defaults(fn=cmd_roundtrip)
    p = sub.add_parser("calls"); p.add_argument("query"); p.set_defaults(fn=cmd_calls)
    args = ap.parse_args()
    _vbf_path = args.vbf
    args.fn(args)


if __name__ == "__main__":
    main()
