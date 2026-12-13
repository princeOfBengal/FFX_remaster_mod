#!/usr/bin/env python3
"""Entities of a mod location, placed in Blender, written as new workers of its script (plan milestone C2,
docs/maps.md "Entities from Blender").

content/maps/<location>/entities.json (written by tools/blender/ffxo_entities.py, or by hand):

  {"entities": [
     {"kind": "person", "name": "guide", "model": 8273,
      "pos": [-640.0, 35.57, -75.0], "yaw": 0.75,
      "lines": ["{LF}Welcome to the Calm Lands.{BREAK}{LF}Mind the fiends."],
      "lines_fr": ["{LF}Bienvenue dans la Plaine Félicité.{BREAK}{LF}Gare aux monstres."]}
  ]}

Positions are game units (y grows downwards), yaw is radians (yaw a faces (cos a, 0, sin a)). Each line is one
message box in Fahrenheit's text notation (tools/maps/text.py); talking to the person says them in order. "lines" is
English; "lines_<lang>" (fr, de, it, es, ja, ko, zh: text.LANGS) are the same boxes in another of the game's
languages, as many as "lines". The build adds every person's lines to each language's text file of the map, at the
same numbers; a language without its own gets the English ones (in Japanese, Korean and Chinese, in fullwidth
letters), so a box is never empty.

kind "person": a person who stands, turns to the player when talked to, says the lines and turns back. The model must
be one a person of the source event uses: its motion group, turning motions and the map's shared set-up subroutine are
taken from that person's set-up (read from the game's file at build time, so nothing of the game's is stored here).
Quest people (a quest character with "new", docs/quests.md "New people") are persons too, made by location.py from
the quest files with a "present_key": their set-up ends by asking the mod (call 0xF003) whether they are there now,
and hides them if not.

kind "exit": a line on the floor that takes the player to another map when they walk over it, as the game's exits do
(a kind-2 edge trigger: its set-up places the edge, crossing it fades out and calls 0x0011 with the room and entrance).
Before that it tells the mod where it leads (the mod's call 0xF001): a mod location, or a game map as the game has it.

     {"kind": "exit", "name": "to central", "from": [-600, 36, -80], "to": [-600, 36, -40],
      "target": "nagi0100", "entrance": 0}

  from, to   the edge's ends (game units, on the floor)
  target     the event (map) it leads to, by name, or a mod location (content/maps/<id>.json): the game is sent to
             the location's host room and the mod sets it up as that location
  entrance   one of that map's entrances (where the player arrives; for a location, one of its source event's;
             tools/blender/ffxo_entities.py shows the source map's own, and `entities.py entrances <event>` lists any)

kind "save_sphere": a save sphere, made from the source event's own (the kind-1 worker with model 20481): its set-up up
to where it is placed, then our place; and its plain talk (the party healed, the map's own "Save?" choice, the save
menu), with the entrance it records as ours. Loading a save made there puts the player at that entrance of the map
(the mod puts a location's party back where it was); it defaults to the entrance nearest the sphere.
The sphere's idle glow is one of the map's effects, and an effect follows one actor only (the last to bind it). So a
new sphere leaves the glow on the game's sphere and has none of its own (the glow is the orb: without it the sphere is
an empty pedestal), unless "glow": true, which moves the glow to the new sphere (for a location that hides the game's),
or "glow": "own": the location's build adds a copy of the glow's emitter to the map under a new effect number
(tools/maps/effects.py add_emitters) and the new sphere binds that one, so both spheres have an orb. The flash when a
sphere is used is bound by each sphere as it is used, so both have it.

     {"kind": "save_sphere", "name": "sphere", "pos": [-630, 37, -70], "entrance": 4}

kind "chest": a treasure chest, made from the source event's own (a kind-1 worker with model 20482: its set-up, talk,
opening motions and sounds), with our place and facing and our contents; if none of its chests can be changed so, our
template of the game's usual chest, with the parts that differ by map taken from one of them (the map's shared set-up
subroutine, worker 0's functions that open it, its private variable). 101 of the 107 events with chests can have one. The game keeps a chest's "opened" flag in a
bit of a map save variable; ours asks the mod instead (call 0xF000 with the chest's number), which keeps it in its
own save block by location and name (src/ffxo.core/map_chests.cs, map_calls.cs). It gives treasure 0x7000 + its number, which the
mod fills with the contents; build/chests.json tells the mod which. Contents: one of
     "item": id, "count": 1..255     an item (0x2000 Potion, ...; JSON numbers are decimal: 8192)
     "gil": 100..25500               gil, in hundreds (the treasure table stores gil / 100)
     "key_item": id                  a key item (0xA000 ...)
     "equipment": n                  one of the game's 86 pieces of equipment (battle/kernel/buki_get.bin, 0..85)
     "equipment": {"character": "tidus", "type": "weapon", "slots": 2, "abilities": [32798]}
                                     a piece of our own: tidus, yuna, auron, kimahri, wakka, lulu or rikku; weapon or
                                     armor; 1..4 slots; up to that many auto-abilities (0x8000.., such as 0x801E
                                     = 32798); the game names it from them, as it does the pieces monsters drop

     {"kind": "chest", "name": "chest", "pos": [-630, 37, -70], "yaw": 1.57, "item": 8192, "count": 2}

  python tools/maps/entities.py models <event>     the models the event's people use, with what is taken from them
  python tools/maps/entities.py entrances <event>  the event's entrances (yaw, position)
  python tools/maps/entities.py sphere <event>     the event's save sphere, as a new one would be made from it
  python tools/maps/entities.py chest <event>      the event's chest, as a new one would be made from it
"""
from __future__ import annotations

import argparse
import json
import re
import sys
from dataclasses import dataclass
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
import ebp  # noqa: E402
from text import LANGS  # noqa: E402

KINDS = {"person", "exit", "save_sphere", "chest"}
SPHERE_MODEL = 20481


@dataclass
class Model:
    model: int
    worker: int                        # the event's person it is taken from
    motion_group: tuple[int, int]
    turn_motions: list[int]            # four, for 0x00c5
    setup: int | None                  # the shared set-up subroutine (jsr, with the model in I0), if the person uses one


def people_models(ev: ebp.Event) -> dict[int, Model]:
    out: dict[int, Model] = {}
    for w in ev.workers:
        if w.type != 1:
            continue
        lines = ebp.disasm_worker(ev, w)
        if "function 0" not in lines:
            continue
        i = lines.index("function 0") + 1
        j = next((k for k in range(i, len(lines)) if lines[k].startswith("function ")), len(lines))
        f0 = "\n".join(lines[i:j]) + "\n"
        m = re.search(r"pushii (\d+)\n    callpopa loadModel\n", f0)
        mg = re.search(r"pushii (\d+)\n    pushii (\d+)\n    callpopa loadModelMotionGroup\n", f0)
        tm = re.search(r"((?:    pushi -?\d+(?: @\d+)?\n){4})    callpopa 0x00c5", f0)
        js = re.search(r"popi0\n    jsr (\S+)\n", f0)
        if not (m and mg and tm):
            continue
        model = int(m.group(1))
        if model in out:
            continue
        turns = [int(x.split()[1]) for x in tm.group(1).strip().splitlines()]
        out[model] = Model(model, w.index, (int(mg.group(1)), int(mg.group(2))), turns,
                           int(js.group(1), 0) if js else None)
    return out


def load(path: Path) -> list[dict]:
    data = json.loads(path.read_text(encoding="utf-8"))
    return check(data.get("entities", []), path.name)


def check(ents: list[dict], label: str) -> list[dict]:
    """Raises ValueError for an entity that cannot be built; returns the list."""
    names = set()
    for n, e in enumerate(ents):
        where = f"{label}: entity {n} ({e.get('name', '?')})"
        if e.get("kind") not in KINDS:
            raise ValueError(f"{where}: kind must be one of {sorted(KINDS)}")
        def point(key: str) -> None:
            if len(e.get(key, [])) != 3 or not all(isinstance(c, (int, float)) for c in e[key]):
                raise ValueError(f"{where}: {key} must be [x, y, z]")
        if e["kind"] == "person":
            point("pos")
            if not isinstance(e.get("model"), int):
                raise ValueError(f"{where}: model must be a number")
            if not isinstance(e.get("yaw", 0.0), (int, float)):
                raise ValueError(f"{where}: yaw must be a number")
            if not isinstance(e.get("lines", []), list) or not all(isinstance(s, str) for s in e.get("lines", [])):
                raise ValueError(f"{where}: lines must be a list of strings")
            for key in [k for k in e if k.startswith("lines_")]:
                lang = key[len("lines_"):]
                if lang not in LANGS or lang == "en":
                    raise ValueError(f"{where}: {key}: no such language; lines_ takes one of "
                                     f"{', '.join(k for k in LANGS if k != 'en')} (lines is English)")
                v = e[key]
                if not isinstance(v, list) or not all(isinstance(s, str) for s in v):
                    raise ValueError(f"{where}: {key} must be a list of strings")
                if len(v) != len(e.get("lines", [])):
                    raise ValueError(f"{where}: {key} has {len(v)} lines and lines {len(e.get('lines', []))}: each "
                                     f"language says the same message boxes")
        elif e["kind"] == "save_sphere":
            point("pos")
            if "entrance" in e and (not isinstance(e["entrance"], int) or e["entrance"] < 0):
                raise ValueError(f"{where}: entrance must be a number from 0")
            if not (isinstance(e.get("glow", False), bool) or e.get("glow") == "own"):
                raise ValueError(f"{where}: glow must be true, false or \"own\"")
        elif e["kind"] == "chest":
            point("pos")
            if not isinstance(e.get("yaw", 0.0), (int, float)):
                raise ValueError(f"{where}: yaw must be a number")
            what = [key for key in ("item", "key_item", "gil", "equipment") if key in e]
            if len(what) != 1:
                raise ValueError(f"{where}: give one of item (with count), key_item, gil or equipment")
            v = e[what[0]]
            if what[0] == "gil" and not (isinstance(v, int) and 100 <= v <= 25500 and v % 100 == 0):
                raise ValueError(f"{where}: gil must be 100..25500, in hundreds (the treasure table stores gil / 100)")
            if what[0] == "equipment":
                piece(v, where)          # raises if it is not a piece
            elif what[0] != "gil" and not (isinstance(v, int) and 0 <= v <= 0xFFFF):
                raise ValueError(f"{where}: {what[0]} must be an id (such as 0x2000 for a Potion; JSON takes it in decimal)")
            if not isinstance(e.get("count", 1), int) or not 1 <= e.get("count", 1) <= 255 or ("count" in e and what[0] != "item"):
                raise ValueError(f"{where}: count must be 1..255, with item")
            if not isinstance(e.get("name"), str) or not e["name"]:
                raise ValueError(f"{where}: a chest needs a name (its opened flag is kept by location and name)")
        else:
            point("from")
            point("to")
            if not isinstance(e.get("target"), str) or not e["target"]:
                raise ValueError(f"{where}: target must be an event name (such as nagi0100)")
            if not isinstance(e.get("entrance", 0), int) or e.get("entrance", 0) < 0:
                raise ValueError(f"{where}: entrance must be a number from 0")
        if e.get("name") in names:
            raise ValueError(f"{where}: two entities have this name")
        names.add(e.get("name"))
    return ents


def f(v: float) -> str:
    s = f"{float(v):.6g}"
    return s if any(c in s for c in ".en") else s + ".0"


def turn(target_line: str) -> str:
    """Turn to the rotation target set just before (the map's people do it this way)."""
    return f"""{target_line}
    call 0x00c6
    popi3
    pushi3
    call 0x00c7
    callpopa playCharMotion
    pushf 0.0
    pushi3
    pushii 15
    pushii 30
    call computeRotationDuration
    callpopa setRotationTiming
    pushii 0
    pushii 4099
    pushii 0
    callpopa startRotation
    callpopa waitForRotation
    callpopa resetMotion
"""


def say(line: int, label: str) -> str:
    return f"""    pushii 0
    pushii 256
    pushii 448
    pushii 4
    callpopa positionMessage
    pushii 0
    pushii 1
    callpopa setMessageBoxTransparent
    pushii 0
    pushii {line}
    callpopa displayFieldString
    pushii 0
    pushii 28674
    callpopa setTextFlags
    pushii 0
    pushii 0
    callpopa 0x006a
{label}_wait:
    pushii 0
    call 0x008f
    pushii 1
    eq
    popxncjmp {label}_later
    jmp {label}_done
{label}_later:
    pushii 1
    callpopa wait
    jmp {label}_wait
{label}_done:
    pushii 0
    callpopa 0x007c
    pushii 0
    callpopa 0x006b
    pushii 0
    pushii 1
    callpopa 0x0084
"""


PERSON_PRESENT = 0xF003   # the mod's call: 1 if the quest person with this key is there now (src/ffxo.core/quest_people.cs)


def absent(key: int) -> str:
    """End of a quest person's set-up: ask the mod whether they are there now; if not, hide them as the game's people
    leave a scene (talk and touch off, no collision, hidden). The mod shows or hides them later as the quest moves on."""
    return f"""    pushi {key}
    call 0x{PERSON_PRESENT:04x}
    popxcjmp present
    pushii 0
    callpopa disableFieldInteraction
    pushii 1
    callpopa disableFieldInteraction
    pushii 1
    callpopa 0x500f
    pushii 1
    callpopa 0x5008
present:
"""


def person(e: dict, m: Model, first_line: int) -> str:
    """The listing of a new kind-1 worker for a person entity; its lines are numbered from first_line."""
    x, y, z = e["pos"]
    setup = f"""    pushii {m.model}
    popi0
    jsr {m.setup}
""" if m.setup is not None else ""
    turns = "".join(f"    pushi {t}\n" for t in m.turn_motions)
    tail = absent(e["present_key"]) if "present_key" in e else ""
    out = f"""worker new kind 1    ; entity "{e.get('name', '')}": person, model {m.model} (as the game's worker {m.worker})
function 0
{setup}    pushii -1
    callpopa linkWorkerToChr
    pushf 1.0
    callpopa 0x0017
    pushf 16.0
    callpopa 0x006c
    pushf {f(x)}
    pushf {f(y)}
    pushf {f(z)}
    callpopa setPosition
    pushii -1
    call getWorkerIndex
    callpopa 0x0077
    pushf {f(e.get('yaw', 0.0))}
    callpopa setRotationYaw
    pushii {m.motion_group[0]}
    pushii {m.motion_group[1]}
    callpopa loadModelMotionGroup
    pushii {m.model}
    callpopa loadModel
    pushii 1
    callpopa 0x502a
    pushii -1
    callpopa setActorWeight
{turns}    callpopa 0x00c5
    pushii 0
    callpopa enableFieldInteraction
    pushii 1
    callpopa enableFieldInteraction
{tail}    ret
function 1
    callpopa halt
function 2
"""
    lines = e.get("lines", [])
    if lines:
        out += "    callpopa 0x005e\n    callpopa saveRotation\n"
        out += turn("""    pushii 0
    call getWorkerX
    pushii 0
    call getWorkerY
    pushii 0
    call getWorkerZ
    call 0x00f4
    callpopa setRotationTarget1""")
        out += "    pushii -1\n    call getWorkerIndex\n    pushii 1\n    callpopa 0x507e\n"
        for i in range(len(lines)):
            out += say(first_line + i, f"line{i}")
        out += "    pushii -1\n    call getWorkerIndex\n    pushii 0\n    callpopa 0x507e\n"
        out += "    callpopa 0x005d\n    pushii 8\n    callpopa 0x505c\n    callpopa resetMotion2\n"
        out += turn("    call SavedRotation1\n    callpopa setRotationTarget1")
    out += "    ret\n" + "".join(f"function {i}\n    ret\n" for i in range(3, 8))
    return out


@dataclass
class Sphere:
    worker: int                        # the event's save sphere it is taken from
    setup: list[str]                   # its function 0 up to (not with) the arguments of setPosition
    talk: list[str]                    # its function 2 (the plain save talk)
    entrance: int                      # the entrance its talk records (0x016f)


def _function(lines: list[str], n: int) -> list[str]:
    """The lines of function n (from a disasm_worker listing; functions that share code end at the next one)."""
    i = lines.index(f"function {n}") + 1
    j = next((k for k in range(i, len(lines)) if lines[k].startswith("function ")), len(lines))
    return lines[i:j]


def save_sphere(ev: ebp.Event) -> Sphere:
    """The parts of the event's own save sphere a new one is made of."""
    for w in ev.workers:
        if w.type != 1:
            continue
        lines = ebp.disasm_worker(ev, w)
        if "function 0" not in lines or "function 2" not in lines:
            continue
        f0, f2 = _function(lines, 0), _function(lines, 2)
        t0 = "\n".join(f0) + "\n"
        if f"    pushii {SPHERE_MODEL}\n    callpopa loadModel\n" not in t0:
            continue
        t2 = "\n".join(f2) + "\n"
        if "callpopa showModularMenu" not in t2 or "callpopa displayFieldChoice" not in t2:
            continue
        at = next(i for i, s in enumerate(f0) if s.strip().startswith("callpopa setPosition"))
        args_from = max(i for i in range(at) if re.match(r"\s+(call|callpopa|jsr|ret)\b", f0[i])) + 1
        setup = f0[:args_from]
        used = {m.group(1) for s in setup for m in [re.search(r"jmp (\S+)|cjmp (\S+)", s)] if m and m.group(1)}
        if any(re.fullmatch(r"\w+:", s) for s in setup) or used:
            raise ValueError(f"the save sphere (worker {w.index}) jumps in its set-up before it is placed")
        ent = re.findall(r"pushii (\d+)\n    callpopa 0x016f", t2)
        if len(ent) != 1 or not f2 or f2[-1].strip() != "ret":
            raise ValueError(f"the save sphere's talk (worker {w.index}, function 2) is not of the plain shape")
        return Sphere(w.index, setup, f2, int(ent[0]))
    raise ValueError(f"{Path(ev.path).stem} has no save sphere to make one from (a kind-1 worker with model "
                     f"{SPHERE_MODEL} whose talk opens the save menu)")


_GLOW = r"    pushii (\d+)\n    pushii 0\n    callpopa bindGfxToTarget\n    pushii \1\n    pushii 1\n    callpopa 0x8002[^\n]*\n"


def sphere_glow(ev: ebp.Event) -> int:
    """The effect number of the source map's save sphere glow (bound in its set-up)."""
    sp = save_sphere(ev)
    found = re.findall(_GLOW, "\n".join(sp.setup) + "\n")
    if len(found) != 1:
        raise ValueError(f"the save sphere's set-up (worker {sp.worker}) does not start its glow as expected")
    return int(found[0])


def sphere_(e: dict, ev: ebp.Event) -> str:
    """The listing of a new kind-1 worker for a save sphere entity."""
    sp = save_sphere(ev)
    x, y, z = e["pos"]
    ents = ebp.entrances(ev)
    if "entrance" in e:
        ent = e["entrance"]
        if ent >= len(ents):
            raise ValueError(f"entity {e.get('name')}: {Path(ev.path).stem} has {len(ents)} entrances, not {ent}")
    else:
        ent = min(range(len(ents)), key=lambda i: (ents[i][1] - x) ** 2 + (ents[i][3] - z) ** 2)
    talk = "\n".join(sp.talk) + "\n"
    talk = re.sub(r"pushii \d+\n    callpopa 0x016f", f"pushii {ent}\n    callpopa 0x016f", talk)
    setup = "\n".join(sp.setup) + "\n"
    glow = e.get("glow", False)
    if glow is False:
        # the idle glow: bindGfxToTarget(g, 0) then 0x8002(g, 1), as every save sphere of the game has it
        setup, n = re.subn(_GLOW, "", setup)
        if n != 1 or re.search(r"Gfx|callpopa 0x80", setup):
            raise ValueError(f"the save sphere's set-up (worker {sp.worker}) does not start its glow as expected")
    elif glow == "own":
        if "orb" not in e:
            raise ValueError(f"entity {e.get('name')}: \"glow\": \"own\" needs the map's new emitter (a location "
                             f"build adds it)")
        g = e["orb"]
        setup, n = re.subn(_GLOW, f"    pushii {g}\n    pushii 0\n    callpopa bindGfxToTarget\n    pushii {g}\n"
                                  f"    pushii 1\n    callpopa 0x8002\n", setup)
        if n != 1:
            raise ValueError(f"the save sphere's set-up (worker {sp.worker}) does not start its glow as expected")
    note = f", with its own glow (effect {e['orb']})" if glow == "own" else ", with the idle glow" if glow else ""
    return (f"worker new kind 1    ; entity \"{e.get('name', '')}\": save sphere (as the game's worker {sp.worker}), "
            f"records entrance {ent}{note}\nfunction 0\n" + setup.rstrip("\n") + f"""
    pushf {f(x)}
    pushf {f(y)}
    pushf {f(z)}
    callpopa setPosition
    pushii 0
    callpopa enableFieldInteraction
    pushii 1
    callpopa enableFieldInteraction
    ret
function 1
    callpopa halt
function 2
""" + talk + "".join(f"function {i}\n    ret\n" for i in range(3, 8)))


CHEST_MODEL = 20482
MOD_TREASURE = 0x7000     # obtainTreasure numbers from here are the location's own chests (src/ffxo.core/triggers.cs)
CHEST_OPENED = 0xF000     # the mod's call (group 0xF, src/ffxo.core/map_calls.cs): 1 if the location's chest K is opened
# a chest's "opened" flag: a bit of an array variable's element (index, variable, bit) or of a plain variable
# ("s", variable, bit); tested (load, bit, and) and set (load, bit, or, store; stack-neutral)
_TEST_A = re.compile(r"    pushii (\d+)\n    pushar (v\d+)\n    pushii (\d+)\n    and\n")
_TEST_S = re.compile(r"    pushv (v\d+)\n    pushii (\d+)\n    and\n")
_SET_A = re.compile(r"    pushii (\d+)\n    repush\n    pushar (v\d+)\n    pushii (\d+)\n    or\n    popar (v\d+)\n")
_SET_S = re.compile(r"    pushv (v\d+)\n    pushii (\d+)\n    or\n    popv (v\d+)\n")
_OBTAIN = re.compile(r"    pushii (\d+)\n    pushii (\d+)\n    callpopa obtainTreasure\n")
# placed with plain numbers (setPosition or warpToPoint), turned with a plain number or towards a plain point
_PLACE = re.compile(r"    pushf [^\n]+\n    pushf [^\n]+\n    pushf [^\n]+\n    callpopa (setPosition|warpToPoint)\n")
_YAW = re.compile(r"(?:    pushf [^\n]+\n    pushf [^\n]+\n    pushf [^\n]+\n    call 0x00f4[^\n]*\n|    pushf [^\n]+\n)"
                  r"    callpopa setRotationYaw\n")
# the parts a chest made from our template takes from one of the event's chests
_REQ = re.compile(r"    pushii (\d+)\n    pushii 0\n    pushii (\d+)\n    req\n    popa\n")
_REQCHG6 = re.compile(r"    pushii 0\n    pusharp (v\d+)\n    pushii 0\n    pushii 6\n    reqchg\n")
_PREFIX = re.compile(r"(?:    pushii 20482\n    popi0\n)?    jsr 0x[0-9a-f]+\n")
LID_OPEN = 1342312450      # the chest's open pose (setMotionMoves) and its opening motion (playCharMotion3)
LID_OPENING = 1342312448
CHEST_SOUND = -2147483639


def _tests(t: str) -> list[tuple[str, str, str]]:
    return _TEST_A.findall(t) + [("s", v, b) for v, b in _TEST_S.findall(t)]


def _sets(t: str) -> set[tuple[str, str, str, str]]:
    return set(_SET_A.findall(t)) | {("s", v, b, v2) for v, b, v2 in _SET_S.findall(t)}


@dataclass
class Chest:
    worker: int                        # the event's chest it is taken from
    private: int                       # bytes of private data (its private variables: v358 in nagi0000, for reqchg)
    how: str                           # "own": the worker itself, changed; "template": ours, with parts of it
    text: str = ""                     # own: its listing (functions and labels, without the "worker" line)
    flag: tuple[str, str, str] = ("", "", "")  # own: its "opened" flag, "v21[0] bit 1" = ("0", "v21", "1"), "s" plain
    treasure: int = 0                  # own: what it gives (a number of the treasure table, takara.bin)
    prefix: str = ""                   # template: its set-up before loadModel (the map's shared subroutine)
    opening: tuple[str, str] = ("", "")  # template: req (level, function) of worker 0 to open it, and after
    after: tuple[str, str] = ("", "")
    var: str = ""                      # template: the private variable its reqchg passes (to function 6)
    motion: int = LID_OPENING          # template: the lid's opening motion


def _chest_workers(ev: ebp.Event):
    """The event's chests: (worker, its listing lines, its text) of each kind-1 worker that loads model 20482."""
    for w in ev.workers:
        if w.type != 1:
            continue
        try:
            lines = ebp.disasm_worker(ev, w)
        except ValueError:
            continue
        t = "\n".join(lines[1:]) + "\n"
        if f"    pushii {CHEST_MODEL}\n    callpopa loadModel\n" in t and "function 0" in lines and "function 2" in lines:
            yield w, lines, t


def _own(ev: ebp.Event) -> Chest | None:
    """The event's first chest that a new one can be made from as it is: its "opened" flag one bit of one variable,
    only set (or + store) and tested (and + jump), tested in its set-up, and its set-up placing and turning it with
    plain numbers (or towards a plain point). Everything else it does (which party member opens it, riding a chocobo,
    ...) is kept."""
    for w, lines, t in _chest_workers(ev):
        sets, obtains = _sets(t), _OBTAIN.findall(t)
        if len(sets) != 1 or not obtains or len({o[1] for o in obtains}) != 1:
            continue
        idx, var, bit, var2 = sets.pop()
        flag = (idx, var, bit)
        f0 = "\n".join(_function(lines, 0)) + "\n"
        if var2 != var or flag not in _tests(f0) or not (_PLACE.search(f0) and _YAW.search(f0)):
            continue
        if len(_PLACE.findall(t)) != 1 or len(_YAW.findall(t)) != 1:
            continue
        if re.search(rf"\b{var}\b", _unflag(t, flag, "")):     # the flag's variable used in some other way
            continue
        return Chest(w.index, ebp.U32(ev.s, w.head + ebp.W_PRIVATE_LEN), "own", t, flag, int(obtains[0][1]))
    return None


def _template(ev: ebp.Event) -> Chest | None:
    """The event's first chest whose parts a chest of our template can take: a set-up that only calls the map's shared
    subroutine before loading the model, a talk that asks worker 0 to open it and, after obtainTreasure, to finish,
    and a swap (reqchg) to function 6 for its opened state."""
    for w, lines, t in _chest_workers(ev):
        f0 = "\n".join(_function(lines, 0)) + "\n"
        f2 = "\n".join(_function(lines, 2)) + "\n"
        load_at = f0.find(f"    pushii {CHEST_MODEL}\n    callpopa loadModel\n")
        if load_at < 0:
            continue
        pre = f0[:load_at]
        reqs, ob, swap = list(_REQ.finditer(f2)), f2.find("callpopa obtainTreasure"), _REQCHG6.search(t)
        before = [r for r in reqs if r.end() < ob]
        after = [r for r in reqs if r.start() > ob]
        if not _PREFIX.fullmatch(pre) or ob < 0 or not before or not after or not swap:
            continue
        # a talk with branches (which party member, a trial's chest) asks several times: the first branch's two
        motion = re.search(r"    pushi (\d+)\n    callpopa playCharMotion3\n", f2)
        return Chest(w.index, ebp.U32(ev.s, w.head + ebp.W_PRIVATE_LEN), "template", prefix=pre,
                     opening=before[-1].groups(), after=after[0].groups(), var=swap.group(1),
                     motion=int(motion.group(1)) if motion else LID_OPENING)
    return None


def chest(ev: ebp.Event) -> Chest:
    """What a new chest of the event is made from: one of its own chests as it is (_own), else our template with the
    parts of one of its chests (_template)."""
    c = _own(ev) or _template(ev)
    if c is None:
        raise ValueError(f"{Path(ev.path).stem} has no chest to make one from (a kind-1 worker with model "
                         f"{CHEST_MODEL} whose set-up calls the map's shared subroutine and whose talk asks worker 0 to "
                         f"open it; 101 of the 107 events with chests have one, docs/maps.md \"Chests from Blender\")")
    return c


def _unflag(t: str, flag: tuple[str, str, str], test: str) -> str:
    """The listing with the flag's tests replaced by test (code that pushes whether it is opened) and its sets removed
    (each is stack-neutral: index, repush, load, or, store; or load, or, store)."""
    t = _TEST_A.sub(lambda m: test if m.groups() == flag else m.group(0), t)
    t = _TEST_S.sub(lambda m: test if ("s", *m.groups()) == flag else m.group(0), t)
    t = _SET_A.sub(lambda m: "" if m.groups()[:3] == flag else m.group(0), t)
    return _SET_S.sub(lambda m: "" if ("s", *m.groups()[:2]) == flag else m.group(0), t)


# equipment (battle/kernel/buki_get.bin, read by MsFieldItemGet for a treasure of type 5): 86 pieces of 16 bytes:
# flags, character, type (0 weapon, 1 armor), 0, damage formula (1: the usual), power (16), critical (3), slots, then
# four auto-abilities (u16, 0x00FF: none); the game names a piece from its character, type and abilities
GAME_PIECES = 86
CHARACTERS = ["tidus", "yuna", "auron", "kimahri", "wakka", "lulu", "rikku"]
EQUIP_TYPES = ["weapon", "armor"]
AUTO_ABILITIES = range(0x8000, 0x8000 + 134)     # battle/kernel/a_ability.bin, entries 0..133


def piece(v, where: str = "equipment") -> bytes | None:
    """A chest's equipment: None for one of the game's pieces (a number), else our piece's 16 bytes (buki_get.bin's
    layout). Raises ValueError if it is neither."""
    if isinstance(v, int) and not isinstance(v, bool):
        if not 0 <= v < GAME_PIECES:
            raise ValueError(f"{where}: equipment {v}: the game has pieces 0..{GAME_PIECES - 1} (buki_get.bin)")
        return None
    if not isinstance(v, dict) or set(v) - {"character", "type", "slots", "abilities"}:
        raise ValueError(f"{where}: equipment is a number (one of the game's pieces) or "
                         f"{{\"character\", \"type\", \"slots\", \"abilities\"}}")
    if v.get("character") not in CHARACTERS:
        raise ValueError(f"{where}: equipment character must be one of {', '.join(CHARACTERS)}")
    if v.get("type") not in EQUIP_TYPES:
        raise ValueError(f"{where}: equipment type must be weapon or armor")
    slots, abilities = v.get("slots", 1), v.get("abilities", [])
    if not isinstance(slots, int) or not 1 <= slots <= 4:
        raise ValueError(f"{where}: equipment slots must be 1..4")
    if not isinstance(abilities, list) or len(abilities) > slots or not all(
            isinstance(a, int) and a in AUTO_ABILITIES for a in abilities):
        raise ValueError(f"{where}: equipment abilities: up to {slots} (its slots) auto-ability ids, "
                         f"0x{AUTO_ABILITIES[0]:04X}..0x{AUTO_ABILITIES[-1]:04X} (JSON takes them in decimal)")
    if len(set(abilities)) != len(abilities):
        raise ValueError(f"{where}: equipment abilities: one of each")
    ab = abilities + [0xFF] * (4 - len(abilities))
    return bytes([0, CHARACTERS.index(v["character"]), EQUIP_TYPES.index(v["type"]), 0, 1, 16, 3, slots]) + \
        b"".join(a.to_bytes(2, "little") for a in ab)


def chest_entry(e: dict) -> int:
    """The chest's contents as a treasure-table entry (4 bytes, as a little-endian number): type, amount, 16-bit id.
    Type 2: an item (amount = count), 0x0A: a key item, 5: equipment (a piece of buki_get.bin; ours goes in place of
    piece 0), 0: gil (amount × 100)."""
    if "item" in e:
        return 2 | e.get("count", 1) << 8 | e["item"] << 16
    if "key_item" in e:
        return 0x0A | 1 << 8 | e["key_item"] << 16
    if "equipment" in e:
        return 5 | 1 << 8 | (e["equipment"] if piece(e["equipment"]) is None else 0) << 16
    return 0 | (e["gil"] // 100) << 8


def contents(e: dict) -> str:
    if "item" in e:
        return f"item 0x{e['item']:04X} x{e.get('count', 1)}"
    if "key_item" in e:
        return f"key item 0x{e['key_item']:04X}"
    if "equipment" in e:
        v = e["equipment"]
        if isinstance(v, int):
            return f"equipment {v}"
        ab = " ".join(f"0x{a:04X}" for a in v.get("abilities", []))
        return f"equipment {v['character']} {v['type']} {v.get('slots', 1)}{' ' + ab if ab else ''}"
    return f"{e['gil']} gil"


def chests(ents: list[dict]) -> list[dict]:
    """The location's chests, numbered as their workers ask the mod about them (for build/chests.json); "piece" is
    our equipment's 16 bytes (hex), which the mod puts in place of piece 0 of buki_get.bin."""
    out = []
    for k, e in enumerate(x for x in ents if x["kind"] == "chest"):
        c = {"id": k, "name": e["name"], "entry": chest_entry(e), "contents": contents(e)}
        p = piece(e["equipment"]) if "equipment" in e else None
        if p is not None:
            c["piece"] = p.hex()
        out.append(c)
    return out


def chest_(e: dict, ev: ebp.Event, k: int) -> str:
    """The listing of a new kind-1 worker for chest entity number k, with our place and facing, the mod asked whether it
    is opened (call 0xF000), and treasure MOD_TREASURE + k, which the mod fills with its contents and marks opened (it
    keeps the flag in its own save block, by location and chest name): the event's own chest changed so, or our
    template with the parts of one (chest())."""
    c = chest(ev)
    x, y, z = e["pos"]
    yaw = e.get("yaw", 0.0)
    head = f"worker new kind 1{f' private {c.private}' if c.private else ''}    ; entity \"{e.get('name', '')}\": chest"
    if c.how == "template":
        return (f"{head} (our template, with the parts of the game's worker {c.worker}), {contents(e)}, mod chest {k}\n"
                + _template_text(c, k, (x, y, z), yaw))
    t = _unflag(c.text, c.flag, f"    pushii {k}\n    call 0x{CHEST_OPENED:04x}\n")
    t = _OBTAIN.sub(lambda m: f"    pushii {m.group(1)}\n    pushii {MOD_TREASURE + k}\n    callpopa obtainTreasure\n", t)
    t = _PLACE.sub(lambda m: f"    pushf {f(x)}\n    pushf {f(y)}\n    pushf {f(z)}\n    callpopa {m.group(1)}\n", t)
    t = _YAW.sub(f"    pushf {f(yaw)}\n    callpopa setRotationYaw\n", t)
    flag = f"{c.flag[1]} bit {c.flag[2]}" if c.flag[0] == "s" else f"{c.flag[1]}[{c.flag[0]}] bit {c.flag[2]}"
    return f"{head} (as the game's worker {c.worker}, whose flag was {flag} and treasure {c.treasure}), " \
           f"{contents(e)}, mod chest {k}\n" + t


def _template_text(c: Chest, k: int, pos: tuple[float, float, float], yaw: float) -> str:
    """Our chest (the shape of most of the game's, bsil0300 worker 11 for one): set-up: the map's shared subroutine,
    the model, place and facing, and if the mod says it is opened, the open pose and its talk swapped for function 6
    (empty); talk: control off, worker 0 opens it, the lid's motion and sound, obtainTreasure, worker 0 finishes,
    the swap, control on."""
    x, y, z = pos
    swap = f"""    pushii 0
    pusharp {c.var}
    pushii 0
    pushii 6
    reqchg
"""
    opened = f"""    pushii 0
    pushi {LID_OPEN}
    callpopa setMotionMoves
""" + swap
    return f"""function 0
{c.prefix}    pushii {CHEST_MODEL}
    callpopa loadModel
    pushf 6.0
    callpopa setThickness
    pushii -1
    callpopa setActorWeight
    pushii 0
    callpopa 0x0060
    pushf {f(x)}
    pushf {f(y)}
    pushf {f(z)}
    callpopa setPosition
    pushii -1
    call getWorkerIndex
    callpopa 0x0077
    pushf {f(yaw)}
    callpopa setRotationYaw
    pushii {k}
    call 0x{CHEST_OPENED:04x}
    popxncjmp j0
{opened}j0:
    ret
function 1
    callpopa halt
function 2
    callpopa 0x005e
    pushii 1
    callpopa 0x015e
    pushii {c.opening[0]}
    pushii 0
    pushii {c.opening[1]}
    req
    popa
    pushi {c.motion}
    callpopa playCharMotion3
    pushii 0
    pushi {LID_OPEN}
    callpopa setMotionMoves
    pushii 30
    callpopa wait
    pushi {CHEST_SOUND}
    callpopa playSfx
    pushii 15
    callpopa wait
    pushii 1
    pushii {MOD_TREASURE + k}
    callpopa obtainTreasure
    pushii {c.after[0]}
    pushii 0
    pushii {c.after[1]}
    req
    popa
{swap}    pushii 0
    callpopa 0x015e
    callpopa 0x005d
    ret
function 3
function 4
function 5
function 6
    ret
"""


MAPS = HERE.parent.parent / "content" / "maps"
GO_TO = 0xF001            # the mod's call (src/ffxo.core/map_calls.cs): the next scene is this location (its key), 0: plain


def location_key(loc: str) -> int:
    """A location's key, as the mod computes it (MapDef.key: FNV-1a over the id, 31 bits, odd)."""
    h = 2166136261
    b = loc.encode("utf-16-le")            # C# chars: UTF-16 code units
    for i in range(0, len(b), 2):
        h = ((h ^ int.from_bytes(b[i:i + 2], "little")) * 16777619) & 0xFFFFFFFF
    return (h & 0x7FFFFFFF) | 1


def exit_target(target: str) -> tuple[str, int, str, int]:
    """Where an exit leads: (what, room, event whose entrances count, key). An event name: that room, plain (key 0).
    A mod location (content/maps/<id>.json): its host room (its source's, unless it names a host), as that location."""
    loc = MAPS / f"{target}.json"
    if loc.exists():
        m = json.loads(loc.read_text(encoding="utf-8"))
        host = (m.get("host") or m.get("source") or "").lower()
        room = ebp.event_ids().get(host)
        if room is None:
            raise ValueError(f"location {target}: no event named {host!r} to host it")
        return f"location {target} (in room {host})", room, m["source"].lower(), location_key(target)
    room = ebp.event_ids().get(target.lower())
    if room is None:
        raise ValueError(f"no event or mod location named {target!r}")
    return target.lower(), room, target.lower(), 0


def exit_(e: dict) -> str:
    """The listing of a new kind-2 worker for an exit entity (shaped like the game's plainest exits, and telling the
    mod first where it leads: call 0xF001 with the target location's key, or 0 for a game map, so the next scene is set
    up as that location or as the plain room)."""
    what, room, source, key = exit_target(e["target"])
    tpath, tdata = ebp.load(source)
    n = len(ebp.entrances(ebp.parse(tpath, tdata)))
    ent = e.get("entrance", 0)
    if ent >= n:
        raise ValueError(f"entity {e.get('name')}: {e['target']} has {n} entrances (0..{n - 1}), not {ent}")
    (x1, y1, z1), (x2, y2, z2) = e["from"], e["to"]
    return f"""worker new kind 2    ; entity "{e.get('name', '')}": exit to {what} (room {room}), entrance {ent}
function 0
    pushf {f(x1)}
    pushf {f(y1)}
    pushf {f(z1)}
    pushf {f(x2)}
    pushf {f(y2)}
    pushf {f(z2)}
    callpopa setCollisionEdgePosition
    pushii 10
    pushii 10
    callpopa setCollisionEdgeLength
    pushii 1
    callpopa 0x007f
    ret
function 1
    callpopa halt
function 2
function 3
    ret
function 4
    pushi {key}
    callpopa 0x{GO_TO:04x}
    pushii 15
    callpopa setRoomFadeoutTime
    pushii 0
    callpopa setRoomFadeoutMode
    pushii {room}
    pushii {ent}
    callpopa 0x0011
    ret
function 5
function 6
function 7
    ret
"""


def listing(ents: list[dict], ev: ebp.Event, first_line: int) -> tuple[str, list[str]]:
    """The listing of every entity's worker, and the new lines they say (numbered from first_line)."""
    models = people_models(ev)
    text, lines = "", []
    k = 0
    for e in ents:
        if e["kind"] == "chest":
            text += chest_(e, ev, k) + "\n"
            k += 1
            continue
        if e["kind"] == "exit":
            text += exit_(e) + "\n"
            continue
        if e["kind"] == "save_sphere":
            text += sphere_(e, ev) + "\n"
            continue
        m = models.get(e["model"])
        if m is None:
            raise ValueError(f"entity {e.get('name')}: model {e['model']} is not one a person of {Path(ev.path).stem} "
                             f"uses; choose one of {sorted(models)} (entities.py models {Path(ev.path).stem})")
        text += person(e, m, first_line + len(lines)) + "\n"
        lines += e.get("lines", [])
    return text, lines


def lines_in(ents: list[dict], lang: str) -> list[str]:
    """The new lines in a language, in the order listing() numbers them: a person's lines_<lang>, else its English."""
    out: list[str] = []
    for e in ents:
        if e["kind"] == "person":
            out += e.get(f"lines_{lang}", e.get("lines", [])) if lang != "en" else e.get("lines", [])
    return out


def main() -> None:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--vbf", type=Path, default=ebp.DEFAULT_VBF)
    sub = ap.add_subparsers(dest="cmd", required=True)
    p = sub.add_parser("models"); p.add_argument("event")
    p = sub.add_parser("entrances"); p.add_argument("event")
    p = sub.add_parser("sphere"); p.add_argument("event")
    p = sub.add_parser("chest"); p.add_argument("event")
    args = ap.parse_args()
    ebp._vbf_path = args.vbf
    path, d = ebp.load(args.event)
    ev = ebp.parse(path, d)
    if args.cmd == "sphere":
        e = {"kind": "save_sphere", "name": "example", "pos": list(ebp.entrances(ev)[0][1:])}
        sys.stdout.write(sphere_(e, ev))
        return
    if args.cmd == "chest":
        e = {"kind": "chest", "name": "example", "pos": list(ebp.entrances(ev)[0][1:]), "yaw": 0.0, "item": 0x2000}
        sys.stdout.write(chest_(e, ev, 0))
        return
    if args.cmd == "entrances":
        print(f"{args.event} (room {ebp.event_ids().get(args.event.lower(), '?')}):")
        for i, (yaw, x, y, z) in enumerate(ebp.entrances(ev)):
            print(f"  entrance {i}: ({x:.1f}, {y:.1f}, {z:.1f}), yaw {yaw:.3f}")
        return
    for m in sorted(people_models(ev).values(), key=lambda m: m.model):
        print(f"model {m.model:5}: as worker {m.worker:3}, motion group {m.motion_group}, "
              f"set-up subroutine {m.setup if m.setup is not None else '-'}")


if __name__ == "__main__":
    main()
