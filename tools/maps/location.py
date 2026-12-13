#!/usr/bin/env python3
"""Builds a mod location's own copies of game files (plan milestone C2, docs/maps.md "Files of its own").

  python tools/maps/location.py build <location> [--vbf FFX_Data.vbf]
  python tools/maps/location.py build --all

content/maps/<location>.json may name, beside it in content/maps/<location>/:
  "walkmesh": an OBJ floor      -> the map's mapout.vpa with that floor (tools/maps/vpa.py)
  "geometry": a glTF binary     -> the map's HD model (.dae.phyre) with the segments the file changes
                                    (tools/maps/geometry.py), and for new objects with textures of their own, the
                                    textures and the map's asset header (.ahwin32) listing them
  "textures": {name: PNG}       -> the map's textures of those names (.dds.phyre, e.g. "12544_20_000_000_4_256_256")
                                    with new images, in their own formats (tools/phyre/texture.py)
  "script":   an .atel listing   -> the source event's .ebp with the workers in the listing rebuilt (tools/maps/ebp.py)
  "entities": an entities.json   -> new workers for the entities (people placed in Blender) and their new lines
                                    (tools/maps/entities.py) and the event's lines file in each language with them
                                    added (tools/maps/text.py); with "script", both go in; and build/chests.json,
                                    the chests' contents, read by the mod (src/ffxo.core/map_chests.cs)
  "camera_move": [x, y, z]       -> the source event's cameras moved by that much, in game units as `where` prints
                                    them (y down: [0, -20, 0] for a map raised 20), for a moved or raised map
                                    (tools/maps/cameras.py); workers in "script" are taken as they are
  "cameras": a cameras.json        -> the source event's camera calls and spline/data blocks it names placed there
                                    outright (written by tools/blender/ffxo_entities.py export from the cameras
                                    placed in Blender); the rest moved by "camera_move", if given
  "actor_move": [x, y, z]        -> the places the source event's script gives in the world moved by that much (as
                                    "camera_move"): where people are put, walk and turn to, exit and trigger lines,
                                    and the map's entrances (tools/maps/cameras.py ACTORS); workers in "script" and
                                    entities are taken as they are
  "effect_move": [x, y, z]       -> the map's effect emitters moved by that much (as "camera_move"), in its mapout.vpa
                                    (with "walkmesh", the same file); emitters a script binds are offsets and stay
                                    (tools/maps/effects.py)
  "effects": an effects.json     -> the emitters it names placed there outright (written by
                                    tools/blender/ffxo_entities.py export from the effects placed in Blender); the
                                    rest moved by "effect_move", if given
  "battles": a battles.json      -> the game's fights it names with formations of our own, from the game's monsters
                                    (tools/battle/battles.py; the game reads them while the location is current);
                                    "from" starts a fight from another fight's file (its places and script)
  "encounters": an encounters.json -> the encounter table (btl.bin) with the groups it names given other weights,
                                    danger or battle backdrop ("battlefield": "mihn00_a"); the mod uses it in place
                                    of the game's while the location is current
  "backdrops": {name: {"geometry": a glTF binary, "textures": {name: PNG}}}
                                 -> battle backdrops ("nagi00_a"; tools/battle/backdrops.py) with geometry and
                                    textures of their own, as "geometry" and "textures" do for the map; the location
                                    serves them while it is current, so its battles on that backdrop show them
  "navmap": true                 -> (an addition to hiku2100, the airship's NavMap) the NavMap's script and name
                                    textures with the location that has an "airship" key as a destination
                                    (tools/maps/airship.py)
Quest people (a quest character with "new", docs/quests.md "New people") whose map is the location, or for an
addition its source event, are added as persons beside the entities (quest_people); tools/quest/quest.py builds the
location after the quest, and makes an addition for a game map that has none.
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
import cameras  # noqa: E402
import effects  # noqa: E402
import entities  # noqa: E402
import geometry  # noqa: E402
import text  # noqa: E402
import vpa  # noqa: E402
import airship  # noqa: E402
sys.path.insert(0, str(HERE.parent / "battle"))
import battles  # noqa: E402  (tools/battle/battles.py)

ROOT = HERE.parent.parent
MAPS = ROOT / "content" / "maps"


def count_s(n: int) -> str:
    return f"{n} line{'s' * (n != 1)}"


QUESTS = ROOT / "content" / "quests"
PERSON_FIELDS = {"model", "pos", "yaw", "lines", "stages", "when", "note"}


def person_id(quest: str, name: str) -> str:
    """A quest person's id; the mod hashes it as it does a location's id (QuestPeople.key, MapDef.key)."""
    return f"{quest}.{name}"


def quest_people(loc: str, m: dict) -> list[dict]:
    """The new people of the quests (content/quests/*.json, as tools/quest/quest.py builds them) who stand here: each
    character with "new" whose map is this location or, for an addition, its source event. They become persons of
    the location's script that ask the mod whether they are there (entities.absent)."""
    maps = {loc.lower()} | ({m.get("source", "").lower()} if m.get("addition") else set())
    out = []
    for f in sorted(QUESTS.glob("*.json")):
        q = json.loads(f.read_text(encoding="utf-8"))
        for name, c in q.get("characters", {}).items():
            p = c.get("new")
            if not isinstance(p, dict) or str(c.get("map", "")).lower() not in maps:
                continue
            pid = person_id(q.get("id", f.stem), name)
            out.append({"kind": "person", "name": pid, "model": p.get("model"), "pos": p.get("pos"),
                        "yaw": p.get("yaw", 0.0), "lines": p.get("lines", []),
                        **{k: v for k, v in p.items() if k.startswith("lines_")},
                        "present_key": entities.location_key(pid)})
    return out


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
    try:
        ents = entities.load(own / m["entities"]) if "entities" in m else []
    except ValueError as e:
        print(f"location {loc}: {m['entities']}: {e}")
        return 1
    people = quest_people(loc, m)
    try:
        entities.check(ents + people, "quest people")
    except ValueError as e:
        print(f"location {loc}: {e}")
        return 1
    ents += people
    ents_label = " + ".join(([m["entities"]] if "entities" in m else []) + ([f"{len(people)} quest people"] if people else []))
    orbs = [e for e in ents if e["kind"] == "save_sphere" and e.get("glow") == "own"]
    if "walkmesh" in m or "effect_move" in m or "effects" in m or orbs:
        map_name = m.get("map") or source[:6]
        path, d = vpa.load(map_name)
        vd, notes = d, []
        if "walkmesh" in m:
            f = vpa.read_floor(d)
            if f is None:
                print(f"location {loc}: {path} has no floor")
                return 1
            obj = own / m["walkmesh"]
            g = vpa.from_obj(obj.read_text(encoding="utf-8"), f)
            vd = vpa.replace_floor(d, g)
            open_edges = sum(1 for t in g.tris for n in t[3:6] if n == vpa.NONE)
            notes.append(f"floor from {obj.name}: {len(g.verts)} vertices, {len(g.tris)} triangles, "
                         f"{open_edges} open edges")
        if "effect_move" in m or "effects" in m:
            mv = m.get("effect_move", [0, 0, 0])
            try:
                if not (isinstance(mv, list) and len(mv) == 3 and all(isinstance(v, (int, float)) for v in mv)):
                    raise ValueError(f'"effect_move" must be [x, y, z], not {mv!r}')
                places = effects.load_places(own / m["effects"]) if "effects" in m else {}
                fx = effects.build(map_name, vd, tuple(float(v) for v in mv), places,
                                   effects.map_events(map_name, [source]))
            except ValueError as e:
                print(f"location {loc}: effects: {e}")
                return 1
            vd = fx.data
            src = [f"effect_move {mv}"] * ("effect_move" in m) + ([m["effects"]] if "effects" in m else [])
            notes.append(f"effects from {' + '.join(src)}: {effects.summary(fx)}")
        if orbs:                             # save spheres with an orb of their own: a copy of the glow's emitter each
            try:
                g = entities.sphere_glow(ebp.parse(*ebp.load(source)))
                recs = []
                for e in orbs:
                    e["orb"] = effects.free_number(vd, {x["orb"] for x in orbs if "orb" in x})
                    recs.append(effects.copy_emitter(vd, g, e["orb"]))
                vd = effects.add_emitters(vd, recs)
            except ValueError as e:
                print(f"location {loc}: save sphere orbs: {e}")
                return 1
            notes.append(f"{len(orbs)} emitter{'s' * (len(orbs) > 1)} added: the save sphere glow (effect {g}) as "
                         f"{', '.join(str(e['orb']) + ' for ' + repr(e.get('name', 'sphere')) for e in orbs)}")
        out = out_root / path
        out.parent.mkdir(parents=True, exist_ok=True)
        out.write_bytes(vd)
        print(f"{out.relative_to(ROOT)}: {map_name}'s floor and effects file with")
        for n in notes:
            print(f"  {n}")
        made += 1
    if "geometry" in m:
        map_name = m.get("map") or source[:6]
        glb = own / m["geometry"]
        notes: list[str] = []
        try:
            path, data, edits, extra = geometry.build(map_name, glb, log=notes.append)
        except ValueError as e:
            print(f"location {loc}: {glb.name}: {e}")
            return 1
        out = out_root / path.lower()
        out.parent.mkdir(parents=True, exist_ok=True)
        out.write_bytes(data)
        for xp, xd in extra:                 # new textures and the asset header listing them
            xo = out_root / xp.lower()
            xo.parent.mkdir(parents=True, exist_ok=True)
            xo.write_bytes(xd)
            notes.append(f"{xo.relative_to(ROOT)}: {len(xd)} bytes")
        verts = sum(len(g.streams["Vertex"]) for g in edits.values())
        tris = sum(len(g.indices) for g in edits.values()) // 3
        print(f"{out.relative_to(ROOT)}: HD model of {map_name} from {glb.name}: {len(edits)} segments changed "
              f"({verts} vertices, {tris} triangles)")
        for n in notes:
            print(n)
        made += 1
    if "textures" in m:
        map_name = m.get("map") or source[:6]
        try:
            made_tex = geometry.build_textures(map_name, {k: own / v for k, v in m["textures"].items()})
        except (ValueError, OSError) as e:
            print(f"location {loc}: textures: {e}")
            return 1
        for path, data, note in made_tex:
            out = out_root / path.lower()
            out.parent.mkdir(parents=True, exist_ok=True)
            out.write_bytes(data)
            print(f"{out.relative_to(ROOT)}: {note}")
            made += 1
    for bname, b in (m.get("backdrops") or {}).items():
        bname = bname.lower()
        if not geometry.BACKDROP_NAME.match(bname) or not isinstance(b, dict) or not {"geometry", "textures"} & b.keys():
            print(f"location {loc}: backdrops: give each by name (\"nagi00_a\", tools/battle/backdrops.py list) with "
                  f"\"geometry\" and/or \"textures\"")
            return 1
        if set(b) - {"geometry", "textures", "note"}:
            print(f"location {loc}: backdrop {bname}: unknown keys {sorted(set(b) - {'geometry', 'textures', 'note'})}")
            return 1
        try:
            if "geometry" in b:
                glb = own / b["geometry"]
                notes = []
                path, data, edits, extra = geometry.build(bname, glb, log=notes.append)
                for xp, xd in [(path, data)] + list(extra):
                    xo = out_root / xp.lower()
                    xo.parent.mkdir(parents=True, exist_ok=True)
                    xo.write_bytes(xd)
                tris = sum(len(g.indices) for g in edits.values()) // 3
                print(f"{(out_root / path.lower()).relative_to(ROOT)}: battle backdrop {bname} from {glb.name}: "
                      f"{len(edits)} segments changed ({tris} triangles)" + "".join(f"\n{n}" for n in notes))
                made += 1
            for path, data, note in (geometry.build_textures(bname, {k: own / v for k, v in b["textures"].items()})
                                     if "textures" in b else []):
                out = out_root / path.lower()
                out.parent.mkdir(parents=True, exist_ok=True)
                out.write_bytes(data)
                print(f"{out.relative_to(ROOT)}: battle backdrop {bname}: {note}")
                made += 1
        except (ValueError, OSError) as e:
            print(f"location {loc}: backdrop {bname}: {e}")
            return 1
        except SystemExit as e:              # geometry.load: not in the archive
            print(f"location {loc}: backdrop {bname}: {e} (backdrops.py list)")
            return 1
    nav_textures: list[tuple[str, bytes, str]] = []
    if "script" in m or ents or "camera_move" in m or "cameras" in m or "actor_move" in m or m.get("navmap"):
        path, d = ebp.load(source)
        ev = ebp.parse(path, d)
        listing, names = "", []
        if "script" in m:
            listing += (own / m["script"]).read_text(encoding="utf-8") + "\n"
            names.append(m["script"])
        if m.get("navmap"):
            if source.lower() != airship.NAVMAP or "script" in m:
                print(f"location {loc}: \"navmap\" is for an addition to {airship.NAVMAP} with no \"script\" of its own")
                return 1
            try:
                nav, nav_textures, nav_notes = airship.build(MAPS)
            except ValueError as e:
                print(f"location {loc}: navmap: {e}")
                return 1
            listing += nav
            names.append("the airship destinations")
        lines: list[str] = []
        new_texts: dict[str, tuple[str, bytes]] = {}   # language -> (archive path, its text file with the new lines)
        own_langs: list[str] = []                      # languages with lines of their own (else English)
        try:
            if ents:
                texts = text.load_all(source)
                if "en" not in texts:
                    raise ValueError(f"{source} has no English text file")
                first = text.count(texts["en"][1])
                names.append(f"{ents_label} ({len(ents)} entities)")
                gen, lines = entities.listing(ents, ev, first)
                listing += gen
            cam = None
            if "camera_move" in m or "cameras" in m or "actor_move" in m:
                mv, ma = m.get("camera_move", [0, 0, 0]), m.get("actor_move", [0, 0, 0])
                for key, v in (("camera_move", mv), ("actor_move", ma)):
                    if not (isinstance(v, list) and len(v) == 3 and all(isinstance(x, (int, float)) for x in v)):
                        raise ValueError(f'"{key}" must be [x, y, z], not {v!r}')
                calls, cdata = cameras.load_edits(own / m["cameras"]) if "cameras" in m else ({}, {})
                data, cam, res = cameras.build_edited(ev, tuple(float(v) for v in mv), listing, calls, cdata,
                                                      tuple(float(v) for v in ma))
                if "camera_move" in m:
                    names.append(f"camera_move {mv}")
                if "actor_move" in m:
                    names.append(f"actor_move {ma}")
                if "cameras" in m:
                    names.append(f"{m['cameras']} ({len(calls)} calls, {len(cdata)} blocks)")
            else:
                res = ebp.build(ev, listing)
                data = res.data
            if lines:
                # the script says line n in whatever language is played: every language's file gets them at n
                for lang, (tpath, tdata) in texts.items():
                    if text.count(tdata) != first:
                        raise ValueError(f"{tpath} has {text.count(tdata)} lines and the English {first}: the new "
                                         f"lines would not have the same numbers")
                    said = entities.lines_in(ents, lang)
                    if lang != "en" and said != lines:
                        own_langs.append(lang)
                    new_text, got = text.add_lines(tdata, said, lang)
                    if got != first:
                        raise ValueError(f"{lang}: the new lines start at {got}, not {first}")
                    new_texts[lang] = (tpath, new_text)
        except ValueError as e:
            print(f"location {loc}: {' + '.join(names)}: {e}")
            return 1
        out = out_root / path
        out.parent.mkdir(parents=True, exist_ok=True)
        out.write_bytes(data)
        box = entities.chests(ents)
        if box:
            cout = out_root / "chests.json"
            cout.write_text(json.dumps(box, indent=1) + "\n", encoding="utf-8")
            print(f"{cout.relative_to(ROOT)}: {len(box)} chest{'s' * (len(box) > 1)} "
                  f"({', '.join(c['name'] + ': ' + c['contents'] for c in box)})")
        for lang, (tpath, new_text) in new_texts.items():
            tout = out_root / tpath
            tout.parent.mkdir(parents=True, exist_ok=True)
            tout.write_bytes(new_text)
        if new_texts:
            print(f"{len(new_texts)} text files of {source} ({', '.join(new_texts)}): {len(lines)} lines added to the "
                  f"{count_s(first)}; own lines in {', '.join(own_langs) or 'none'}, English in the rest")
        blocks = ebp.parse_text(listing)
        kept = sorted(b.worker for b in blocks if b.worker is not None)
        parts = [f"workers {', '.join(map(str, kept))} rebuilt"] if kept else []
        if res.added:
            parts.append(f"{len(res.added)} new worker{'s' * (len(res.added) > 1)} ({', '.join(map(str, sorted(res.added)))})")
        if lines:
            parts.append(f"{len(lines)} new line{'s' * (len(lines) > 1)} ({first}..{first + len(lines) - 1})")
        if cam is not None:
            parts.append("its cameras and places moved or placed")
        print(f"{out.relative_to(ROOT)}: script of {source} with {', '.join(parts)} from {' + '.join(names)} "
              f"({len(data) - len(d):+} bytes)")
        if cam is not None:
            print(f"  cameras: {cameras.summary(cam)}")
            if "actor_move" in m:
                print(f"  actors: {cameras.actor_summary(cam)}")
        moved = {o: n for o, n in res.new_of.items() if o != n}
        if moved:
            print(f"  renumbered: {', '.join(f'{o}->{n}' for o, n in moved.items())}; "
                  f"{len(res.run_refs)} worker references computed at run time are left as they are")
        if people:
            print(f"  quest people (the mod learns their workers when they ask whether they are there): "
                  f"{', '.join(p['name'] for p in people)}")
        if nav_textures:
            for tpath, tdata, _ in nav_textures:
                tout = out_root / tpath
                tout.parent.mkdir(parents=True, exist_ok=True)
                tout.write_bytes(tdata)
            for note in nav_notes:
                print(f"  {note}")
            print(f"  {len(nav_textures)} name textures of code {airship.CODE}: "
                  f"{', '.join(dict.fromkeys(n.split(' (')[0].rstrip('0123456789 ') for _, _, n in nav_textures))}")
        made += 1
    fights: dict[str, tuple[bytes, str]] = {}
    if "battles" in m:
        try:
            fights = battles.build(battles.load(own / m["battles"]))
        except ValueError as e:
            print(f"location {loc}: {m['battles']}: {e}")
            return 1
        for path, (data, note) in fights.items():
            out = out_root / path
            out.parent.mkdir(parents=True, exist_ok=True)
            out.write_bytes(data)
            print(f"{out.relative_to(ROOT)}: fight {out.stem} with {note}")
            made += 1
    if "encounters" in m:
        try:
            table, notes = battles.encounters(battles.load_encounters(own / m["encounters"]),
                                              {Path(p).stem for p in fights})
        except ValueError as e:
            print(f"location {loc}: {m['encounters']}: {e}")
            return 1
        out = out_root / battles.TABLE
        out.parent.mkdir(parents=True, exist_ok=True)
        out.write_bytes(table)
        print(f"{out.relative_to(ROOT)}: the encounter table with " + "; ".join(notes))
        made += 1
    if not made:
        print(f"location {loc}: nothing to build (no \"walkmesh\", \"geometry\", \"textures\", \"script\", "
              f"\"entities\", \"camera_move\", \"cameras\", \"actor_move\", \"effect_move\", \"effects\", "
              f"\"battles\", \"encounters\", \"backdrops\" or \"navmap\", and no quest people)")
    return 0


def main() -> None:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--vbf", type=Path, default=vpa.DEFAULT_VBF, help="the game's FFX_Data.vbf")
    ap.add_argument("--fhdedit", type=Path, help=f"Fahrenheit's fhdedit.exe (default {text.FHDEDIT})")
    sub = ap.add_subparsers(dest="cmd", required=True)
    p = sub.add_parser("build")
    p.add_argument("location", nargs="?")
    p.add_argument("--all", action="store_true", help="every location that names a walkmesh or script")
    args = ap.parse_args()
    vpa._vbf_path = ebp._vbf_path = args.vbf
    if args.fhdedit:
        text.FHDEDIT = args.fhdedit
    if args.all:
        locs = [f.stem for f in sorted(MAPS.glob("*.json"))
                if {"walkmesh", "geometry", "textures", "script", "entities", "camera_move", "cameras", "actor_move", "effect_move",
                    "effects", "battles", "encounters", "backdrops", "navmap"} & (d := json.loads(f.read_text(encoding="utf-8"))).keys()
                or quest_people(f.stem, d)]
    elif args.location:
        locs = [args.location]
    else:
        sys.exit("location: give a location or --all")
    sys.exit(max([build(loc) for loc in locs] + [0]))


if __name__ == "__main__":
    main()
