#!/usr/bin/env python3
"""Read-only tool for the FFX/X-2 HD Remaster VBF archives (FFX_Data.vbf, FFX2_Data.vbf, metamenu.vbf).

On-disk layout (worked out from the files; all little-endian):

    0x00  char[4]  magic "SRYK"
    0x04  u32      header_length      (file data starts at or after this offset)
    0x08  u64      file_count (N)
    0x10  N * 16   MD5 of each file path (see verify)
    ....  N * 32   entries: u32 first_block, u32 unknown (equals first_block so far),
                            u64 size, u64 data_offset, u64 name_offset
    ....  u32      name_table_size (includes these 4 bytes)
    ....  ...      NUL-terminated UTF-8 paths, addressed by name_offset (relative to the byte after the u32)
    ....  u16[]    one entry per 64 KiB block: stored size of that block, 0 meaning 0x10000.
                   A block whose stored size is smaller than its uncompressed size is zlib-compressed.

Usage:
    vbf.py list    <archive.vbf> [--out list.tsv]
    vbf.py tree    <archive.vbf> [--depth 4]
    vbf.py extract <archive.vbf> <glob> <out_dir>
    vbf.py verify  <archive.vbf>          (checks every entry's MD5 slot against its path)
"""
from __future__ import annotations

import argparse
import fnmatch
import hashlib
import os
import struct
import sys
import zlib
from collections import Counter
from dataclasses import dataclass

BLOCK = 0x10000


@dataclass(frozen=True)
class Entry:
    index: int
    path: str
    size: int
    offset: int
    first_block: int


class Vbf:
    def __init__(self, path: str):
        self.path = path
        self._f = open(path, "rb")
        head = self._f.read(0x10)
        magic, self.header_length, count = struct.unpack_from("<4sIQ", head)
        if magic != b"SRYK":
            raise ValueError(f"{path}: not a VBF archive (magic {magic!r})")
        self._f.seek(0)
        hdr = self._f.read(self.header_length)

        self.hashes = [hdr[0x10 + 16 * i: 0x20 + 16 * i] for i in range(count)]
        entries_off = 0x10 + 16 * count
        names_off = entries_off + 32 * count
        name_table_size = struct.unpack_from("<I", hdr, names_off)[0]
        names = hdr[names_off + 4: names_off + name_table_size]
        blocks_off = names_off + name_table_size
        nblocks = (self.header_length - blocks_off) // 2
        self.block_sizes = struct.unpack_from(f"<{nblocks}H", hdr, blocks_off)

        self.entries: list[Entry] = []
        for i in range(count):
            first_block, _unk, size, offset, name_off = struct.unpack_from("<IIQQQ", hdr, entries_off + 32 * i)
            end = names.index(b"\0", name_off)
            self.entries.append(Entry(i, names[name_off:end].decode("utf-8"), size, offset, first_block))

    def read(self, e: Entry) -> bytes:
        out = bytearray()
        self._f.seek(e.offset)
        remaining, block = e.size, e.first_block
        while remaining > 0:
            want = min(BLOCK, remaining)
            stored = self.block_sizes[block] or BLOCK
            raw = self._f.read(stored)
            out += zlib.decompress(raw) if stored < want else raw
            remaining -= want
            block += 1
        if len(out) != e.size:
            raise ValueError(f"{e.path}: expected {e.size} bytes, got {len(out)}")
        return bytes(out)

    def close(self) -> None:
        self._f.close()


def cmd_list(v: Vbf, args) -> None:
    out = open(args.out, "w", encoding="utf-8", newline="\n") if args.out else sys.stdout
    for e in sorted(v.entries, key=lambda x: x.path):
        out.write(f"{e.size}\t{e.path}\n")
    if args.out:
        out.close()
        print(f"{len(v.entries)} entries written to {args.out}")


def cmd_tree(v: Vbf, args) -> None:
    counts: Counter[str] = Counter()
    sizes: Counter[str] = Counter()
    exts: dict[str, Counter[str]] = {}
    for e in v.entries:
        parts = e.path.split("/")
        key = "/".join(parts[: min(args.depth, len(parts) - 1)]) or "."
        counts[key] += 1
        sizes[key] += e.size
        ext = parts[-1].split(".", 1)[1] if "." in parts[-1] else "(none)"
        exts.setdefault(key, Counter())[ext] += 1
    print(f"# {os.path.basename(v.path)}: {len(v.entries)} files, {sum(e.size for e in v.entries) / 2**30:.2f} GiB uncompressed")
    print("files\tMiB\tfolder\ttop extensions")
    for key in sorted(counts):
        top = ", ".join(f"{x} {n}" for x, n in exts[key].most_common(4))
        print(f"{counts[key]}\t{sizes[key] / 2**20:.1f}\t{key}\t{top}")


def cmd_extract(v: Vbf, args) -> None:
    n = 0
    for e in v.entries:
        if fnmatch.fnmatchcase(e.path, args.pattern):
            dest = os.path.join(args.out_dir, *e.path.split("/"))
            os.makedirs(os.path.dirname(dest), exist_ok=True)
            with open(dest, "wb") as f:
                f.write(v.read(e))
            n += 1
    print(f"extracted {n} files to {args.out_dir}")


def cmd_verify(v: Vbf, args) -> None:
    bad = 0
    for e in v.entries:
        if hashlib.md5(e.path.lower().encode("utf-8")).digest() != v.hashes[e.index]:
            bad += 1
    print(f"{len(v.entries) - bad}/{len(v.entries)} entries match their MD5 slot")


def main() -> None:
    p = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = p.add_subparsers(dest="cmd", required=True)
    s = sub.add_parser("list"); s.add_argument("vbf"); s.add_argument("--out")
    s = sub.add_parser("tree"); s.add_argument("vbf"); s.add_argument("--depth", type=int, default=4)
    s = sub.add_parser("extract"); s.add_argument("vbf"); s.add_argument("pattern"); s.add_argument("out_dir")
    s = sub.add_parser("verify"); s.add_argument("vbf")
    args = p.parse_args()
    v = Vbf(args.vbf)
    try:
        {"list": cmd_list, "tree": cmd_tree, "extract": cmd_extract, "verify": cmd_verify}[args.cmd](v, args)
    finally:
        v.close()


if __name__ == "__main__":
    main()
