#!/usr/bin/env python3
"""Side quest authoring tool for the FFX overhaul mod (docs/quests.md).

Commands:
  build <src.quest.json>    build a quest: its cutscenes (content/cutscenes/<quest>_<name>.json) and the quest file the
                            game reads (content/quests/<id>.json); check everything and print the quest as an outline;
                            with new people ("new"), also build the location their map's people go in
                            (tools/maps/location.py; it reads the game's files, so run from the repo's .venv)
  check <src.quest.json>    the same checks and outline, writing nothing
  boss <bosses/<id>.json>   check a boss file
  items [filter]            item names usable in give / take / has / item
  maps                      maps with a stage file, their cast and marks (what quests can refer to)

Paths default to this repository's content/ folder.
"""
from __future__ import annotations

import argparse
import copy
import json
import re
import sys
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE.parent / "cutscene"))
import cutscene as cst  # noqa: E402  (tools/cutscene/cutscene.py)
sys.path.insert(0, str(HERE.parent / "maps"))
import location as loc_tool  # noqa: E402  (tools/maps/location.py: builds the maps quest people stand in)
import entities  # noqa: E402  (tools/maps/entities.py)

ROOT = cst.ROOT
CONTENT = cst.CONTENT
ITEMS = {k: v for k, v in json.loads((HERE / "items.json").read_text(encoding="utf-8"))["items"].items()}

QUEST_FIELDS = {"id", "title", "summary", "note", "order", "map", "requires", "characters", "cutscenes", "stages",
                "rewards", "voice_dir"}
CHAR_FIELDS = {"map", "cast", "worker", "display", "model", "stand_in", "new", "note"}
STAGE_FIELDS = {"id", "objective", "complete", "failed", "on", "note"}
EVENTS = ("talk", "touch", "enter", "leave", "item", "treasure", "cutscene_end", "begin", "when", "near")
HANDLER_FIELDS = set(EVENTS) | {"lines", "if", "do", "once", "note", "radius"}
ACTIONS = ("cutscene", "message", "goto", "give", "take", "gil", "set", "clear", "add", "fight", "warp", "wait", "log")
ACTION_FIELDS = set(ACTIONS) | {"count", "value", "speaker", "voice", "entrance", "if", "note"}
COND_FIELDS = {"flag", "not_flag", "value", "eq", "gte", "lte", "story_gte", "story_lt", "has", "count", "lacks",
               "gil_gte", "quest_done", "quest", "at", "map", "all", "any", "not", "note"}
BOSS_FIELDS = {"id", "name", "note", "encounter", "transition", "model", "monsters"}
MONSTER_FIELDS = {"slot", "name", "hp", "mp", "overkill", "strength", "defense", "magic", "magic_defense", "agility",
                  "luck", "evasion", "accuracy", "weak", "resist", "absorb", "immune", "note"}
ELEMENTS = {"fire", "ice", "blizzard", "thunder", "lightning", "water", "holy"}


def norm(name: str) -> str:
    return re.sub(r"[\s\-'_.]", "", name).lower()


ITEM_BY_NORM = {norm(k): v for k, v in ITEMS.items()}


def item_id(name, where, errors):
    if isinstance(name, int):
        if not 0x2000 <= name <= 0x2FFF:
            errors.append(f"{where}: item id 0x{name:X4} is not a consumable item (0x2000-0x2FFF)")
        return name
    v = ITEM_BY_NORM.get(norm(str(name)))
    if v is None:
        close = [k for k in ITEMS if norm(str(name))[:4] in norm(k)][:5]
        errors.append(f"{where}: unknown item '{name}'" + (f" (did you mean {', '.join(close)}?)" if close else
                                                            " ('quest.py items' lists them; key items are not supported)"))
        return 0
    return v


class Ctx:
    def __init__(self, q):
        self.q = q
        self.errors: list[str] = []
        self.warnings: list[str] = []
        self.audio_needed: list[str] = []
        self.flags_read: dict[str, str] = {}
        self.flags_written: set[str] = set()
        self.cutscene_ids: dict[str, str] = {}   # local name -> built id
        self.built: dict[str, dict] = {}         # built id -> cutscene


# ---------------------------------------------------------------- characters, stages, audio
def stage_of(map_name):
    return cst.load_stage(map_name)


def is_new(ctx, name):
    """A new person of the quest's own (a character with "new"): a worker the map build adds, found at run time."""
    return isinstance(ctx.q.get("characters", {}).get(name, {}).get("new"), dict)


def char_map(ctx, name):
    return ctx.q.get("characters", {}).get(name, {}).get("map") or ctx.q.get("map")


def char_worker(ctx, name):
    c = ctx.q.get("characters", {}).get(name)
    if c is None or is_new(ctx, name):
        return None
    if "worker" in c:
        return c["worker"]
    st = stage_of(c.get("map") or ctx.q.get("map"))
    who = c.get("stand_in") or c.get("cast") or name
    if st and who in st.get("cast", {}):
        return st["cast"][who]["worker"]
    return None


def check_characters(ctx):
    q = ctx.q
    for name, c in q.get("characters", {}).items():
        where = f"character {name}"
        for f in c:
            if f not in CHAR_FIELDS:
                ctx.errors.append(f"{where}: unknown field '{f}'")
        m = c.get("map") or q.get("map")
        if not m:
            ctx.errors.append(f"{where}: no map (set 'map' on the character or the quest)")
            continue
        if "new" in c:
            check_new_person(ctx, name, c, m)
            continue
        st = stage_of(m)
        if st is None:
            ctx.errors.append(f"{where}: no stage file content/stages/{m}.json; make one in game (F10, Stage tab)")
            continue
        who = c.get("stand_in") or c.get("cast") or (None if "worker" in c else name)
        if who is not None and who not in st.get("cast", {}):
            ctx.errors.append(f"{where}: the stage {m} has no cast entry '{who}' (cast: {', '.join(st.get('cast', {}))}). "
                              f"Add one in game (F10, Stage tab) or set 'stand_in' to someone who is there")
        if c.get("model"):
            folder = CONTENT / "models" / c["model"]
            ctx.warnings.append(f"{where}: new model '{c['model']}' is not drawn yet (plan workstream A); "
                                f"{who or 'their worker'} stands in" + ("" if folder.exists() else f"; content/models/{c['model']}/ does not exist yet"))
        if c.get("stand_in") and not c.get("model"):
            ctx.warnings.append(f"{where}: stand_in without a model: '{c['stand_in']}' plays them as is")


def check_new_person(ctx, name, c, m):
    """A character with "new": a person who is not in the map at all, added to its script by the map build."""
    where = f"character {name}"
    p = c["new"]
    if not isinstance(p, dict):
        ctx.errors.append(f"{where}: 'new' must be an object (model, pos, yaw, lines, stages, when)"); return
    for f in ("cast", "worker", "stand_in"):
        if f in c:
            ctx.errors.append(f"{where}: a new person has no '{f}' (they are not in the map's own script)")
    for f in p:
        if f not in loc_tool.PERSON_FIELDS and not f.startswith("lines_"):
            ctx.errors.append(f"{where}: new: unknown field '{f}' ({', '.join(sorted(loc_tool.PERSON_FIELDS))}, lines_<language>)")
    if not (re.fullmatch(r"[a-z]{4}\d{4}", m) or (CONTENT / "maps" / f"{m}.json").exists()):
        ctx.errors.append(f"{where}: map '{m}' is neither an event name (such as nagi0000) nor a location in content/maps")
    if (CONTENT / "maps" / f"{m}.json").exists() and cst.load_json(CONTENT / "maps" / f"{m}.json").get("addition"):
        ctx.errors.append(f"{where}: map '{m}' is an addition: give its source event ('{cst.load_json(CONTENT / 'maps' / f'{m}.json').get('source')}')")
    try:
        entities.check([{"kind": "person", "name": name, **{k: v for k, v in p.items() if k not in ("stages", "when", "note")}}], where)
    except ValueError as e:
        ctx.errors.append(str(e).replace(f"{where}: entity 0 ({name})", f"{where}: new"))
    stage_ids = [s.get("id") for s in ctx.q.get("stages", [])]
    st = p.get("stages")
    if st is not None and (not isinstance(st, list) or not st):
        ctx.errors.append(f"{where}: new: stages must be a list of the quest's stage ids (where they are there)")
    for s in st or []:
        if s not in stage_ids:
            ctx.errors.append(f"{where}: new: no stage '{s}' (stages: {', '.join(map(str, stage_ids))})")
    if "when" in p:
        conv_cond(ctx, p["when"], f"{where}: new: when")
    if c.get("model"):
        ctx.warnings.append(f"{where}: new model '{c['model']}' is not drawn yet (plan workstream A); "
                            f"they show as model {p.get('model')}, one of the map's people")


def resolve_audio(ctx, name, where):
    """A voice or sound file: content/audio/<name>, else content/audio/<voice_dir>/<name>. Returns the path to use."""
    if not name:
        return name
    vdir = ctx.q.get("voice_dir") or ctx.q["id"]
    direct = CONTENT / "audio" / name
    in_dir = CONTENT / "audio" / vdir / name
    if direct.exists():
        return name
    if "/" not in name and in_dir.exists():
        return f"{vdir}/{name}"
    want = name if "/" in name else f"{vdir}/{name}"
    if Path(want).suffix.lower() not in cst.AUDIO_EXT:
        ctx.errors.append(f"{where}: audio '{name}' must be .wav, .mp3 or .wma")
    ctx.audio_needed.append(f"content/audio/{want}  ({where})")
    return want


# ---------------------------------------------------------------- cutscenes
def build_cutscenes(ctx):
    q = ctx.q
    names = {n: c.get("display") for n, c in q.get("characters", {}).items() if c.get("display")}
    for local, doc in (q.get("cutscenes") or {}).items():
        doc = copy.deepcopy(doc)
        cid = doc.get("id") or f"{q['id']}_{local}"
        ctx.cutscene_ids[local] = cid
        doc["id"] = cid
        doc.setdefault("map", q.get("map") or next((c.get("map") for c in q.get("characters", {}).values() if c.get("map")), None))
        doc["names"] = {**names, **(doc.get("names") or {})}
        # quest characters played by someone else (a stand-in, a cast entry under another name) get cutscene cast entries
        cast = dict(doc.get("cast") or {})
        people = dict(doc.get("people") or {})
        st = stage_of(doc.get("map"))
        for n, c in q.get("characters", {}).items():
            if (c.get("map") or q.get("map")) != doc.get("map"):
                continue
            if is_new(ctx, n):                 # their worker is known only in game (they ask the mod at set-up)
                people.setdefault(n, loc_tool.person_id(q["id"], n))
                continue
            if st and n in st.get("cast", {}) and not c.get("stand_in"):
                continue
            w = char_worker(ctx, n)
            if w is not None:
                cast.setdefault(n, w)
        if cast:
            doc["cast"] = cast
        if people:
            doc["people"] = people
        # the quest's people in this map stand still for the scene, so nobody wanders into a shot
        hold = list(doc.get("hold") or [])
        for n, c in q.get("characters", {}).items():
            if (c.get("map") or q.get("map")) == doc.get("map") and n not in hold and (
                    is_new(ctx, n) or char_worker(ctx, n) not in (None, -1)):
                hold.append(n)
        if hold:
            doc["hold"] = hold
        where = f"cutscene {local}"
        for i, beat in enumerate(doc.get("beats", [])):
            if isinstance(beat, dict):
                for f in ("voice", "play"):
                    if f in beat:
                        beat[f] = resolve_audio(ctx, beat[f], f"{where} beat {i + 1}")
                for k in beat.get("do", []):
                    for f in ("voice", "play"):
                        if f in k:
                            k[f] = resolve_audio(ctx, k[f], f"{where} beat {i + 1}")
                if "store" in beat:
                    ctx.flags_written.add(beat["store"])
                if "set_flag" in beat:
                    ctx.flags_written.add(beat["set_flag"])
                for k in beat.get("do", []):
                    if "set_flag" in k: ctx.flags_written.add(k["set_flag"])
                    if "store" in k: ctx.flags_written.add(k["store"])
        try:
            cs = cst.build(doc)
        except ValueError as e:
            ctx.errors.append(f"{where}: {e}")
            continue
        errors, warnings = cst.check(cs)
        for e in errors:
            if "no audio file" in e:
                continue   # listed under "audio still needed"
            ctx.errors.append(f"{where}: {e}")
        for w in warnings:
            ctx.warnings.append(f"{where}: {w}")
        ctx.built[cid] = cs


def cutscene_exists(cid):
    return (CONTENT / "cutscenes" / f"{cid}.json").exists()


# ---------------------------------------------------------------- conditions, actions, handlers
def conv_cond(ctx, c, where):
    if c is None:
        return None
    if not isinstance(c, dict):
        ctx.errors.append(f"{where}: a condition must be an object"); return None
    out = {}
    for f, v in c.items():
        if f not in COND_FIELDS:
            ctx.errors.append(f"{where}: unknown condition field '{f}'"); continue
        if f == "note":
            continue
        if f in ("has", "lacks"):
            out[f] = item_id(v, where, ctx.errors)
        elif f in ("all", "any"):
            out[f] = [conv_cond(ctx, x, where) for x in v]
        elif f == "not":
            out[f] = conv_cond(ctx, v, where)
        else:
            out[f] = v
        if f in ("flag", "not_flag", "value"):
            ctx.flags_read.setdefault(v, where)
    if "quest" in c and "at" not in c:
        ctx.errors.append(f"{where}: 'quest' needs 'at' (a stage id of that quest)")
    for f in ("quest_done", "quest"):
        if f in c and c[f] != ctx.q["id"] and not other_quest(c[f]):
            ctx.errors.append(f"{where}: no quest '{c[f]}'")
    if "quest" in c and "at" in c and (oq := other_quest(c["quest"]) if c["quest"] != ctx.q["id"] else ctx.q):
        if c["at"] not in [s.get("id") for s in oq.get("stages", [])]:
            ctx.errors.append(f"{where}: quest {c['quest']} has no stage '{c['at']}'")
    return out


def other_quest(qid):
    for p in (CONTENT / "quests" / "src" / f"{qid}.quest.json", CONTENT / "quests" / f"{qid}.json"):
        if p.exists():
            return cst.load_json(p)
    return None


def conv_action(ctx, a, where, stage_ids):
    if not isinstance(a, dict):
        ctx.errors.append(f"{where}: an action must be an object"); return None
    main = [f for f in ACTIONS if f in a]
    for f in a:
        if f not in ACTION_FIELDS:
            ctx.errors.append(f"{where}: unknown action field '{f}'")
    if len(main) != 1:
        ctx.errors.append(f"{where}: an action needs exactly one of {', '.join(ACTIONS)} (has {', '.join(main) or 'none'})")
        return None
    f = main[0]
    out = {k: v for k, v in a.items() if k not in ("note",)}
    if "if" in a:
        out["if"] = conv_cond(ctx, a["if"], where)
    if f == "cutscene":
        name = a["cutscene"]
        if name in ctx.cutscene_ids:
            out["cutscene"] = ctx.cutscene_ids[name]
        elif not cutscene_exists(name):
            ctx.errors.append(f"{where}: no cutscene '{name}' in the quest's cutscenes or content/cutscenes")
    elif f == "goto" and a["goto"] not in stage_ids:
        ctx.errors.append(f"{where}: goto unknown stage '{a['goto']}' (stages: {', '.join(stage_ids)})")
    elif f in ("give", "take"):
        out[f] = item_id(a[f], where, ctx.errors)
        if not 1 <= a.get("count", 1) <= 99:
            ctx.errors.append(f"{where}: count must be 1 to 99")
    elif f == "fight":
        bp = CONTENT / "bosses" / f"{a['fight']}.json"
        if not bp.exists():
            ctx.errors.append(f"{where}: no boss file content/bosses/{a['fight']}.json")
        else:
            be, bw = check_boss(cst.load_json(bp))
            ctx.errors += [f"boss {a['fight']}: {e}" for e in be]
            ctx.warnings += [f"boss {a['fight']}: {w}" for w in bw]
    elif f == "warp":
        place = a["warp"]
        loc = CONTENT / "maps" / f"{place}.json"
        if loc.exists():
            ctx.errors += [f"{where}: location {place}: {e}" for e in check_location(place, cst.load_json(loc))]
        elif not re.fullmatch(r"[a-z]{4}\d{4}", place):
            ctx.errors.append(f"{where}: warp to unknown place '{place}' (a content/maps id or an event name like nagi0000)")
        if not isinstance(a.get("entrance", 0), int) or a.get("entrance", 0) < 0:
            ctx.errors.append(f"{where}: entrance must be a whole number, 0 or more")
    elif f == "message":
        if a.get("speaker") in ctx.q.get("characters", {}):
            out["speaker"] = ctx.q["characters"][a["speaker"]].get("display") or a["speaker"]
        if "voice" in a:
            out["voice"] = resolve_audio(ctx, a["voice"], where)
        if len(a["message"]) > 140 and "{LF}" not in a["message"]:
            ctx.warnings.append(f"{where}: a long message without {{LF}} line breaks (about 45 characters a line)")
    elif f in ("set", "add"):
        ctx.flags_written.add(a[f])
    return out


def conv_handler(ctx, h, where, stage_ids):
    if not isinstance(h, dict):
        ctx.errors.append(f"{where}: a handler must be an object"); return None
    for f in h:
        if f not in HANDLER_FIELDS:
            ctx.errors.append(f"{where}: unknown handler field '{f}'")
    ev = [f for f in EVENTS if f in h and h[f] not in (None, False)]
    if len(ev) != 1:
        ctx.errors.append(f"{where}: a handler needs exactly one event: {', '.join(EVENTS)} (has {', '.join(ev) or 'none'})")
        return None
    e = ev[0]
    out = {k: v for k, v in h.items() if k not in ("note", "do", "if")}
    where = f"{where} ({e}{' ' + str(h[e]) if not isinstance(h[e], (dict, bool)) else ''})"
    if e in ("talk", "touch"):
        if h[e] not in ctx.q.get("characters", {}):
            ctx.errors.append(f"{where}: '{h[e]}' is not one of the quest's characters")
        elif is_new(ctx, h[e]):
            if "lines" in h and not ctx.q["characters"][h[e]]["new"].get("lines"):
                ctx.errors.append(f"{where}: 'lines' swaps a person's own lines, and the new person '{h[e]}' has none: "
                                  f"give them 'lines' in 'new', or use 'do' (a message or cutscene)")
        elif char_worker(ctx, h[e]) is None:
            ctx.errors.append(f"{where}: cannot find '{h[e]}' in their map's stage cast")
    if "lines" in h:
        if e != "talk":
            ctx.errors.append(f"{where}: 'lines' only works with talk")
        for i, line in enumerate(h["lines"]):
            if len(line) > 140 and "{LF}" not in line:
                ctx.warnings.append(f"{where}: line {i + 1} is long without {{LF}} breaks")
    if e == "item":
        out["item"] = item_id(h["item"], where, ctx.errors)
    if e == "when":
        out["when"] = conv_cond(ctx, h["when"], where)
    if e == "near":
        maps = {c.get("map") or ctx.q.get("map") for c in ctx.q.get("characters", {}).values()} | {ctx.q.get("map")}
        if not any((st := stage_of(m)) and h["near"] in st.get("marks", {}) for m in maps if m):
            ctx.errors.append(f"{where}: no stage mark '{h['near']}' in the quest's maps ({', '.join(m for m in maps if m)})")
    if e == "cutscene_end":
        name = h["cutscene_end"]
        if name in ctx.cutscene_ids:
            out["cutscene_end"] = ctx.cutscene_ids[name]
        elif not cutscene_exists(name):
            ctx.errors.append(f"{where}: no cutscene '{name}'")
    if e in ("enter", "leave") and stage_of(h[e]) is None:
        ctx.warnings.append(f"{where}: no stage file for map '{h[e]}' (fine, but check the event name)")
    if "if" in h:
        out["if"] = conv_cond(ctx, h["if"], where)
    acts = h.get("do", [])
    out["do"] = [x for x in (conv_action(ctx, a, f"{where} action {i + 1}", stage_ids) for i, a in enumerate(acts)) if x]
    if not acts and "lines" not in h:
        ctx.warnings.append(f"{where}: does nothing (no 'do')")
    return out


# ---------------------------------------------------------------- mod locations (docs/maps.md)
def check_location(loc_id, m):
    """The game skips a location named like an event, whose source or host is another location, or that is a second
    addition to a game map, or an addition with another host."""
    errors = []
    if re.fullmatch(r"[a-z]{4}\d{4}", loc_id):
        errors.append("a location cannot have an event's name (it would hide that map); rename the file")
    for f in ("source", "host"):
        v = m.get(f)
        if f == "source" and not v:
            errors.append("no 'source' event")
        elif v and (CONTENT / "maps" / f"{v}.json").exists():
            errors.append(f"'{f}' must be an event, not another location ('{v}')")
        elif v and not re.fullmatch(r"[a-z]{4}\d{4}", v):
            errors.append(f"'{f}' '{v}' does not look like an event name (e.g. nagi0000)")
    if m.get("addition") and m.get("host") not in (None, m.get("source")):
        errors.append("an addition to a game map is set up in its source's own room: give no 'host'")
    if m.get("addition"):
        for f in sorted((CONTENT / "maps").glob("*.json")):
            if f.stem != loc_id:
                o = json.loads(f.read_text(encoding="utf-8"))
                if o.get("addition") and o.get("source") == m.get("source"):
                    errors.append(f"{f.stem} is already the addition to {m.get('source')} (the game skips one)")
    return errors


# ---------------------------------------------------------------- bosses
def check_boss(b):
    errors, warnings = [], []
    for f in b:
        if f not in BOSS_FIELDS:
            errors.append(f"unknown field '{f}'")
    enc = str(b.get("encounter", ""))
    if not (re.fullmatch(r"[A-Za-z0-9_]+:\d+", enc) or re.fullmatch(r"0x[0-9A-Fa-f]+|\d+", enc)):
        errors.append(f"encounter '{enc}' should be '<btl.bin field>:<formation>' (the mod log names every battle fought, "
                      "and the 'battles' command lists all of them)")
    if not b.get("name"):
        warnings.append("no 'name'")
    if b.get("model"):
        warnings.append(f"new model '{b['model']}' is not drawn yet; the stand-in encounter's monsters show")
    for i, m in enumerate(b.get("monsters", [])):
        for f in m:
            if f not in MONSTER_FIELDS:
                errors.append(f"monster {i + 1}: unknown field '{f}'")
        for f in ("strength", "defense", "magic", "magic_defense", "agility", "luck", "evasion", "accuracy"):
            if f in m and not 0 <= m[f] <= 255:
                errors.append(f"monster {i + 1}: {f} must be 0 to 255")
        for f in ("hp", "mp", "overkill"):
            if f in m and not 0 < m[f] <= 99_999_999:
                errors.append(f"monster {i + 1}: {f} out of range")
        for f in ("weak", "resist", "absorb", "immune"):
            for el in m.get(f, []):
                if el.lower() not in ELEMENTS:
                    errors.append(f"monster {i + 1}: unknown element '{el}' (fire, ice, thunder, water, holy)")
    if not b.get("monsters"):
        warnings.append("no monster overrides: the stand-in encounter is fought as is")
    return errors, warnings


# ---------------------------------------------------------------- the quest
def build_quest(src):
    q = src
    ctx = Ctx(q)
    for f in q:
        if f not in QUEST_FIELDS:
            ctx.errors.append(f"unknown quest field '{f}'")
    if not re.fullmatch(r"[a-z0-9_]+", q.get("id", "")):
        ctx.errors.append("'id' must be snake_case (a-z, 0-9, _)")
    for f in ("title", "summary"):
        if not q.get(f):
            ctx.warnings.append(f"no '{f}' (the quest log shows it)")
    check_characters(ctx)
    build_cutscenes(ctx)
    stages = q.get("stages", [])
    stage_ids = [s.get("id", "") for s in stages]
    if len(stages) < 2:
        ctx.errors.append("a quest needs at least two stages: the first (not started) and a complete one")
    if len(set(stage_ids)) != len(stage_ids):
        ctx.errors.append("stage ids must be unique")
    if stages and (stages[0].get("complete") or stages[0].get("failed")):
        ctx.errors.append("the first stage is 'not started': it cannot be complete or failed")
    if not any(s.get("complete") for s in stages):
        ctx.errors.append("no stage is marked \"complete\": true")
    out_stages = []
    for i, s in enumerate(stages):
        where = f"stage {s.get('id', i)}"
        for f in s:
            if f not in STAGE_FIELDS:
                ctx.errors.append(f"{where}: unknown field '{f}'")
        final = s.get("complete") or s.get("failed")
        if not final and i > 0 and not s.get("objective"):
            ctx.warnings.append(f"{where}: no objective (the quest log shows it while the quest is here)")
        if not final and not s.get("on"):
            ctx.errors.append(f"{where}: nothing moves the quest on from here (no 'on' handlers)")
        if final and s.get("on"):
            ctx.warnings.append(f"{where}: handlers on a finished stage never run")
        hs = [h for h in (conv_handler(ctx, h, f"{where} handler {j + 1}", stage_ids) for j, h in enumerate(s.get("on", []))) if h]
        out_stages.append({k: v for k, v in s.items() if k not in ("on", "note")} | {"on": hs})
    # reachability
    edges = {sid: set() for sid in stage_ids}
    for s in stages:
        for h in s.get("on", []):
            for a in h.get("do", []) if isinstance(h, dict) else []:
                if isinstance(a, dict) and "goto" in a:
                    edges.setdefault(s.get("id"), set()).add(a["goto"])
    seen, todo = set(), stage_ids[:1]
    while todo:
        n = todo.pop()
        if n in seen: continue
        seen.add(n)
        todo += list(edges.get(n, ()))
    for sid in stage_ids:
        if sid not in seen:
            ctx.warnings.append(f"stage {sid}: no goto leads here")
    if not any(s.get("complete") and s.get("id") in seen for s in stages):
        ctx.errors.append("no complete stage can be reached from the first stage")
    rewards = [x for x in (conv_action(ctx, a, f"reward {i + 1}", stage_ids) for i, a in enumerate(q.get("rewards", []))) if x]
    if any("goto" in r for r in rewards):
        ctx.errors.append("rewards cannot goto")
    req = conv_cond(ctx, q.get("requires"), "requires") if "requires" in q else None
    for key, where in ctx.flags_read.items():
        if key not in ctx.flags_written and not key.startswith("stats."):
            ctx.warnings.append(f"{where}: reads save value '{key}', which nothing in this quest sets")
    for key in ctx.flags_written:
        if "." not in key:
            ctx.warnings.append(f"save value '{key}': name it '<quest id>.<name>' so quests do not collide")
    built = {
        "id": q["id"], "title": q.get("title", ""), "summary": q.get("summary", ""),
        **({"note": q["note"]} if q.get("note") else {}),
        **({"order": q["order"]} if "order" in q else {}),
        **({"requires": req} if req else {}),
        "characters": {n: {k: (built_new(ctx, v, f"character {n}: new: when") if k == "new" else v) for k, v in c.items() if k != "note"}
                       | ({"map": c.get("map") or q.get("map")} if (c.get("map") or q.get("map")) else {})
                       for n, c in q.get("characters", {}).items()},
        "stages": out_stages,
        "rewards": rewards,
    }
    return built, ctx


def built_new(ctx, p, where):
    """A new person as the game reads them: conditions with item ids, no notes."""
    if not isinstance(p, dict):
        return p
    sub = Ctx(ctx.q)                     # errors were reported by check_new_person already
    return {k: (conv_cond(sub, v, where) if k == "when" else v) for k, v in p.items() if k != "note"}


# ---------------------------------------------------------------- the maps new people stand in (docs/quests.md "New people")
def person_maps(q):
    return sorted({c.get("map") or q.get("map") for c in q.get("characters", {}).values() if isinstance(c.get("new"), dict)})


def location_for(m):
    """Where the new people of map m are built: m itself if it is a location (content/maps/<m>.json), else the
    addition to the game map m; returns (location id, the addition to write if there is none yet, else None)."""
    if (CONTENT / "maps" / f"{m}.json").exists():
        return m, None
    for f in sorted((CONTENT / "maps").glob("*.json")):
        o = json.loads(f.read_text(encoding="utf-8"))
        if o.get("addition") and str(o.get("source", "")).lower() == m.lower():
            return f.stem, None
    return f"{m}_people", {
        "display": m, "source": m, "addition": True,
        "note": f"Made by tools/quest/quest.py: the game map {m} with the new people of the quests who stand in it "
                f"(docs/quests.md \"New people\"). Other additions (entities, exits, ...) can go here too."}


def build_maps(q, ctx):
    """Builds each location the quest's new people stand in, so their workers are in its script."""
    for m in person_maps(q):
        lid, doc = location_for(m)
        if doc is not None:
            out = CONTENT / "maps" / f"{lid}.json"
            out.write_text(json.dumps(doc, indent=2) + "\n", encoding="utf-8")
            print(f"wrote {out.relative_to(ROOT)} (an addition to {m}, for the quest's new people)")
        print(f"Building location {lid} (new people in {m}):")
        if loc_tool.build(lid) != 0:
            ctx.errors.append(f"the build of location {lid} failed (above); the new people in {m} are not in the game yet")


def outline(q, ctx):
    print(f"Quest {q['id']}: \"{q.get('title', '')}\"")
    if q.get("note"):
        print(f"  {q['note']}")
    if q.get("requires"):
        print(f"  Can start when: {cond_text(q['requires'])}")
    print("  Characters:")
    for n, c in q.get("characters", {}).items():
        bits = [f"in {c.get('map') or q.get('map')}"]
        if isinstance(p := c.get("new"), dict):
            bits.append(f"a new person (model {p.get('model')}) at {p.get('pos')}")
            if p.get("stages"): bits.append(f"there at stages {', '.join(p['stages'])}")
            if p.get("when"): bits.append(f"there when {cond_text(p['when'])}")
            if p.get("lines"): bits.append(f"{len(p['lines'])} line(s) of their own")
        if c.get("stand_in"): bits.append(f"played by {c['stand_in']}")
        elif c.get("cast") and c["cast"] != n: bits.append(f"cast '{c['cast']}'")
        if c.get("model"): bits.append(f"new model {c['model']} (not drawn yet)")
        print(f"    {n}{' (' + c['display'] + ')' if c.get('display') else ''}: {', '.join(bits)}")
    for i, s in enumerate(q.get("stages", [])):
        tag = " [complete]" if s.get("complete") else " [failed]" if s.get("failed") else " [not started]" if i == 0 else ""
        print(f"  Stage {i} {s.get('id')}{tag}: {s.get('objective', '')}")
        for h in s.get("on", []):
            ev = next((f for f in EVENTS if f in h and h[f] not in (None, False)), "?")
            evs = {"talk": f"talk to {h.get('talk')}", "touch": f"walk into {h.get('touch')}", "enter": f"enter {h.get('enter')}",
                   "leave": f"leave {h.get('leave')}", "item": f"gain {item_name(h.get('item'))}", "treasure": f"open treasure {h.get('treasure')}",
                   "cutscene_end": f"cutscene {h.get('cutscene_end')} ends", "begin": "on arrival",
                   "when": f"when {cond_text(h.get('when'))}", "near": f"near {h.get('near')} (radius {h.get('radius', 12)})"}[ev]
            if "lines" in h: evs += f" (their own talk, {len(h['lines'])} line(s) replaced)"
            if h.get("if"): evs += f", if {cond_text(h['if'])}"
            if h.get("once"): evs += ", once"
            print(f"    - {evs}:")
            for a in h.get("do", []):
                print(f"        {action_text(a)}")
    if q.get("rewards"):
        print("  Rewards: " + "; ".join(action_text(a) for a in q["rewards"]))


def item_name(i):
    for k, v in ITEMS.items():
        if v == i: return k.replace("_", " ").title()
    return f"item 0x{i:X4}" if isinstance(i, int) else str(i)


def cond_text(c):
    if not c: return "always"
    parts = []
    for f, v in c.items():
        if f == "flag": parts.append(f"{v} set")
        elif f == "not_flag": parts.append(f"{v} not set")
        elif f == "value": parts.append(f"{v}" + "".join(f" {op} {c[op]}" for op in ("eq", "gte", "lte") if op in c))
        elif f in ("has", "lacks"): parts.append(f"{'has' if f == 'has' else 'lacks'} {c.get('count', 1)} {item_name(v)}")
        elif f in ("all", "any"): parts.append(f" {'and' if f == 'all' else 'or'} ".join(f"({cond_text(x)})" for x in v))
        elif f == "not": parts.append(f"not ({cond_text(v)})")
        elif f in ("eq", "gte", "lte", "count", "at"): continue
        elif f == "quest": parts.append(f"quest {v} at {c.get('at')}")
        else: parts.append(f"{f} {v}")
    return ", ".join(parts)


def action_text(a):
    t = (f"cutscene {a['cutscene']}" if "cutscene" in a else f"message \"{a['message']}\"" if "message" in a else
         f"go to stage {a['goto']}" if "goto" in a else f"give {a.get('count', 1)} {item_name(a['give'])}" if "give" in a else
         f"take {a.get('count', 1)} {item_name(a['take'])}" if "take" in a else f"gil {a['gil']:+d}" if "gil" in a else
         f"set {a['set']} = {a.get('value', 1)}" if "set" in a else f"clear {a['clear']}" if "clear" in a else
         f"add {a.get('value', 1)} to {a['add']}" if "add" in a else f"fight {a['fight']} (the rest waits for a win)" if "fight" in a else
         f"go to {a['warp']}, entrance {a.get('entrance', 0)}" if "warp" in a else
         f"wait {a['wait']} frames" if "wait" in a else f"log {a.get('log')}")
    return t + (f"  [if {cond_text(a['if'])}]" if a.get("if") else "")


def report(ctx):
    for w in ctx.warnings: print(f"warning: {w}")
    for e in ctx.errors: print(f"error: {e}")
    if ctx.audio_needed:
        print("Audio still needed (the creator supplies these; until then the lines play silent):")
        for a in sorted(set(ctx.audio_needed)): print(f"  {a}")
    print(f"{len(ctx.errors)} error(s), {len(ctx.warnings)} warning(s)")
    return 1 if ctx.errors else 0


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = ap.add_subparsers(dest="cmd", required=True)
    b = sub.add_parser("build"); b.add_argument("src")
    c = sub.add_parser("check"); c.add_argument("src")
    bo = sub.add_parser("boss"); bo.add_argument("file")
    it = sub.add_parser("items"); it.add_argument("filter", nargs="?")
    sub.add_parser("maps")
    a = ap.parse_args()
    sys.stdout.reconfigure(encoding="utf-8")
    if a.cmd == "items":
        for k, v in ITEMS.items():
            if not a.filter or norm(a.filter) in norm(k):
                print(f"  {k.replace('_', ' ').title():24s} 0x{v:04X}")
        return 0
    if a.cmd == "maps":
        for p in sorted((CONTENT / "stages").glob("*.json")):
            st = cst.load_json(p)
            print(f"{st.get('map', p.stem)}: {st.get('note', '')}")
            print(f"  cast: {', '.join(st.get('cast', {}))}")
            print(f"  marks: {', '.join(st.get('marks', {}))}")
        return 0
    if a.cmd == "boss":
        e, w = check_boss(cst.load_json(Path(a.file)))
        for x in w: print(f"warning: {x}")
        for x in e: print(f"error: {x}")
        print(f"{len(e)} error(s), {len(w)} warning(s)")
        return 1 if e else 0
    src = cst.load_json(Path(a.src))
    built, ctx = build_quest(src)
    outline(src, ctx)
    if a.cmd == "build" and not ctx.errors:
        for cid, cs in ctx.built.items():
            out = CONTENT / "cutscenes" / f"{cid}.json"
            out.write_text(cst.dump(cs), encoding="utf-8")
            print(f"wrote {out.relative_to(ROOT)}")
        qdir = CONTENT / "quests"
        qdir.mkdir(exist_ok=True)
        out = qdir / f"{built['id']}.json"
        out.write_text(json.dumps(built, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
        print(f"wrote {out.relative_to(ROOT)}")
        build_maps(src, ctx)
        for cid, cs in ctx.built.items():
            print(f"Cutscene {cid}:")
            cst.print_timeline(cs)
    elif a.cmd == "build":
        print("not written: fix the errors first")
    return report(ctx)


if __name__ == "__main__":
    sys.exit(main())
