#!/usr/bin/env python3
"""Event text for the FFX overhaul mod: plan milestone C2, docs/maps.md "New text".

The HD game reads a map's lines from a file of their own per language, beside the event script:
  ffx_ps2/ffx/master/jppc/event/obj/na/nagi0000/nagi0000.ebp     the script
  ffx_ps2/ffx/master/new_uspc/event/obj_ps3/na/nagi0000/nagi0000.bin   its English lines (as the game opens them)
(The script's EV01 table holds a copy of the lines too, chunk 4 at +0x14, but the game does not show those.) A text
file is an index of two 4-byte entries per line (u16 offset from the file start, a byte that is 0x80 when the line
has page breaks, the number of choices), then the encoded lines. This tool lists them and appends new ones; the
game's own lines are never rewritten.

Lines are written in Fahrenheit's text notation ({LF}, {BREAK}, {CHOICE:00}, {MACRO:06:29}, ...; a field line starts
with {LF}, as the game's do) and encoded by Fahrenheit's fhdedit (LGPL, run as a program; --fhdedit), with the
English macro dictionary read from FFX_Data.vbf.

  python tools/maps/text.py list <event> [out.txt]   every line, numbered from 0 (as displayFieldString takes them)
  python tools/maps/text.py try <event> "<line>"...  encode lines and show what they decode back to
"""
from __future__ import annotations

import argparse
import struct
import subprocess
import sys
import tempfile
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
import ebp  # noqa: E402

FHDEDIT = Path(r"F:\FFX_Lab\game\fahrenheit\bin\fhdedit.exe")
MACRO_DICT = "ffx_ps2/ffx/master/new_uspc/menu/macrodic.dcp"
EN_CHUNK = 4                  # the EV01 table entry of the script's own copy of the English lines (not shown)
LANG = "us"                   # new_<LANG>pc: the English lines
ARGS = ["-e", "GAME", "-l", "English", "-it", "COM_X2", "-g", "FFX"]


def _run(cmd: list[str]) -> None:
    r = subprocess.run(cmd, capture_output=True, text=True)
    if r.returncode != 0 or "Unhandled exception" in r.stdout + r.stderr:
        raise ValueError(f"fhdedit failed: {(r.stdout + r.stderr).strip().splitlines()[:2]}")


def _dict(tmp: Path) -> Path:
    p = tmp / "macrodic.dcp"
    if not p.exists():
        v = ebp.archive()
        e = next(e for e in v.entries if e.path.lower() == MACRO_DICT)
        p.write_bytes(v.read(e))
    return p


def chunk(data: bytes, i: int = EN_CHUNK) -> tuple[int, int]:
    """Start and end of chunk i of an EV01 file."""
    table = []
    for k in range(15):
        o = ebp.U32(data, 4 + 4 * k)
        if o == 0xFFFFFFFF:
            break
        table.append(o)
    start = table[i]
    return start, min([o for o in table if o > start] + [len(data)])


def count(text_chunk: bytes) -> int:
    return ebp.U16(text_chunk, 0) // 8


def decode(text_chunk: bytes) -> list[str]:
    with tempfile.TemporaryDirectory() as t:
        tmp = Path(t)
        (tmp / "in.bin").write_bytes(text_chunk)
        _run([str(FHDEDIT), "decompile", "-i", str(tmp / "in.bin"), "-o", str(tmp), *ARGS])
        out = (tmp / "in.bin.txt").read_text(encoding="utf-8")
    lines = out.split("{END}")
    return [s.lstrip("\r\n") for s in lines[:count(text_chunk)]]


def encode(lines: list[str]) -> list[bytes]:
    """Each line encoded, with its end byte."""
    if not lines:
        return []
    for s in lines:
        if "{END}" in s or "\n" in s:
            raise ValueError(f"a line holds {{END}} or a line break (use {{LF}}): {s!r}")
    with tempfile.TemporaryDirectory() as t:
        tmp = Path(t)
        (tmp / "out").mkdir()
        (tmp / "in.txt").write_text("".join(s + "{END}\n" for s in lines), encoding="utf-8")
        _run([str(FHDEDIT), "compile", "-i", str(tmp / "in.txt"), "-o", str(tmp / "out"), "-m", str(_dict(tmp)), *ARGS])
        b = next((tmp / "out").iterdir()).read_bytes()
    offs = [ebp.U16(b, 8 * i) for i in range(len(lines))] + [len(b)]
    out = [b[offs[i]:offs[i + 1]] for i in range(len(lines))]
    if count(b) != len(lines) or any(not s.endswith(b"\x00") for s in out):
        raise ValueError("fhdedit's output does not read as the lines given")
    return out


def append(text_chunk: bytes, lines: list[str]) -> tuple[bytes, int]:
    """The chunk with the lines added after the game's; the number of the first new line."""
    n = count(text_chunk)
    new = encode(lines)
    k = len(new)
    old_data = text_chunk[8 * n:]
    index = bytearray()
    for i in range(n):
        off, b2, b3 = struct.unpack_from("<HBB", text_chunk, 8 * i)
        if struct.unpack_from("<HBB", text_chunk, 8 * i + 4) != (off, b2, b3):
            raise ValueError(f"line {i}: its two index entries differ")
        index += struct.pack("<HBBHBB", off + 8 * k, b2, b3, off + 8 * k, b2, b3)
    at = 8 * (n + k) + len(old_data)
    data = bytearray()
    for s, b in zip(lines, new):
        e = struct.pack("<HBB", at + len(data), 0x80 if "{BREAK}" in s else 0, s.count("{CHOICE"))
        index += e + e
        data += b
    out = bytes(index) + old_data + bytes(data)
    out += bytes((-len(out)) % 16)
    if len(out) > 0xFFFF:
        raise ValueError(f"the text chunk would be {len(out)} bytes; line offsets are 16-bit")
    return out, n


def text_path(event_path: str, lang: str = LANG) -> str:
    """The archive path of an event's lines in a language (the file the HD game reads them from)."""
    p = event_path.replace("\\", "/")
    if "/jppc/event/obj/" not in p or not p.endswith(".ebp"):
        raise ValueError(f"{event_path}: not an event script path (…/jppc/event/obj/…/<event>.ebp)")
    return p.replace("/jppc/event/obj/", f"/new_{lang}pc/event/obj_ps3/")[:-4] + ".bin"


def load(event: str, lang: str = LANG) -> tuple[str, bytes]:
    """The archive path and bytes of an event's lines (event: a name such as nagi0000, or its script's path)."""
    path, _ = ebp.load(event)
    tp = text_path(path, lang)
    v = ebp.archive()
    e = next((e for e in v.entries if e.path.lower() == tp.lower()), None)
    if e is None:
        raise ValueError(f"{event}: no {tp} in the archive")
    return e.path, v.read(e)


def add_lines(text_file: bytes, lines: list[str]) -> tuple[bytes, int]:
    """A text file with lines added after the game's; the number of the first one. Checked by decoding the result."""
    if not lines:
        return text_file, count(text_file)
    out, first = append(text_file, lines)
    back, old = decode(out), decode(text_file)
    if back[:first] != old or [b.replace(chr(13), "") for b in back[first:]] != lines:
        raise ValueError("the new text does not decode back as intended")
    return out, first


def main() -> None:
    global FHDEDIT
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--vbf", type=Path, default=ebp.DEFAULT_VBF)
    ap.add_argument("--fhdedit", type=Path, default=FHDEDIT)
    sub = ap.add_subparsers(dest="cmd", required=True)
    p = sub.add_parser("list"); p.add_argument("event"); p.add_argument("out", nargs="?")
    p = sub.add_parser("try"); p.add_argument("event"); p.add_argument("lines", nargs="+")
    args = ap.parse_args()
    ebp._vbf_path, FHDEDIT = args.vbf, args.fhdedit
    path, d = load(args.event)
    if args.cmd == "list":
        text = "".join(f"{i}: {s}\n" for i, s in enumerate(decode(d)))
        if args.out:
            Path(args.out).write_text(text, encoding="utf-8")
            print(f"{args.out}: {text.count(chr(10))} lines of {path}")
        else:
            sys.stdout.buffer.write(text.encode("utf-8"))
    else:
        out, first = add_lines(d, args.lines)
        for i, s in enumerate(args.lines):
            print(f"{first + i}: {s}")
        print(f"{path}: {len(out) - len(d):+} bytes; decodes back as given")


if __name__ == "__main__":
    main()
