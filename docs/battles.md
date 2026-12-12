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
id is `(field id << 16) | fight number` (nagi00 is 0x1A9). For weights and changing the table, see "Encounter tables"
below.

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

## Encounter tables (C4, second part)

Status: built and **tried in game 2026-12-12: works** (results below). Code: tools/battle/battles.py
(`encounters`, `table_with`), the location build's `"encounters"`, src/ffxo.core/map_encounters.cs, and the mod
commands `encounter <group> [distance]` and `btltable <field>`.

A location can have its own encounter table: which fights each of its groups (the floor's encounter zones) gives,
how often, and how soon. The build writes a whole `btl.bin` with the named groups replaced. The game reads `btl.bin`
only once, when the battle system starts, so serving the file would do nothing. Instead, while the location is the
current scene, the mod points the three globals every lookup uses at the location's table, and points them back at
the game's afterwards.

```jsonc
// content/maps/calm_battles/encounters.json
{
  "fields": {
    "nagi00": {
      "0": { "fights": { "nagi00_00": 1, "nagi00_05": 1, "nagi00_06": 2 }, "danger": 50 }
    }
  }
}
```

- Groups are named by number. `"danger"` (how soon a fight comes) and `"battlefield"` default to the group's own.
  Groups not named stay as the game has them, byte for byte.
- **A group gives only its own fights, and they keep their places; only the weights change** (0 to 15; the fights not
  named get 0). The Calm Lands' plains (group 0) has 00 to 06, of which the game uses 00, 02 and 03.
  The game loads a fight's file by its place in the field's table, not by its number: in game, a 3-entry group of
  00, 05 and 06 picked "nagi00:6" (third place) and loaded the game's `nagi00_02` (Nebiros, Shred, Flame Flan),
  the field's third fight. So a group that is shorter, reordered or has other numbers loads the wrong files, and the
  build refuses those.
- **A location's `"battles"` gives those fights its own monsters**, so a group can still have any monsters, in up to as
  many fights as it has places. Adding places or fight numbers would mean changing how the game finds the files (the
  PS2 CD tables, `cdrom.mdg` and `cdrom.fnd`, Fahrenheit's `cd.cs` notes); not done. The build also refuses formations
  for numbers the table never lists (`nagi00_07`, `nagi00_20`): in game, `battle nagi00:7` and `battle nagi00:20`
  both loaded another fight's file.

### How the game picks a random fight

`FUN_00871bc0` (the field update) calls `FUN_00780d10(map id, group, distance walked)`. The map id (the word at +4 of
`FUN_00785240()`'s result) picks the table record with that id. The group is the encounter zone of the floor the leader
stands on. The walked distance adds up; past a threshold the group's danger sets the chance of a fight. Then a random
number modulo the group's total weight picks an entry: the weights add up in order, and each is **the high four bits**
of the entry's second byte (`shr eax, 4` at 0x780F23). The fight's name (in the log, and the encounter id) is the record's name plus
`_%02d` of the entry's first byte (`FUN_00781020`), but the file comes from the entry's place (above).

The file has the weights in the low four bits. In game, the live table had the Calm Lands' weights in both halves
(`0x22` where the file has `0x02`), while other fields kept only the low half. So the game copies a field's weights
into the high half while it is in use, and story scripts probably switch fights on and off that way. A location's
groups get each weight in both halves, so they work either way.

The table's globals (module offsets): 0xD2A9C4 the loaded file (freed on reset; never changed by the mod), 0xD2A9C8
the field records, 0xD2A9CC the field data, 0xD2A9D0 the record count. `FUN_0079d250` sets the last three from the
file when the battle system starts (`FUN_00781700`).

**Offline check** (`battles.py check`): every field's data is rebuilt from its groups byte for byte; then all 95
fields are edited at once and read back as written, with none of the game's other bytes changed.

**Testing:** `encounter <group> [distance]` runs the game's own random check as if the party had walked that far
(default 5000) in that group of the current map. Around the Calm Lands agency it needs encounter level 2 (`enc 2`;
put it back with `enc 1`). `btltable <field>` logs the live table's bytes for a field and whose table it is.

### Results (2026-12-12, save 87, nothing saved)

- In `calm_battles` the log says "uses its own encounter table", and `btltable nagi00` shows the location's group 0.
  After warping to the plain map: "the game's encounter table is back", with the game's bytes.
- `enc 2` then `encounter 0 50000`: the game's random check chose a fight from the location's table (`nagi00:7` from
  the first version's 1:3 table of 00 and 07), and the battle started.
- `battle nagi00:0` in the location still loads the location's own `nagi00_00` (Dingo, Condor, Water Flan).
- `battle nagi00:7` and `battle nagi00:20` loaded another fight's file (Coeurl and Mech Scouters, as `nagi00_06`).
- A 3-entry table (00, 05 and 06, all with our formations, weights 1:1:2): the random check picked "nagi00:6", and the
  battle had the game's `nagi00_02` monsters, with no sign in the log of the location's file being used. This is the
  place finding above. The build now keeps the group's 7 entries (weights 1, 0, 0, 0, 0, 1, 2).
- **That table, in game (entrance 0, away from the save sphere):** five random checks picked 06, 00, 06, 00 and 05,
  and each battle loaded the location's own file (the log's "serves its own nagi00_0N.bin"): Raldos and Bunyips
  (five monsters), Dingo, Condor and Water Flan, and three Bombs. None of the game's other Calm Lands fights came up.
  All won; back on the field each time; nothing saved.
- Testing note: the battle-end trigger can fire before the rewards screens or after the field is back, so an Enter
  press after it may reach the field. At entrance 4 that opens the save sphere: it made saves 88 to 91 and once opened
  its menu. Field set-up is not logged after a battle, so it cannot be the signal; look at the screen before each
  press after a battle, or test away from the sphere (`warp calm_battles 0`, a canyon on the plains, is clear).
