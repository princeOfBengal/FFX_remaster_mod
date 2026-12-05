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
jump 5 of the worker lands. Instructions are indented. Operands:
  pushii -5            16-bit immediate                 pushi 100000      a 32-bit constant (pooled; "@7" pins the slot)
  pushf 1.5            a float constant (pooled)         pushv v12         variable 12 of the script (also popv, ...)
  jmp j5 / cjmp name   a jump label (new names are fine) callpopa setPosition  a call target, by name or "0x0013"
  jsr 4, system 0x12   plain numbers                     op_XX [n]         any opcode by number
  zeros 7              that many 0x00 bytes (padding)
Lines starting with ";" are comments. Variables, the map's entrances and the other tables are kept as in the game file.

Layout when assembling: a worker whose new code fits in its old place is written there (the rest padded with zeros);
otherwise its code goes to the end of the script chunk. Function and jump tables, and the shared int and float
constant tables, are rewritten in place when they do not grow and moved to the end of the chunk when they do. Nothing
else moves (later structures hold offsets that are not all understood), and the chunks after the script shift.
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
        return self.s[self.code_start:self.code_start + self.code_len]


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
    # each worker's code runs from its first entry point to the next worker's (code is laid out in worker order)
    starts = sorted((min(w.funcs + w.jumps), w.index) for w in ev.workers if w.funcs or w.jumps)
    for k, (a, wi) in enumerate(starts):
        w = ev.workers[wi]
        w.start = 0 if k == 0 else a
        w.end = starts[k + 1][0] if k + 1 < len(starts) else ev.code_len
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


def parse_text(text: str) -> dict[int, list[tuple[int, str]]]:
    blocks: dict[int, list[tuple[int, str]]] = {}
    cur = None
    for no, raw in enumerate(text.splitlines(), 1):
        line = raw.split(";", 1)[0].strip()
        if not line:
            continue
        m = re.fullmatch(r"worker\s+(\d+)", line)
        if m:
            cur = int(m.group(1))
            if cur in blocks:
                raise ValueError(f"line {no}: worker {cur} appears twice")
            blocks[cur] = []
            continue
        if cur is None:
            raise ValueError(f"line {no}: code before the first 'worker' line")
        blocks[cur].append((no, line))
    return blocks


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


def assemble(ev: Event, text: str) -> bytes:
    blocks = parse_text(text)
    ints, floats = list(ev.ints), list(ev.floats)
    built: dict[int, Assembled] = {}
    for wi, lines in blocks.items():
        if wi >= len(ev.workers):
            raise ValueError(f"worker {wi}: the script has {len(ev.workers)} workers (adding workers is not supported yet)")
        try:
            built[wi] = assemble_worker(ev, ev.workers[wi], lines, ints, floats)
        except ValueError as e:
            raise ValueError(f"worker {wi}: {e}") from None

    s = bytearray(ev.s)
    tail = bytearray()
    placed: dict[int, tuple[int, bytes, list[int], list[int]]] = {}   # worker -> code address, code, functions, jumps
    base = (len(s) + 15) & ~15

    def put_tail(b: bytes) -> int:
        """Appends b (16-aligned) after the chunk; its chunk offset."""
        tail.extend(bytes((-len(tail)) % 16))
        at = base + len(tail)
        tail.extend(b)
        return at

    def all_workers(off: int, value: int, fmt: str) -> None:
        for w in ev.workers:
            struct.pack_into(fmt, s, w.head + off, value)

    for wi, a in built.items():
        w = ev.workers[wi]
        code = a.code
        nfun = max([len(w.funcs)] + [i + 1 for i in a.funcs])
        missing = [i for i in range(nfun) if i not in a.funcs]
        if missing:
            raise ValueError(f"worker {wi}: functions {missing} are missing (every function needs its 'function N' line)")
        # place the code
        if len(code) <= w.end - w.start:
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
        for (count_off, table_off, old, new) in ((W_COUNT_FUNCS, W_OFF_FUNCS, w.funcs, funcs),
                                                 (W_COUNT_JUMPS, W_OFF_JUMPS, w.jumps, jumps)):
            blob = struct.pack(f"<{len(new)}I", *new)
            if len(new) <= len(old):
                struct.pack_into(f"<{len(new)}I", s, U32(s, w.head + table_off), *new)
            else:
                struct.pack_into("<I", s, w.head + table_off, put_tail(blob))
                struct.pack_into("<H", s, w.head + count_off, len(new))

    for table, old, count_off, table_off in ((ints, ev.ints, W_COUNT_INTS, W_OFF_INTS),
                                             (floats, ev.floats, W_COUNT_FLOATS, W_OFF_FLOATS)):
        if len(table) > len(old):
            all_workers(table_off, put_tail(struct.pack(f"<{len(table)}I", *table)), "<I")
            all_workers(count_off, len(table), "<H")

    if tail:
        tail.extend(bytes((-len(tail)) % 16))
        s = s + bytes(base - len(s)) + tail
    out = rebuild_file(ev, bytes(s))
    check(out, placed, ints, floats)
    return out


def check(out: bytes, placed: dict[int, tuple[int, bytes, list[int], list[int]]], ints: list[int], floats: list[int]) -> None:
    """Reads the new file back: every rebuilt worker's tables and code, and the constants, must be where intended."""
    chunks = [U32(out, 4 + 4 * i) for i in range(15)]
    s = out[chunks[0]:]
    cs = U32(s, 0x30)
    for wi, (at, code, funcs, jumps) in placed.items():
        h = U32(s, 0x38 + 4 * wi)
        nfun, njmp = struct.unpack_from("<2H", s, h + W_COUNT_FUNCS)
        fo, jo = U32(s, h + W_OFF_FUNCS), U32(s, h + W_OFF_JUMPS)
        got_f = [U32(s, fo + 4 * i) for i in range(nfun)]
        got_j = [U32(s, jo + 4 * i) for i in range(njmp)]
        if got_f != funcs or got_j[:len(jumps)] != jumps or s[cs + at: cs + at + len(code)] != code:
            raise ValueError(f"worker {wi}: the written file does not read back as assembled")
    h0 = U32(s, 0x38)
    ni, nf = struct.unpack_from("<2H", s, h0 + W_COUNT_INTS)
    if [U32(s, U32(s, h0 + W_OFF_INTS) + 4 * i) for i in range(ni)] != ints or             [U32(s, U32(s, h0 + W_OFF_FLOATS) + 4 * i) for i in range(nf)] != floats:
        raise ValueError("the written constant tables do not read back as assembled")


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
            for wi, lines in parse_text(text).items():
                a = assemble_worker(ev, w := ev.workers[wi], lines, ints, floats)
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
