#!/usr/bin/env python3
"""The battle backdrops and their battlefield numbers (plan milestone C4, docs/battles.md "Battle backdrops").

  python tools/battle/backdrops.py list            every backdrop: its number, HD model, and the fields that use it
  python tools/battle/backdrops.py check           every battlefield number of the encounter table matches its field

A battle backdrop is a map of its own: an HD model with textures (ffx_data/gamedata/ps3data/btlmap/<area>/<name>/,
e.g. btlmap/nagi/nagi00_a) and PS2 data (ffx_ps2/ffx/master/jppc/btlmap/<area>/<name>/bin/mapout.vpa). An encounter
group's battlefield number (btl.bin; tools/battle/battles.py) picks it: 0x401 plus the backdrop's place in the PS2 CD
name table's list of backdrops (ffx_ps2/ffx/proj/battle/jp/cddata/cdrom.fnd, in order of each backdrop's first
mapout.vpa). The Calm Lands' plains have 0x425, nagi00_a. A number below 0x400 is a field's map id instead (nagi01 is
0x1AA): the fight is on that field's own map.

The HD model is edited like a field's (tools/maps/geometry.py with the backdrop's name, "nagi00_a"), and a location's
"backdrops" key (tools/maps/location.py) gives a backdrop other geometry and textures while the location is current.
Only the standard library is used.
"""
from __future__ import annotations

import argparse
import struct
import sys
from functools import lru_cache
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
import battles  # noqa: E402

FND = "ffx_ps2/ffx/proj/battle/jp/cddata/cdrom.fnd"
FIRST = 0x401           # the battlefield number of the list's first backdrop (grid00_a)
FIELD_LIMIT = 0x400     # below this, a battlefield number is a field's map id


def hd_model(name: str) -> str:
    return f"ffx_data/gamedata/ps3data/btlmap/{name[:4]}/{name}/mdl/d3d11/{name}.dae.phyre"


@lru_cache(maxsize=1)
def backdrops() -> list[str]:
    """The backdrops' names in battlefield order: backdrops()[n - 0x401] has number n."""
    d = battles.read(FND)
    count = struct.unpack_from("<I", d, 0)[0]
    offs = struct.unpack_from(f"<{count}I", d, 4)
    names: list[str] = []
    for o in offs:
        s = d[o:d.index(b"\0", o)].decode("latin-1").lower()
        if "/btlmap/" in s and s.endswith("/bin/mapout.vpa"):
            n = s.split("/")[-3]
            if n not in names:
                names.append(n)
    return names


def number(name_or_number) -> int:
    """A backdrop's name ("nagi00_a") or a battlefield number -> the number."""
    if isinstance(name_or_number, int):
        return name_or_number
    s = str(name_or_number).strip().lower()
    if s.startswith("0x") or s.isdigit():
        return int(s, 0)
    names = backdrops()
    if s not in names:
        raise ValueError(f"no battle backdrop {s!r} (backdrops.py list)")
    return FIRST + names.index(s)


def name(n: int) -> str | None:
    """A battlefield number -> its backdrop's name (None for a field's map id or a number past the list)."""
    k = n - FIRST
    names = backdrops()
    return names[k] if 0 <= k < len(names) else None


def describe(n: int) -> str:
    b = name(n)
    if b:
        return f"0x{n:X} ({b})"
    return f"0x{n:X} (a field's map)" if n < FIELD_LIMIT else f"0x{n:X} (no backdrop)"


def users() -> dict[int, list[str]]:
    """Battlefield number -> the fields whose encounter groups use it."""
    out: dict[int, list[str]] = {}
    for field, (_, groups) in battles.table().items():
        for g in groups:
            out.setdefault(g.battlefield, [])
            if field not in out[g.battlefield]:
                out[g.battlefield].append(field)
    return out


def cmd_list(_a) -> int:
    use = users()
    for k, b in enumerate(backdrops()):
        n = FIRST + k
        hd = "HD model" if battles.exists(hd_model(b)) else "no HD model"
        print(f"0x{n:X} {b:10s} {hd:12s} {', '.join(sorted(use.get(n, []))) or '-'}")
    fields = sorted(n for n in use if n < FIELD_LIMIT)
    print(f"{len(backdrops())} backdrops; {len(fields)} battlefield numbers below 0x{FIELD_LIMIT:X} are fields' maps")
    return 0


def cmd_check(_a) -> int:
    """Each backdrop number in the table should be a backdrop of its field's area (test and unused fields aside)."""
    bad = ok = 0
    for n, fields in sorted(users().items()):
        if n < FIELD_LIMIT:
            continue
        b = name(n)
        real = [f for f in fields if not f.startswith(("test", "zzzz"))]
        if b is None:
            print(f"0x{n:X}: past the list ({len(backdrops())} backdrops), used by {', '.join(fields)}")
            bad += 1
        elif real and not any(f[:4] == b[:4] for f in real):
            print(f"0x{n:X} = {b}: used by {', '.join(fields)}, none of its area")
            bad += 1
        else:
            ok += 1
    print(f"{ok} backdrop numbers match a field of their area; {bad} do not")
    return 1 if bad else 0


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--vbf", type=Path, default=battles.DEFAULT_VBF)
    sub = ap.add_subparsers(dest="cmd", required=True)
    sub.add_parser("list")
    sub.add_parser("check")
    a = ap.parse_args()
    battles._vbf_path = a.vbf
    return {"list": cmd_list, "check": cmd_check}[a.cmd](a)


if __name__ == "__main__":
    sys.exit(main())
