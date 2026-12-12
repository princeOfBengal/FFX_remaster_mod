#!/usr/bin/env python3
"""Battle formations for the FFX overhaul mod: plan milestone C4, docs/battles.md.

A fight is a file of its own, ffx_ps2/ffx/master/jppc/battle/btl/<field>_<nn>/<field>_<nn>.bin in FFX_Data.vbf (863
of them in 93 fields). The encounter table, battle/kernel/btl.bin, lists each field's groups (a battlefield and the
fights that can happen there, with weights); a fight's number is <nn>. A location can carry its own copy of a fight
(tools/maps/location.py, "battles"), which the game reads while that location is the current scene: a formation of
our own from the game's monsters, in place of the game's. It can also have its own encounter table ("encounters"),
which the mod puts in place of the game's while the location is current. The game loads a fight's file by its place
in the field's table, not by its number, so a location's groups keep their own fights in their places (only the
weights change), and formations are only for the fights the table lists.

Commands:
  list [prefix]               every fight (or those of fields starting with prefix): its monsters and how many places
                              it has for monsters, and the encounter table's groups
  monsters [text]             every monster (m000..m360) with its English name (those containing text)
  check                       rebuild every fight with its own monsters (the bytes must come back the same) and with
                              its monsters swapped (only the formation's monster ids may change)
  make <fight> <monster>... <out.bin>
                              a copy of the fight with those monsters (names, "m014" or numbers)

The original files are read from the lab game's FFX_Data.vbf (--vbf). Only the standard library is used.

File layout (little-endian; from FFXDataParser's BattleFile, MIT, and checked on every fight by `check`):
  u32 n, then n u32 chunk offsets (0 = absent); a chunk runs to the next larger offset.
  chunk 0  the fight's ATEL script. In most fights its only workers are the generic ones (battle slots 0, 62 and
           63): the monsters bring their own AI from their own files (battle/mon/_mNNN/mNNN.bin).
  chunk 1  which script worker plays which battle role
  chunk 2  the formation, 0x1C bytes: +0 voice lines, +1 and +2 flags, +3 under water, +4..+0xB zero, then 8 u16
           monster ids at +0xC (0x1000 | monster number; 0xFFFF = empty)
  chunk 3  places, per area (0x60 bytes each): +1 area count, +4 party places, +5 aeon places, +6 monster places,
           +0x20 offset of the monster places (16 bytes each: x, y, z, w). A formation can have at most as many
           monsters as each area has monster places.
  chunk 4+ text and fonts
btl.bin: two chunks: 0x0E-byte field records (u16 id, u16 offset of its data in chunk 1, u16, 6-byte name, u16),
then the data: byte formation count, byte group count, then groups of (byte count, u16 battlefield, byte danger,
byte total weight, then (byte fight number, byte weight) each). A fight's id is (field id << 16) | fight number.
"""
from __future__ import annotations

import argparse
import json
import struct
import sys
from dataclasses import dataclass
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE.parent / "vbf"))
import vbf as vbf_mod  # noqa: E402  (tools/vbf/vbf.py)

DEFAULT_VBF = Path(r"F:\FFX_Lab\game\data\FFX_Data.vbf")
BTL_ROOT = "ffx_ps2/ffx/master/jppc/battle/btl/"
MON_ROOT = "ffx_ps2/ffx/master/jppc/battle/mon/"
TABLE = "ffx_ps2/ffx/master/jppc/battle/kernel/btl.bin"
NAMES = [f"ffx_ps2/ffx/master/new_uspc/battle/kernel/monster{i}.bin" for i in (1, 2, 3)]
FORMATION = 2
PLACES = 3
SLOTS = 8
MONSTER = 0x1000
EMPTY = 0xFFFF

_vbf: vbf_mod.Vbf | None = None
_vbf_path = DEFAULT_VBF
_by_path: dict[str, vbf_mod.Entry] = {}


def archive() -> vbf_mod.Vbf:
    global _vbf
    if _vbf is None:
        if not _vbf_path.exists():
            sys.exit(f"battles: no archive at {_vbf_path} (give --vbf)")
        _vbf = vbf_mod.Vbf(str(_vbf_path))
        _by_path.update({e.path: e for e in _vbf.entries})
    return _vbf


def exists(path: str) -> bool:
    archive()
    return path in _by_path


def read(path: str) -> bytes:
    v = archive()
    if path not in _by_path:
        raise ValueError(f"{path} is not in {_vbf_path}")
    return v.read(_by_path[path])


def fight_path(name: str) -> str:
    return f"{BTL_ROOT}{name}/{name}.bin"


def monster_path(n: int) -> str:
    return f"{MON_ROOT}_m{n:03d}/m{n:03d}.bin"


def fight_names() -> list[str]:
    archive()
    return sorted(p.split("/")[6] for p in _by_path if p.startswith(BTL_ROOT) and p.endswith(".bin"))


def chunk_spans(d: bytes) -> list[tuple[int, int]]:
    """(start, end) of each chunk; (0, 0) for an absent one."""
    n = struct.unpack_from("<I", d)[0]
    offs = struct.unpack_from(f"<{n}I", d, 4)
    ends = sorted({o for o in offs if 0 < o <= len(d)} | {len(d)})
    return [(o, min(e for e in ends if e > o)) if 0 < o < len(d) else (0, 0) for o in offs]


@dataclass
class Fight:
    name: str
    monsters: list[int]          # monster numbers (no 0x1000), in slot order, empty slots left out
    places: list[int]            # monster places per area
    at: int                      # file offset of the formation's monster ids

    @property
    def room(self) -> int:
        return min(self.places) if self.places else 0


def parse(name: str, d: bytes) -> Fight | None:
    sp = chunk_spans(d)
    if len(sp) <= PLACES or sp[FORMATION][1] - sp[FORMATION][0] < 0x1C:
        return None
    f0 = sp[FORMATION][0]
    ids = struct.unpack_from(f"<{SLOTS}H", d, f0 + 0xC)
    p0, p1 = sp[PLACES]
    areas = d[p0 + 1] if p1 > p0 else 0
    places = [d[p0 + 0x60 * i + 6] for i in range(areas)]
    return Fight(name, [m & 0xFFF for m in ids if m != EMPTY], places, f0 + 0xC)


# ---------------------------------------------------------------- monster names

def _text(b: bytes) -> str:
    """The game's text bytes in Latin letters (its table follows ASCII from the space at 0x3A; digits at 0x30)."""
    out = []
    for c in b:
        if c == 0:
            break
        if 0x30 <= c <= 0x39:
            out.append(chr(c))
        elif 0x3A <= c <= 0x49:
            out.append(chr(c - 0x1A))
        elif 0x50 <= c <= 0x69:
            out.append(chr(c - 0x50 + ord("A")))
        elif 0x6A <= c <= 0x6F:
            out.append("[\\]^_`"[c - 0x6A])
        elif 0x70 <= c <= 0x89:
            out.append(chr(c - 0x70 + ord("a")))
        else:
            out.append("?")
    return "".join(out)


_names: dict[int, str] | None = None


def monster_names() -> dict[int, str]:
    """Monster number -> English name, from the kernel's monster1..3.bin."""
    global _names
    if _names is None:
        _names = {}
        for p in NAMES:
            d = read(p)
            first, last, size, total, off = struct.unpack_from("<HHHHI", d, 8)
            strs = off + total
            for i in range(last - first + 1):
                no = struct.unpack_from("<H", d, off + i * size)[0]
                _names[first + i] = _text(d[strs + no:strs + no + 64])
    return _names


def monster_number(spec) -> int:
    """A monster from a number, "m014" or its English name (case ignored; must be unique)."""
    names = monster_names()
    if isinstance(spec, int):
        n = spec
    elif isinstance(spec, str) and spec.lower().startswith("m") and spec[1:].isdigit():
        n = int(spec[1:])
    elif isinstance(spec, str) and spec.isdigit():
        n = int(spec)
    else:
        hits = sorted(k for k, v in names.items() if v.lower() == str(spec).lower())
        if not hits:
            raise ValueError(f"no monster named {spec!r} (battles.py monsters lists them)")
        if len(hits) > 1:
            raise ValueError(f"{len(hits)} monsters are named {spec!r}: {', '.join(f'm{k:03d}' for k in hits)}; "
                             f"give one by number")
        n = hits[0]
    if n not in names:
        raise ValueError(f"no monster m{n:03d}")
    if not exists(monster_path(n)):
        raise ValueError(f"monster m{n:03d} ({names[n]}) has no file of its own")
    return n


def describe(nums: list[int]) -> str:
    names = monster_names()
    return ", ".join(f"{names.get(m, '?')} (m{m:03d})" for m in nums) or "no monsters"


# ---------------------------------------------------------------- building

def with_monsters(d: bytes, name: str, monsters: list) -> bytes:
    """The fight's file with another formation: up to 8 monsters, at most as many as each area has places for."""
    f = parse(name, d)
    if f is None:
        raise ValueError(f"fight {name} has no formation")
    nums = [monster_number(m) for m in monsters]
    if not 1 <= len(nums) <= SLOTS:
        raise ValueError(f"a formation has 1 to {SLOTS} monsters, not {len(nums)}")
    room = max(f.room, len(f.monsters))     # 11 scripted fights have more monsters than places (the script brings them)
    if len(nums) > room:
        raise ValueError(f"fight {name} has places for {room} monster{'s' * (room != 1)}, not {len(nums)}; "
                         f"start from a fight with more (\"from\"; battles.py list shows them)")
    out = bytearray(d)
    ids = [MONSTER | n for n in nums] + [EMPTY] * (SLOTS - len(nums))
    struct.pack_into(f"<{SLOTS}H", out, f.at, *ids)
    return bytes(out)


def build(spec: dict) -> dict[str, tuple[bytes, str]]:
    """A location's battles file -> {archive path: (file, note)}.
    {"battles": {"nagi00_00": {"monsters": ["Chimera", "m014"]}}}; "from": another fight's file to start from (its
    places and script). Only the game's own fight numbers can be used: the game finds a fight's file through its PS2
    CD tables (cdrom.mdg / cdrom.fnd), and a number they do not list loads another fight (docs/battles.md)."""
    out = {}
    for name, b in spec.get("battles", {}).items():
        src = b.get("from", name)
        if not exists(fight_path(src)):
            raise ValueError(f"battle {name}: no fight {src}")
        if not exists(fight_path(name)):
            raise ValueError(f"battle {name}: the game has no fight {name}, and a new number cannot be added yet (the "
                             f"game's CD tables do not list it); use one of the field's own (battles.py list)")
        check_loadable(name, f"battle {name}")
        d = with_monsters(read(fight_path(src)), src, b["monsters"])
        note = describe(parse(name, d).monsters) + (f" (from {src}'s file)" if src != name else "")
        out[fight_path(name)] = (d, note)
    return out


KEYS = {"monsters", "from", "note"}


def load(path: Path) -> dict:
    spec = json.loads(path.read_text(encoding="utf-8"))
    if not isinstance(spec.get("battles"), dict):
        raise ValueError("a battles file is {\"battles\": {\"<fight>\": {\"monsters\": [...]}}}")
    for name, b in spec["battles"].items():
        if not isinstance(b, dict) or not isinstance(b.get("monsters"), list):
            raise ValueError(f"battle {name}: needs \"monsters\": [...]")
        if set(b) - KEYS:
            raise ValueError(f"battle {name}: unknown keys {sorted(set(b) - KEYS)}")
    return spec


# ---------------------------------------------------------------- the encounter table

@dataclass
class Group:
    battlefield: int
    danger: int
    fights: list[tuple[int, int]]      # (fight number, weight byte as the file has it; ours: the weight)
    ours: bool = False
    total: int = 0                     # the file's total weight byte (the game's groups)


def table() -> dict[str, tuple[int, list[Group]]]:
    """btl.bin: field name -> (id, groups)."""
    d = _table_override or read(TABLE)
    (r0, r1), (c1, _) = chunk_spans(d)[:2]
    out = {}
    for r in range(r0, r1 - 0x0D, 0x0E):
        fid, off = struct.unpack_from("<HH", d, r)
        name = d[r + 6:r + 12].split(b"\0")[0].decode("ascii", "replace")
        if not name or name == "system":
            continue
        p = c1 + off
        gc = d[p + 1]
        p += 2
        groups = []
        for _ in range(gc):
            n, bf, danger = d[p], struct.unpack_from("<h", d, p + 1)[0], d[p + 3]
            groups.append(Group(bf, danger, [(d[p + 5 + 2 * k], d[p + 6 + 2 * k]) for k in range(n)], total=d[p + 4]))
            p += 5 + 2 * n
        out[name] = (fid, groups)
    return out


def listed(field: str) -> set[int] | None:
    """The fight numbers the game's encounter table lists for a field (None: the field is not in the table)."""
    tab = table()
    if field not in tab:
        return None
    return {n for g in tab[field][1] for n, _ in g.fights}


def check_loadable(name: str, where: str) -> None:
    """Only the fights the game's table lists for their field can be loaded: in game, fights nagi00_07 (no file) and
    nagi00_20 (a file the table does not list) both loaded nagi00_06 (docs/battles.md)."""
    field, _, num = name.rpartition("_")
    nums = listed(field)
    if nums is not None and int(num) not in nums:
        raise ValueError(f"{where}: the game cannot load {name}: its encounter table lists only "
                         f"{', '.join(f'{field}_{n:02d}' for n in sorted(nums))} for {field}, and another number "
                         f"loads one of those instead")


MAX_WEIGHT = 15
_table_override: bytes | None = None      # check_table reads a rebuilt table back through table()


def field_data(groups: list[Group], total_count: int) -> bytes:
    """A field's data in btl.bin. Each weight goes in both halves of its byte: the game's data has it in the low four
    bits, and the encounter code (FUN_00780d10) reads the high four (see docs/battles.md)."""
    out = bytearray([total_count, len(groups)])
    for g in groups:
        if not g.ours:                  # the game's group, byte for byte
            out += bytes([len(g.fights)]) + struct.pack("<h", g.battlefield) + bytes([g.danger, g.total])
            out += b"".join(bytes([n, w]) for n, w in g.fights)
            continue
        tot = sum(w for _, w in g.fights)
        if tot > 255:
            raise ValueError("a group's weights add up to at most 255")
        out += bytes([len(g.fights)]) + struct.pack("<h", g.battlefield) + bytes([g.danger, tot])
        for n, w in g.fights:
            out += bytes([n, w << 4 | w])
    return bytes(out)


def table_with(d: bytes, fields: dict[str, list[Group]]) -> bytes:
    """btl.bin with those fields' groups: their new data is added after the game's, and only their records' offsets
    change (u16 offsets from chunk 1's start)."""
    (r0, r1), (c1, c1_end) = chunk_spans(d)[:2]
    out = bytearray(d)
    done = set()
    for r in range(r0, r1 - 0x0D, 0x0E):
        name = d[r + 6:r + 12].split(b"\0")[0].decode("ascii", "replace")
        if name not in fields:
            continue
        off = struct.unpack_from("<H", d, r + 2)[0]
        groups = fields[name]
        count = len({n for g in groups for n, _ in g.fights})
        while len(out) % 2:
            out.append(0)
        new = len(out) - c1
        if new > 0xFFFF:
            raise ValueError("the encounter table is too large")
        out += field_data(groups, max(count, d[c1 + off]))
        struct.pack_into("<H", out, r + 2, new)
        done.add(name)
    if set(fields) - done:
        raise ValueError(f"the encounter table has no field {', '.join(sorted(set(fields) - done))}")
    struct.pack_into("<I", out, 4 + 4 * 2, len(out))     # the header's end
    return bytes(out)


ENC_KEYS = {"fights", "danger", "battlefield", "note"}


def encounters(spec: dict, own_fights: set[str]) -> tuple[bytes, list[str]]:
    """A location's encounters file -> (btl.bin, notes).
    {"fields": {"nagi00": {"0": {"fights": {"nagi00_00": 3, "nagi00_05": 1}, "danger": 50}}}}: the groups it names
    (by number: the floor's encounter zones) give their own fights with those weights (the rest 0; without "fights",
    the game's); "danger" (how soon a fight comes) and "battlefield" (a backdrop's name, "mihn00_a", or a number;
    tools/battle/backdrops.py) default to the group's own. A group's fights stay in their places, because the
    game loads a fight's file by its place in the table; "battles" gives them other monsters. own_fights is unused
    and kept for the caller."""
    tab = table()
    fields: dict[str, list[Group]] = {}
    notes = []
    for field, gs in spec.get("fields", {}).items():
        if field not in tab:
            raise ValueError(f"the encounter table has no field {field} (battles.py list)")
        groups = list(tab[field][1])
        for k, g in gs.items():
            if not str(k).isdigit() or not isinstance(g, dict):
                raise ValueError(f"{field}: groups are named by number (\"0\") and each is {{\"fights\": ...}}")
            if set(g) - ENC_KEYS:
                raise ValueError(f"{field} group {k}: unknown keys {sorted(set(g) - ENC_KEYS)}")
            i = int(k)
            if i >= len(groups):
                raise ValueError(f"{field} has {len(groups)} groups, not {i + 1}")
            # The game loads a fight's file by the entry's place in the field's table (the record's +4 plus the
            # entry's place counted over all groups), not by its number: so a group keeps its own fights in their
            # own places, and only their weights change (0 for those the location leaves out).
            own = [n for n, _ in groups[i].fights]
            weights = {}
            for name, w in g.get("fights", {}).items():
                f, _, num = name.rpartition("_")
                if f != field or not num.isdigit():
                    raise ValueError(f"{field} group {k}: {name} is not a fight of {field} ({field}_<nn>)")
                if int(num) not in own:
                    raise ValueError(f"{field} group {k} can only give its own fights "
                                     f"({', '.join(f'{field}_{n:02d}' for n in own)}): the game loads a group's "
                                     f"fights by their place in the table; give {name}'s monsters to one of those "
                                     f"in \"battles\"")
                if not isinstance(w, int) or not 0 <= w <= MAX_WEIGHT:
                    raise ValueError(f"{field} group {k}: {name}'s weight is 0 to {MAX_WEIGHT}")
                weights[int(num)] = w
            if "fights" in g and not any(weights.values()):
                raise ValueError(f"{field} group {k}: no fight has a weight")
            danger = g.get("danger", groups[i].danger)
            if not isinstance(danger, int) or not 0 <= danger <= 255:
                raise ValueError(f"{field} group {k}: danger is 0 to 255")
            try:
                import backdrops            # tools/battle/backdrops.py: a backdrop's name -> its battlefield number
                bf = backdrops.number(g.get("battlefield", groups[i].battlefield))
            except ValueError as e:
                raise ValueError(f"{field} group {k}: {e}") from None
            if bf >= backdrops.FIELD_LIMIT and backdrops.name(bf) is None:
                raise ValueError(f"{field} group {k}: battlefield 0x{bf:X} is no backdrop (backdrops.py list)")
            if bf >= backdrops.FIELD_LIMIT and not exists(backdrops.hd_model(backdrops.name(bf))):
                raise ValueError(f"{field} group {k}: {backdrops.name(bf)} has no HD model (backdrops.py list)")
            where = f", battlefield {backdrops.describe(bf)}" if bf != groups[i].battlefield else ""
            if "fights" in g:
                fights = [(n, weights.get(n, 0)) for n in own]
                groups[i] = Group(bf, danger, fights, ours=True)
                notes.append(f"{field} group {i}: " + ", ".join(f"{field}_{n:02d} x{w}" for n, w in fights if w)
                             + f" (the group's other fights x0), danger {danger}{where}")
            else:                           # the game's fights and weights, as they are
                old = groups[i]
                groups[i] = Group(bf, danger, old.fights, ours=False, total=old.total)
                notes.append(f"{field} group {i}: the game's fights, danger {danger}{where}")
        fields[field] = groups
    return table_with(read(TABLE), fields), notes


def load_encounters(path: Path) -> dict:
    spec = json.loads(path.read_text(encoding="utf-8"))
    if not isinstance(spec.get("fields"), dict):
        raise ValueError("an encounters file is {\"fields\": {\"<field>\": {\"<group>\": {\"fights\": {...}}}}}")
    return spec


# ---------------------------------------------------------------- commands

def cmd_list(a) -> None:
    for name in fight_names():
        if a.prefix and not name.startswith(a.prefix):
            continue
        f = parse(name, read(fight_path(name)))
        if f is None:
            print(f"{name}: no formation")
            continue
        print(f"{name}: {describe(f.monsters)}; places for {f.room}"
              + (f" (areas {f.places})" if len(set(f.places)) > 1 else ""))
    for field, (fid, groups) in table().items():
        if a.prefix and not field.startswith(a.prefix[:6]):
            continue
        for i, g in enumerate(groups):
            print(f"table {field} (id {fid:#x}) group {i}: battlefield {g.battlefield:#x}, danger {g.danger}: "
                  + ", ".join(f"{field}_{n:02d} x{w}" for n, w in g.fights))


def cmd_monsters(a) -> None:
    for n, s in sorted(monster_names().items()):
        if not a.text or a.text.lower() in s.lower():
            print(f"m{n:03d}  {s}" + ("" if exists(monster_path(n)) else "  (no file)"))


def cmd_check(a) -> None:
    names = fight_names()
    swapped = flagged = none = 0
    bad = []
    pool = [n for n in monster_names() if exists(monster_path(n))]
    for k, name in enumerate(names):
        d = read(fight_path(name))
        f = parse(name, d)
        if f is None or not f.monsters:
            none += 1
            continue
        if with_monsters(d, name, f.monsters) != d:
            ids = struct.unpack_from(f"<{SLOTS}H", d, f.at)
            if any(m != EMPTY and m & 0xF000 != MONSTER for m in ids) or EMPTY in ids[:len(f.monsters)]:
                flagged += 1      # flags in the ids, or gaps between monsters
            else:
                bad.append(f"{name}: not rebuilt as it was")
            continue
        n = max(1, min(f.room, SLOTS))
        mons = [pool[(k * 7 + i * 13) % len(pool)] for i in range(n)]
        out = with_monsters(d, name, mons)
        if len(out) != len(d) or parse(name, out).monsters != mons:
            bad.append(f"{name}: swapped formation not as asked")
        if any(d[i] != out[i] for i in range(len(d)) if not f.at <= i < f.at + 2 * SLOTS):
            bad.append(f"{name}: bytes outside the monster ids changed")
        swapped += 1
    print(f"{len(names)} fights: {swapped} rebuilt and swapped, {flagged} with flags or gaps in their ids (not "
          f"rebuilt the same), {none} with no monsters; {len(bad)} with problems")
    for b in bad[:20]:
        print(" ", b)
    print(check_table())


def check_table() -> str:
    """Every field's data rebuilt from its groups comes back byte for byte; an edited group reads back as written."""
    d = read(TABLE)
    (r0, r1), (c1, _) = chunk_spans(d)[:2]
    tab = table()
    bad = []
    for r in range(r0, r1 - 0x0D, 0x0E):
        name = d[r + 6:r + 12].split(b"\0")[0].decode("ascii", "replace")
        if name not in tab:
            continue
        off = struct.unpack_from("<H", d, r + 2)[0]
        data = field_data(tab[name][1], d[c1 + off])
        if d[c1 + off:c1 + off + len(data)] != data:
            bad.append(f"{name}: not rebuilt as it was")
    global _table_override
    edited = {f: [Group(g.battlefield, g.danger, [(n, (k + n) % 4) for n, _ in g.fights] or [(0, 1)], ours=True)
                  for k, g in enumerate(gs)] for f, (_, gs) in tab.items()}
    new = table_with(d, edited)
    _table_override = new
    try:
        back = table()
    finally:
        _table_override = None
    for f, gs in edited.items():
        got = back[f][1]
        if [(g.battlefield, g.danger, [(n, w & 15) for n, w in g.fights]) for g in got] != \
                [(g.battlefield, g.danger, g.fights) for g in gs] or any(w >> 4 != w & 15 for g in got for _, w in g.fights):
            bad.append(f"{f}: edited groups read back otherwise")
    a, b = bytearray(d), bytearray(new[:len(d)])
    for r in range(r0, r1 - 0x0D, 0x0E):            # the records' data offsets may change; nothing else of the game's
        a[r + 2:r + 4] = b[r + 2:r + 4] = b"\0\0"
    a[12:16] = b[12:16] = b"\0" * 4
    if a != b:
        bad.append("bytes of the game's table changed")
    return (f"encounter table: {len(tab)} fields rebuilt the same, and all edited at once; {len(bad)} with problems"
            + "".join(f"\n  {b}" for b in bad[:20]))


def cmd_make(a) -> None:
    d = with_monsters(read(fight_path(a.fight)), a.fight, a.monsters)
    Path(a.out).write_bytes(d)
    print(f"{a.out}: {a.fight} with {describe(parse(a.fight, d).monsters)}")


def main() -> None:
    global _vbf_path
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--vbf", type=Path, default=DEFAULT_VBF)
    sub = ap.add_subparsers(dest="cmd", required=True)
    p = sub.add_parser("list")
    p.add_argument("prefix", nargs="?", default="")
    p = sub.add_parser("monsters")
    p.add_argument("text", nargs="?", default="")
    sub.add_parser("check")
    p = sub.add_parser("make")
    p.add_argument("fight")
    p.add_argument("monsters", nargs="+")
    p.add_argument("out")
    a = ap.parse_args()
    _vbf_path = a.vbf
    try:
        {"list": cmd_list, "monsters": cmd_monsters, "check": cmd_check, "make": cmd_make}[a.cmd](a)
    except ValueError as e:
        sys.exit(f"battles: {e}")


if __name__ == "__main__":
    main()
