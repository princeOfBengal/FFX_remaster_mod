#!/usr/bin/env python3
"""Builds a mod location's own copies of game files (plan milestone C2, docs/maps.md "Files of its own").

  python tools/maps/location.py build <location> [--vbf FFX_Data.vbf]
  python tools/maps/location.py build --all

content/maps/<location>.json may name, beside it in content/maps/<location>/:
  "walkmesh": an OBJ floor      -> the map's mapout.vpa with that floor (tools/maps/vpa.py)
  "script":   an .atel listing   -> the source event's .ebp with the workers in the listing rebuilt (tools/maps/ebp.py)
The map is "map" if given, else the source event's (nagi0000 -> nagi00). The output goes to
content/maps/<location>/build/<archive path>, which the mod serves while the location is the current scene. It is made
from the game's own files (read from FFX_Data.vbf), so it stays out of git; the folder is emptied before each build.
"""
from __future__ import annotations

import argparse
import json
import shutil
import sys
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
import ebp  # noqa: E402
import vpa  # noqa: E402

ROOT = HERE.parent.parent
MAPS = ROOT / "content" / "maps"


def build(loc: str) -> int:
    src = MAPS / f"{loc}.json"
    if not src.exists():
        print(f"location: no {src.relative_to(ROOT)}")
        return 1
    m = json.loads(src.read_text(encoding="utf-8"))
    own = MAPS / loc
    out_root = own / "build"
    if out_root.exists():
        shutil.rmtree(out_root)
    source = m.get("source", "")
    made = 0
    if "walkmesh" in m:
        map_name = m.get("map") or source[:6]
        path, d = vpa.load(map_name)
        f = vpa.read_floor(d)
        if f is None:
            print(f"location {loc}: {path} has no floor")
            return 1
        obj = own / m["walkmesh"]
        g = vpa.from_obj(obj.read_text(encoding="utf-8"), f)
        out = out_root / path
        out.parent.mkdir(parents=True, exist_ok=True)
        out.write_bytes(vpa.replace_floor(d, g))
        open_edges = sum(1 for t in g.tris for n in t[3:6] if n == vpa.NONE)
        print(f"{out.relative_to(ROOT)}: floor of {map_name} from {obj.name}: {len(g.verts)} vertices, "
              f"{len(g.tris)} triangles, {open_edges} open edges")
        made += 1
    if "script" in m:
        path, d = ebp.load(source)
        ev = ebp.parse(path, d)
        text_file = own / m["script"]
        try:
            res = ebp.build(ev, text_file.read_text(encoding="utf-8"))
        except ValueError as e:
            print(f"location {loc}: {text_file.name}: {e}")
            return 1
        data = res.data
        out = out_root / path
        out.parent.mkdir(parents=True, exist_ok=True)
        out.write_bytes(data)
        blocks = ebp.parse_text(text_file.read_text(encoding="utf-8"))
        kept = sorted(b.worker for b in blocks if b.worker is not None)
        parts = ([f"workers {', '.join(map(str, kept))} rebuilt"] if kept else []) +                 ([f"{len(res.added)} new worker{'s' * (len(res.added) > 1)} ({', '.join(map(str, res.added))})"]
                 if res.added else [])
        print(f"{out.relative_to(ROOT)}: script of {source} with {' and '.join(parts)} from {text_file.name} "
              f"({len(data) - len(d):+} bytes)")
        moved = {o: n for o, n in res.new_of.items() if o != n}
        if moved:
            print(f"  renumbered: {', '.join(f'{o}->{n}' for o, n in moved.items())}; "
                  f"{len(res.run_refs)} worker references computed at run time are left as they are")
        made += 1
    if not made:
        print(f"location {loc}: nothing to build (no \"walkmesh\" or \"script\")")
    return 0


def main() -> None:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--vbf", type=Path, default=vpa.DEFAULT_VBF, help="the game's FFX_Data.vbf")
    sub = ap.add_subparsers(dest="cmd", required=True)
    p = sub.add_parser("build")
    p.add_argument("location", nargs="?")
    p.add_argument("--all", action="store_true", help="every location that names a walkmesh or script")
    args = ap.parse_args()
    vpa._vbf_path = ebp._vbf_path = args.vbf
    if args.all:
        locs = [f.stem for f in sorted(MAPS.glob("*.json"))
                if {"walkmesh", "script"} & json.loads(f.read_text(encoding="utf-8")).keys()]
    elif args.location:
        locs = [args.location]
    else:
        sys.exit("location: give a location or --all")
    sys.exit(max([build(loc) for loc in locs] + [0]))


if __name__ == "__main__":
    main()
