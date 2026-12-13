#!/usr/bin/env python3
"""Cutscene authoring tool for the FFX overhaul mod (docs/cutscenes.md).

Commands:
  stage <map>                  what a map offers: cast, marks, camera presets, emotions, named motions
  build <beats.json> [-o out]  turn a sequential beat script into a timeline (content/cutscenes/<id>.json) and check it
  check <cutscene.json>        validate a timeline against its stage, the character libraries and the audio folder
  timeline <cutscene.json>     print a timeline as readable lines (frame, seconds, what happens)

Only the standard library is used. Paths default to this repository's content/ folder.
"""
from __future__ import annotations

import argparse
import json
import math
import re
import sys
import wave
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
CONTENT = ROOT / "content"
FPS = 30

# every field a timeline key may have (CutsceneKey in src/ffxo.core/cutscene.cs)
KEY_FIELDS = {
    "t", "note", "frames", "wait",
    "fade",
    "eye", "target", "camera", "shot", "on", "with", "angle", "height", "distance", "follow", "reset",
    "actor", "worker", "pos", "face", "walk_to", "move_to", "look_at", "motion", "anim", "motion_speed", "idle",
    "emotion", "expression", "face_tex", "pose", "pose_space", "pose_clear", "hide",
    "text", "speaker", "voice", "win", "at", "auto",
    "choice", "prompt", "branches", "store",
    "label", "goto", "if_flag", "equals", "set_flag", "value", "end",
    "play", "channel", "volume", "loop", "stop", "sfx", "bgm_fade",
}
CUTSCENE_FIELDS = {"id", "note", "map", "lock_control", "cast", "people", "keep_motion", "hold", "tracks"}
SHOTS = {"extreme_close", "close", "medium", "full", "wide", "over_shoulder", "two_shot"}
AUTO_BONES = {"head", "neck", "chest", "spine"} | {f"{s}_{b}" for s in "lr" for b in ("shoulder", "upper_arm", "forearm", "hand")}
BEAT_FIELDS = {"do", "say", "line", "hold", "overlap", "note", "label", "goto"}
AUDIO_EXT = {".wav", ".mp3", ".wma"}


# ---------------------------------------------------------------- loading
def _scan(text: str, drop_comments: bool) -> str:
    """Copies text, keeping strings intact; drops comments, or (second pass) commas right before } or ]."""
    out, i, n = [], 0, len(text)
    while i < n:
        c = text[i]
        if c == '"':                                   # a string, copied as is
            j = i + 1
            while j < n and text[j] != '"':
                j += 2 if text[j] == "\\" else 1
            out.append(text[i:j + 1]); i = j + 1
        elif drop_comments and text.startswith("//", i):
            j = text.find("\n", i); i = n if j < 0 else j
        elif drop_comments and text.startswith("/*", i):
            j = text.find("*/", i + 2); i = n if j < 0 else j + 2
        elif not drop_comments and c == ",":
            j = i + 1
            while j < n and text[j] in " \t\r\n":
                j += 1
            if j < n and text[j] in "}]":
                i += 1                                 # a trailing comma
            else:
                out.append(c); i += 1
        else:
            out.append(c); i += 1
    return "".join(out)


def relaxed_json(text: str) -> str:
    """JSON as the game reads it (comments and trailing commas allowed), as strict JSON."""
    return _scan(_scan(text, True), False)


def load_json(path: Path):
    return json.loads(relaxed_json(path.read_text(encoding="utf-8-sig")))


def load_stage(map_name: str | None):
    if not map_name:
        return None
    p = CONTENT / "stages" / f"{map_name}.json"
    if p.exists():
        return load_json(p)
    # a mod location (docs/maps.md) uses its source map's stage; one step only, a source is an event
    loc = CONTENT / "maps" / f"{map_name}.json"
    if loc.exists():
        src = load_json(loc).get("source")
        sp = CONTENT / "stages" / f"{src}.json" if src else None
        if sp and sp.exists():
            return load_json(sp)
    return None


def load_characters():
    libs = []
    d = CONTENT / "characters"
    if d.exists():
        for p in sorted(d.glob("*.json")):
            try:
                lib = load_json(p)
                lib["_file"] = p.name
                libs.append(lib)
            except (OSError, ValueError) as e:
                print(f"warning: {p.name}: {e}", file=sys.stderr)
    return libs


def defaults(libs):
    return next((l for l in libs if l.get("chr") is None), {"emotions": {}, "bones": {}, "faces": {}, "motions": {}})


def lib_for(libs, chr_id):
    return next((l for l in libs if chr_id is not None and l.get("chr") == chr_id), None)


def cast_of(cs, stage):
    cast = {"player": {"worker": -1, "chr": None}}
    if stage:
        for name, a in stage.get("cast", {}).items():
            cast[name.lower()] = {"worker": a.get("worker"), "chr": a.get("chr")}
    for name, w in (cs.get("cast") or {}).items():
        cast[name.lower()] = {"worker": w, "chr": None}
    # new quest people (docs/quests.md "New people"): workers the map build adds, which the mod finds in game
    for name in (cs.get("people") or {}):
        cast[name.lower()] = {"worker": None, "chr": None}
    return cast


def audio_length_frames(name: str):
    p = CONTENT / "audio" / name
    if p.suffix.lower() == ".wav" and p.exists():
        try:
            with wave.open(str(p)) as w:
                return math.ceil(w.getnframes() / w.getframerate() * FPS)
        except (wave.Error, OSError):
            return None
    return None


# ---------------------------------------------------------------- check
def keys_of(cs):
    for track, keys in (cs.get("tracks") or {}).items():
        for k in keys:
            yield track, k


def check(cs, quiet=False):
    """Returns (errors, warnings)."""
    errors, warnings = [], []
    for f in cs:
        if f not in CUTSCENE_FIELDS:
            errors.append(f"unknown cutscene field '{f}'")
    stage = load_stage(cs.get("map"))
    if cs.get("map") and stage is None:
        warnings.append(f"no stage file content/stages/{cs['map']}.json: names of marks and cast cannot be checked")
    libs = load_characters()
    dflt = defaults(libs)
    cast = cast_of(cs, stage)
    marks = (stage or {}).get("marks", {})
    cameras = (stage or {}).get("cameras", {})
    for f in ("keep_motion", "hold"):
        for n in cs.get(f) or []:
            if str(n).lower() not in cast:
                errors.append(f"{f} names '{n}', who is not in the cast")
    labels = {}
    for _, k in keys_of(cs):
        if "label" in k:
            if k["label"] in labels:
                errors.append(f"label '{k['label']}' is defined twice")
            labels[k["label"]] = k.get("t", 0)

    def where(k):
        return f"frame {k.get('t', 0)}"

    def place(k, field):
        v = k.get(field)
        if v is None:
            return
        if isinstance(v, str):
            if v == "none" and field == "look_at":
                return
            if v.lower() not in cast and v not in marks:
                errors.append(f"{where(k)}: {field} '{v}' is neither a mark of {cs.get('map')} nor in the cast")
        elif isinstance(v, list):
            if len(v) != 3 or not all(isinstance(x, (int, float)) for x in v):
                errors.append(f"{where(k)}: {field} must be [x, y, z]")
        elif isinstance(v, (int, float)):
            if field != "face":
                errors.append(f"{where(k)}: {field} cannot be a yaw (only face can)")
        else:
            errors.append(f"{where(k)}: {field} must be a name, [x, y, z] or (face) a yaw")

    blacked_out = False
    camera_used = False
    for track, k in sorted(keys_of(cs), key=lambda tk: tk[1].get("t", 0)):
        for f in k:
            if f not in KEY_FIELDS:
                errors.append(f"{where(k)}: unknown field '{f}' (track {track})")
        if not isinstance(k.get("t", 0), int) or k.get("t", 0) < 0:
            errors.append(f"{where(k)}: t must be a whole number of frames >= 0")
        if "frames" in k and (not isinstance(k["frames"], int) or k["frames"] < 0):
            errors.append(f"{where(k)}: frames must be a whole number >= 0")
        fade = k.get("fade")
        if fade is not None:
            if fade not in ("out", "in"):
                errors.append(f"{where(k)}: fade must be 'out' or 'in'")
            blacked_out = fade == "out"
        actor = k.get("actor")
        actor_chr = None
        if actor is not None:
            if actor.lower() not in cast:
                errors.append(f"{where(k)}: actor '{actor}' is not in the cast ({', '.join(sorted(cast))})")
            else:
                actor_chr = cast[actor.lower()]["chr"]
                if actor.lower() in ("player", "tidus") and actor_chr is None:
                    actor_chr = 1
        is_actor = actor is not None or "worker" in k
        actor_fields = {"pos", "face", "walk_to", "move_to", "look_at", "motion", "anim", "motion_speed", "idle", "emotion",
                        "expression", "face_tex", "pose", "pose_space", "pose_clear", "hide"}
        if not is_actor and any(f in k for f in actor_fields):
            errors.append(f"{where(k)}: {', '.join(f for f in k if f in actor_fields)} need an 'actor'")
        for f in ("pos", "face", "walk_to", "move_to", "look_at"):
            place(k, f)
        if "move_to" in k and k.get("frames", 0) <= 0:
            warnings.append(f"{where(k)}: move_to without frames happens at once")
        # camera
        if any(f in k for f in ("eye", "target", "camera", "shot")):
            camera_used = True
        for f in ("eye", "target"):
            if f in k and (not isinstance(k[f], list) or len(k[f]) != 3):
                errors.append(f"{where(k)}: {f} must be [x, y, z]")
        if "camera" in k and k["camera"] not in cameras:
            errors.append(f"{where(k)}: no camera preset '{k['camera']}' (stage has: {', '.join(cameras) or 'none'})")
        if "shot" in k:
            if k["shot"] not in SHOTS:
                errors.append(f"{where(k)}: shot must be one of {', '.join(sorted(SHOTS))}")
            if "on" not in k:
                errors.append(f"{where(k)}: shot needs 'on'")
            if k["shot"] in ("over_shoulder", "two_shot") and "with" not in k:
                errors.append(f"{where(k)}: {k['shot']} needs 'with'")
        for f in ("on", "with"):
            if f in k and k[f].lower() not in cast:
                errors.append(f"{where(k)}: shot actor '{k[f]}' is not in the cast")
        # motions, emotions, faces, bones
        lib = lib_for(libs, actor_chr)
        if "anim" in k:
            if lib is None:
                errors.append(f"{where(k)}: anim '{k['anim']}' but {actor} (chr {actor_chr}) has no character library; use 'motion' ids or name motions in the editor")
            elif k["anim"] not in lib.get("motions", {}):
                errors.append(f"{where(k)}: {lib.get('name')} has no motion '{k['anim']}' (has: {', '.join(lib.get('motions', {})) or 'none'})")
        if "emotion" in k:
            known = set(dflt.get("emotions", {})) | set((lib or {}).get("emotions", {}))
            if k["emotion"] not in known:
                errors.append(f"{where(k)}: unknown emotion '{k['emotion']}' (known: {', '.join(sorted(known))})")
        if "expression" in k:
            known = set(dflt.get("faces", {})) | set((lib or {}).get("faces", {}))
            if k["expression"] not in known:
                warnings.append(f"{where(k)}: no face named '{k['expression']}' for {actor} (has: {', '.join(sorted(known)) or 'none'}); it will be skipped")
        if k.get("pose_space", "joint") not in ("joint", "body"):
            errors.append(f"{where(k)}: pose_space must be 'joint' or 'body'")
        if "pose" in k:
            if not isinstance(k["pose"], dict):
                errors.append(f"{where(k)}: pose must map bone names to [x, y, z] degrees")
            else:
                # head, neck, chest and spine are found from any skeleton in game when no library names them
                bones = set(dflt.get("bones", {})) | set((lib or {}).get("bones", {})) | AUTO_BONES
                for b, rot in k["pose"].items():
                    if not (isinstance(rot, list) and len(rot) == 3):
                        errors.append(f"{where(k)}: pose bone '{b}' needs [x, y, z] degrees")
                    if not b.isdigit() and b not in bones:
                        warnings.append(f"{where(k)}: {actor} has no bone alias '{b}' yet (name joints in the editor's Characters tab)")
        # dialogue
        if "text" in k:
            if not isinstance(k["text"], str) or not k["text"]:
                errors.append(f"{where(k)}: text must be a non-empty string")
            else:
                for line in re.split(r"\{LF\}|\{BREAK\}", k["text"]):
                    plain = re.sub(r"\{[^}]*\}", "", line)
                    if len(plain) > 52:
                        warnings.append(f"{where(k)}: a line is {len(plain)} characters; the window fits about 45 (add {{LF}})")
                if k["text"].count("{LF}") + k["text"].count("{BREAK}") >= 3 and "{BREAK}" not in k["text"]:
                    warnings.append(f"{where(k)}: more than 3 lines on one page; use {{BREAK}}{{LF}} for a new page")
            if blacked_out:
                warnings.append(f"{where(k)}: dialogue while the screen is black")
        if "choice" in k:
            ch = k["choice"]
            if not isinstance(ch, list) or not ch or not all(isinstance(c, str) for c in ch):
                errors.append(f"{where(k)}: choice must be a list of option strings")
            elif len(ch) > 4:
                warnings.append(f"{where(k)}: {len(ch)} options; the game's choice windows show up to 4")
            br = k.get("branches")
            if br is not None:
                if len(br) != len(ch):
                    errors.append(f"{where(k)}: branches needs one label (or null) per option")
                for b in br:
                    if b and b not in labels:
                        errors.append(f"{where(k)}: branch '{b}' has no label")
        if "goto" in k and k["goto"] not in labels:
            errors.append(f"{where(k)}: goto '{k['goto']}' has no label")
        # audio
        for f in ("play", "voice"):
            if f in k:
                p = CONTENT / "audio" / k[f]
                if p.suffix.lower() not in AUDIO_EXT:
                    errors.append(f"{where(k)}: {f} '{k[f]}' must be .wav, .mp3 or .wma")
                elif not p.exists():
                    errors.append(f"{where(k)}: no audio file content/audio/{k[f]}")
        if "volume" in k and not (0 <= k["volume"] <= 1):
            errors.append(f"{where(k)}: volume is 0..1")
    if blacked_out:
        warnings.append("the screen is black at the end (a fade out with no fade in after it)")
    if not quiet and not camera_used:
        warnings.append("no camera keys: the map's own camera is used throughout")
    return errors, warnings


# ---------------------------------------------------------------- timeline text
def describe(k):
    parts = []
    if "label" in k: parts.append(f"[{k['label']}]")
    if "fade" in k: parts.append(f"fade {k['fade']} over {k.get('frames', 1)}f")
    if "camera" in k: parts.append(f"camera preset {k['camera']}")
    if "shot" in k:
        s = f"{k['shot']} shot on {k.get('on')}"
        if "with" in k: s += f" with {k['with']}"
        if "angle" in k: s += f" at {k['angle']} deg"
        if k.get("follow"): s += ", following"
        parts.append(s)
    if "eye" in k: parts.append(f"camera eye {k['eye']} target {k.get('target')}")
    if any(f in k for f in ("camera", "shot", "eye")) and k.get("frames", 0) > 1: parts.append(f"moving over {k['frames']}f")
    if k.get("reset"): parts.append("camera back to the map's")
    who = k.get("actor") or (f"worker {k['worker']}" if "worker" in k else None)
    for f, verb in (("pos", "stands at"), ("face", "turns to"), ("walk_to", "walks to"), ("move_to", "glides to"), ("look_at", "looks at")):
        if f in k: parts.append(f"{who} {verb} {k[f]}")
    for f in ("anim", "motion", "emotion", "expression"):
        if f in k: parts.append(f"{who} {f} {k[f]}")
    if "pose" in k: parts.append(f"{who} pose {k['pose']}")
    if k.get("pose_clear"): parts.append(f"{who} pose cleared")
    if k.get("idle"): parts.append(f"{who} back to idle")
    if "text" in k:
        sp = k.get("speaker")
        parts.append((f"{sp}: " if sp else "") + "\"" + re.sub(r"\{LF\}|\{BREAK\}", " / ", k["text"]) + "\"" + (f" (voice {k['voice']})" if "voice" in k else ""))
    if "choice" in k:
        opts = [f"{o} -> {b}" if b else o for o, b in zip(k["choice"], k.get("branches") or [None] * len(k["choice"]))]
        parts.append(f"choice{(' ' + repr(k['prompt'])) if 'prompt' in k else ''}: " + " | ".join(opts))
    if "play" in k: parts.append(f"play {k['play']} on {k.get('channel', 'music')}{' looping' if k.get('loop') else ''}")
    if "stop" in k: parts.append(f"stop {k['stop']}")
    if "sfx" in k: parts.append(f"game sfx {k['sfx']}")
    if "set_flag" in k: parts.append(f"set {k['set_flag']} = {k.get('value', 1)}")
    if "goto" in k: parts.append((f"if {k['if_flag']} " if "if_flag" in k else "") + f"go to {k['goto']}")
    if k.get("end"): parts.append("end")
    if k.get("wait") is True: parts.append("(waits)")
    return "; ".join(parts) or "(nothing)"


def print_timeline(cs):
    print(f"{cs.get('id')} on {cs.get('map')}: {cs.get('note', '')}")
    for track, k in sorted(keys_of(cs), key=lambda tk: tk[1].get("t", 0)):
        t = k.get("t", 0)
        print(f"  {t:5d}  {t / FPS:6.2f}s  {track:9s} {describe(k)}")


# ---------------------------------------------------------------- build (beats -> timeline)
def key_duration(k):
    """Frames a key keeps going after it starts without holding the clock (so the next beat waits for it)."""
    if k.get("wait") is True:
        return 0     # the runtime holds the clock itself
    d = 0
    if any(f in k for f in ("eye", "target", "camera", "shot")) and k.get("frames", 0) > 1:
        d = max(d, k["frames"])
    if "move_to" in k or "pose" in k or k.get("pose_clear") or "emotion" in k:
        d = max(d, k.get("frames", 0))
    if "stop" in k:
        d = max(d, k.get("frames", 0))
    return d


def build(beats_doc):
    cs = {f: beats_doc[f] for f in ("id", "note", "map", "lock_control", "cast", "people", "keep_motion", "hold") if f in beats_doc}
    names = {n.lower(): v for n, v in (beats_doc.get("names") or {}).items()}
    tracks: dict[str, list] = {}

    def track_of(k):
        if "fade" in k: return "screen"
        if any(f in k for f in ("eye", "target", "camera", "shot", "reset")): return "camera"
        if "text" in k or "choice" in k: return "dialogue"
        if any(f in k for f in ("play", "stop", "sfx", "bgm_fade")): return "audio"
        if any(f in k for f in ("label", "goto", "set_flag", "end")): return "flow"
        return "actors"

    t = 0
    for i, beat in enumerate(beats_doc.get("beats", [])):
        if not isinstance(beat, dict):
            raise ValueError(f"beat {i + 1} must be an object")
        keys = []
        extra = {f: v for f, v in beat.items() if f not in BEAT_FIELDS}
        if "label" in beat:
            keys.append({"label": beat["label"]})
        if "say" in beat or "line" in beat:
            who = beat.get("say")
            actor_part = {f: extra.pop(f) for f in list(extra) if f in ("emotion", "anim", "motion", "look_at", "face", "expression", "pose", "pose_space", "walk_to", "pos")}
            shot = extra.pop("shot", None)
            if shot:
                cam = {"shot": shot, "on": extra.pop("on", who), "frames": extra.pop("shot_frames", 1)}
                for f in ("with", "angle", "height", "distance", "follow"):
                    if f in extra: cam[f] = extra.pop(f)
                keys.append(cam)
            if actor_part and who:
                keys.append({"actor": who, **actor_part, **({"frames": 8} if "emotion" in actor_part or "pose" in actor_part else {})})
            line = {"text": beat.get("line", "")}
            speaker = extra.pop("speaker", None) or (names.get(who.lower()) if who else None)
            if speaker: line["speaker"] = speaker
            for f in ("voice", "auto", "win", "at", "wait"):
                if f in extra: line[f] = extra.pop(f)
            keys.append(line)
        if extra:
            keys.append(extra)
        for k in beat.get("do", []):
            keys.append(dict(k))
        if "goto" in beat:
            keys.append({"goto": beat["goto"]})
        dur = 0
        for k in keys:
            if "walk_to" in k and "wait" not in k and not beat.get("overlap"):
                k["wait"] = True     # the next beat starts when the walker arrives
            if "t" in k:
                raise ValueError(f"beat {i + 1}: keys in beats get their time from the beat order; remove 't'")
            k_t = dict(k)
            k_t = {"t": t, **k_t} if t else k_t
            tracks.setdefault("script", []).append(k_t)   # one track: keys at the same frame run in script order
            dur = max(dur, key_duration(k))
        if not beat.get("overlap"):
            t += dur
        t += max(int(beat.get("hold", 0)), 1)   # at least a frame per beat, so beats read in order on the timeline
    cs["tracks"] = tracks
    return cs


def dump(cs):
    text = json.dumps(cs, indent=2, ensure_ascii=False)
    # number arrays on one line, like the game's writer
    return re.sub(r"\[\s*(-?[\d.eE+-]+(?:\s*,\s*-?[\d.eE+-]+)*)\s*\]",
                  lambda m: "[" + re.sub(r"\s*,\s*", ", ", m.group(1)) + "]", text) + "\n"


# ---------------------------------------------------------------- stage summary
def print_stage(map_name):
    stage = load_stage(map_name)
    libs = load_characters()
    if stage is None:
        print(f"No stage file content/stages/{map_name}.json. Make one in game: F10, Stage tab, Create stage file.")
        return 1
    print(f"Stage {map_name}: {stage.get('note', '')}")
    print("Cast (use these names as 'actor', 'on', 'with', and as places):")
    print("  player: the party leader (always available)")
    for n, a in stage.get("cast", {}).items():
        lib = lib_for(libs, a.get("chr") if a.get("worker") != -1 or a.get("chr") else 1)
        print(f"  {n}: worker {a.get('worker')}, chr {a.get('chr')}{' - ' + a['note'] if a.get('note') else ''}"
              + (f"  [library {lib['name']}: motions {', '.join(lib.get('motions', {})) or 'none'}; faces {', '.join(lib.get('faces', {})) or 'none'}; bones {', '.join(lib.get('bones', {})) or 'none'}]" if lib else "  [no character library]"))
    print("Marks (places; 'pos' at a mark also turns the actor to its facing):")
    for n, m in stage.get("marks", {}).items():
        print(f"  {n}: {m.get('pos')}{' facing ' + str(m['face']) if 'face' in m else ''}{' - ' + m['note'] if m.get('note') else ''}")
    print("Camera presets ('camera'):")
    for n, c in stage.get("cameras", {}).items():
        print(f"  {n}: eye {c.get('eye')} target {c.get('target')}{' - ' + c['note'] if c.get('note') else ''}")
    emotions = set(defaults(libs).get("emotions", {}))
    for lib in libs:
        emotions |= set(lib.get("emotions", {}))
    print(f"Emotions: {', '.join(sorted(emotions))}")
    audio = sorted(p.name for p in (CONTENT / "audio").glob("*") if p.suffix.lower() in AUDIO_EXT) if (CONTENT / "audio").exists() else []
    print(f"Audio files (content/audio): {', '.join(f'{a} ({audio_length_frames(a) / FPS:.1f}s)' if audio_length_frames(a) else a for a in audio) or 'none'}")
    return 0


def report(cs):
    errors, warnings = check(cs)
    for w in warnings: print(f"warning: {w}")
    for e in errors: print(f"error: {e}")
    print(f"{len(errors)} error(s), {len(warnings)} warning(s)")
    return 1 if errors else 0


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = ap.add_subparsers(dest="cmd", required=True)
    s = sub.add_parser("stage"); s.add_argument("map")
    b = sub.add_parser("build"); b.add_argument("beats"); b.add_argument("-o", "--out")
    c = sub.add_parser("check"); c.add_argument("cutscene")
    t = sub.add_parser("timeline"); t.add_argument("cutscene")
    a = ap.parse_args()
    sys.stdout.reconfigure(encoding="utf-8")
    if a.cmd == "stage":
        return print_stage(a.map)
    if a.cmd == "build":
        doc = load_json(Path(a.beats))
        if "id" not in doc:
            print("error: the beat script needs an 'id'"); return 1
        cs = build(doc)
        out = Path(a.out) if a.out else CONTENT / "cutscenes" / f"{doc['id']}.json"
        out.write_text(dump(cs), encoding="utf-8")
        print(f"wrote {out.relative_to(ROOT) if out.is_relative_to(ROOT) else out}")
        print_timeline(cs)
        return report(cs)
    cs = load_json(Path(a.cutscene))
    if a.cmd == "timeline":
        print_timeline(cs); return 0
    return report(cs)


if __name__ == "__main__":
    sys.exit(main())
