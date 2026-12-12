"""Place a mod location's entities in Blender (plan milestone C2, docs/maps.md "Entities from Blender").

    blender -b -P tools/blender/ffxo_entities.py -- scene  <location>   make content/maps/<location>/<location>.blend
    blender -b <file.blend> -P tools/blender/ffxo_entities.py -- export <location>   write its entities.json

In Blender's own Python console or Text Editor the same works with `sys.argv` set, or by calling scene()/export().

`scene` builds a reference scene from the game's files: the location's floor (the map's walkmesh, or the location's
own floor OBJ if it has one) in the collection "ffxo floor"; in "ffxo reference" (moved by "actor_move", if given, as
a build moves them), a marker for each of the source event's people (named "<worker> chr <model>"), a gate for each of its exits ("<worker> exit to <event> <entrance>")
and an arrow for each of its entrances ("entrance <n>", facing the way the player arrives); and the location's
entities (if entities.json exists) in "ffxo entities". The .blend holds the game's floor, so it stays out of git
(content/maps/*/*.blend).

An entity is any object in "ffxo entities" with the custom property ffxo_kind:
  ffxo_kind  = "person"
  ffxo_model = 8273                  a model one of the source event's people uses (tools/maps/entities.py models)
  ffxo_lines = "{LF}Hello.\n{LF}..."  one message box per line of the text (Fahrenheit text notation), in English
  ffxo_lines_fr = "{LF}Bonjour.\n..."  the same boxes in another of the game's languages (fr, de, it, es, ja, ko, zh),
                                     as many lines; a language without its own gets the English
Its location is where it stands (the feet); it faces its local +Y (the nose of the marker `scene` makes).

  ffxo_kind     = "exit"
  ffxo_target   = "nagi0100"         the map it leads to: an event name, or a mod location's id (content/maps/<id>.json)
  ffxo_entrance = 0                  where the player arrives there (tools/maps/entities.py entrances <event>)
A gate: the edge between its vertices 0 and 1 (the bottom of the gate `scene` makes, in world space) is the line the
player crosses. Move, turn or stretch the object as a whole (or move those two vertices in Edit Mode).

  ffxo_kind     = "save_sphere"
  ffxo_entrance = -1                 the entrance a save made there records (-1: the one nearest the sphere)
  ffxo_glow     = 0                  1: take the idle glow from the game's sphere (a map's glow follows one sphere);
                                     2: an orb of its own (the build adds an emitter for it to the map's effects)
Its location is where the sphere stands. It is made from the source map's own save sphere (tools/maps/entities.py).

  ffxo_kind     = "chest"
  ffxo_contents = "item 0x2000 2"    what it gives: "item <id> [count]", "gil <amount>" (hundreds, up to 25500),
                                     "key_item <id>" (ids in hex or decimal; 0x2000 is a Potion), "equipment <n>" (one
                                     of the game's pieces, 0..85) or "equipment <character> <weapon|armor> <slots>
                                     [<auto-ability>...]" (ours: "equipment tidus weapon 2 0x801E")
A box with a nose towards its front (+Y, as a person's). It is made from the source map's own chest; the mod keeps
whether it was opened by location and name, so renaming a chest makes it closed again.

Add more of any kind by duplicating one (Shift+D) and editing its properties.

Geometry (plan milestone C3, docs/maps.md "Geometry of its own"): if the location names "geometry" (a .glb beside it),
`scene` also imports that file into the collection "ffxo geometry" (making it from the game's map first, with
tools/maps/geometry.py, if it does not exist yet), and `export` writes the collection back to it. Each object is one
segment of the map's HD model (its name starts "s<number>"; ffxo_segment holds the number): move, reshape or delete its
faces, or join new ones into it (Ctrl+J) to give them its material. A deleted object leaves its segment as the game's;
an object with no faces left empties it. The file holds the game's geometry, so it stays out of git.

Cameras (plan milestone C3, docs/maps.md "Cameras placed in Blender"): if the location names "cameras" (a .json beside
it), `scene` also shows the source event's cameras, as a build makes them (moved by "camera_move", with the edits in
that file), in the collection "ffxo cameras", one collection per worker function that sets a camera ("w70 f11"); each
object holds the call it stands for in ffxo_call (tools/maps/cameras.py names them) or a data block in ffxo_data:
  camSetPos       a camera at the eye, aimed at its look-at point (or at its filters' middle), its lens from the
                  function's screen depth (camSetScrDpt), so looking through it (Numpad 0) shows the game's view
  camSetPolar     a camera at the eye it puts at its distance and angles from the function's look-at point
                  (refSetPos); moving it or the look-at point changes the angles and distance
  refSetPos       an empty at the look-at point
  …Filter, …Filter2   an edge (vertices 0 and 1): a line on the ground the look-at point is kept to one side of
  …FilterY, …FilterY2 two vertices whose heights are the range the look-at point is kept in
  …Hypot…          an empty at the point (for the x, z forms only its ground position counts)
  data 0x…        the points of a spline or a block of data points (vertices in order)
Move them (or their vertices in Edit Mode); `export` writes every call and block that differs from the game's (moved)
into the cameras file. Calls the script computes are not shown, and neither are cameras that follow an actor
(refSetAct with camSetPolar), which move with it.

Effects (plan milestone C3, docs/maps.md "Effects for a reshaped map"): if the location names "effects" (a .json
beside it), `scene` also shows the map's effect emitters (glows, smoke, sparkles: tools/maps/effects.py), as a build
makes them (moved by "effect_move", with the places in that file), in the collection "ffxo effects": an empty per
emitter, "fx <index> (effect <number>)", holding the index in ffxo_emitter. Move them; `export` writes every emitter
that is not where the build would put it into the effects file. Emitters a script binds to an actor or a part of the
map are offsets from it, and are not shown.

Axes: the scene is Z up, in game units; Blender (X, Y, Z) = game (x, -z, -y) (the game's y grows downwards), the same
as importing the floor OBJ from tools/maps/vpa.py with "Y up". A game yaw a faces (cos a, 0, sin a); a marker turned by
r about Z faces game yaw -r - pi/2.
"""
from __future__ import annotations

import json
import math
import re
import sys
from pathlib import Path

import bpy

ROOT = Path(__file__).resolve().parent.parent.parent
sys.path.insert(0, str(ROOT / "tools" / "maps"))
import cameras as cam_mod  # noqa: E402
import ebp  # noqa: E402
import effects as fx_mod  # noqa: E402
import entities as ents_mod  # noqa: E402
import geometry as geo_mod  # noqa: E402
import vpa  # noqa: E402

MAPS = ROOT / "content" / "maps"
FLOOR, REFERENCE, ENTITIES, GEOMETRY = "ffxo floor", "ffxo reference", "ffxo entities", "ffxo geometry"
CAMERAS = "ffxo cameras"
EFFECTS = "ffxo effects"
SCREEN_HEIGHT = 448.0         # the screen depth (camSetScrDpt) is a focal length in these units of screen height
CAMERA_TOLERANCE = 2e-3       # game units (and degrees for polar angles): what export counts as a change
PERSON_HEIGHT = 16.0          # marker size, game units
GATE_HEIGHT = 20.0


def to_blender(x: float, y: float, z: float) -> tuple[float, float, float]:
    return (x, -z, -y)


def to_game(bx: float, by: float, bz: float) -> tuple[float, float, float]:
    return (bx, -bz, -by)


def yaw_to_r(a: float) -> float:
    return -a - math.pi / 2


def r_to_yaw(r: float) -> float:
    a = -r - math.pi / 2
    return math.atan2(math.sin(a), math.cos(a))


def collection(name: str, color: str = "NONE") -> bpy.types.Collection:
    c = bpy.data.collections.get(name) or bpy.data.collections.new(name)
    if c.name not in bpy.context.scene.collection.children:
        bpy.context.scene.collection.children.link(c)
    c.color_tag = color
    return c


def person_mesh(name: str) -> bpy.types.Mesh:
    """A box PERSON_HEIGHT tall standing on its origin, with a nose towards +Y (its front)."""
    me = bpy.data.meshes.get(name)
    if me:
        return me
    w, h = 3.0, PERSON_HEIGHT
    v = [(-w, -w, 0), (w, -w, 0), (w, w, 0), (-w, w, 0), (-w, -w, h), (w, -w, h), (w, w, h), (-w, w, h),
         (-1, w, h * 0.75), (1, w, h * 0.75), (0, w + 4, h * 0.8), (0, w, h * 0.9)]
    f = [(0, 3, 2, 1), (4, 5, 6, 7), (0, 1, 5, 4), (1, 2, 6, 5), (2, 3, 7, 6), (3, 0, 4, 7),
         (8, 9, 10), (9, 11, 10), (11, 8, 10)]
    me = bpy.data.meshes.new(name)
    me.from_pydata(v, [], f)
    me.update()
    return me


def chest_mesh(name: str) -> bpy.types.Mesh:
    """A box 16 wide, 10 deep and 10 tall resting on its origin, with a nose towards +Y (its front)."""
    me = bpy.data.meshes.get(name)
    if me:
        return me
    w, d, h = 8.0, 5.0, 10.0
    v = [(-w, -d, 0), (w, -d, 0), (w, d, 0), (-w, d, 0), (-w, -d, h), (w, -d, h), (w, d, h), (-w, d, h),
         (-1, d, h * 0.5), (1, d, h * 0.5), (0, d + 4, h * 0.6), (0, d, h * 0.7)]
    f = [(0, 3, 2, 1), (4, 5, 6, 7), (0, 1, 5, 4), (1, 2, 6, 5), (2, 3, 7, 6), (3, 0, 4, 7),
         (8, 9, 10), (9, 11, 10), (11, 8, 10)]
    me = bpy.data.meshes.new(name)
    me.from_pydata(v, [], f)
    me.update()
    return me


def contents_text(e: dict) -> str:
    """A chest entity's contents as ffxo_contents."""
    if "item" in e:
        return f"item 0x{e['item']:04X} {e.get('count', 1)}"
    if "key_item" in e:
        return f"key_item 0x{e['key_item']:04X}"
    if "equipment" in e:
        v = e["equipment"]
        if isinstance(v, int):
            return f"equipment {v}"
        return " ".join(["equipment", v["character"], v["type"], str(v.get("slots", 1)),
                         *(f"0x{a:04X}" for a in v.get("abilities", []))])
    return f"gil {e.get('gil', 100)}"


def contents_fields(name: str, text: str) -> dict:
    """ffxo_contents as the entity's fields."""
    p = text.split()
    try:
        if p and p[0] == "item" and len(p) in (2, 3):
            return {"item": int(p[1], 0), **({"count": int(p[2], 0)} if len(p) == 3 else {})}
        if p and p[0] in ("gil", "key_item") and len(p) == 2:
            return {p[0]: int(p[1], 0)}
        if p and p[0] == "equipment" and len(p) == 2:
            return {"equipment": int(p[1], 0)}
        if p and p[0] == "equipment" and 4 <= len(p) <= 8:
            return {"equipment": {"character": p[1], "type": p[2], "slots": int(p[3], 0),
                                  "abilities": [int(a, 0) for a in p[4:]]}}
    except ValueError:
        pass
    raise SystemExit(f"FFXO export: chest {name}: ffxo_contents {text!r} is not 'item <id> [count]', 'gil <amount>', "
                     f"'key_item <id>', 'equipment <piece>' or 'equipment <character> <weapon|armor> <slots> "
                     f"[<ability>...]'")


def gate_mesh(name: str, a, b) -> bpy.types.Mesh:
    """A vertical quad standing on the edge from a to b (Blender coordinates): vertices 0 and 1 are a and b."""
    a, b = tuple(a), tuple(b)
    up = lambda v: (v[0], v[1], v[2] + GATE_HEIGHT)
    me = bpy.data.meshes.new(name)
    me.from_pydata([a, b, up(b), up(a)], [], [(0, 1, 2, 3)])
    me.update()
    return me


def sphere_mesh(name: str) -> bpy.types.Mesh:
    """An octahedron 12 units across, resting on its origin (a save sphere's place)."""
    me = bpy.data.meshes.get(name)
    if me:
        return me
    r = 6.0
    me = bpy.data.meshes.new(name)
    me.from_pydata([(r, 0, r), (0, r, r), (-r, 0, r), (0, -r, r), (0, 0, 2 * r), (0, 0, 0)], [],
                   [(0, 1, 4), (1, 2, 4), (2, 3, 4), (3, 0, 4), (1, 0, 5), (2, 1, 5), (3, 2, 5), (0, 3, 5)])
    me.update()
    return me


def arrow_mesh(name: str) -> bpy.types.Mesh:
    """A flat arrow on the floor pointing along +Y."""
    me = bpy.data.meshes.get(name)
    if me:
        return me
    me = bpy.data.meshes.new(name)
    me.from_pydata([(-3, -6, 0.5), (3, -6, 0.5), (3, 2, 0.5), (6, 2, 0.5), (0, 9, 0.5), (-6, 2, 0.5), (-3, 2, 0.5)],
                   [], [(0, 1, 2, 6), (6, 2, 3, 4, 5)])
    me.update()
    return me


def floor_object(loc: str, m: dict) -> bpy.types.Object:
    map_name = m.get("map") or m["source"][:6]
    path, d = vpa.load(map_name)
    f = vpa.read_floor(d)
    if "walkmesh" in m and (MAPS / loc / m["walkmesh"]).exists():
        f = vpa.from_obj((MAPS / loc / m["walkmesh"]).read_text(encoding="utf-8"), f)
    # vpa keeps the game's own coordinates (the OBJ export negates y for "Y up"); faces up (+Z)
    verts = [to_blender(x / f.scale, y / f.scale, z / f.scale) for x, y, z, _w in f.verts]
    me = bpy.data.meshes.new(f"{map_name} floor")
    me.from_pydata(verts, [], [(t[0], t[1], t[2]) for t in f.tris])
    me.update()
    return bpy.data.objects.new(f"{map_name} floor", me)


def people(ev: ebp.Event) -> list[tuple[int, int, tuple[float, float, float], float]]:
    """The event's people with a fixed place in their set-up: worker, model, position, yaw."""
    out = []
    for w in ev.workers:
        if w.type != 1:
            continue
        lines = ebp.disasm_worker(ev, w)
        if "function 0" not in lines:
            continue
        i = lines.index("function 0") + 1
        j = next((k for k in range(i, len(lines)) if lines[k].startswith("function ")), len(lines))
        f0 = "\n".join(lines[i:j]) + "\n"
        p = re.search(r"pushf (\S+)\n    pushf (\S+)\n    pushf (\S+)\n    callpopa setPosition\n", f0)
        mdl = re.search(r"pushii (\d+)\n    callpopa loadModel2?\n", f0)
        yw = re.search(r"pushf (\S+)\n    callpopa setRotationYaw\n", f0)
        try:
            pos = tuple(float(x) for x in p.groups()) if p else None
            yaw = float(yw.group(1)) if yw else 0.0
        except ValueError:
            continue
        if pos:
            out.append((w.index, int(mdl.group(1)) if mdl else 0, pos, yaw))
    return out


def exits(ev: ebp.Event) -> list[tuple[int, tuple, tuple, int | None, int | None]]:
    """The event's exits (edge triggers whose cross function calls 0x0011): worker, the two ends, room, entrance."""
    out = []
    for w in ev.workers:
        if w.type != 2:
            continue
        text = "\n".join(ebp.disasm_worker(ev, w)) + "\n"
        e = re.search(r"((?:    pushf \S+\n){6})    callpopa setCollisionEdgePosition\n", text)
        t = re.search(r"pushii (\d+)\n    pushii (\d+)\n    callpopa 0x0011", text)
        if not e or not t:
            continue
        try:
            v = [float(line.split()[1]) for line in e.group(1).strip().splitlines()]
        except ValueError:
            continue
        out.append((w.index, tuple(v[:3]), tuple(v[3:]), int(t.group(1)), int(t.group(2))))
    return out


def add_marker(name: str, coll: bpy.types.Collection, pos, yaw: float, mesh: bpy.types.Mesh) -> bpy.types.Object:
    o = bpy.data.objects.new(name, mesh)
    o.location = to_blender(*pos)
    o.rotation_euler = (0.0, 0.0, yaw_to_r(yaw))
    coll.objects.link(o)
    return o


def scene(loc: str) -> Path:
    m = json.loads((MAPS / f"{loc}.json").read_text(encoding="utf-8"))
    bpy.ops.wm.read_factory_settings(use_empty=True)
    floor = floor_object(loc, m)
    collection(FLOOR, "COLOR_04").objects.link(floor)
    floor.hide_select = True
    path, d = ebp.load(m["source"])
    ev = ebp.parse(path, d)
    ref = collection(REFERENCE, "COLOR_07")
    ref_mesh = person_mesh("reference person")
    am_ = actor_move(m)
    shift = lambda p: (p[0] + am_[0], p[1] + am_[1], p[2] + am_[2])     # noqa: E731
    for wi, model, pos, yaw in people(ev):
        o = add_marker(f"{wi} chr {model}", ref, shift(pos), yaw, ref_mesh)
        o.display_type = "WIRE"
        o.hide_select = True
    names = {i: n for n, i in ebp.event_ids().items()}
    for wi, a, b, room, ent in exits(ev):
        o = bpy.data.objects.new(f"{wi} exit to {names.get(room, room)} {ent}",
                                 gate_mesh(f"exit {wi}", to_blender(*shift(a)), to_blender(*shift(b))))
        o.display_type = "WIRE"
        o.hide_select = True
        ref.objects.link(o)
    am = arrow_mesh("entrance")
    for i, (yaw, x, y, z) in enumerate(ebp.entrances(ev)):
        o = add_marker(f"entrance {i}", ref, shift((x, y, z)), yaw, am)
        o.hide_select = True
    n_geo = import_geometry(loc, m) if "geometry" in m else 0
    n_cam = import_cameras(loc, m, ev) if "cameras" in m else 0
    n_fx = import_effects(loc, m) if "effects" in m else 0
    own = collection(ENTITIES, "COLOR_01")
    pm = person_mesh("ffxo person")
    ef = MAPS / loc / m.get("entities", "entities.json")
    for e in (ents_mod.load(ef) if ef.exists() else []):
        if e["kind"] == "exit":
            o = bpy.data.objects.new(e.get("name", "exit"), gate_mesh(f"ffxo {e.get('name', 'exit')}",
                                                                      to_blender(*e["from"]), to_blender(*e["to"])))
            own.objects.link(o)
            o["ffxo_kind"] = "exit"
            o["ffxo_target"] = e["target"]
            o["ffxo_entrance"] = e.get("entrance", 0)
            continue
        if e["kind"] == "save_sphere":
            o = add_marker(e.get("name", "save sphere"), own, e["pos"], 0.0, sphere_mesh("ffxo save sphere"))
            o["ffxo_kind"] = "save_sphere"
            o["ffxo_entrance"] = e.get("entrance", -1)
            o["ffxo_glow"] = 2 if e.get("glow") == "own" else int(bool(e.get("glow", False)))
            continue
        if e["kind"] == "chest":
            o = add_marker(e["name"], own, e["pos"], e.get("yaw", 0.0), chest_mesh("ffxo chest"))
            o["ffxo_kind"] = "chest"
            o["ffxo_contents"] = contents_text(e)
            continue
        o = add_marker(e.get("name", "person"), own, e["pos"], e.get("yaw", 0.0), pm)
        o["ffxo_kind"] = e["kind"]
        o["ffxo_model"] = e["model"]
        o["ffxo_lines"] = "\n".join(e.get("lines", []))
        for key in [k for k in e if k.startswith("lines_")]:
            o[f"ffxo_{key}"] = "\n".join(e[key])
    if not own.objects:
        models = ents_mod.people_models(ev)
        o = add_marker("person", own, people(ev)[0][2] if people(ev) else (0, 0, 0), 0.0, pm)
        o["ffxo_kind"] = "person"
        o["ffxo_model"] = min(models) if models else 0
        o["ffxo_lines"] = "{LF}Hello."
    out = MAPS / loc / f"{loc}.blend"
    out.parent.mkdir(parents=True, exist_ok=True)
    bpy.ops.wm.save_as_mainfile(filepath=str(out))
    print(f"FFXO scene: {out} ({len(floor.data.polygons)} floor triangles, {len(ref.objects)} reference objects, "
          f"{len(own.objects)} entities" + (f", {n_geo} geometry objects" if n_geo else "")
          + (f", {n_cam} camera objects" if n_cam else "") + (f", {n_fx} effect emitters" if n_fx else "") + ")")
    return out


def actor_move(m: dict) -> tuple[float, float, float]:
    mv = m.get("actor_move", [0, 0, 0])
    return (float(mv[0]), float(mv[1]), float(mv[2]))


def camera_move(m: dict) -> tuple[float, float, float]:
    mv = m.get("camera_move", [0, 0, 0])
    return (float(mv[0]), float(mv[1]), float(mv[2]))


def look_at(o: bpy.types.Object, target) -> None:
    from mathutils import Vector
    direction = Vector(target) - o.location
    if direction.length > 1e-6:
        o.rotation_euler = direction.to_track_quat("-Z", "Y").to_euler()


def camera_object(name: str, coll: bpy.types.Collection, eye, scr_depth: float) -> bpy.types.Object:
    cam = bpy.data.cameras.new(name)
    cam.sensor_fit = "VERTICAL"
    cam.sensor_height = SCREEN_HEIGHT / 10        # Blender keeps sensor sizes small: both in tenths
    cam.lens = scr_depth / 10
    cam.display_size = 10.0
    cam.clip_start, cam.clip_end = 1.0, 20000.0
    o = bpy.data.objects.new(name, cam)
    o.location = to_blender(*eye)
    coll.objects.link(o)
    return o


def point_mesh(name: str, coll: bpy.types.Collection, pts: list, edges: list) -> bpy.types.Object:
    me = bpy.data.meshes.new(name)
    me.from_pydata([to_blender(*p) for p in pts], edges, [])
    o = bpy.data.objects.new(name, me)
    coll.objects.link(o)
    return o


def import_cameras(loc: str, m: dict, ev: ebp.Event) -> int:
    """The source event's cameras, as a build makes them, into the collection "ffxo cameras"."""
    cf = MAPS / loc / m["cameras"]
    calls, data = cam_mod.load_edits(cf) if cf.exists() else ({}, {})
    vals, pts = cam_mod.values_as_built(ev, camera_move(m), calls, data)
    top = collection(CAMERAS, "COLOR_06")
    n = 0
    for off, ps in sorted(pts.items()):
        kind = next((s.data[off] for s in cam_mod.shots(ev) if off in s.data), "spline")
        o = point_mesh(f"data {off:#x} ({kind})", top, ps, [(i, i + 1) for i in range(len(ps) - 1)])
        o["ffxo_data"] = f"{off:#x}"
        n += 1
    for shot in cam_mod.shots(ev):
        sc = bpy.data.collections.new(f"w{shot.worker} f{shot.func}")
        made: list[bpy.types.Object] = []
        depth = next((float(c.inputs[0][2]) for c in shot.calls if c.name == "camSetScrDpt"
                      and c.inputs[0][0] == "const"), 1024.0)
        filt = [vals[c.id] for c in shot.calls if c.id in vals and c.name.endswith(("SetFilter", "SetFilter2"))]
        fy = next((vals[c.id][0] for c in shot.calls if c.id in vals and c.name.endswith(("FilterY", "FilterY2"))), None)
        looks: list[tuple[str, tuple]] = []
        mid_xz = ((sum(f[0] + f[2] for f in filt) / (2 * len(filt)), sum(f[1] + f[3] for f in filt) / (2 * len(filt)))
                  if filt else None)
        eyes = []
        for c in shot.calls:
            if c.id not in vals:
                continue
            v = vals[c.id]
            if c.name == "refSetPos":
                o = bpy.data.objects.new(c.id, None)
                o.empty_display_type, o.empty_display_size = "SPHERE", 3.0
                o.location = to_blender(*v)
                sc.objects.link(o)
                looks.append((c.id, tuple(v)))
            elif c.name == "camSetPos":
                o = camera_object(c.id, sc, v, depth)
                eyes.append(o)
            elif c.name == "camSetPolar":
                if not looks:
                    continue                       # it follows an actor (refSetAct): nothing to place
                lid, lp = looks[-1]
                o = camera_object(c.id, sc, cam_mod.polar_eye(lp, *v), depth)
                o["ffxo_look"] = lid
                look_at(o, to_blender(*lp))
            elif c.name.endswith(("SetFilter", "SetFilter2")):
                y = fy if fy is not None else (looks[-1][1][1] if looks else 0.0)
                o = point_mesh(c.id, sc, [(v[0], y, v[1]), (v[2], y, v[3])], [(0, 1)])
            elif c.name.endswith(("FilterY", "FilterY2")):
                x, z = mid_xz or ((looks[-1][1][0], looks[-1][1][2]) if looks else (0.0, 0.0))
                o = point_mesh(c.id, sc, [(x, v[0], z), (x, v[1], z)], [(0, 1)])
            elif "Hypot" in c.name or c.name in cam_mod.COORDS:
                o = bpy.data.objects.new(c.id, None)
                o.empty_display_type, o.empty_display_size = "PLAIN_AXES", 4.0
                p = (v[0], fy if fy is not None else 0.0, v[1]) if c.axes == "xz" else tuple(v[:3])
                o.location = to_blender(*p)
                sc.objects.link(o)
            else:
                continue
            o["ffxo_call"] = c.id
            made.append(o)
        k = 0
        for o in eyes:                                # the k-th eye looks at the k-th look-at point (or the last)
            if looks:
                look_at(o, to_blender(*looks[min(k, len(looks) - 1)][1]))
            elif mid_xz:
                look_at(o, to_blender(mid_xz[0], fy if fy is not None else 0.0, mid_xz[1]))
            k += 1
        if made:
            top.children.link(sc)
            n += len(made)
        else:
            bpy.data.collections.remove(sc)
    return n


def export_cameras(loc: str, m: dict) -> Path | None:
    """The collection "ffxo cameras" to the location's cameras file: every call and data block that differs from
    the game's (moved by "camera_move")."""
    coll = bpy.data.collections.get(CAMERAS)
    if coll is None or "cameras" not in m:
        return None
    path, d = ebp.load(m["source"])
    ev = ebp.parse(path, d)
    base, base_pts = cam_mod.values_as_built(ev, camera_move(m))
    objs = list(coll.all_objects)
    by_id = {str(o["ffxo_call"]): o for o in objs if "ffxo_call" in o}
    world = lambda o: to_game(*o.matrix_world.translation)             # noqa: E731
    verts = lambda o: [to_game(*(o.matrix_world @ v.co)) for v in o.data.vertices]   # noqa: E731
    calls, data = {}, {}
    for cid, o in sorted(by_id.items()):
        if cid not in base:
            raise SystemExit(f"FFXO export: {cid} is no camera call of {m['source']}")
        name, b = cid.split()[2], base[cid]
        if name == "camSetPolar":
            look = by_id.get(str(o.get("ffxo_look", "")))
            if look is None:
                raise SystemExit(f"FFXO export: {cid} has no look-at object ({o.get('ffxo_look')})")
            new = cam_mod.polar_of(world(look), world(o))
            dyaw = (new[0] - b[0] + 180) % 360 - 180
            if abs(dyaw) <= CAMERA_TOLERANCE and all(abs(new[i] - b[i]) <= CAMERA_TOLERANCE for i in (1, 2)):
                continue
            new[0] = b[0] + dyaw
        else:
            axes = cam_mod.EDITS[name].replace("-", "")
            if o.type == "MESH":
                ps = verts(o)
                if len(ps) < 2:
                    raise SystemExit(f"FFXO export: {cid} needs its two vertices")
                new = ([ps[0][0], ps[0][2], ps[1][0], ps[1][2]] if axes == "xzxz" else
                       [ps[0][1], ps[1][1]] if axes == "yy" else list(ps[0]))
            else:
                p = world(o)
                new = [p[0], p[2]] if axes == "xz" else list(p)
            if all(abs(x - y) <= CAMERA_TOLERANCE for x, y in zip(new, b)):
                continue
        calls[cid] = [round(x, 4) for x in new]
    for o in objs:
        if "ffxo_data" not in o:
            continue
        off = int(str(o["ffxo_data"]), 16)
        ps = verts(o)
        if len(ps) != len(base_pts.get(off, [])):
            raise SystemExit(f"FFXO export: {o.name} has {len(ps)} points, not {len(base_pts.get(off, []))} "
                             f"(a block keeps its number of points)")
        if any(abs(p[a] - q[a]) > CAMERA_TOLERANCE for p, q in zip(ps, base_pts[off]) for a in range(3)):
            data[f"{off:#x}"] = [[round(c, 4) for c in p] for p in ps]
    out = MAPS / loc / m["cameras"]
    out.write_text(json.dumps({"calls": calls, "data": data}, indent=1) + "\n", encoding="utf-8", newline="\n")
    print(f"FFXO export: {out} ({len(calls)} camera calls and {len(data)} data blocks placed)")
    return out


def effects_as_built(loc: str, m: dict, own: bool = True) -> list:
    """The map's emitters as a build makes them (moved by "effect_move", and with the effects file's places if own)."""
    map_name = m.get("map") or m["source"][:6]
    _, d = vpa.load(map_name)
    mv = m.get("effect_move", [0, 0, 0])
    ef = MAPS / loc / m["effects"]
    places = fx_mod.load_places(ef) if own and ef.exists() else {}
    built = fx_mod.build(map_name, d, (float(mv[0]), float(mv[1]), float(mv[2])), places,
                         fx_mod.map_events(map_name, [m["source"]]))
    return fx_mod.emitters(built.data, {e.effect for e in fx_mod.emitters(d) if e.index in built.bound})


def import_effects(loc: str, m: dict) -> int:
    """The map's free effect emitters, as a build makes them, into the collection "ffxo effects"."""
    coll = collection(EFFECTS, "COLOR_02")
    n = 0
    for e in effects_as_built(loc, m):
        if e.bound:
            continue
        o = bpy.data.objects.new(f"fx {e.index} (effect {e.effect})", None)
        o.empty_display_type = "SPHERE" if e.effect == 0 else "CIRCLE"
        o.empty_display_size = 6.0
        o.location = to_blender(*e.pos)
        o["ffxo_emitter"] = e.index
        coll.objects.link(o)
        n += 1
    return n


def export_effects(loc: str, m: dict) -> Path | None:
    """The collection "ffxo effects" to the location's effects file: every emitter not where the build would put it
    (moved by "effect_move")."""
    coll = bpy.data.collections.get(EFFECTS)
    if coll is None or "effects" not in m:
        return None
    base = {e.index: e for e in effects_as_built(loc, m, own=False)}
    places = {}
    for o in sorted(coll.all_objects, key=lambda o: int(o.get("ffxo_emitter", -1))):
        if "ffxo_emitter" not in o:
            continue
        i = int(o["ffxo_emitter"])
        if i not in base:
            raise SystemExit(f"FFXO export: {o.name}: the map has no emitter {i}")
        p = to_game(*o.matrix_world.translation)
        if any(abs(p[a] - base[i].pos[a]) > CAMERA_TOLERANCE for a in range(3)):
            places[str(i)] = [round(c, 4) for c in p]
    out = MAPS / loc / m["effects"]
    out.write_text(json.dumps({"emitters": places}, indent=1) + "\n", encoding="utf-8", newline="\n")
    print(f"FFXO export: {out} ({len(places)} effect emitters placed)")
    return out


def import_geometry(loc: str, m: dict) -> int:
    """The location's geometry file into the collection "ffxo geometry" (made from the game's map first if it does not
    exist yet)."""
    glb = MAPS / loc / m["geometry"]
    if not glb.exists():
        path, d = geo_mod.load(m.get("map") or m["source"][:6])
        glb.write_bytes(geo_mod.to_glb(geo_mod.MapModel(path, d)))
        print(f"FFXO scene: {glb} made from {path}")
    before = set(bpy.data.objects)
    bpy.ops.import_scene.gltf(filepath=str(glb))
    coll = collection(GEOMETRY, "COLOR_05")
    new = [o for o in bpy.data.objects if o not in before]
    for o in new:
        for c in list(o.users_collection):
            c.objects.unlink(o)
        coll.objects.link(o)
    texture_geometry(loc, m, [o for o in new if o.type == "MESH"])
    return len(new)


def texture_geometry(loc: str, m: dict, objs: list) -> None:
    """Gives each geometry object its segment's colour texture: the location's own PNG where "textures" names one,
    else the game's (decoded once into <location>/game_textures/, which stays out of git)."""
    path, d = geo_mod.load(m.get("map") or m["source"][:6])
    seg_tex = geo_mod.segment_textures(geo_mod.MapModel(path, d))
    own = {k.lower(): MAPS / loc / v for k, v in m.get("textures", {}).items()}
    game = geo_mod.export_textures(seg_tex.values(), MAPS / loc / "game_textures", log=lambda _m: None)
    mats: dict[str, bpy.types.Material] = {}
    for o in objs:
        if o.get("ffxo_texture"):            # a new object with a texture of its own (export_geometry)
            png = MAPS / loc / o["ffxo_texture"]
            key = f"own {png.name}"
            if key not in mats and png.exists():
                mats[key] = image_material(f"ffxo {png.stem}", png, False)
            if key in mats:
                o.data.materials.clear()
                o.data.materials.append(mats[key])
            continue
        n = o.get("ffxo_segment")
        if n is None:
            hit = re.match(r"s(\d+)", o.name)
            n = int(hit.group(1)) if hit else -1
        tp = seg_tex.get(int(n))
        if tp is None:
            continue
        stem = geo_mod.texture_stem(tp)
        if stem not in mats:
            png = own.get(stem, game[tp])
            alpha = any("transparent" in ms.name for ms in o.material_slots if ms.material)
            mats[stem] = image_material(f"ffxo {stem}", png, alpha)
            mats[stem]["ffxo_game_texture"] = stem
        o.data.materials.clear()
        o.data.materials.append(mats[stem])
    print(f"FFXO scene: {len(mats)} textures on the geometry"
          + (f" ({len([s for s in mats if s in own])} of the location's own)" if own else ""))


def image_material(name: str, png: Path, alpha: bool) -> bpy.types.Material:
    """A material showing one image (UV map 1), its alpha too if `alpha`."""
    mat = bpy.data.materials.new(name)
    mat.use_nodes = True
    nt = mat.node_tree
    bsdf = next(nd for nd in nt.nodes if nd.type == "BSDF_PRINCIPLED")
    img = nt.nodes.new("ShaderNodeTexImage")
    img.image = bpy.data.images.load(str(png), check_existing=True)
    img.location = (-400, 200)
    nt.links.new(img.outputs["Color"], bsdf.inputs["Base Color"])
    if alpha:
        nt.links.new(img.outputs["Alpha"], bsdf.inputs["Alpha"])
    bsdf.inputs["Roughness"].default_value = 0.9
    return mat


def mark_new_objects(loc: str, objs: list) -> int:
    """Each geometry object that is no segment of the map (a new one) gets "ffxo_texture": the image of its material's
    first Image Texture node, as a path relative to the location's folder. An image with no file there yet (made or
    painted in Blender) is saved there as a PNG first. tools/maps/geometry.py turns these objects into new segments
    with materials of their own."""
    own = MAPS / loc
    n = 0
    for o in objs:
        if o.type != "MESH" or o.get("ffxo_segment") is not None or re.match(r"s\d+", o.name):
            continue
        img = None
        for ms in o.material_slots:
            if ms.material and ms.material.use_nodes:
                img = next((nd.image for nd in ms.material.node_tree.nodes
                            if nd.type == "TEX_IMAGE" and nd.image is not None), None)
            if img:
                break
        if img is None:
            print(f"FFXO export: {o.name!r} is not a segment of the map and has no image texture; left out")
            continue
        src = Path(bpy.path.abspath(img.filepath)) if img.filepath else None
        if src is None or not src.exists() or img.is_dirty or own not in src.resolve().parents:
            src = own / f"{re.sub(r'[^A-Za-z0-9_]+', '_', Path(img.name).stem)}.png"
            img.filepath_raw = str(src)
            img.file_format = "PNG"
            img.save()
        o["ffxo_texture"] = src.resolve().relative_to(own.resolve()).as_posix()
        n += 1
    return n


def export_geometry(loc: str, m: dict) -> Path | None:
    """The collection "ffxo geometry" to the location's geometry file (glTF, as tools/maps/geometry.py reads it)."""
    coll = bpy.data.collections.get(GEOMETRY)
    if coll is None or "geometry" not in m:
        return None
    out = MAPS / loc / m["geometry"]
    new = mark_new_objects(loc, list(coll.all_objects))
    if new:
        print(f"FFXO export: {new} new objects with textures of their own")
    bpy.ops.object.select_all(action="DESELECT")
    for o in coll.all_objects:
        o.select_set(True)
    bpy.ops.export_scene.gltf(filepath=str(out), export_format="GLB", use_selection=True, export_extras=True,
                              export_yup=True, export_texcoords=True, export_normals=True,
                              export_vertex_color="ACTIVE", export_materials="NONE")
    print(f"FFXO export: {out} ({len(coll.all_objects)} geometry objects)")
    return out


def export(loc: str) -> Path:
    m = json.loads((MAPS / f"{loc}.json").read_text(encoding="utf-8"))
    geo = export_geometry(loc, m)
    cams = export_cameras(loc, m)
    fx = export_effects(loc, m)
    if "entities" not in m and (geo or cams or fx) is not None:
        print(f"FFXO export: {loc}.json names no \"entities\"; only the geometry, cameras and effects were written")
        return geo or cams or fx
    coll = bpy.data.collections.get(ENTITIES)
    if coll is None:
        raise SystemExit(f"FFXO export: no collection '{ENTITIES}' in this file")
    out_ents = []
    for o in sorted(coll.all_objects, key=lambda o: o.name):
        kind = o.get("ffxo_kind")
        if not kind:
            continue
        if kind == "exit":
            if o.type != "MESH" or len(o.data.vertices) < 2:
                raise SystemExit(f"FFXO export: exit {o.name} needs a mesh with vertices 0 and 1 (the edge)")
            ends = [to_game(*(o.matrix_world @ o.data.vertices[i].co)) for i in (0, 1)]
            out_ents.append({"kind": "exit", "name": o.name,
                             "from": [round(c, 3) for c in ends[0]], "to": [round(c, 3) for c in ends[1]],
                             "target": str(o.get("ffxo_target", "")), "entrance": int(o.get("ffxo_entrance", 0))})
            continue
        x, y, z = to_game(*o.matrix_world.translation)
        if kind == "save_sphere":
            e = {"kind": "save_sphere", "name": o.name, "pos": [round(x, 3), round(y, 3), round(z, 3)]}
            if int(o.get("ffxo_entrance", -1)) >= 0:
                e["entrance"] = int(o["ffxo_entrance"])
            if int(o.get("ffxo_glow", 0)):
                e["glow"] = "own" if int(o["ffxo_glow"]) == 2 else True
            out_ents.append(e)
            continue
        r = o.matrix_world.to_euler().z
        if kind == "chest":
            out_ents.append({"kind": "chest", "name": o.name, "pos": [round(x, 3), round(y, 3), round(z, 3)],
                             "yaw": round(r_to_yaw(r), 4), **contents_fields(o.name, str(o.get("ffxo_contents", "")))})
            continue
        e = {"kind": str(kind), "name": o.name, "model": int(o.get("ffxo_model", 0)),
             "pos": [round(x, 3), round(y, 3), round(z, 3)], "yaw": round(r_to_yaw(r), 4)}
        lines = [s for s in str(o.get("ffxo_lines", "")).split("\n") if s.strip()]
        if lines:
            e["lines"] = lines
        for key in sorted(k for k in o.keys() if k.startswith("ffxo_lines_")):
            said = [s for s in str(o[key]).split("\n") if s.strip()]
            if said:
                e[key[len("ffxo_"):]] = said
        out_ents.append(e)
    out = MAPS / loc / m.get("entities", "entities.json")
    out.write_text(json.dumps({"entities": out_ents}, indent=2, ensure_ascii=False) + "\n", encoding="utf-8", newline="\n")
    ents_mod.load(out)   # validates
    print(f"FFXO export: {out} ({len(out_ents)} entities)")
    return out


def main(argv: list[str]) -> None:
    if len(argv) != 2 or argv[0] not in ("scene", "export"):
        raise SystemExit("usage: ... -- scene|export <location>")
    (scene if argv[0] == "scene" else export)(argv[1])


if __name__ == "__main__":
    main(sys.argv[sys.argv.index("--") + 1:] if "--" in sys.argv else [])
