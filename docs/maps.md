# Mod locations

Status: built 2026-12-04, **every step of the test plan passed in game 2026-12-04/05** (results under "Test plan"). Plan workstream C, milestone C1 ("clone an existing map").
Code: [src/ffxo.core/maps.cs](../src/ffxo.core/maps.cs). Reverse-engineering notes: [docs/re/ffx-exe.md](re/ffx-exe.md),
"Rooms and events".

## The idea: a location is a variant hosted in a room

FFX knows its places as **rooms**, and a room id is also the id of the **event** (map script) loaded there. Instead of
adding room ids, a mod location borrows an existing room (its **host**) and has its **source** event's files loaded
when that room is set up. The mod remembers which location is active.

| Comes from the source event | Comes from the host room |
|---|---|
| The map script: people, exits, chests, triggers, cameras | The room id the game and the save see |
| Message text (loaded through the event's path) | Event-id checks in the exe (about 60 places), sound commands sent with the room id |
| Motions and the field (geometry, walkmesh) the script loads | The location name the game shows (save screen) |

Why not new room ids:
- **Event loading:** events are files at fixed slots of archive group 0xC (event id × 0x12), and the event-name table
  has 402 entries.
- **Scattered checks:** the current event id is read in about 60 places in the exe.
- **Saves:** a save made in a new room would not load in the game without the mod.

With a host room, saves stay ordinary saves of the host room. The mod's save block records the location, so loading
with the mod puts the player back in it. Loading without the mod puts them in the host room's own map.

## Writing one

`content/maps/<id>.json`:

```json
{
  "display": "Calm Lands (a copy)",
  "source": "nagi0000",
  "host": "nagi0000",
  "note": "..."
}
```

| Field | Meaning |
|---|---|
| `source` | Event (map script) whose files are loaded, e.g. `nagi0000` |
| `host` | Room the game believes it is in. Default: the source's own room |
| `display` | The place's name for the player |
| `note` | For people |

The id (the file name) is what quests, stages and cutscenes use as the map name while the player is there. Stages fall
back to the source's stage file (`content/stages/<source>.json`), so marks and cast work unless the location has its
own stage.

Rules (the game skips a location that breaks them, and `quest.py` reports it):
- the id must not look like an event name (`nagi0001`), since it would hide that map;
- `source` and `host` must be events, not other locations.

**Going there:**
- quests: an action `{ "warp": "<location or event name>", "entrance": 0 }`; the actions after it wait for the next scene;
- debugging: `warp <location or event name> [entrance]` in `fahrenheit/ffxo_quest.cmd`.

Entrances are the source event's own list (the place an exit of another map would bring the player). **Leaving:**
- the source script's exits lead where they always did, and the location ends;
- `warp` to the host's event name goes to the real host map.

A scene set up again in the same room (after a battle, for example) stays the location. A `warp` request that no scene
takes within 30 seconds (the game ignored the transition) is dropped, so a later ordinary visit to the host room stays
ordinary.

Moving between a host room and a location in it does not change the room id, so the mod treats every scene init as a
possible map change: quests see `leave` and `enter` for the location, and the cutscene camera and actor caches start
over.

Demo locations:
- `agency_copy`: the travel agency map as itself, to test the bookkeeping;
- `besaid_in_calm`: the `bsvr0000` event set up in the Calm Lands room, to test file substitution and see what comes
  from where. It is not yet confirmed in game that `bsvr0000` is Besaid village.

## How it works

- **The scene init.** "TK:Init Scene" (`FUN_0088e070`) gets the room id and calls `AtelEventSetUp(room)`
  (`FUN_00872ef0`).
- **Loading the event.** `AtelEventSetUp` reads the event file through `FUN_0088d2c0(0xC, event × 0x12)` and takes its
  path from `FUN_008ab7d0(0xC, slot)`. It cuts the event path (`na/nagi0000`) out of that path; the message files are
  then loaded by that path (`/ffx_ps2/ffx/master/new_<lang>pc/event/obj_ps3/<path>…`). Nothing else calls those two
  functions.
- **What the mod hooks.**
  - `AtelEventSetUp`: decides whether this scene is a location: one requested by `warp`, the one the loaded save was
    made in, or the current one when its room is set up again.
  - The two file functions: redirect the host's slot to the source's while the location is set up.
- **Transitions.** `AtelSetEventJump2(room, entrance, fade)` (`FUN_0086ff40`) starts the transition; the room is stored
  in the save struct by `FUN_0088ea60`.
- **Saves.** The save block value `map.variant` holds the location (a hash of its id). After a save loads, the next
  scene init of the host room becomes the location. If the game set the scene up just before the block was read (as
  the plain host room), the mod loads it again as the location a second later and puts the party leader back where
  the save had them.

## Test plan (needs the game)

1. **Load.** Deploy, load save 87 (`nagi0000`). Check the log for `Map agency_copy: nagi0000 (223) in room nagi0000
   (223)` and the same for `besaid_in_calm` (`bsvr0000`'s id).
2. **Identical copy.** `warp agency_copy`, then check:
   - the log shows `scene 223 set up as agency_copy`;
   - the map looks the same;
   - `quests` reports the map as `agency_copy`;
   - the lost_pendant quest does not react there (its map is `nagi0000`).
3. **Back to the original.** `warp nagi0000`: the log shows `scene 223 set up` and the quest works again.
4. **Substitution.** `warp besaid_in_calm`. Expected: Besaid's people, text and field around the player. Note what
   comes from the Calm Lands:
   - music and sound;
   - the location name in the menu;
   - random battles.
   It is also possible that the field is chosen by the room and the scene breaks.
5. **Battle.** In a location, fight a random battle: the scene after it must still be the location.
6. **Saving and loading.**
   - Save at a sphere in a location (or autosave by changing maps), return to the title, load: the player must be back
     in the location, where they saved. The log says which way it went: the scene set up as the location directly, or
     "loading it again as" followed by "party leader put back".
   - Load the same save with the mod disabled: the player must be in the host room (`nagi0000`).
7. **Leaving through an exit.** The source script's exits take the player out, and the log shows a plain `scene … set
   up`.

### Results, 2026-12-04 (save 87, lab game)

- **1, 2, 3, 4 pass.** Both locations resolve (`besaid_in_calm` = bsvr0000, event 17, in room 223). `warp
  agency_copy`, `warp besaid_in_calm` and `warp nagi0000` each give one "left map … / entered map …" pair naming the
  right places, though the room id stays 223 throughout. Besaid's village, people and NPC scripts run in room 223.
- **5 passes** (a boss fight, `fight plains_shade`, in `besaid_in_calm`): after the victory the player is back in
  Besaid. A battle does not set the scene up again.
- **6 (with the mod) passes.** The game **autosaves on every map change**, warps included, so the Autosave slot holds
  a save made in the location. Loading it logs `the save was made in agency_copy`, then `scene 223 set up as
  agency_copy`. PostLoadGame comes before the load's scene init, so the location is built directly at the saved
  position. The "loading it again" path (a teleport) was not needed.
- **6 (without the mod) passes** (2026-12-05). The besaid_in_calm autosave (Tidus at (-3.3, -18.6, 578.5) in
  Besaid's space) is listed as "Besaid Village": the save's place name comes from the script that ran. Loaded with an
  empty load order, it puts the player in the Calm Lands (nagi0000) at its entrance 0, on the floor. Tidus walks, the
  camera follows and random battles happen. The game appears to place the player by the saved entrance, not the saved
  coordinates (only entrance 0 was tried), so a location's position should not strand anyone in the host map.
- **7 passes** (2026-12-05). From `agency_copy`'s entrance 0, stepping Tidus back over the south exit (around z = -1910)
  ran the source script's exit: `scene 329 set up` (a plain scene, the location is over), then "left map 223
  (agency_copy) for 329" and "entered map 329 (mcfr1400)".
- **Known limit of the reload path:** putting the leader back with setPosition (0x0013) moves Tidus but leaves the
  camera where it was, even while he walks. That path only runs if a load ever sets the scene up before PostLoadGame;
  if it does, it needs a camera fix.

## Files of its own (C2, first part: the floor)

Status: built 2026-12-05, **every step of the test plan passed in game the same day** (results below). Code: [src/ffxo.core/map_files.cs](../src/ffxo.core/map_files.cs),
[tools/maps/vpa.py](../tools/maps/vpa.py). Format: [docs/re/ffx-exe.md](re/ffx-exe.md), "The floor in `mapout.vpa`".

A location can carry its own copies of game files in `content/maps/<id>/build/<archive path>`. While the location is
the current scene, the game gets those instead of the archive's. The first use is a new **floor** (walkmesh): the
source map's `mapout.vpa` with its floor section replaced.

**Making a floor:**
1. Export the source map's floor: `python tools/maps/vpa.py export nagi00 content/maps/<id>/floor.from_game.obj`.
   The OBJ is in game units, Y up. Each triangle's flags (collision group and the rest) are its material name,
   `f_XXXXXXXX`; keep them on the faces you keep, and give new faces one of them.
2. Edit it in Blender (import and export OBJ with "Y up", triangulated or not: faces are split into fans). Triangles
   connect where they share a vertex; split edges (T-junctions) are walls.
3. Name it in the location: `"walkmesh": "floor.obj"` (and `"map": "nagi00"` if the map is not the source event's own,
   `nagi0000` → `nagi00`).
4. `python tools/maps/location.py build <id>` writes `content/maps/<id>/build/ffx_ps2/.../mapout.vpa`, made from
   the game's own file (read from `FFX_Data.vbf`, `--vbf` to point elsewhere). Then deploy. (`build --all` builds
   every location that has files of its own.)

Files made from the game's (`build/` and `*.from_game.obj`) stay out of git; a released mod will need to build them
on the player's machine from their own game.

Limits: at most 65535 vertices and 65534 triangles; vertices within ±32767 / scale game units of the map's origin
(±2093 for nagi00). Other parts of `mapout.vpa` (sections 5, 14, 15) are kept as they are: what they hold is not known
yet, so a floor far from the original one may disagree with them.

**Test location `calm_raised`:** the Calm Lands travel agency map with the game's floor moved up 20 units
(`vpa.py export nagi00 content/maps/calm_raised/walkmesh.from_game.obj --raise 20`, then `location.py build
calm_raised`).

### Test plan (needs the game)

1. **Load.** Deploy; the log lists `Map calm_raised: nagi0000 (223) in room nagi0000 (223), …, own files:
   ffx_ps2/ffx/master/jppc/map/nagi/nagi00/bin/mapout.vpa`.
2. **Served.** From nagi0000 (save 87), `warp calm_raised`. The log shows `calm_raised serves its own …mapout.vpa`
   during the scene init. The quest command `files on` logs every other map file the game opens as well.
3. **Used.** Tidus and the other people walk about 20 units above the grass.
4. **Back.** `warp nagi0000`: the game's own floor again (the log shows the plain `game opens …mapout.vpa`).
5. **Save and load** in `calm_raised` (autosave): the raised floor comes back with the location.

### Results, 2026-12-05 (save 87, lab game)

- **1 passes.** The log lists `calm_raised` with its own `…/nagi00/bin/mapout.vpa`.
- **2 passes.** The game opens `mapout.vpa` three times during each scene init (after the mod has chosen the
  location), including on a warp within the same map, so the location's file is the one loaded. The title map's
  `mapout.vpa` is opened the same way.
- **3 passes.** Tidus appears and stands 20 units above the grass, his shadow on the real ground below him. The floor
  under him at entrance 0 is triangle 672 at y −101.7; the game's floor there is at −81.7. He walks on the raised
  floor (about 100 units forward, still on it), and 20 of 23 actors stand on the floor. This also settles the
  direction of y: it grows downwards. Exits and battles on the new floor were not tried.
- **4 passes.** `warp nagi0000` loads the game's own `mapout.vpa`, and Tidus stands on the grass at y −81.7.
- **5 passes.** The warp into `calm_raised` autosaved; after quitting and relaunching, loading that autosave logs
  `the save was made in calm_raised`, the location serves its floor again, and Tidus floats at y −101.7.

## Script of its own (C2, second part)

Status: built 2026-12-05, **every step of the test plan passed in game the same day** (results below). Code: [tools/maps/ebp.py](../tools/maps/ebp.py),
[tools/maps/location.py](../tools/maps/location.py); the mod serves the result like the floor. Format:
[docs/re/ffx-exe.md](re/ffx-exe.md), "Event scripts (`.ebp`)".

A location can rebuild workers of its source event's script (an event's script is a set of **workers**: the map's
director, each person, each trigger; each has numbered **functions**, such as its set-up and its talk handler).

**Editing a script:**
1. List the source event's code: `python tools/maps/ebp.py disasm nagi0000 content/maps/<id>/nagi0000.from_game.atel`
   (`--workers 12,20` for only some workers). `ebp.py info nagi0000` lists the workers, with the models they load.
2. Edit the listing. Workers left out of the file are kept as the game has them. Within a worker:
   - `function N` marks where function N starts; every function the worker had must still be there.
   - `jN:` is a jump target; jumps name it (`jmp j3`). New labels can have any name.
   - Constants are written as values (`pushf 1.5`, `pushi 100000`); the assembler finds or adds their slots.
   - Calls name their target (`callpopa setPosition`) or give its ID (`callpopa 0x0013`). `ebp.py calls <text>`
     searches the 1,183 names (from FFXDataParser).
3. Name it in the location: `"script": "nagi0000.from_game.atel"`, and run `python tools/maps/location.py build <id>`.
   The output is `content/maps/<id>/build/ffx_ps2/.../event/obj/na/nagi0000/nagi0000.ebp`.

A worker whose new code fits in its old place stays there; a longer one, and constant or jump tables that grow, go to
the end of the script chunk. Nothing else in the file moves, because some of the structures after the code hold
offsets whose layout is not known yet. Not possible yet: new workers, new variables, changed map entrances.

Like the floor, the listing and the build come from the game's file and stay out of git (`*.from_game.atel`,
`build/`). New content written from scratch (a worker of the mod's own) could be committed; a released mod will need a
way to apply its edits on the player's machine.

**Test location `calm_script`:** worker 12 of `nagi0000` (a person by the agency, model 8280, shown once the story
counter `v0` is at least 2400) placed at (−640, 35.57, −75), right by entrance 4 (the agency, (−652.7, 36.8, −62.1)),
instead of (−679.7, 35.57, −38.5). The edit also repeats a `setRotationYaw`, so the worker's code no longer fits and
moves to the end of the chunk, and the two new floats move the float table: the build is 9,376 bytes larger.

### Test plan (needs the game)

1. **Before.** Load save 87 (nagi0000), `warp nagi0000 4`, `where 12`: the person stands at about (−679.7, 35.6,
   −38.5). `files on` first: the log shows whether the game opens `…/event/obj/na/nagi0000/nagi0000.ebp` through the
   file hook at all.
2. **Served.** `warp calm_script 4`: the log shows `calm_script serves its own …nagi0000.ebp` during the scene init.
3. **Used.** `where 12`: about (−640.0, 35.6, −75.0), and on screen the person stands right by the party. The rest of
   the map works: people, talking, the save sphere, leaving.
4. **Back.** `warp nagi0000 4`: the person is back at their own place.

### Results, 2026-12-05 (save 87, lab game)

- **1 passes.** In `nagi0000` worker 12 (chr 8280) is the woman behind the agency counter, at (−679.7, 35.6, −38.5).
  The game opens `…/event/obj/na/nagi0000/nagi0000.ebp` three times during each scene init, through the file hook.
- **2 passes.** `warp calm_script 4` logs `calm_script serves its own …nagi0000.ebp` three times, then `scene 223 set
  up as calm_script`.
- **3 passes.** `where 12` gives (−640.0, 35.6, −75.0): she stands in front of the counter beside Tidus. So the
  worker's code moved to the end of the chunk runs, and the moved float table is read: the game does not use the
  header's code length to bound the code. The rest of the map runs: the man in green walks his route, and the save
  sphere (worker 68) opens its menu (Save, Board airship, Play blitzball) as in the plain map. `talk 12` opens nothing
  in either map (her shop is reached some other way), so her own talk was not tested.
- **4 passes.** Back in `nagi0000` she is behind the counter at (−679.7, 35.6, −38.5) again.

## Next (C2)

- **Blender entities.** People, chests, a save sphere and exits placed in Blender, written as workers of a location's
  script (needs new workers, and learning how the game's own workers do each of these).
- **Unused host rooms.** The exe still has unused developer rooms (`test01`…`test39`, `sample01`, `camtest0`) that
  could host locations without sharing a real map's room.
