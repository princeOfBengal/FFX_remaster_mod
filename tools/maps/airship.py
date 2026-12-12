#!/usr/bin/env python3
"""A mod location as an airship destination (plan milestone C5, docs/maps.md "Airship destinations").

  python tools/maps/airship.py list                       the NavMap's destinations: code, name, room, entrance
  python tools/maps/airship.py label "<name>" <out.png>   a list name made from the game's own letters (to look at)

The airship's NavMap is the event hiku2100. Its script builds the destination list itself: it puts destination codes
in an array (v18), some only when a save flag says they were found, shows each code's name as a 2D sprite
(call 0x801d(layer, code)), and when one is chosen jumps to that code's room (0x0011(room, entrance)). Every path that
depends on the destination is a switch on the code: a chain of `pushii N / pushy / eq / popxcjmp jN`.

The names are textures of the NavMap map's 2D layers, one per code (ffx_data/gamedata/ps3data/map/hiku/hiku22/2d/tex/
d3d11/0_<layer>_<w>_<h>_<code>.dds.phyre): the plain name in each of the 15 list slots (layers 11 to 25), the name
on a banner (layer 3) and in Spiran script (layers 8 and 9). There are 27 codes (0 is blank, for empty slots). Code 12
(Bevelle Temple) has its textures but is never listed and has no jump, so a mod location can take it: one destination.

A location's "airship" key: {"name": "Calm Basin", "entrance": 0, "near": "Calm Lands", "listed": "always"}.
The NavMap addition (built with the location, tools/maps/location.py) is hiku2100 with:
  - the location's code added at the end of the list when the mod's call 0xF002(key) says it is listed ("listed":
    "always", the default, or the name of a mod save value that is not 0, which quests set);
  - in every switch that has a case for "near" (default Calm Lands) and none for code 12, a case for 12 copied from
    it: the globe position and camera are near's, the sprites are code 12's, and the jump goes to the location
    (0xF001(key), then 0x0011(its host room, "entrance"));
  - code 12's name textures: the list name and the banner made from the game's own letters ("name"), or the PNGs in
    "label" (512x64) and "banner" (512x64); the Spiran name from "spiran" (512x64), else left empty (the Spiran
    script is cursive: its letters join, so they cannot be cut from the game's names).
The letters are cut from the game's other names at build time (Font), so nothing of the game's goes into git.
"""
from __future__ import annotations

import argparse
import json
import re
import statistics
import sys
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
sys.path.insert(0, str(HERE.parent / "phyre"))
import ebp  # noqa: E402
import entities  # noqa: E402  (location keys and rooms, as exits have them)
import geometry  # noqa: E402  (archive access: geometry.load)
import texture as tx  # noqa: E402

NAVMAP = "hiku2100"
CODE = 12                       # Bevelle Temple: textures, but never listed and no jump
NAMES = {1: "Baaj Temple", 2: "Besaid Island", 3: "Kilika Port", 4: "Luca", 5: "Mi'ihen Highroad",
         6: "Djose Highroad", 7: "Moonflow", 8: "Guadosalam", 9: "Thunder Plains", 10: "Lake Macalania",
         11: "Bikanel Island", 12: "Bevelle Temple", 13: "Calm Lands", 14: "Mt. Gagazet", 15: "Zanarkand Ruins",
         16: "Sin", 17: "Omega Ruins", 18: "Highbridge", 19: "Besaid Ruins 1", 20: "Besaid Ruins 2",
         21: "Mushroom Rock", 22: "Besaid Falls", 23: "Mi'ihen Ruins", 24: "Battle Site", 25: "Sanubia Sands",
         26: "Penance"}
TEX = "ffx_data/gamedata/ps3data/map/hiku/hiku22/2d/tex/d3d11/0_{layer}_{size}_{code}.dds.phyre"
LIST_LAYERS = range(11, 26)
SIZES = {3: "172_22", 8: "128_18", 9: "128_18", **{n: "132_16" for n in LIST_LAYERS}}
LISTED = 0xF002                 # the mod's call (src/ffxo.core/map_calls.cs): 1 if the location is listed now
GO_TO = 0xF001
KEYS = {"name", "entrance", "near", "listed", "label", "banner", "spiran", "note"}


def code_of(name: str) -> int:
    for c, n in NAMES.items():
        if n.lower() == str(name).lower():
            return c
    raise ValueError(f"no NavMap destination {name!r} (airship.py list)")


def tex_path(layer: int, code: int) -> str:
    return TEX.format(layer=layer, size=SIZES[layer], code=code)


def read_tex(layer: int, code: int):
    p, d = geometry.load(tex_path(layer, code))
    t = tx.read(d, p)
    w, h, lv = t.level(0)
    return t, w, h, bytearray(tx.decode(t.fmt, w, h, lv))


# ================================================================ letters
def _runs(cols: list[bool]) -> list[tuple[int, int]]:
    out, start = [], None
    for x, c in enumerate(cols + [False]):
        if c and start is None:
            start = x
        elif not c and start is not None:
            out.append((start, x))
            start = None
    return out


class Font:
    """Letters cut from the game's names of one layer. A letter's core is its bright pixels (list names: opaque and
    brighter than 120; banner: 100 brighter than code 0's bar), which 25 of the 26 names have apart; each letter is
    cut halfway between its core and its neighbours', so it keeps its outline and shadow."""

    def __init__(self, layer: int, background: bytes | None = None):
        self.layer = layer
        self.background = background
        self.glyphs: dict[str, tuple[int, int, list[bytes], list[list[int]]]] = {}
        halves, spaces, lefts = [], [], []
        self.w = self.h = 0
        for code, name in NAMES.items():
            if code == CODE:
                continue
            _, w, h, px = read_tex(layer, code)
            self.w, self.h = w, h
            cores = _runs([any(self._core(px, (y * w + x) * 4) for y in range(h)) for x in range(w)])
            chars = [c for c in name if c != " "]
            if len(cores) != len(chars):
                continue                                  # letters that touch: this name gives none
            gaps = [cores[k + 1][0] - cores[k][1] for k in range(len(cores) - 1)]
            k, sp = 0, []                                 # sp[k]: the gap after letter k is a space
            for i, ch in enumerate(name):
                if ch == " ":
                    continue
                if k + 1 < len(cores):
                    sp.append(name[i + 1] == " ")
                k += 1
            for g, is_space in zip(gaps, sp):
                (spaces if is_space else halves).append(g)
            lefts.append(cores[0][0])
            for k, ch in enumerate(chars):
                if ch in self.glyphs:
                    continue
                a0, b0 = cores[k]
                lo = a0 - (gaps[k - 1] // 2 if k > 0 and not sp[k - 1] else 0)
                hi = b0 + ((gaps[k] + 1) // 2 if k < len(gaps) and not sp[k] else 0)
                cols = [b"".join(px[(y * w + x) * 4:(y * w + x) * 4 + 4] for y in range(h)) for x in range(lo, hi)]
                strength = [[self._ink(px, (y * w + x) * 4) for y in range(h)] for x in range(lo, hi)]
                self.glyphs[ch] = (a0 - lo, b0 - a0, cols, strength)   # core offset and width, columns, ink
        self.gap = round(statistics.median(halves)) if halves else 4
        self.space = round(statistics.median(spaces)) if spaces else self.gap * 4
        self.left = round(statistics.median(lefts)) if lefts else 0

    def _core(self, px, i: int) -> bool:
        luma = (px[i] + px[i + 1] + px[i + 2]) / 3
        if self.background is None:
            return px[i + 3] > 200 and luma > 120
        bg = self.background
        return luma - (bg[i] + bg[i + 1] + bg[i + 2]) / 3 > 100

    def _ink(self, px, i: int) -> int:
        """How much of the pixel is the letter's (0 to 255): its alpha on a clear image; on the banner, how far its
        colour is from the bar's (the alpha is left out: the named banners' bar is less see-through than code 0's)."""
        if self.background is None:
            return px[i + 3]
        bg = self.background
        return min(255, 4 * max(abs(px[i + k] - bg[i + k]) for k in range(3)))

    def missing(self, text: str) -> list[str]:
        return sorted({c for c in text if c != " " and c not in self.glyphs})

    def compose(self, text: str, base: bytes | None = None) -> bytes:
        """The text in this layer's letters, on `base` (the empty banner) or on a clear image."""
        miss = self.missing(text)
        if miss:
            raise ValueError(f"the game's names have no letter {', '.join(repr(c) for c in miss)} for the "
                             f"{'list' if self.layer in LIST_LAYERS else 'banner'}; give a PNG instead")
        w, h = self.w, self.h
        out = bytearray(base) if base is not None else bytearray(w * h * 4)
        x = self.left                                     # where the next letter's core starts
        for ch in text:
            if ch == " ":
                x += self.space - self.gap
                continue
            off, core_w, cols, strength = self.glyphs[ch]
            start = x - off
            for dx, col in enumerate(cols):
                cx = start + dx
                if not 0 <= cx < w:
                    raise ValueError(f"{text!r} is too long for the NavMap's names ({w} pixels)")
                for y in range(h):
                    o = (y * w + cx) * 4
                    src = col[y * 4:y * 4 + 4]
                    s = strength[dx][y]
                    if base is None:
                        if s >= out[o + 3]:
                            out[o:o + 4] = src
                    else:
                        for k in range(4):
                            out[o + k] = (src[k] * s + out[o + k] * (255 - s)) // 255
            x += core_w + self.gap
        return bytes(out)


def empty_bar() -> bytes:
    """The banner with no name. Code 0's banner has the same colours as the named ones' bar but is more see-through
    (alpha 143 where they have 179), so its alpha is mapped, row by row, as it is in the shortest name's banner past
    that name (Sin: x from 200)."""
    bar = bytearray(read_tex(3, 0)[3])
    _, w, h, sin = read_tex(3, code_of("Sin"))
    table: dict[tuple[int, int], int] = {}
    for y in range(h):
        for x in range(200, w):
            i = (y * w + x) * 4
            table.setdefault((y, bar[i + 3]), sin[i + 3])
    for y in range(h):
        for x in range(w):
            i = (y * w + x) * 4
            bar[i + 3] = table.get((y, bar[i + 3]), min(255, round(bar[i + 3] * 1.25)))
    return bytes(bar)


def flip(w: int, h: int, px: bytes) -> bytes:
    """The NavMap's 2D textures are stored bottom row first: a PNG as people draw it is turned over to match."""
    row = w * 4
    return b"".join(px[(h - 1 - y) * row:(h - y) * row] for y in range(h))


def banner_of(name: str) -> tuple[int, int, bytes]:
    """The banner with the name in the game's letters: (w, h, pixels as stored)."""
    _, w, h, code0 = read_tex(3, 0)
    return w, h, Font(3, bytes(code0)).compose(name, empty_bar())


def name_textures(spec: dict, own: Path) -> list[tuple[str, bytes, str]]:
    """Code 12's textures in every layer: [(archive path, file, note)]."""
    out = []
    name = spec.get("name", "")

    def png(key: str, w: int, h: int) -> bytes | None:
        if key not in spec:
            return None
        pw, ph, rgba = tx.png_read(own / spec[key])
        if (pw, ph) != (w, h):
            raise ValueError(f"\"{key}\": {spec[key]} is {pw}x{ph}; the NavMap's is {w}x{h}")
        return flip(w, h, rgba)

    t, w, h, _ = read_tex(LIST_LAYERS[0], CODE)
    label = png("label", w, h)
    if label is None:
        label = Font(LIST_LAYERS[0]).compose(name)
    for layer in LIST_LAYERS:
        t, w, h, _ = read_tex(layer, CODE)
        out.append((tex_path(layer, CODE), tx.make(t, w, h, label), f"list slot {layer - 10}"))
    t, w, h, _ = read_tex(3, CODE)
    banner = png("banner", w, h)
    if banner is None:
        banner = banner_of(name)[2]
    out.append((tex_path(3, CODE), tx.make(t, w, h, banner), "banner"))
    for layer in (8, 9):
        t, w, h, _ = read_tex(layer, CODE)
        sp = png("spiran", w, h) or bytes(w * h * 4)
        out.append((tex_path(layer, CODE), tx.make(t, w, h, sp), "Spiran name" + ("" if "spiran" in spec else " (empty)")))
    return out


# ================================================================ the script
CASE = re.compile(r"pushii (\d+)$")


def chains(lines: list[str]) -> list[tuple[int, int, dict[int, str]]]:
    """Switches on the destination code: (index of the label line, index after the chain, {code: case label})."""
    out = []
    for i, ln in enumerate(lines):
        if not re.fullmatch(r"j\w+:", ln.strip()):
            continue
        cases, k = {}, i + 1
        while k + 3 < len(lines) and CASE.match(lines[k].strip()) and lines[k + 1].strip() == "pushy" \
                and lines[k + 2].strip() == "eq" and lines[k + 3].strip().startswith("popxcjmp "):
            cases[int(CASE.match(lines[k].strip()).group(1))] = lines[k + 3].split()[1]
            k += 4
        if len(cases) >= 3:
            out.append((i, k, cases))
    return out


def _label_at(lines: list[str], name: str) -> int:
    for i, ln in enumerate(lines):
        if ln.strip() == f"{name}:":
            return i
    raise ValueError(f"no label {name}")


def patch(lines: list[str], near: int, key: int, room: int, entrance: int, tag: str) -> tuple[list[str], int, int]:
    """One worker's lines with a case for CODE copied from `near`'s in every switch that has one for `near`: a new
    test, or where the switch has a case for CODE already (Bevelle's globe position and sprites), that test sent to
    the copy. (lines, cases made, jumps)."""
    added = jumps = 0
    for at, end, cases in sorted(chains(lines), reverse=True):
        if near not in cases:
            continue
        stops = {f"{lab}:" for lab in cases.values()} | {lines[at].strip()}
        s = _label_at(lines, cases[near])
        e = s + 1
        while e < len(lines) and lines[e].strip() not in stops and not lines[e].strip().startswith(("function", "worker")):
            e += 1
        block = lines[s + 1:e]
        if not block or not block[-1].strip().split()[0] in ("jmp", "ret", "end"):
            nxt = lines[e].strip()
            if not nxt.endswith(":"):
                raise ValueError(f"case {near} at line {s} runs on into {nxt!r}")
            block.append(f"    jmp {nxt[:-1]}")
        inner = {ln.strip()[:-1] for ln in block if re.fullmatch(r"j\w+:", ln.strip())}
        ren = {lab: f"{lab}_{tag}" for lab in inner}
        new = []
        for ln in block:
            st = ln.strip()
            if st.endswith(":") and st[:-1] in ren:
                new.append(f"{ren[st[:-1]]}:")
                continue
            parts = st.split()
            if len(parts) == 2 and parts[0].endswith("jmp") and parts[1] in ren:
                ln = f"    {parts[0]} {ren[parts[1]]}"
            new.append(ln)
        for i in range(len(new) - 1):              # the sprites are CODE's
            if new[i + 1].strip().startswith("callpopa 0x801d") and new[i].strip() == f"pushii {near}":
                new[i] = f"    pushii {CODE}"
        for i in range(len(new) - 2, 0, -1):       # the jump goes to the location
            if new[i + 1].strip().startswith("callpopa 0x0011") and new[i].strip().startswith("pushii") \
                    and new[i - 1].strip().startswith("pushii"):
                new[i - 1:i + 1] = [f"    pushi {key}", f"    callpopa 0x{GO_TO:04x}", f"    pushii {room}",
                                    f"    pushii {entrance}"]
                jumps += 1
        case = f"j{CODE}_{tag}_{added}"
        prev = lines[at - 1].strip().split()[0] if at else "ret"
        head = [] if prev in ("jmp", "ret", "end") else [f"    jmp {lines[at].strip()[:-1]}"]
        if CODE in cases:                          # its test now goes to the copy
            k = next(k for k in range(at + 1, end, 4) if lines[k].strip() == f"pushii {CODE}")
            lines = lines[:k + 3] + [f"    popxcjmp {case}"] + lines[k + 4:]
            test = []
        else:
            test = [f"    pushii {CODE}", "    pushy", "    eq", f"    popxcjmp {case}"]
        lines = lines[:at] + head + [f"{case}:"] + new + [lines[at]] + test + lines[at + 1:]
        added += 1
    return lines, added, jumps


LIST_END = ["pushv v16", "pushii 1", "sub", "popv v16", "pushv v16", "popv v17"]


def add_to_list(lines: list[str], key: int) -> list[str]:
    st = [ln.strip() for ln in lines]
    for i in range(len(st) - len(LIST_END)):
        if st[i:i + len(LIST_END)] == LIST_END:
            skip = f"jlist_{CODE}"
            return lines[:i] + [f"    pushi {key}", f"    call 0x{LISTED:04x}", f"    popxncjmp {skip}",
                                "    pushv v16", f"    pushii {CODE}", "    popar v18", "    pushv v16",
                                "    pushii 1", "    add", "    popv v16", f"{skip}:"] + lines[i:]
    raise ValueError("hiku2100 no longer has the end of its destination list where it was")


def destinations(maps_dir: Path) -> list[tuple[str, dict, dict]]:
    """Every location with an "airship" key: [(id, location, its airship spec)]."""
    out = []
    for f in sorted(maps_dir.glob("*.json")):
        m = json.loads(f.read_text(encoding="utf-8"))
        if isinstance(m.get("airship"), dict):
            out.append((f.stem, m, m["airship"]))
    return out


def build(maps_dir: Path) -> tuple[str, list[tuple[str, bytes, str]], list[str]]:
    """The NavMap addition: (listing of the patched workers, [(archive path, texture, note)], notes)."""
    dests = destinations(maps_dir)
    if not dests:
        raise ValueError("no location has an \"airship\" key")
    if len(dests) > 1:
        raise ValueError(f"only one location can be an airship destination so far (code {CODE}): "
                         f"{', '.join(d[0] for d in dests)}")
    loc, m, spec = dests[0]
    if set(spec) - KEYS:
        raise ValueError(f"{loc}: airship: unknown keys {sorted(set(spec) - KEYS)}")
    if not spec.get("name") and not ("label" in spec and "banner" in spec):
        raise ValueError(f"{loc}: airship: give a \"name\" (or \"label\" and \"banner\" PNGs)")
    if m.get("addition"):
        raise ValueError(f"{loc}: an addition to a game map is that map; the airship goes there already")
    near = code_of(spec.get("near", "Calm Lands"))
    listed = spec.get("listed", "always")
    if not isinstance(listed, str) or not listed:
        raise ValueError(f"{loc}: airship: \"listed\" is \"always\" or a mod save value's name")
    _, room, counted, key = entities.exit_target(loc)
    entrance = spec.get("entrance", 0)
    n_entr = len(ebp.entrances(ebp.parse(*ebp.load(counted))))
    if not isinstance(entrance, int) or not 0 <= entrance < n_entr:
        raise ValueError(f"{loc}: airship: {counted} has entrances 0 to {n_entr - 1}, not {entrance!r}")
    path, d = ebp.load(NAVMAP)
    ev = ebp.parse(path, d)
    text = ebp.disasm(ev, {0, 9})
    blocks = text.split("\nworker ")
    head, workers = blocks[0], ["worker " + b for b in blocks[1:]]
    notes, total, jumps = [], 0, 0
    for i, wtext in enumerate(workers):
        lines = wtext.split("\n")
        wi = int(lines[0].split()[1])
        lines, n, j = patch(lines, near, key, room, entrance, f"w{wi}")
        if wi == 9:
            lines = add_to_list(lines, key)
        total += n
        jumps += j
        workers[i] = "\n".join(lines)
    if jumps != 1:
        raise ValueError(f"hiku2100: expected one jump for {NAMES[near]} to copy, found {jumps}")
    notes.append(f"{loc} as destination code {CODE} ({spec.get('name') or spec.get('label')}): listed when "
                 f"{'always' if listed == 'always' else 'the save value ' + repr(listed) + ' is set'}; {total} cases "
                 f"copied from {NAMES[near]}'s; the jump goes to room {room}, entrance {entrance}")
    listing = head + "\n" + "\n".join(workers) + "\n"
    return listing, name_textures(spec, maps_dir / loc), notes


# ================================================================ commands
def cmd_list(_a) -> int:
    path, d = ebp.load(NAVMAP)
    ev = ebp.parse(path, d)
    text = ebp.disasm(ev, {9})
    lines = text.split("\n")
    for at, end, cases in chains(lines):
        jumps = {}
        for code, lab in cases.items():
            s = _label_at(lines, lab)
            for k in range(s, min(s + 40, len(lines))):
                if lines[k].strip().startswith("callpopa 0x0011"):
                    jumps[code] = (int(lines[k - 2].split()[1]), int(lines[k - 1].split()[1]))
                    break
        if len(jumps) == len(cases):
            names = {v: k for k, v in ebp.event_ids().items()}
            for code in sorted(cases):
                r, e = jumps[code]
                print(f"{code:2d} {NAMES.get(code, '?'):18s} room {r:3d} ({names.get(r, '?')}), entrance {e}")
            print(f"code {CODE} ({NAMES[CODE]}) has name textures but no case: a mod location can take it")
            return 0
    print("hiku2100: the destination switch was not found")
    return 1


def cmd_label(a) -> int:
    f = Font(LIST_LAYERS[0])
    px = f.compose(a.name)
    tx.png_write(a.out, f.w, f.h, flip(f.w, f.h, px))
    w, h, b = banner_of(a.name)
    banner = str(Path(a.out).with_suffix("")) + "_banner.png"
    tx.png_write(banner, w, h, flip(w, h, b))
    print(f"{a.out}, {banner}: {a.name!r} in the game's letters; letters known: {''.join(sorted(f.glyphs))}")
    return 0


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = ap.add_subparsers(dest="cmd", required=True)
    sub.add_parser("list")
    p = sub.add_parser("label")
    p.add_argument("name")
    p.add_argument("out")
    a = ap.parse_args()
    try:
        return {"list": cmd_list, "label": cmd_label}[a.cmd](a)
    except ValueError as e:
        sys.exit(f"airship: {e}")


if __name__ == "__main__":
    sys.exit(main())
