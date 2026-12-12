# Battles (C4)

Plan milestone C4: new formations from existing monsters, then new battle backdrops. New monster types (models and
AI) are a separate, later effort.

## Formations of our own (C4, first part)

Status: built and **tried in game 2026-12-12: works** (results below). Code: tools/battle/battles.py, the location
build's `"battles"` (tools/maps/location.py), and the mod command `battle <field>:<n>` (src/ffxo.core/bosses.cs).

A location can change the game's fights while it is the current scene: its `"battles"` file names fights and the
monsters each should have. The build writes the location's own copy of each fight's file, and the mod serves it
like any other file of the location (docs/maps.md, "Files of its own"). Random battles there, and scripted ones,
then show our monsters. The game's own fights elsewhere are not touched.

```jsonc
// content/maps/calm_battles.json
{ "source": "nagi0000", "battles": "battles.json" }

// content/maps/calm_battles/battles.json
{
  "battles": {
    "nagi00_00": { "monsters": ["m009", "m028", "m016"], "note": "Dingo, Condor and Water Flan" },
    "nagi00_05": { "monsters": ["m193", "m193", "m193"] }
  }
}
```

- A monster is given by number (`"m014"` or `14`) or by its English name. Names that more than one monster has
  (the Monster Arena's copies, for example) must be given by number; the build says which.
- `python tools/battle/battles.py list nagi00` lists a field's fights with their monsters and how many places each has
  for monsters, and the encounter table's groups. `battles.py monsters [text]` lists the monsters.
- A formation has 1 to 8 monsters, and at most as many as the fight has places for (`places for 3`). For more,
  `"from": "<other fight>"` starts from another fight's file (its places and script) and puts it in the named fight's
  place.
- The fight's battlefield (backdrop) comes from the encounter table, not from the fight's file, so it stays.

### How a fight is stored

A fight is `ffx_ps2/ffx/master/jppc/battle/btl/<field>_<nn>/<field>_<nn>.bin` (863 fights in 93 fields). The layout
is from FFXDataParser's `BattleFile` (Karifean/FFXDataParser, MIT) and was checked on every fight:

| Chunk | Holds |
|---|---|
| 0 | The fight's ATEL script. Most fights have only the generic workers (battle slots 0, 62 and 63): monsters bring their own AI from their own files (`battle/mon/_mNNN/mNNN.bin`). |
| 1 | Which script worker plays which battle role |
| 2 | The formation, 0x1C bytes: +0 voice lines, +1 and +2 flags, +3 under water, then 8 u16 monster ids at +0xC (`0x1000 \| number`, `0xFFFF` empty) |
| 3 | Places per area (0x60-byte headers): +4 party, +5 aeon and +6 monster place counts, +0x20 offset of the monster places (16 bytes each) |
| 4+ | Text and fonts |

A new formation changes only the eight monster ids. Eleven scripted fights (Sin's spawn, Seymour Omnis, the
Zanarkand Sinscales, and others) have more monsters than places, because their scripts bring the rest in. The tool
allows a formation as many monsters as the fight already has, if that is more than its places.

The encounter table, `battle/kernel/btl.bin`, has two chunks: 0x0E-byte field records (u16 id, u16 offset of the
field's data in chunk 1, u16, 6-byte name, u16), then the data (byte formation count, byte group count, then groups
of byte count, u16 battlefield, byte danger, byte total weight, and a (fight number, weight) byte pair each). A fight's
id is `(field id << 16) | fight number` (nagi00 is 0x1A9). The Calm Lands group lists fights 1, 4, 5 and 6 with
weight 0, and they happen in the game anyway, so the meaning of those bytes is not settled. Changing the table (which
fights a location has, and how often) is not done yet.

**Monster names** come from `new_uspc/battle/kernel/monster1..3.bin` (kernel tables: +8 first index, +0xA last,
+0xC record size 0x80, +0xE table size, +0x10 table offset; the name's offset in the strings after the table is the
record's first u16). The game's text bytes follow ASCII from the space at 0x3A, with digits at 0x30 and letters at
0x50 (`A`) and 0x70 (`a`).

**Offline check** (`battles.py check`): every fight is rebuilt with its own monsters (the bytes come back the same)
and with other monsters (only the eight ids change). 851 fights pass; the other 12 have no monsters.

**Testing:** the mod command `battle <field>:<n>` (in `fahrenheit/ffxo_quest.cmd`) starts any fight from the field at
once, the way the game's scripted battles start. With a location current, its own copy of the fight is used.

### Results (2026-12-12, save 87, nothing of ours saved)

- `calm_battles`, `battle nagi00:0`: the mod served the location's `nagi00_00.bin`, and the fight showed Dingo,
  Condor and Water Flan on the Calm Lands battlefield (the game's is Skoll, Flame Flan and Mech Scouter). Won by
  attacking; back on the field afterwards.
- `battle nagi00:5`: three Bombs in place of the Malboro. Won; back on the field.
- Not seen yet: a random battle in the location (the command starts the same fight files).
- Testing note: Enter presses after a battle ends talk to whatever is in front of the leader. At entrance 4 that is
  the save sphere, and two stray presses made two new saves (88 and 89). Stop pressing on the end trigger.
