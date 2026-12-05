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
an empty pedestal), unless "glow": true, which moves the glow to the new sphere (for a location that hides the game's). The flash when a sphere is used is bound by each sphere as it is
used, so both have it.

     {"kind": "save_sphere", "name": "sphere", "pos": [-630, 37, -70], "entrance": 4}

kind "chest": a treasure chest, made from the source event's own (a kind-1 worker with model 20482: its set-up, talk,
opening motions and sounds), with our place and facing and our contents. The game keeps a chest's "opened" flag in a
bit of a map save variable; ours asks the mod instead (call 0xF000 with the chest's number), which keeps it in its
own save block by location and name (src/ffxo.core/map_chests.cs, map_calls.cs). It gives treasure 0x7000 + its number, which the
mod fills with the contents; build/chests.json tells the mod which. Contents: one of
     "item": id, "count": 1..255     an item (0x2000 Potion, ...; JSON numbers are decimal: 8192)
     "gil": 100..25500               gil, in hundreds (the treasure table stores gil / 100)
     "key_item": id                  a key item (0xA000 ...)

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
    ents = data.get("entities", [])
    names = set()
    for n, e in enumerate(ents):
        where = f"{path.name}: entity {n} ({e.get('name', '?')})"
        if e.get("kind") not in KINDS:
            raise ValueError(f"{where}: kind must be one of {sorted(KINDS)}")
        def point(key: str) -> None:
            if len(e.get(key, [])) != 3 or not all(isinstance(c, (int, float)) for c in e[key]):
                raise ValueError(f"{where}: {key} must be [x, y, z]")
        if e["kind"] == "person":
            point("pos")
            if not isinstance(e.get("model"), int):
                raise ValueError(f"{where}: model must be a number")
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
            if not isinstance(e.get("glow", False), bool):
                raise ValueError(f"{where}: glow must be true or false")
        elif e["kind"] == "chest":
            point("pos")
            if not isinstance(e.get("yaw", 0.0), (int, float)):
                raise ValueError(f"{where}: yaw must be a number")
            what = [key for key in ("item", "key_item", "gil") if key in e]
            if len(what) != 1:
                raise ValueError(f"{where}: give one of item (with count), key_item or gil")
            v = e[what[0]]
            if what[0] == "gil" and not (isinstance(v, int) and 100 <= v <= 25500 and v % 100 == 0):
                raise ValueError(f"{where}: gil must be 100..25500, in hundreds (the treasure table stores gil / 100)")
            if what[0] != "gil" and not (isinstance(v, int) and 0 <= v <= 0xFFFF):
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


def person(e: dict, m: Model, first_line: int) -> str:
    """The listing of a new kind-1 worker for a person entity; its lines are numbered from first_line."""
    x, y, z = e["pos"]
    setup = f"""    pushii {m.model}
    popi0
    jsr {m.setup}
""" if m.setup is not None else ""
    turns = "".join(f"    pushi {t}\n" for t in m.turn_motions)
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
    ret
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
    if not e.get("glow", False):
        # the idle glow: bindGfxToTarget(g, 0) then 0x8002(g, 1), as every save sphere of the game has it
        glow = r"    pushii (\d+)\n    pushii 0\n    callpopa bindGfxToTarget\n    pushii \1\n    pushii 1\n    callpopa 0x8002[^\n]*\n"
        setup, n = re.subn(glow, "", setup)
        if n != 1 or re.search(r"Gfx|callpopa 0x80", setup):
            raise ValueError(f"the save sphere's set-up (worker {sp.worker}) does not start its glow as expected")
    return (f"worker new kind 1    ; entity \"{e.get('name', '')}\": save sphere (as the game's worker {sp.worker}), "
            f"records entrance {ent}{', with the idle glow' if e.get('glow') else ''}\nfunction 0\n" + setup.rstrip("\n") + f"""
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
_TEST = re.compile(r"    pushii (\d+)\n    pushar (v\d+)\n    pushii (\d+)\n    and\n")
_SET = re.compile(r"    pushii (\d+)\n    repush\n    pushar (v\d+)\n    pushii (\d+)\n    or\n    popar (v\d+)\n")
_OBTAIN = re.compile(r"    pushii (\d+)\n    pushii (\d+)\n    callpopa obtainTreasure\n")
_PLACE = re.compile(r"    pushf [^\n]+\n    pushf [^\n]+\n    pushf [^\n]+\n    callpopa setPosition\n")
_YAW = re.compile(r"    pushf [^\n]+\n    callpopa setRotationYaw\n")


@dataclass
class Chest:
    worker: int                        # the event's chest it is taken from
    text: str                          # its listing (functions and labels, without the "worker" line)
    flag: tuple[str, str, str]         # its "opened" flag: (index, variable, bit), "v21[0] bit 1" = ("0", "v21", "1")
    treasure: int                      # what it gives (a number of the treasure table, takara.bin)
    private: int                       # bytes of private data (its private variables: v358 in nagi0000, for reqchg)


def chest(ev: ebp.Event) -> Chest:
    """The event's first chest of the shape a new one is made from: a kind-1 worker with model 20482 whose "opened" flag
    is one bit of one variable, only set (or + store) and tested (and + jump), tested in its set-up, and whose set-up
    places and turns it with plain numbers. Other tests (which party member opens it, ...) are kept."""
    for w in ev.workers:
        if w.type != 1:
            continue
        try:
            lines = ebp.disasm_worker(ev, w)
        except ValueError:
            continue
        t = "\n".join(lines[1:]) + "\n"
        if f"    pushii {CHEST_MODEL}\n    callpopa loadModel\n" not in t or "function 0" not in lines:
            continue
        sets, obtains = set(_SET.findall(t)), _OBTAIN.findall(t)
        if len(sets) != 1 or not obtains or len({o[1] for o in obtains}) != 1:
            continue
        idx, var, bit, var2 = sets.pop()
        flag = (idx, var, bit)
        f0 = "\n".join(_function(lines, 0)) + "\n"
        if var2 != var or flag not in _TEST.findall(f0) or not (_PLACE.search(f0) and _YAW.search(f0)):
            continue
        if len(_PLACE.findall(t)) != 1 or len(_YAW.findall(t)) != 1:
            continue
        if re.search(rf"\b{var}\b", _unflag(t, flag, "")):     # the flag's variable used in some other way
            continue
        return Chest(w.index, t, flag, int(obtains[0][1]), ebp.U32(ev.s, w.head + ebp.W_PRIVATE_LEN))
    raise ValueError(f"{Path(ev.path).stem} has no chest to make one from (a kind-1 worker with model {CHEST_MODEL} "
                     f"whose opened flag is one variable bit, tested in its set-up, and which is placed and turned with "
                     f"plain numbers; 45 of the 107 events with chests have one, docs/maps.md \"Chests from Blender\")")


def _unflag(t: str, flag: tuple[str, str, str], test: str) -> str:
    """The listing with the flag's tests replaced by test (code that pushes whether it is opened) and its sets removed
    (each is stack-neutral: index, repush, load, or, store)."""
    t = _TEST.sub(lambda m: test if m.groups() == flag else m.group(0), t)
    return _SET.sub(lambda m: "" if m.groups()[:3] == flag else m.group(0), t)


def chest_entry(e: dict) -> int:
    """The chest's contents as a treasure-table entry (4 bytes, as a little-endian number): type, amount, 16-bit id.
    Type 2: an item (amount = count), 0x0A: a key item, 0: gil (amount × 100)."""
    if "item" in e:
        return 2 | e.get("count", 1) << 8 | e["item"] << 16
    if "key_item" in e:
        return 0x0A | 1 << 8 | e["key_item"] << 16
    return 0 | (e["gil"] // 100) << 8


def contents(e: dict) -> str:
    if "item" in e:
        return f"item 0x{e['item']:04X} x{e.get('count', 1)}"
    if "key_item" in e:
        return f"key item 0x{e['key_item']:04X}"
    return f"{e['gil']} gil"


def chests(ents: list[dict]) -> list[dict]:
    """The location's chests, numbered as their workers ask the mod about them (for build/chests.json)."""
    return [{"id": k, "name": e["name"], "entry": chest_entry(e), "contents": contents(e)}
            for k, e in enumerate(x for x in ents if x["kind"] == "chest")]


def chest_(e: dict, ev: ebp.Event, k: int) -> str:
    """The listing of a new kind-1 worker for chest entity number k: the event's own chest with our place and facing,
    the mod asked whether it is opened (call 0xF000), and treasure MOD_TREASURE + k, which the mod fills with its
    contents and marks opened (it keeps the flag in its own save block, by location and chest name)."""
    c = chest(ev)
    x, y, z = e["pos"]
    t = _unflag(c.text, c.flag, f"    pushii {k}\n    call 0x{CHEST_OPENED:04x}\n")
    t = _OBTAIN.sub(lambda m: f"    pushii {m.group(1)}\n    pushii {MOD_TREASURE + k}\n    callpopa obtainTreasure\n", t)
    t = _PLACE.sub(f"    pushf {f(x)}\n    pushf {f(y)}\n    pushf {f(z)}\n    callpopa setPosition\n", t)
    t = _YAW.sub(f"    pushf {f(e.get('yaw', 0.0))}\n    callpopa setRotationYaw\n", t)
    return (f"worker new kind 1{f' private {c.private}' if c.private else ''}    ; entity \"{e.get('name', '')}\": chest (as the game's worker {c.worker}, whose flag "
            f"was {c.flag[1]}[{c.flag[0]}] bit {c.flag[2]} and treasure {c.treasure}), {contents(e)}, mod chest {k}\n" + t)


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
