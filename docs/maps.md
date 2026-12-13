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
| `addition` | `true`: not a place of its own but additions to the source's game map (see "Additions to game maps") |
| `airship` | The location as an airship destination: `{"name", "entrance", "near", "listed"}` (see "Airship destinations") |
| `navmap` | `true` on the addition to `hiku2100` that puts the `airship` location in the NavMap (see "Airship destinations") |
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
offsets whose layout is not known yet. New workers: see "New workers" below. Not possible yet: new variables,
changed map entrances.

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

## New workers (C2, third part)

Status: built 2026-12-05; **the second design passed every step of the test plan in game the same day** (the first
crashed; results below). Code: [tools/maps/ebp.py](../tools/maps/ebp.py).

A listing can add workers: `worker new kind 1` starts one, written like any other worker. Kinds 1 (a person or an
object, the kind with a model) and 2 (an edge trigger, such as an exit; "Exits from Blender" below) can be added so
far. Worker kinds, from FFXDataParser and a survey of all 396 events:

| kind | what | functions |
|---|---|---|
| 0 | subroutine, reached by `jsr` | one |
| 1 | person or object (has a model) | 0 set-up, 1 idle/main, 2 talk, 3 scout, 4 ?, 5 touch (8 in all) |
| 2, 3 | the player's edge and zone triggers | 2 talk, 3 scout, 4 cross (map exits: `callpopa 0x0011`), 5 touch, 6 enter, 7 leave |
| 4 | scenario (a director; nagi0000's 21 kind-4 workers run its story scenes) | |
| 5, 6 | edge and zone triggers | 5: 2 cross; 6: 2 enter, 3 leave |

**Where new workers go.** In every event the workers come in kind groups: 1, 4, 2/3, 5/6, 0. The game relies on it:
it finds each worker's runtime structure by number from the group sizes (kind 1 0xB58 bytes, kind 4 0x558, 2/3
0x5B8, 5/6 0x2E8, subroutines 0x30), and some loops walk "the kind-1 workers" as numbers 0 up to their count
([docs/re/ffx-exe.md](re/ffx-exe.md), "Event scripts"). So a new person is numbered right after the last kind-1
worker, and each later group starts one place further on. To change as few numbers as possible, only the **first
worker of each later group moves, to the group's end**; the rest keep their numbers. In `nagi0000` with one new
person: the new person is 72, and 72 → 93 (the story scenario), 93 → 107 (a zone trigger), 107 → 149 (an edge
trigger), 149 → 150 (the shared set-up subroutine).

**Renumbering.** Every reference to a moved worker is rewritten: the header's main worker, `jsr` operands, and the
worker argument of `req` and its variants, `reqwait`, and calls whose parameter is a worker (getWorkerX,
waitForWorker, …; from FFXDataParser's call list) when its value is a constant. The assembler follows the stack
through straight-line code to find the instruction that produced each argument (stack effects from FFXDataParser's
`ScriptOpcode.java`). Over all 396 events it finds a producer for every worker argument: 152,403 constant numbers of
people (never moved), 27,093 "self" (−1), 21,306 constants naming a scenario, trigger or subroutine (rewritten when
moved), 26,227 results of getWorkerIndex (right by construction), and 8,677 computed at run time (`add`, variables).
Those are left as they are and the build reports how many (126 in `nagi0000`; the ones read there are position
queries on people, whose numbers do not change). Not covered: a worker number given to a call whose parameter
FFXDataParser does not mark as a worker.

The worker table (inline at 0x38) grows over the first worker headers, which move to the end of the chunk. A new
worker shares worker 0's variable, constant and shared-data tables and has no private data. Worker numbers in a
listing are always the game file's own; `location.py build` prints the new numbers and the renumbered workers.

Checks: the round trip is still byte-identical on all 396 events (11,574 workers). Adding two new people to every
event (one calling the event's last subroutine) builds and reads back: counts, the kind order, the new workers'
tables and code, and every other worker's code equal to the game's with only the renumbering applied; the result
lists and assembles back byte-identical: 396 of 396.

**Test location `calm_newnpc`:** [content/maps/calm_newnpc/new_person.atel](../content/maps/calm_newnpc/new_person.atel),
our own code (committed): one new person in `nagi0000`, model 8273 (the map's model for worker 11) at (−640, 35.57,
−75) beside entrance 4. Set-up as the map's people do it (the shared set-up subroutine, then model, place and
facing); idle halts; talking turns them to the player, shows string 247 of the map's text (worker 11's first line,
until new text is possible) and turns them back.

### Test plan (needs the game)

1. **Served.** `warp calm_newnpc 4`: the log shows `calm_newnpc serves its own …nagi0000.ebp`, then the scene set-up.
2. **Standing.** `where 72`: about (−640.0, 35.6, −75.0), chr 8273, and on screen a person stands by the party.
3. **Talking.** Walk up and press the action button: they turn to Tidus and say the line; after closing it they turn
   back and the player can move.
4. **The rest of the map.** `where 11` (the other chr 8273 person) and the man in green as usual; the save sphere
   (worker 68) opens its menu.
5. **Back.** `warp nagi0000 4`: no extra person; `where 72` is the scenario again (no actor).

### Results, 2026-12-05 (save 87, lab game)

- **First design: crashed.** With the new person numbered 149 (after the triggers, before the subroutine), the file
  was served and the person's set-up ran (setPosition at (−640, 35.57, −75), the facing, both interaction calls),
  then the game crashed during the scene set-up: an access violation in `FUN_008691d0` with worker 149 in hand. The
  decomp showed the by-number layout above: worker 149 had been given a trigger-sized structure. Hence the second
  design.
- **1 passes.** The log shows `calm_newnpc serves its own …nagi0000.ebp`, then `scene 223 set up as calm_newnpc`.
- **2 passes.** `where 72` gives chr 8273 at (−640.0, 36.6, −75.0): a man in an orange vest stands beside Tidus.
- **3 passes.** Walking into him stops Tidus (he blocks the way). Facing him and pressing the action button: he turns
  to Tidus and says string 247 ("I have a message from Cid." and its following pages); after the last page he turns
  back and the minimap and control return. `talk 72` does the same.
- **4 passes.** Worker 11 stands at (−765.6, 35.7, −47.6) as in the plain map, the man in green walks his route, and
  `talk 68` opens the save sphere's menu (Save, Board airship, Play blitzball). The renumbered workers were checked
  in the build: the two triggers now call the scenario as 93. Their own triggers are story-gated (`v0` ≤ 2385 or
  < 2410), so they could not fire in this save.
- **5 passes.** Back in `nagi0000` there is no extra person and `where 72` has no actor (the scenario).

## Entities from Blender (C2, fourth part)

Status: built and tested in game 2026-12-05 (results below). Code: [tools/blender/ffxo_entities.py](../tools/blender/ffxo_entities.py),
[tools/maps/entities.py](../tools/maps/entities.py), [tools/maps/text.py](../tools/maps/text.py).

People are placed in Blender and become new workers of the location's script, saying lines of their own.

**Placing people:**
1. `blender -b -P tools/blender/ffxo_entities.py -- scene <id>` makes `content/maps/<id>/<id>.blend`: the map's
   floor ("ffxo floor"; the location's own floor OBJ if it has one), a wire marker for each of the source event's
   people at their set-up place ("ffxo reference", named `<worker> chr <model>`), and the entities ("ffxo entities";
   a starter person if there are none). Z is up, in game units: Blender (X, Y, Z) = game (x, −z, −y).
2. In Blender, move and turn the people (a marker's nose, local +Y, is where it faces), duplicate them (Shift+D), and
   set their custom properties: `ffxo_kind` = `person`, `ffxo_model` (a model one of the event's people uses:
   `python tools/maps/entities.py models nagi0000`), `ffxo_lines` (one message box per line of the text, in
   Fahrenheit's notation: `{LF}` new line, `{BREAK}` next page; start each with `{LF}` as the game's field lines do).
3. `blender -b content/maps/<id>/<id>.blend -P tools/blender/ffxo_entities.py -- export <id>` writes
   `content/maps/<id>/entities.json` (positions, yaw in the game's terms, model, lines). Name it in the location:
   `"entities": "entities.json"`, then `python tools/maps/location.py build <id>`.

The `.blend` holds the game's floor, so it stays out of git (`content/maps/*/*.blend`); `entities.json` is ours.

**What a person is** ([tools/maps/entities.py](../tools/maps/entities.py)): a new kind-1 worker written from our
own template, in the shape of the map's people. Its set-up runs the map's shared set-up subroutine, links its
character, places and turns it, loads the model with its motion group, and registers its turning motions; the model's
motion group, turning motions and set-up subroutine are read from the game's person who uses that model (at build
time, so nothing of the game's is stored). Idle: halt. Talk: player control off, turn to the player, each line in its
own message box, turn back, control on.

**New text** ([tools/maps/text.py](../tools/maps/text.py)): the HD game shows a map's lines from a file of their
own per language, beside the script: `ffx_ps2/ffx/master/new_uspc/event/obj_ps3/<xx>/<event>/<event>.bin` for
English (seen with the file trace, `files on`). The script's EV01 table holds a copy of the lines too (chunk 4,
`+0x14`), but the game does not show those: a line added only there leaves an empty, invisible message box that waits
for ever, with control off. A text file is an index of two identical 4-byte entries per line (u16 offset; 0x80 if
the line has page breaks; the number of choices), then the encoded lines. New lines are encoded by Fahrenheit's
`fhdedit` (run as a program, with the English macro dictionary from `FFX_Data.vbf`) and added after the game's: the
index grows by their entries and every old offset moves by that much; the game's lines are not re-encoded (fhdedit's
compile of the whole file is not byte-identical: it drops the 0x80 bytes). The build writes the location's own copy
of the English file, decodes it and checks that the old lines are unchanged and the new ones read as written.
`text.py list <event>` lists the lines with their numbers (as `displayFieldString` takes them).

At first only the English file got the new lines, and the game played in another language would have shown nothing
for a new line and waited (as above). Every language's file now gets them: see "Lines in every language" below.

Checks: the scene's reference people all stand on the floor (ray cast, within 0.1 unit), so the axes are right; a
person turned towards a point exports the yaw the game gives that direction (atan2).

**Test location `calm_people`:** [content/maps/calm_people/entities.json](../content/maps/calm_people/entities.json),
made with the steps above: a "merchant" (model 8280) at (−660, 39.0, −82) and a "traveller" (model 8273) at (−640,
36.6, −75), both facing entrance 4 (the agency). The build: new workers 72 (merchant) and 73 (traveller), new lines
361 (merchant) and 362–363 (traveller).

### Test plan (needs the game)

1. **Standing.** `warp calm_people 4`; `where 72`, `where 73`: about the positions above, chr 8280 and 8273; on
   screen both stand by the agency facing the party.
2. **Own lines.** Talk to each: the merchant says "Potions? Sorry, the counter's over there."; the traveller says
   the two-page welcome, then "I was put here from Blender, you know.", turning to Tidus and back.
3. **The map's own text.** `talk 11`: worker 11's line is still the game's (the old lines were not disturbed).
4. **The rest of the map** as before: the save sphere (`talk 68`) and the man in green.

### Results, 2026-12-05 (save 87, lab game)

- **First try: no text.** Both people stood where they were placed and `talk 72` ran the merchant's talk up to
  `displayFieldString(0, 361)`, but no message box showed and the game waited with control off. The file trace showed
  the game reads the lines from `new_uspc/…/nagi0000.bin`, not the script's chunk 4, where the build had put them.
  The build now adds them to the English file instead (above).
- **1 passes.** `where 72`: chr 8280 at (−660.0, 39.0, −82.0); `where 73`: chr 8273 at (−640.0, 36.6, −75.0). On
  screen a woman in blue stands in front of Tidus and a man in an orange vest beside him, neither there in the plain
  map.
- **2 passes.** The log shows `calm_people serves its own …new_uspc/event/obj_ps3/na/nagi0000/nagi0000.bin`. `talk 72`:
  "Potions? Sorry, the counter's over there." `talk 73`: "Welcome to the Calm Lands, traveller.", "Mind the fiends
  past the agency." (the `{BREAK}` page), then "I was put here from Blender, you know."; after each, the minimap and
  control return.
- **3 passes.** `talk 11` shows the game's own line ("When Sin fell on Bevelle, …").
- **4 passes.** The action button by the save sphere opens its menu (Save, Board airship, Play blitzball); the man in
  green walks his route. (Save was chosen by a stray key press and backed out of; nothing was saved.)
- **Rebuilding while the game runs.** After the build first added the English file, `maps` and warps back into
  `calm_people` still left the game reading its own `.bin`; after a restart the location's copy was served. Not
  explained yet; restart the game after a build adds a new file to a location.

## Exits from Blender (C2, fifth part)

Status: built and tested in game 2026-12-05 (results below). Code: [tools/maps/ebp.py](../tools/maps/ebp.py) (new workers of
any group), [tools/maps/entities.py](../tools/maps/entities.py) (kind `exit`),
[tools/blender/ffxo_entities.py](../tools/blender/ffxo_entities.py) (gates, the map's exits and entrances).

**The game's exits.** A map exit is a kind-2 worker, an edge trigger. Its set-up (function 0) places a line with
`setCollisionEdgePosition(x1, y1, z1, x2, y2, z2)` (on the floor), then `setCollisionEdgeLength(10, 10)` and
`0x007f(1)`; crossing it runs function 4, which sets a fade (`setRoomFadeoutTime(15)`, `setRoomFadeoutMode(0)`) and
calls `0x0011(room, entrance)`. Some exits first ask worker 0 (the party leader) to walk out (`req` function 23–25)
and wait; `nagi0000` worker 101 does not, and ours are shaped like it. The room is the target event's id
(`ffx_ps2/ffx/proj/event/header/eventid.bin`, read by `ebp.event_ids()`); the entrance is an index into the target
script's entrance table (header `+0x04`..`+0x08`, 0x20 bytes each: u32, u16, u16, then yaw, x, y, z;
`ebp.entrances()`; `python tools/maps/entities.py entrances nagi0100` lists them).

**New workers of any group.** A new worker goes after the last worker of its own group (1, 4, 2/3, 5/6, 0); each
later group starts as many places further on as were added before it, and only the workers whose places are taken
move to their group's end (as for people). The header's count for the group grows with it: `+0x14` kinds 2/3,
`+0x16` kind 4, `+0x1C` kinds 5/6, and `+0x36` (every worker but the subroutines; the kind-1 count is that less the
three others). All 396 events' headers agree with their workers, and the build checks the written ones do. Adding an
exit to `nagi0000`: it becomes worker 107 (the end of the 2/3 group); the first 5/6 worker (107) moves to 149 and the
subroutine to 150.

**Placing exits.** In the scene `ffxo_entities.py scene` makes, "ffxo reference" now also shows the map's own exits
as wire gates (`<worker> exit to <event> <entrance>`) and its entrances as arrows (`entrance <n>`, pointing the way
the player faces on arriving). An exit entity is a gate (a vertical quad) in "ffxo entities" with `ffxo_kind` =
`exit`, `ffxo_target` (an event name) and `ffxo_entrance`; the line between its vertices 0 and 1 (its bottom, in
world space) is the edge. `export` writes `{"kind": "exit", "name", "from", "to", "target", "entrance"}`; the build
checks the target exists and has that entrance.

Checks: `ebp.py roundtrip` still byte-identical on all 396 events; adding two people and two exits to every event
builds, reads back with the counts and kinds as intended, and lists and assembles back identically (396/396); the
Blender scene made from `calm_people`'s entities exports the same `entities.json`.

**Test location `calm_people`** gets an exit, placed in Blender with a ray cast onto the floor: "to central", a gate
from (−614.2, 35.1, −89.9) to (−638.6, 41.1, −107.4), 45 units behind entrance 4 (past the two people, towards the
plain), leading to `nagi0100` (Calm Lands, the central part; room 279) entrance 0. The build: new workers 72, 73
(the people) and 109 (the exit); 72→93, 73→94, 93→107, 94→108, 107→149, 108→150, 109→151, 149→152.

### Test plan (needs the game)

1. **Still standing.** `warp calm_people 4`, `enc 0` (no random battles while walking); `where 72`, `where 73` as
   before; `talk 73` still says the traveller's lines.
2. **Crossing.** Put Tidus just short of the gate (`atel 0013 0 <x y z>`) and walk him over it: the screen fades,
   the log shows a plain `scene 279 set up` (the location is over), and the party stands in the Calm Lands' central
   part at its entrance 0, (61.0, 2.4, −345.0).
3. **The other way.** Back in `calm_people`, cross the gate from the far side: note whether it fires (the game's
   exits are only ever crossed outwards).
4. **The map's own exits** still lead where they did (the location's renumbered triggers).

### Results, 2026-12-05 (save 87, lab game)

- **1 passes.** `warp calm_people 4`: the location serves its script and English text; `where 72`: chr 8280 at
  (−660.0, 39.0, −82.0), `where 73`: chr 8273 at (−640.0, 36.6, −75.0), as before.
- **2 passes.** `atel 0013 0 -635.1 38.5 -86.5` put Tidus about 15 units short of the gate on the camp side; holding
  Down for 0.4 s walked him over it: the screen faded, the log shows `scene 279 set up` (plain: the location is over)
  and `left map 223 (calm_people) for 279`, and Tidus stands at (61.0, 2.4, −345.0), `nagi0100`'s entrance 0.
- **3: it fires both ways.** Back in `calm_people`, putting Tidus on the far side with `atel 0013` (a jump across the
  line) did not fire it; walking him back over it towards the camp did (`scene 279 set up` again). So an exit fires
  when the player walks over it in either direction, not when moved across it by a script.
- **4 passes.** `warp calm_people 1` (beside the game's exit to `nagi0700`, worker 99, not renumbered) and walking
  into the passage: `scene 307 set up`, `left map 223 (calm_people) for 307`.

## Save spheres from Blender (C2, sixth part)

Status: built and tried in game 2026-12-05 (results below, with a retest after the idle glow was left on the game's
sphere). Code: [tools/maps/entities.py](../tools/maps/entities.py) (kind
`save_sphere`), [tools/blender/ffxo_entities.py](../tools/blender/ffxo_entities.py).

**The game's save spheres.** A save sphere is a kind-1 worker with model 20481. 105 workers in 97 events; about 100
share one 1,193-line form, and the smallest (`bvyt0900` worker 20, 178 lines) shows the core:
- set-up (function 0): the map's shared set-up subroutine (`jsr`), `loadModel 20481`, `setThickness 6`,
  `setActorWeight -1`, `0x0060(0)`, the idle glow (`bindGfxToTarget(g, 0)`, `0x8002(g, 1)`; the effect number is the
  map's own), then `setPosition` (from a shared array the map fills, `v170` in `nagi0000`);
- talk (function 2): player control off, `0x016f(entrance)` (the entrance a save made here records), a sound, the
  activation glow, `req` worker 0's heal function (`nagi0000` worker 0 function 26: `fillPartyMemberHp`/`Mp` for
  every party member, then a motion), a first-time message (a bit of a map variable, `v2` bit 1 here), the map's own
  "save?" choice (`displayFieldChoice`, lines 332/333 in `nagi0000`), on "yes" a fade and
  `showModularMenu(0x40200000)` (the save menu), the glow off, worker 0's function 27, control on.
- `nagi0000`'s sphere has more: a story check after its set-up swaps its talk (`reqchg`) for variants with the airship
  and blitzball (functions 6–10); the plain one is still function 2.

**A new save sphere** is made at build time from the source event's own (the first kind-1 worker with model 20481
whose function 2 opens the save menu; nothing of the game's is stored): its function 0 up to the arguments of
`setPosition`, then our place and `enableFieldInteraction` 0 and 1; its function 2 as it is, but recording our
entrance (the entity's `entrance`, else the one nearest the sphere); functions 3–7 empty. Its `deactivate`/`activate`
of worker 80 are renumbered by the build like any constant worker argument. `python tools/maps/entities.py sphere
<event>` prints the listing for that event; it works for the 96 events whose sphere it reads (in the archive, with
the plain talk), and each builds, with and without the glow.

**One glow per map.** A map's effects are a list the field loads (`FUN_0072a7f0`, list at `0xD2C258`: a count at +4,
then 0x50-byte emitters from +0x20, each with a 16-bit effect number at +0x44). `bindGfxToTarget(g, target)` (call
group 8, handler `0x91B070` → `FUN_00862800` → `FUN_0072A530`) marks the first emitter numbered `g` as following the
caller's model; there is one such emitter per effect, so an effect follows one actor, the last to bind it. In game, our
sphere bound the idle glow (effect 1 in `nagi0000`) after the game's sphere did, and the game's sphere lost its glow.
Every save sphere starts its glow the same way (`bindGfxToTarget(g, 0)`, `0x8002(g, 1)`; `g` is 1 in 83 of the 96
events, else 2, 3, 7, 11, 15, 20, 61, 90 or 104). So a new sphere leaves those two calls out and has no idle glow,
unless the entity says `"glow": true` (for a location that hides the game's sphere: the new one takes the glow). The
flash when a sphere is used (`unbindGfx`, `bindGfxToTarget`, `0x8002` in the talk) is bound by each sphere as it is
used, so both have it. The glow is also the sphere's orb: model 20481 is only the ring and the base, so a sphere
without the glow is an empty pedestal (the retest below). A second glow needs a new emitter in the map's effect list: `"glow": "own"` (below, "A second save
sphere orb").

In Blender: an octahedron in "ffxo entities" with `ffxo_kind` = `save_sphere`, `ffxo_entrance` (−1: the nearest) and
`ffxo_glow` (1: take the glow).

**Test location `calm_people`** gets a save sphere at (−654.3, 40.1, −94.1), placed in Blender 25 units behind entrance
4 and 20 to the side (the floor found by a ray cast), recording entrance 4. Entities are numbered in name order, so
the workers are now 72 (merchant), 73 (the sphere), 74 (traveller) and 110 (the exit).

### Test plan (needs the game)

1. **Standing.** `warp calm_people 4`: `where 73` (chr of model 20481) at the place above; it glows; the game's own
   sphere (worker 68) still stands by the agency and glows (with the change after the results: ours does not).
2. **Saving.** Walk up to it and press the action button (or `talk 73`): the party is healed, the "save?" choice
   shows, "yes" opens the save menu. Back out of the menu without saving (the user's numbered saves stay as they are).
3. **The game's sphere** (`talk 68`) still opens its own menu; the traveller (`talk 74`) and the exit still work.

### Results, 2026-12-05 (save 87, lab game)

- **1: stands, but takes the glow.** `warp calm_people 4`: `where 73` gives a chr of model 20481 at
  (−654.3, 40.1, −94.1); it stands on the floor and glows. The game's sphere (worker 68) stands but has **lost its
  glow** (see "One glow per map" above).
- **2 passes.** `talk 73`: the "Save / Cancel" choice shows; "Save" opens the save menu (the save area list); Esc backs
  out to the field with control. Nothing was saved.
- **3 passes.** `talk 68` opens the game's own menu (Save / Board airship / Play blitzball / Cancel; cancelled), and
  the traveller (`talk 74`) says his lines.

Retest with the glow left on the game's sphere (same day, same save):
- The game's sphere has its glowing orb again. Ours (worker 73, same place) shows only the ring and the base: **the
  orb is the glow**, so a new sphere in a map that keeps the game's sphere looks like an empty pedestal.
- `talk 73`: "Save / Cancel", Cancel: back to the field with control; the game's orb still glows after ours was used.
- `talk 68`: the game's menu (Save / Board airship / Play blitzball / Cancel), Cancel: back to the field.
- So one map has one working orb. A second needs a second emitter in the map's effect list (not yet known), or the
  location hides the game's sphere and the new one takes the glow (`"glow": true`, the first test's case).

## Chests from Blender (C2, seventh part)

Status: built and tried in game 2026-12-05 (results below). Code: [tools/maps/entities.py](../tools/maps/entities.py) (kind
`chest`), [tools/maps/location.py](../tools/maps/location.py) (`build/chests.json`),
[src/ffxo.core/map_chests.cs](../src/ffxo.core/map_chests.cs) (the contents and the flag), [map_calls.cs](../src/ffxo.core/map_calls.cs) (the mod's call group),
[tools/blender/ffxo_entities.py](../tools/blender/ffxo_entities.py).

**The game's chests.** A chest is a kind-1 worker with model 20482 (251 workers in 107 events). `nagi0000` worker 59:
- set-up (function 0): the shared subroutine, the model, `setPosition`, `setRotationYaw`; then if its "opened" flag is
  set (`v21[0] & 1`), the open pose (`setMotionMoves`) and its talk swapped (`reqchg` to function 6, an empty one).
  Function 8 (the model loaded again) does the same test.
- talk (function 2): control off, `0x015e(1)`, `req` worker 0's open-chest function, the lid's motion, a sound,
  `obtainTreasure(1, 115)`, worker 0's after-function, the swap, the flag set (`v21[0] |= 1`), control on. Two
  branches on another variable (`v18`), one per opening motion; each gives the treasure and sets the flag.
- The flag is a bit of a **map save variable** (`v21`: save u8 at 0x95; `bsil0300`: `v1` bit 8). The script's "save"
  variables start at `SaveData` +0x1EC (story progress: script 0xA00, Fahrenheit's `SaveData.story_progress` 0xBEC,
  used by 310 events). The script variables of all events cover save 0x0–0x19FF with gaps, but the gaps lie in parts
  of `SaveData` that Fahrenheit does not describe, so a borrowed bit could be the exe's own data.
- `obtainTreasure(window, n)` (Std 0x015B; init `0x85A8A0`) calls `MsFieldItemGet(n)` (`0x798FD0`), which decodes entry
  n of the loaded treasure table (`battle/kernel/takara.bin`, 498 entries; the loaded file at `[0x1135FF4]`) into a
  struct at `0x2310EA0` (gil +0xCC, item +0xD0 flag / +0xD4 id / +0xE4 count, key item +0xD1 / +0xEC, equipment
  +0xD2 / +0xEE); `obtainTreasure` then adds it and shows the game's "Obtained …" message. An entry is 4 bytes: type,
  amount, u16 id. Type 2: an item (amount = count; entry 1 is 2 Potions, `02 02 00 20`); 5: equipment (id indexes a
  second table); 0x0A: a key item; any other: gil, amount × 100 (entry 115, `nagi0000`'s chest: 10,000 gil).

**A new chest** keeps its flag in the mod's own save block instead (`ModSave`, `chest.<location>.<name>`): nothing of
the game's save memory is borrowed, a save made with chests still loads without the mod, and a chest stays opened as
long as its name stays the same (renaming makes it closed again).
- **The mod's call group.** Call targets are `0xGIII` (group, index); FUN_00877880(group, table) fills the 16-group
  table at VA 0x1328558, and the game leaves groups 2, 3, 0xA, 0xE and 0xF on a default table. No game script calls
  them (all 396 events). The mod registers group **0xF** (its own table, 0x1000 entries; it hooks FUN_00877880 so a
  re-registration keeps it): **call 0xF000(K)** returns 1 if chest K of the current location was opened. An entry is
  init, exec, float-return, int-return (Fahrenheit `AtelCallTarget`); ours has only the int return (as most of the
  game's simple calls), which pops its argument from the `AtelStack`.
- **The worker** is the source event's own chest, made at build time (`entities.py chest <event>` prints it): the
  whole worker, with the flag's tests replaced by `pushii K; call 0xF000` and its sets removed (each is
  stack-neutral), `obtainTreasure`'s number replaced by **0x7000 + K**, and our place and facing. Other tests (`v18`)
  stay. It asks for the source worker's private data (16 zero bytes in `nagi0000`): its `reqchg` reads a private
  variable (`v358`), so `ebp.py` now gives a new worker private data when its header says `worker new kind 1 private 16`.
- **The contents.** `location.py` writes `build/chests.json` (number, name, the contents as a treasure entry). When
  `MsFieldItemGet` is asked for 0x7000 + K in a location that has chest K, the mod's treasure hook puts the chest's
  entry in place of entry 0 of the loaded table, lets the game decode entry 0, puts entry 0 back and sets the flag. So
  the game's own message, inventory and sound code run for our contents.
- **Which events.** A chest is made from the event's first chest of the plain shape: the flag one bit of one variable,
  only tested and set, tested in its set-up; placed and turned with plain numbers. 45 of the 107 events with chests
  have one; in the others the first chest is placed or turned from variables (31), keeps its flag another way (29:
  set in several bits or none, or not tested in its set-up), gives several treasures (1) or other (1). Each of the
  45 builds with a new chest. (Now 101 events: see "Chests in more maps, and equipment".)

In Blender: a box with a nose (its front) in "ffxo entities" with `ffxo_kind` = `chest` and `ffxo_contents` =
`item 0x2000 2`, `gil 1000` or `key_item 0xA000`.

**Test location `calm_people`** gets a chest placed in Blender 10 units behind entrance 4 and 25 to the side (the
floor found by a ray cast), at (−626.5, 35.7, −55.7), its front towards the entrance, with 2 Potions. Entities are
numbered in name order: 72 (the chest), 73 (merchant), 74 (save sphere), 75 (traveller), 111 (the exit).

### Test plan (needs the game)

1. **Standing, closed.** `warp calm_people 4`: `where 72` (chr of model 20482) at the place above, closed; the log
   says `chest 0 (chest) of calm_people: not opened` (the mod's call answered).
2. **Opening.** Note the Potion count; walk up and press the action button (or `talk 72`): the lid opens, "Obtained
   Potion x2" (the game's message), the count is 2 higher; the log says `chest 0 (chest) of calm_people opened`.
3. **Stays open.** Leave and come back (`warp calm_people 4` again): the chest stands open, and talking to it gives
   nothing. The game's chest flag (`v21` bit 1, the Calm Lands chest) is unchanged.
(Saving is not part of the test: the flag is a `ModSave` value, and the mod's save block is written and read with
each game save, milestone B1.)

### Results, 2026-12-05 (save 87, lab game)

- **1 passes.** `warp calm_people 4`: the location serves its script, text and `chests.json`; `where 72` gives a chr
  of model 20482 at (−626.5, 35.7, −55.7), standing closed by the rope; the log says `chest 0 (chest) of
  calm_people: not opened`, so the game ran the mod's call 0xF000 from the chest's set-up.
- **2 passes.** `talk 72`: the lid opens with the game's motion and sound, the game's message "Obtained Potion x2!"
  shows; the log says `chest 0 (chest) of calm_people opened: item 0x2000 x2`, then `opened treasure 28672` and
  `gained item 0x2000 x2` (the inventory watcher). After the message, control comes back and the chest stands open.
- **3 passes.** `warp calm_people 4` again: `chest 0 (chest) of calm_people: opened`, the chest stands open, and
  `talk 72` gives nothing (no message, no item; control stays). The new chest's script has no reads or writes of the
  game's chest flag (`v21`), so the Calm Lands chest is untouched.
- Nothing was saved; the user's saves are as they were.

## Exits into mod locations (C2, eighth part)

Status: built and tried in game 2026-12-05, all three cases work (results below). Code: [tools/maps/entities.py](../tools/maps/entities.py) (`exit_`,
`exit_target`, `location_key`), [src/ffxo.core/map_calls.cs](../src/ffxo.core/map_calls.cs) (call 0xF001).

**The problem.** An exit calls `0x0011(room, entrance)`, and a location is hosted in an existing room: the game only
knows rooms. Which location a room is set up as is the mod's choice at the scene init (`Maps.h_setup`): a location
asked for by `warp` or by loading a save made there, else the current location again if the same room is set up again
(after a battle), else the plain room. So an exit could not lead into a location, and an exit from a location to its
own host room (`calm_people` → `nagi0000`, both room 223) would have kept the location.

**An exit now tells the mod where it leads** before it jumps: its fade-out function starts with
`pushi key; callpopa 0xF001`, the mod's second call (group 0xF; the group moved to its own file,
[map_calls.cs](../src/ffxo.core/map_calls.cs)). `key` is the target location's `MapDef.key` (FNV-1a over its id, 31
bits, odd: the number the mod's save block already records the current location by; `entities.py` computes the same,
and `calm_people`'s, 794315809, matches the one in a save made there), or 0 for a game map. With a key the mod asks
for that location at the next scene init, as `warp` does; with 0 it asks for the plain room. Then `0x0011` goes to the
location's host room (its `host`, else its source's room) at one of the source event's entrances, which the build
checks. In `entities.json` (and as `ffxo_target` in Blender) an exit's `target` is an event name or a location id
(content/maps/<id>.json; a location cannot have an event's name).

**Test location `calm_people`** gets two more gates placed in Blender (on floor found by ray casts by entrance 4):
- "to besaid", behind entrance 4 to one side, from (−584.6, 34.6, −62.5) to (−600.9, 35.4, −74.2): into the location
  `besaid_in_calm` (Besaid village's files set up in the Calm Lands room 223, the same room), entrance 0;
- "to agency", ahead of it to the other side, from (−702.6, 35.7, −61.1) to (−718.9, 35.4, −72.8): into `nagi0000`
  entrance 4, the plain room behind `calm_people` itself.
Workers: 111 "to agency", 112 "to besaid", 113 "to central" (kind 2, in name order).

### Test plan (needs the game)

1. **Into a location.** `warp calm_people 4`, walk over "to besaid": the log says `an exit leads to besaid_in_calm`
   and `scene 223 set up as besaid_in_calm`; Besaid village shows, the party at its entrance 0.
2. **Into the plain host room.** `warp calm_people 4`, walk over "to agency": `an exit leads to a game map`, `scene 223
   set up` (plain); the agency without our people, chest and sphere.
3. **To another game map** still works: "to central" leads to `nagi0100` (`scene 279 set up`).

### Results (2026-12-05, save 87, nothing saved)

1. **Into a location: works.** Over "to besaid": `an exit leads to besaid_in_calm (room 223)`, `scene 223 set up as
   besaid_in_calm`; Besaid village in the Calm Lands room, the party at its entrance 0.
2. **Into the plain host room: works.** Over "to agency" (worker 111): `an exit leads to a game map`, `scene 223 set
   up` with no location; the party at `nagi0000` entrance 4, and the agency without the merchant, the traveller and the
   chest that `calm_people` adds (80 actor slots instead of 84). Before 0xF001 the mod would have kept `calm_people`
   here, since the same room was set up again.
3. **To another game map: works.** Over "to central": `an exit leads to a game map`, `scene 279 set up` (`nagi0100`).

**Testing note.** `um win drive "hold <vk> <ms>"` (the time is in milliseconds) can leave a movement key held in the
game when an exit fires during the hold: the key-up comes during the fade and the game misses it, so the party runs
on by itself through the next scene's exits. Clear it after each walk by tapping all four arrows
(`hold 0x25 40` … `hold 0x28 40`).

## Lines in every language (C2, ninth part)

Status: built and tried in game 2026-12-05 in French and Japanese (results below). Code: [tools/maps/text.py](../tools/maps/text.py) (`LANGS`,
`written`, `load_all`), [tools/maps/entities.py](../tools/maps/entities.py) (`lines_<lang>`, `lines_in`),
[tools/maps/location.py](../tools/maps/location.py), [tools/blender/ffxo_entities.py](../tools/blender/ffxo_entities.py)
(`ffxo_lines_<lang>`).

**The game's languages.** The archive has a text file per map in eight languages, `new_<xx>pc/event/obj_ps3/…`:
`us` English, `fr`, `de`, `it`, `sp` Spanish, `jp`, `kr`, `ch` (Chinese). The game plays the one in
`Documents\SQUARE ENIX\FINAL FANTASY X&X-2 HD Remaster\GameSetting.ini` (`Language=en`, `fr`, `de`, `it`, `es`,
`jp`, `kr`, `ch`; read at start-up). Of the 332 events with text files, 318 have all eight, and in each of those every
language has the same number of lines (only the credits differ), so a line's number means the same line in every
language, as the script needs.

**What the build does.** A person's `lines` are English; `lines_fr`, `lines_de`, `lines_it`, `lines_es`, `lines_ja`,
`lines_ko`, `lines_zh` (our codes; `ffxo_lines_<code>` in Blender) are the same message boxes in another language, as
many as `lines`. The build adds every person's lines to each language's file of the source event at the same numbers
(it checks the counts match), a language without lines of its own getting the English, so no box is ever empty. Each
file is decoded back and checked as before.

**Encoding, per language** (fhdedit with `-l <language>`):
- fhdedit's compile reads a macro dictionary but does not use it to encode, and it cannot read the French, German,
  Italian or Spanish ones (`e0 ('1396') must be equal to '1401'`: an index whose two entries differ). Every language
  is compiled with the English one.
- The Japanese, Korean and Chinese fonts have Latin letters only in their fullwidth forms (U+FF01–FF5E, space
  U+3000). `text.written` widens ASCII outside the text ops, as Fahrenheit's `IMPLICIT_CJK_EXTENSION` does (its
  fhdedit does not use that flag). The fonts lack some fullwidth forms: `"` becomes `”` (U+201D) and, in Japanese
  and Chinese, `'` becomes `’` (U+2019); still missing in all three: `` # $ < > @ [ \ ] ^ ` | `` (and `_` in
  Chinese).
- A character a font lacks makes fhdedit stop, and then crash in its logger (it looks for `bin\mods\loadorder`). The
  tool then finds the character (halving the line's characters) and names it: `Japanese: the game's font has no '['
  (nor its fullwidth form '［')`.
- Checked offline: an English line and a line of its own encode and decode back in all eight languages (French,
  German, Italian and Spanish accents; Japanese, Korean and Chinese text).

**Test location `calm_people`:** the merchant now has `lines_fr` ("Des potions ? Désolé, le comptoir est là-bas.") and
`lines_ja` ("ポーション？　ごめん、カウンターはあっちだよ。"); the traveller has English only. The build writes eight text files
with lines 361–363: the merchant's own in French and Japanese, English in the rest. Workers: 72 the chest, 73 the
merchant, 74 the save sphere, 75 the traveller (kind 1, in the order of `entities.json`).

### Test plan (needs the game)

Set `Language=fr` in GameSetting.ini (and back to `en` after), start, load save 87, `warp calm_people 4`:
1. **Own lines.** `talk 73`: the merchant says the French line.
2. **English in their place.** `talk 75`: the traveller's two English boxes, in the French game.
3. **The game's lines** are still French: `talk 11`.

Then `Language=jp`: the merchant's Japanese line; the traveller's lines in fullwidth Latin letters.

### Results (2026-12-05, save 87, nothing saved; GameSetting.ini put back as it was)

- **French: all pass.** The log shows `calm_people serves its own …/new_frpc/event/obj_ps3/na/nagi0000/nagi0000.bin`.
  `talk 73`: "Des potions ? Désolé, le comptoir est là-bas." (accents right). `talk 75`: "Welcome to the Calm Lands,
  traveller.", "Mind the fiends past the agency.", "I was put here from Blender, you know.", control back after.
  `talk 11`: the game's own French line ("Quand Sin est tombé sur Bevelle, …"). The chest (`talk 72`, by mistake)
  gave "Gagné : Potion x 2", the game's own French message.
- **Japanese: all pass.** `…/new_jppc/…/nagi0000.bin` served. `talk 73`: "ポーション？　ごめん、カウンターはあっちだよ。".
  `talk 75`: the three English boxes; the HD font draws the fullwidth letters at about the width of ordinary ones, so
  they read as plain English and fit the box.

## Chests in more maps, and equipment (C2, tenth part)

Status: built 2026-12-06; tried in game 2026-12-06: works (contents, equipment, the opened flag), except that the lid
of the chest in `ruins_chest` (`bsil0300`) does not move (open finding, see Results). Code: [tools/maps/entities.py](../tools/maps/entities.py) (`_own`,
`_template`, `_template_text`, `piece`), [src/ffxo.core/map_chests.cs](../src/ffxo.core/map_chests.cs),
[tools/blender/ffxo_entities.py](../tools/blender/ffxo_entities.py).

**More maps.** A new chest could be made only in the 45 events with a chest of the plain shape. Now **101 of the 107**
can have one (each checked: the event builds with a new chest), two ways:
- **The map's own chest, changed** (`_own`; 85 events, from 45): besides the plain shape, a chest placed with
  `warpToPoint` (not `setPosition`), turned towards a point (`pointToYaw(x, y, z)`, replaced by our yaw), or whose flag
  is a bit of a plain variable (`pushv v1; pushii 8; and` … `or; popv v1`, `bsil0300`) is changed the same way.
  Everything else it does is kept: `nagi0000`'s chest, for one, opens differently when the party rides a chocobo
  (`v18`: worker 0's functions 30/31 and another motion).
- **Our template** (`_template`; the other 16 events: Bikanel, Gagazet, Zanarkand Dome, Bevelle, the Cloisters of
  Djose and Macalania, …): the game's usual chest (the shape of 192 of its 251; `bsil0300` worker 11 is one), written
  by us, with the parts that differ by map taken from one of the map's chests: the set-up before `loadModel` (the
  map's shared subroutine), worker 0's functions that open it and finish (the `req` just before and just after
  `obtainTreasure`; a talk with branches gives several), the private variable its `reqchg` to function 6 passes, and
  its private data size. Set-up: model, place, facing, `0xF000(K)`, if opened the open pose and the swap. Talk:
  control off, open, the lid's motion (1342312448/50) and sound, `obtainTreasure(1, 0x7000 + K)`, finish, swap,
  control on.
- The other 6 (`bvyt1100`, `kami0400`, `klyt0000`, `lmyt0000`, `ptkl0200`, `ptkl0600`) have no chest of that kind
  (no `obtainTreasure`, the model loaded outside the set-up, a trial's own logic).

**Equipment.** A treasure of type 5 gives a piece of `battle/kernel/buki_get.bin` (86 pieces of 16 bytes; loaded at
`[0x1135FFC]` next to `takara.bin`, same header): flags, character (0 Tidus … 6 Rikku), type (0 weapon, 1 armor), 0,
damage formula (1), power (16), critical (3), slots, four auto-abilities (u16; `0x00FF` none). `MsFieldItemGet`'s
decoder (`FUN_00799420`) copies the piece into the treasure struct, and the game names it from its character, type and
abilities (as monsters' drops). A chest may give:
- `"equipment": n`: the game's piece n (entry type 5, id n);
- `"equipment": {"character": "tidus", "type": "weapon", "slots": 2, "abilities": [32798]}`: a piece of our own:
  `chests.json` carries its 16 bytes (`piece`), and the mod puts them in place of piece 0 of the loaded table for the
  call (entry type 5, id 0), as it does the treasure entry, then puts piece 0 back. Auto-abilities are
  0x8000..0x8085 (`a_ability.bin`, 134).
In Blender: `ffxo_contents` = `equipment 2` or `equipment tidus weapon 2 0x801E`.

**Test locations** (each chest placed in Blender in front of entrance 0, on the floor found by a ray cast):
- `desert_chest` (`bika0100`, Sanubia Desert; template): worker 24, our piece `tidus weapon 2 0x801E`.
- `ruins_chest` (`bsil0300`, Besaid; its own chest, flag in plain `v1`): worker 15, the game's piece 2.
- `calm_people` (`nagi0000`, its own chest): unchanged, 2 Potions (the widened code must still make it the same).

### Test plan (needs the game)

1. `warp desert_chest 0`: the chest stands closed in front of the party (`chest 0 (chest) of desert_chest: not
   opened`). Open it: the lid's motion and sound, "Obtained <a Tidus weapon>", the log `opened: equipment tidus
   weapon 2 0x801E`; the weapon is in the equipment list with 2 slots and the ability. Warp again: it stands open.
2. `warp ruins_chest 0`: the same with the game's piece 2.
3. `warp calm_people 4`, `talk 72`: still 2 Potions.

### Results (2026-12-06, English, save 87, nothing saved)

- **`desert_chest`** (template, our piece): passes. Closed at first (`0xF000` asked, "not opened"); opening it plays
  the lid and sound, shows "Obtained Flametongue!" and logs the contents. The equipment list gains entry 96: a Tidus
  weapon with 2 slots and `0x801E`. Treasure entry 0 and piece 0 are back as they were after the call. Warped in
  again, it stands open and gives nothing.
- **`ruins_chest`** (its own chest, flag in plain `v1`, the game's piece 2): it gives "Obtained Astral Rod!" (entry 97: a
  Yuna weapon, 4 slots, `0x800D`) and stays opened. **But the lid never moves**: it stays shut while opening and when
  warped in again, though the open pose is set. *Open finding.*
  - Ruled out: our worker is the game's `bsil0300` worker 11 with only place, facing and flag changed. A build with
    our template instead is the same code, so it was not tried in game. The map's shared set-up subroutine (worker 36
    after renumbering) is the same as `bika0100`'s, where the lid works. The renumbering is right (15→17, 17→21,
    21→35, 35→36), and the `req`s go to worker 0's functions 17/18, which are not renumbered.
  - So the cause is outside the chest's script: maybe the map's resources (the chest model's motions not loaded for
    this event), maybe how the engine updates motion in `bsil0300` (fixed cameras). The game's own chests there could
    not be watched (fixed camera), so it is not yet known whether they move. Next: look at `bsil0300`'s own chest
    from a camera that shows it, or look for what loads an object model's motions per event.
- **`calm_people`**: not retried in game. Built with the new tools and with the last commit's tools, its files are
  byte for byte the same (`chests.json` too: no `piece` for a chest without our equipment). The C# takes the old path
  when there is no `piece`.

## Geometry of its own (C3, first part)

Status: built 2026-12-09; **tried in game 2026-12-10: works** (results below). Code:
[tools/maps/geometry.py](../tools/maps/geometry.py), [tools/maps/location.py](../tools/maps/location.py) ("geometry"),
[tools/blender/ffxo_entities.py](../tools/blender/ffxo_entities.py) (collection "ffxo geometry"). Plan milestone C3,
option (a): new geometry in the game's own format, drawn by its own shaders.

**What a field's HD geometry is.** One PhyreEngine cluster per map,
`ffx_data/gamedata/ps3data/map/<area>/<map>/mdl/d3d11/<map>.dae.phyre` (Calm Lands: `nagi/nagi00`, 12 MB), with its
textures beside it (`tex/`, `fp/tex/`; their names are PS2 texture pages). The cluster format is the characters' one
(docs/re/character-assets.md; reader tools/phyre/phyre.py). In it:
- **Instances** (`PMeshInstance`, 45 in nagi00) draw **meshes** (`PMesh`, 61), each made of **segments**
  (`PMeshSegment`, 198): one material each, triangle lists.
- A segment's vertices are in **vertex blocks** (`PDataBlock`: stride, count, offset and size in the file's vertex
  buffer, and streams: `Vertex`, `Normal`, `ST` (UV), `Tangent`, `Binormal`, `Color`; 26 segments have a second UV set
  with its own tangents). Its indices are 16-bit, in the file's index buffer (offset, count, size, lowest and highest
  index in the segment's `PIndexDataBlockD3D11`). The blocks and index lists sit back to back in file order.
- Vertices are already in **map space**: each instance's bounds (`PMeshInstanceBounds`, min and size) are exactly
  its vertices' extents (all 8,860 instances of the 357 models agree). **Map space = game space / 10, mirrored in x,
  y up: map (x, y, z) = game (−x/10, −y/10, z/10).** Found by fitting nagi00's floor to the model: of the eight axis
  signs only this one puts every sampled floor vertex within 3 game units of the visible ground (500 of 500).
- Swaying meshes (grass, foliage: `PModifierNetworkDynamicMesh`, 16 in nagi00) can be edited too, since
  2026-12-11 ("Swaying segments" below). Their target meshes, which no instance draws, are rewritten with them.
  Not editable: vertex blocks shared by two segments (none seen). Of 30,459 segments in all maps, 28,270 can be
  edited: all but the 2,189 morph targets.

**How a location gets its own.** `geometry.py` rebuilds the cluster keeping every object as it is: an edited segment
gets new vertex blocks (same streams and strides, new counts, sizes and offsets) and a new index list; every other
block and list keeps its bytes; the buffers are laid out again in the old order; the instances of edited meshes get new
bounds; the header's buffer sizes are updated. Nothing else in the file refers to vertex or index counts. All 357
models with meshes (25 more are empty) come back **byte for byte**, both as they are and with every editable segment
rewritten from its own data (`geometry.py roundtrip`). The location serves the file like its floor ("Files of its own";
the game opens it through the same `PStreamFile` hook while the scene is set up).

**Making it:**
1. Name a geometry file in the location: `"geometry": "geometry.glb"`.
2. `blender -b -P tools/blender/ffxo_entities.py -- scene <location>`: the scene now also holds the collection
   "ffxo geometry", one object per editable segment, named `s<number> <material>` (it is made from the game's map the
   first time). It lines up with the floor and the entities (Z up, game units).
3. Edit: move, reshape or delete faces; to add geometry, model it and join it (Ctrl+J) into the object whose material it
   should have. Give new geometry UVs in the first UV map (it is the set the texture uses) and the object's material.
   Leaving an object out keeps its segment as the game's; an object with no faces left empties it.
4. `-- export <location>` writes the collection back (glTF; by hand: File › Export › glTF, +Y up, with custom
   properties, UVs, normals and the active vertex colours), then `location.py build <location>`.

`geometry.py export <map> <out.glb> [--raise N]` writes the same file without Blender (`--all` adds the segments that
cannot be edited, for reference). Reading it back:
- Each object finds its segment by `ffxo_segment` or by its name.
- A segment whose triangles come back the same (positions and UVs within 0.001, in any vertex order) keeps its own
  bytes. An untouched map exported from Blender rebuilds to the game's file byte for byte.
- An edited segment takes its positions, normals, UVs and colours from the file. Colours are snapped to 1/255 (the
  game's are 8-bit). Tangents and binormals are recomputed from the UVs; this method agrees with the game's on 99.5%
  of the vertices. A stream the file lacks is taken from the original vertex nearest each new one.
- Mirrored axes turn faces inside out, so the tool reverses each triangle's order on the way out and back.
- **UV sets:** 26 of nagi00's segments have two. In 23 of them the first is (0, 0) everywhere and the texture uses the
  second, so the tool puts the set that varies first (`TEXCOORD_0`, Blender's first UV map) and maps it back.

Limits: at most 65,535 vertices per segment (16-bit indices); the map's effects are not moved with it (later: "Effects
for a reshaped map"); the
floor is separate (C2). New materials and textures came later ("New objects with textures of their own"), and moving
the cameras with a moved map later still ("Cameras for a reshaped map").

**Test location `calm_geometry`:** the Calm Lands agency map with its floor and all its editable geometry raised 20
units (`vpa.py export … --raise 20`, `geometry.py export … --raise 20`), and a 15-unit box made in Blender on the ground
30 units in front of entrance 0, joined into the ground segment under it (s079: 12 more triangles).

### Test plan (needs the game)

1. `files on`, then `warp calm_geometry 0`: the log shows `calm_geometry serves its own …/nagi00.dae.phyre`.
2. The map draws; Tidus stands on the visible ground (not 20 units above it), with his shadow at his feet.
3. The box stands in front of him.
4. `warp nagi0000 0`: the game's own model (`game opens …/nagi00.dae.phyre`), the same view 20 units lower.

### Results (2026-12-10, save 87, nothing saved)

- **1 passes.** The location serves its own `nagi00.dae.phyre` during the scene set-up, with its floor.
- **2 passes.** The whole map draws from the rebuilt file, with the game's textures, colours and lighting. Tidus
  stands on the raised ground with his shadow under him, and walks on it (`where 0`: y −102.6, 20 units above the
  game's ground there).
- **3 passes.** The box stands where it was placed in Blender. It shows a flat ochre part of the ground's texture.
  The test script made it without UVs (Blender 5.3's `create_cube(calc_uvs=True)` fills only a UV map that exists),
  and the tool then kept the UV sets in the file's order, so the set the game samples came from the nearest ground
  vertex. Both are fixed in the next part, where the box shows its texture. The map's fixed camera there looks straight at it, so only its front face shows.
  The party walks through it, since the floor has no box.
- **4 passes.** The plain map loads the game's model; ground, walls and colours look the same as in the location. The
  only differences are the raise and the box. In the location the camera sits relatively lower, because the map's
  cameras were not raised.

## Textures of its own (C3, second part)

Status: built and **tried in game 2026-12-10: works** (results below). Code:
[tools/phyre/texture.py](../tools/phyre/texture.py), tools/maps/geometry.py (`material_textures`, `build_textures`,
`export --textures`), tools/maps/location.py ("textures"), tools/blender/ffxo_entities.py (textured geometry).

**What a texture file is.** `ps3data/map/<area>/<map>/tex/d3d11/<name>.dds.phyre` (also `fp/tex/` and other
sub-folders), a small cluster:
- A `PAssetReference` naming it and one `PTexture2D`. The texture's format is a user-fixup string: DXT1 (10,034 map
  textures), DXT5 (15,459), DXT3 (16) or ARGB8 (95, the 256×1 colour-correction tables). Its fields: `m_width` +0x1C,
  `m_height` +0x20, `m_mipmapCount` +0x0C (levels below the largest), `m_maxMipLevel` +0x10 (the same, except in the
  colour-correction tables).
- The header's `max_texture_buffer_size` is the largest level's size.
- After the cluster come the levels, largest first, back to back, and nothing else.
- 94 more files are cube maps (`PTextureCubeMap`), which are left alone.

All 25,604 two-dimensional map textures come back byte for byte when written again from their own levels. The DXT
blocks are the standard BC1–3.

**Which texture a segment uses.** A segment's material (`PMaterial`) points (+4) at its `PParameterBuffer`. The buffer
names its textures through user fixups of type `PAssetReferenceImport`: a 16-bit big-endian index into the model's
import list (`PS3Data/map/nagi/nagi00/tex/12544_20_000_000_4_256_256.dds`, which is
`…/tex/d3d11/12544_….dds.phyre` in the archive). Most materials use one texture. Water and sky materials also sample
normal maps (`_n`) and reflections; the tool picks the colour texture. In 60 sampled maps, 5,511 of 5,518 editable segments
find a texture that exists; the other 7 have materials that sample none. (The reader named these fixups' types wrongly before: in map models type ids count classes from 20, not
16. tools/phyre/phyre.py now counts from the number of primitive types.)

**Encoding.** `texture.py` decodes all four formats, and encodes a PNG into the texture's own format with every level
down to 1×1, made by averaging. The image may have another size (sides powers of two). The encoder is simple
(endpoints from each block's colour range, nearest palette entry). Re-encoding the game's own images loses little:
39–51 dB on DXT1, 45–54 dB (colour) and 59–64 dB (alpha) on DXT5. It takes about 2 seconds for 1024×1024.

**Making one:**
1. Paint a PNG (8-bit; RGB or RGBA), from the game's texture or from scratch. The game's are in
   `content/maps/<location>/game_textures/` once the Blender scene has been made (or
   `geometry.py export <map> <out.glb> --textures`); they stay out of git.
2. Name it in the location, by the texture's name: `"textures": {"12544_20_000_000_4_256_256": "checker.png"}`.
3. `location.py build <location>` writes `build/…/tex/d3d11/<name>.dds.phyre`, which the mod serves like the model.
4. The Blender scene shows every segment with its colour texture: the location's own PNG where it names one, else the
   game's. Painting the image in Blender and saving it over the PNG works too.

A texture belongs to its map's folder, so replacing it changes every surface of that map that uses it (in nagi00,
`12544` covers 16 segments, 3,096 triangles). For new geometry with a texture of its own, see "New objects with
textures of their own".

**Test:** `calm_geometry` replaces the ground's grass `12544` (DXT1, 1024×1024) with `checker.png` (512×512, an
orange and teal checker with an X, made for the test). The box from the first part is made again in Blender with UVs
and joined into the same segment.

### Results (2026-12-10, save 87, nothing saved)

- **Served.** `files on`, `warp calm_geometry 0`: the location serves its model and `…/12544_20_000_000_4_256_256.dds.phyre`
  (scene 6).
- **Drawn.** Everywhere that texture is used, the ground shows the checker, with the X lines running across it and
  the game's vertex colours and lighting on top. The box shows the checker's top-left quarter on its front face, as its
  UVs say.
- **Gone again.** `warp nagi0000 0` opens the game's texture again (scene 7), and the grass is back. A second
  `warp calm_geometry 0` serves the checker again (scene 8), and the view is the same as the first time. No texture is
  kept from one scene to the next.

## New objects with textures of their own (C3, third part)

Status: built and **tried in game 2026-12-10: works** (results below). Code:
[tools/phyre/cluster_write.py](../tools/phyre/cluster_write.py) (the cluster writer), tools/maps/geometry.py
(`add_segments`, `rename_texture`, `asset_header_with`, `light_under`, `build`), tools/maps/location.py,
tools/blender/ffxo_entities.py (`mark_new_objects`).

**Making one.** In the location's Blender scene, add an object to the "ffxo geometry" collection that is no segment
of the map (not joined into one), and give it a material with an Image Texture node. On export, the add-on saves the
image as a PNG in the location's folder if it isn't there yet, and stores its path in the object's `ffxo_texture`.
`location.py build` then turns each such object into a new segment with a material and a texture of its own. Optional
`ffxo_like` (custom property, a segment number) picks the segment it copies; otherwise the tool takes the nearest usable
one, opaque first. Without painted vertex colours, the object gets the baked light of the surface under it.

**The cluster writer.** `cluster_write.Editable` decodes a cluster into instance lists (objects, array regions, and
fixups by kind). It can add and insert objects and lists, renumbering every fixup that points past them. It writes
the cluster again, packing every fixup the long way (pack type 5, all fields). It also recomputes the list headers, the
header classes (one layout per list whose class has bit 2 of descriptor word 7 set: `PParameterBuffer`,
`PModifierNetworkInfoPacket`, `PAnimationClipBinding`), and the header's sizes. All 382 map models and 872 character
models read back with the same content. The game loads a re-packed `nagi00` and draws it the same.

**List alignment.** The game doesn't read where each instance list starts. It adds up the lists' sizes from the
start of the data block and rounds each start up to its class's alignment, which it takes from its own class
descriptors (word 8 of the game's runtime descriptor). That is 4 for nearly every class and 16 for a few, of which
`PModifierNetworkInfoPacket` is the one found in the game's files. In all 8072 of the game's clusters lists have no
gaps between them, and all 982 `PModifierNetworkInfoPacket` lists start on a 16-byte boundary. A file that grows the
lists before one by a size that isn't a multiple of 16 is read from the wrong place from that list on (see the
results of 2026-12-11 below). `Editable.write` therefore pads the list before such a list with zero bytes at the end
of its array region (`cluster_write.ALIGN`). The game's own files need no padding, so they still write back the same.

**What a new segment is made of** (`add_segments`, on the game's file before the geometry is rebuilt):
1. A copy of the template material's `PParameterBuffer` list (each material has a list of its own), inserted after the
   last one. Its colour texture's user fixup is replaced by one naming the new import (one record per import, as in
   the game's files). It gets copies of its `PSamplerState`s: in the game's files no sampler state is shared between
   buffers (0 of 969 in nagi00).
2. A new `PAssetReferenceImport`, `PS3Data/map/<area>/<map>/tex/ffxo_<png>.dds`.
3. A copy of the material, pointing at the new buffer, and of its `PAssetReference`.
4. Copies of the template's `PDataBlock`s and `PVertexStream`s. `rebuild()` then writes their data.
5. The segment, inserted after its mesh's others. Its material index is the new slot, and the mesh's segment count
   grows by one.
6. A new slot in the mesh's material set, and the mesh's slot count (+0x30) one higher. A set of two or more is a
   pointer array (a pointer-array record with its count, filled by one pointer fixup per slot), which grows by one.
   A set of one has no record: its one pointer is the material itself, as in Phyre's small arrays, sometimes with no
   array index. It gets a record of two, and its pointer becomes slot 0.
7. A new `PMeshInstanceSegmentContext` in the mesh's instance, with the instance's count (+0x24) one higher.

The template must be editable, drawn by one instance, use one UV set, and sample a texture.

**The material's name matters.** The game reads the PS2 texture numbers from the part of a material's id after
`#_collada_<map>_` (`12672_20_000_000_4_256_256…`). A material called `…nagi00.dae#ffxo_crate` crashes the game while
the map loads: an access violation in `FFX.exe+0x2F6CC0`, where a material's `TextureSampler` lookup comes back empty.
A new material therefore takes its template's id with its own name after it:
`…#_collada_nagi00_12672_20_000_000_4_256_256_clamp_opaque-VertexColor-ffxo_crate`. Found in game by adding the
parts one at a time: the parameter buffer, import and material alone load; the asset reference with our name crashes;
the same with the template's name, or the template's name plus ours, loads.

**Other files.** The new texture is encoded from the PNG in the template texture's format. Its `PAssetReference`
gets the import's name, since the game matches them by name. The map's asset header (`<map>.ahwin32`, a C header
listing the files loaded with the map) gets a line for it after its last texture, and `g_fileNamesCount` goes up by
one. Both are served from the location's build folder like the model.

**Vertex colours.** The game's map colours are baked light (128/255 is neutral: the sky dome has it everywhere;
the ground here is about 0.15–0.4). New geometry without colours of its own first took the nearest map vertex's
colour. That was a dark wall base, and the crate drew almost black. `light_under` takes the colour inside the
triangle under the object instead. The crate then draws as lit as the ground around it.

**Test:** `calm_geometry` gets a crate, a 12-unit cube with `crate.png` (256×256, a wooden crate drawn by a script
for the test) on every face, set beside the box.

**Offline check:** two new segments (different textures) added to every map model with a usable template, a
single-slot mesh's where there is one (both in that mesh). Each must parse, round-trip through the writer, rebuild,
name its own texture, and leave the template's texture as it was. All 356 such maps pass, 336 of them through a
single-slot mesh. Of the 382 map models, 25 can't be read by the geometry tool, and `luca08`'s one segment samples no
texture.

### Results (2026-12-10, save 87, nothing saved)

- **First try: crash.** On `warp calm_geometry 0` the game served the model, the asset header and `ffxo_crate.dds.phyre`
  (scene 6), then closed with an access violation (above).
- **Narrowed down** (each variant copied into the deployed mod, `maps` to rescan, warp out and in):
  - A re-packed `nagi00`: loads.
  - The new segment reusing the grass texture: crashes.
  - The parameter buffer alone: loads. With the import and material: loads.
  - With the asset reference named `ffxo_crate`: crashes. With the template's name: loads. With the template's name
    plus `-ffxo_crate`: loads.
- **Works.** With the name fixed, the location serves the model, the asset header and `ffxo_crate.dds.phyre`
  (scene 14). The crate stands beside the box with its own texture (planks, frame, X brace and nails). With the floor's
  light (scene 18), it is lit like the ground around it.
- **Gone again.** `warp nagi0000 0` shows the plain map: grass, no box, no crate.

### Single-slot meshes, and two new objects (2026-12-11, save 87, nothing saved)

- **Single-slot meshes work.** A second crate (`crate2`, stacked on the first) copying segment 186 (mesh 54, one
  slot), alone in the model: loads, and the crate shows its texture.
- **Two new objects crashed.** Both crates together crashed the game while the map loaded, in the same place as the
  bad name above (`FFX.exe+0x2F6CC0`), on material 1, an original one. Tests that changed only some parts gave
  results that seemed to contradict each other. One copied parameter buffer with no material using it loaded. Adding
  the new import (used or not) crashed. Yet the whole single crate, which adds more, loaded.
- **The cause.** The crash dumps Windows writes by default hold only the stack. Fahrenheit's launcher
  (`fhstage0.exe`) is already the game's debugger, so no second debugger can attach. A full crash dump (Windows Error
  Reporting `LocalDumps\FFX.exe`, `DumpType` 2, set by the user) and a full dump of a working load (`MiniDumpWriteDump`
  on the running game) showed the following. The game walks every `PMaterial` (stride 0x18), finds its effect's
  `TextureSampler`, and checks the sampler's offset against the size word at the start of the material's parameter
  buffer. In the crash, every pointer into a `PParameterBuffer` or `PModifierNetworkInfoPacket` list landed 8 bytes
  past its object, onto the buffer's parameter count (28) instead of its size (0x260). The game's per-list records
  showed why. From list 26, the first `PModifierNetworkInfoPacket` list, which the game aligns to 16, every list's
  start was 8 bytes past where the file has it. The two crates added 1480 bytes before list 26 (8 more than a multiple
  of 16). Every variant that crashed had added 8 more than a multiple of 16, and every one that loaded a multiple of
  16 (the single crate: 768).
- **Fixed** by the list alignment above. With both crates (templates 108 and 186, one texture), `calm_geometry` loads.
  Both crates draw with their texture, the second stacked on the first. `warp nagi0000 0` shows the plain map.

## Swaying segments (C3, fourth part)

The grass and foliage that sway in the wind are morphs. A `PModifierNetworkDynamicMesh` blends each vertex between
two copies of its mesh's positions, by weights an animation drives (`PMorphModifierWeightsUserDataObject`, two
weights). Found in nagi00 and checked in all 54 map models that have such meshes (2,189 segments, `geometry.Morph`):
- The two copies are kept in the cluster itself, not the vertex buffer: one `PDynamicDataBlock` each (stride 12,
  positions only; the data sits in the list's array region). The dynamic mesh points at them in pairs, through
  `m_modifierNetworkInputs` (pointers into that array region, at each block's data).
- For segment k of the drawn mesh, the first copy is the segment's own positions. The second is the positions of
  segment k of the next mesh, which no instance draws and which has the same vertices and triangles (its target).
  Where a segment doesn't sway, the two copies are equal.
- Its `PDynamicSegmentDesc` holds its vertex count (`m_elementCount`).

**Editing one** (`MapModel.rebuild`, done for every edited swaying segment):
- The target gets the same triangles. Each new vertex sways as the nearest old one did: its target position is its
  new position plus that vertex's old offset. Vertices are matched both as they are and after taking out the
  segment's move as a whole, whichever is nearer. So a raised or moved clump keeps its sway vertex for vertex, and
  so does what an edit leaves in place. The move as a whole (`_shift`) is found without knowing which vertex is
  which: of no move and the shifts of the mean and of the bounds' centre and corners, the one whose matches lie
  closest, refined to the median offset of its matches. One alone isn't enough: a vertex added at an edge moves the
  bounds and the mean.
- The nearest-vertex search (`_nearest`) starts at the first ring of grid cells that reaches the old vertices, so a
  clump moved far away is matched as fast as one left in place.
- Both copies, their element and byte counts, and the segment's count are written again (`morph_blocks`). If the
  vertex count changes, the cluster writer moves the later data and the array records and pointers into it.
  Otherwise the copies are rewritten in place, so all 357 models still round-trip byte for byte.
- A swaying segment can't be a template for new objects: the morph keeps one target per segment of its mesh.

**Offline check:** in every one of the 54 models, every swaying segment raised 5 units, with one more vertex and
triangle each. Each result must pass the writer's check. Both copies must equal the segment and its target, with
the right counts, and every input pointer must land on its block's data. Each old vertex must keep its sway offset.
All 54 models pass (2,189 segments, about 3 minutes). 6 of 915,583 old vertices take another vertex's sway: vertices
at the same place that sway differently, where either match is as good.

**Test:** `calm_geometry`'s swaying segments, which were left out of the 20-unit raise before, raised with the rest
(exported raised from the game's model and added to the Blender scene).

### Results (2026-12-11, save 87, nothing saved)

- `calm_geometry` loads with all 32 swaying segments edited (168 segments changed in all).
- Walking north onto the plain, the see-through grass edge lies on the raised checker ground. Before, it would have
  been hidden 20 units underneath.
- It still sways. Over four frames 0.8 s apart, the grass edge changed by 1.01, 0.21 and 1.19 (mean grey level)
  against the first frame, while rock and checker beside it stayed at 0.0.
- `warp nagi0000 0` shows the plain map.

## Cameras for a reshaped map (C3, fifth part)

Status: built and **tried in game 2026-12-12: works** (results below). Code: tools/maps/cameras.py, tools/maps/location.py
(`"camera_move"`).

A map's cameras come from its event script: group 6 calls, mostly from the map's camera worker (docs/re/ffx-exe.md,
"Camera"). Many of them take world positions, so a map raised or moved in a location kept its old cameras. In
`calm_geometry`, raised 20 units, the camera sat 20 units too low. A location can now move them with it:

```json
"camera_move": [0, -20, 0]
```

in game units, as the mod's `where` prints them (y points down, so a raise of 20 is −20). The build then serves its
own copy of the source's event with every camera coordinate moved. Workers given in the location's own `"script"` are
taken as they are; new entities need nothing.

**What moves**, from the decompiled call handlers:
- `camSetPos` and `refSetPos`: the eye and the point it looks at. Spline paths are registered from these too
  (`camRegSpline`).
- The filters that keep the look-at point in an area (`refSetFilter2`: a line on the ground, `refSetFilterY2`: a
  height range), and the hypot forms (a point on the ground, or a point).
- Splines and data points kept in the script's shared data (`camSetSpline2`, `refSetSplineFilter2`,
  `camSetDataPoint…`), which the calls name by pointer: a count, then points (x, y, z, w) or records of 0x30 bytes
  that start with one.
- Calls relative to an actor or to the look-at point (`refSetAct`, `camSetPolar`, `camSetBtlPolar`) move with the map
  by themselves.

Only constants pushed for a call can be moved: the tool follows the stack within straight-line code (as the worker
renumbering does). A coordinate the script computes or reads from a variable is left alone and reported.
`python tools/maps/cameras.py list <event>` shows what an event's cameras place.

**Offline check** (`cameras.py check`): every one of the 396 events, its cameras moved by (12.5, −20, −7.25), must
build. Each found coordinate must move by exactly that (as a 32-bit float), every other line of every worker must
stay the same, and the shared data must differ only by the moved points. All 396 pass, in 1.5 minutes:
- 289 events have cameras, with 71,096 coordinates and 5,007 spline and data points moved;
- 1,073 coordinates are computed (mostly `camSetPos` from variables) and left as they are;
- 2 data blocks don't have the usual shape and are left as they are.

In nagi0000: 821 coordinates in 10 workers (worker 63 has 635, the camera worker 70 has 65) and 84 points in 7
blocks, none computed.

**Test:** `calm_geometry` with `"camera_move": [0, -20, 0]`. Compare its views with the plain map's at the same
places.

### Results (2026-12-12, save 87, nothing saved)

- The location serves its own `nagi0000.ebp` (+9,728 bytes) with its floor, model and textures.
- At entrance 0, Tidus stands where he does on screen in the plain map, between the same rock walls. Before, the
  camera sat lower and he stood higher in the frame.
- After walking north for 3.5 and then 3 more seconds (the camera follows, then a wide view of the plain), the
  location's views match the plain map's. Searching for the best shift of the location's cliffs and sky onto the
  plain map's gives 0 pixels after the first walk and 3 (of 1080) after the second, where Tidus stood about 4 units
  further on. The same view before the camera move was off by 30 or more.

## Cameras placed in Blender (C3, sixth part)

Status: built and **tried in game 2026-12-12: works** (results below). Code: tools/maps/cameras.py,
tools/blender/ffxo_entities.py (cameras in the scene and in `export`), tools/maps/location.py (`"cameras"`).

Moving every camera with the map ("camera_move") fits a map that is moved or raised. A map whose shape changes needs
its cameras placed one by one. A location that names a cameras file

```json
"cameras": "cameras.json"
```

gets the source event's cameras in its Blender scene (`ffxo_entities.py -- scene <location>`), in the collection
"ffxo cameras", one collection per worker function that sets a camera ("w70 f13"):
- an eye position (`camSetPos`) is a Blender camera, aimed at its look-at point (or at the middle of its filters). Its
  lens comes from the function's screen depth, so looking through it (Numpad 0) shows roughly the game's view;
- an eye set by angles and a distance from a look-at point (`camSetPolar`) is a camera there too. Moving it or the
  look-at point changes the angles and distance;
- a look-at point (`refSetPos`) is an empty;
- a filter line is an edge, a height range two vertices, a hypot point an empty;
- a spline or a block of data points is a line of vertices, in the collection itself ("data 0x3dc0 (spline)").

Each object names its call in `ffxo_call` (for example `w70 f13 camSetPos 0`: the first `camSetPos` in function 13 of
worker 70, numbered as in the game's file; `cameras.py list <event>` lists them all) or its block in `ffxo_data`.
Move them, or their vertices in Edit Mode. `export` then writes every call and block that now differs from the game's
(moved by `"camera_move"`, if given) into the cameras file, as values in game units. The build sets those outright
and moves the rest. A block keeps its number of points. A camera that follows an actor with fixed angles (refSetAct
with camSetPolar) moves with the actor and isn't shown, and neither are calls the script computes.

**What the calls mean** (decompiled, docs/re/ffx-exe.md): `camSetPolar (yaw, pitch, distance)` puts the eye at
look-at + distance × (cos pitch cos yaw, sin pitch, cos pitch sin yaw), angles in degrees, absolutely
(`camSetPolarOffset` adds to the current ones). `camSetScrDpt` is the screen depth: the field of view's half height
has a tangent of 224 / depth (measured in game, below).

**Finding a map's camera:** many functions set up the same camera, and only the camera worker's calls are shown. In
nagi0000, `camSetPos(-637.2, 1.4, -201)` with its filters is in workers 63, 70, 144 and 146; only worker 70 (the camera
worker) set it at entrance 4. The mod's ATEL trace logs every camera call with its worker, in the core log
(`ATEL w70 6002...`).

**Offline check** (`cameras.py check`): in each of the 396 events, the first call of each kind with constant values
and the first data block are set outright, and the rest are moved. Each set call must read back as given, each moved
coordinate moved, every other line the same, and the shared data the same apart from the points written. All 396
pass: 2,522 calls and blocks set, 67,981 coordinates and 5,007 points moved. Through Blender, a scene exported without
changes writes no edits (polar cameras included). A polar camera moved 30 units up exports angles that put it there to
the third decimal.

**Test location `calm_cameras`:** the plain Calm Lands with three edits made in its Blender scene: the agency's fixed
eye (`w70 f13 camSetPos 0`) moved 120 up and 60 along x, the eye path at entrance 0 (`data 0x3dc0`, the spline of
`w70 f6`) raised 60, and a polar camera moved up 30. Compare each place with the plain map.

### Results (2026-12-12, save 87, nothing saved)

- The location serves its own `nagi0000.ebp`.
- Entrance 0: the eye rides the raised path. The camera looks down on Tidus from above the gorge; the plain map's looks
  along it at his height.
- Entrance 4: the first try edited worker 63's copy of the agency camera, and the view stayed the game's. The trace
  showed worker 70 setting it, so the edit moved to `w70 f13` (rebuilt and copied in, then `maps`). After that, the
  trace shows `camSetPos(-577.176, -118.556, -200.97)`, the value placed in Blender, and the view looks down on the
  agency from high on its left.
- Field of view: with Tidus 17 units tall and the field of view's half height at 224 / screen depth, he should be 290
  and 143 pixels tall (of 1080) in the plain and edited views. He measures 287 and 145. His feet sit about 40 pixels
  higher than predicted in both, so the look-at point is a little lower than 13 units above his feet.
- Not done: no polar camera was seen in game (none is set where the test went).

## Effects for a reshaped map (C3, seventh part)

Status: built and **tried in game 2026-12-12: works** (results below). Code: tools/maps/effects.py,
tools/maps/location.py (`"effect_move"`, `"effects"`), tools/blender/ffxo_entities.py (effects in the scene and in
`export`).

**Where a map's effects are.** The glows, smoke, steam and floating lights of a field map are the PS2 particle system
("ppp"), and their emitters are a section of the map's `mapout.vpa` (the file that holds the floor): the MAP1 header's
offset at +0x38, read by `FUN_0072a7f0` (docs/re/ffx-exe.md, "Map effects"). Each emitter (0x50 bytes) has a place in
game units, a rotation, a scale, a particle program and an effect number. Effect 0 runs all the time (smoke, steam,
lights in the air); other numbers are started and stopped by the script. A script call can bind an emitter to an
actor or to a part of the map (the save sphere's orb is effect 1 bound to the sphere); its place is then an offset
from what it follows. In the 274 field maps that have effects there are 5,630 emitters; 609 are bound by their map's
scripts.

**Lights:** nothing to move. Characters are lit by `setActorLight` calls in the event script (an index, a colour and
two angles: directional, 10,291 calls), and the map's own light is baked into its vertex colours. The HD model has no
light objects.

**Moved with the map:** a location's `"effect_move": [x, y, z]` (in game units, as `"camera_move"`) moves every free
emitter in its `mapout.vpa`; with `"walkmesh"` it is the same file. Bound emitters stay: they follow their actor. Which
effect numbers are bound is read from every event of the map (`nagi0000`, …); a bind whose number the script computes
is reported. `calm_geometry` (raised 20) now has `"effect_move": [0, -20, 0]`: 4 of nagi00's 9 emitters move, and the
5 bound ones (the save sphere's orb and four effects the script binds) stay.

**Placed in Blender:** a location that names `"effects": "effects.json"` gets the map's free emitters in its Blender
scene, in the collection "ffxo effects": an empty per emitter, "fx 6 (effect 0)" (a sphere for an always-running
effect, a circle for one the script starts), with its index in `ffxo_emitter`. Move them; `export` writes every
emitter that is not where the build would put it into the effects file (`{"emitters": {"6": [x, y, z]}}`), and the
build puts those there and moves the rest by `"effect_move"`. `python tools/maps/effects.py list <map>` lists a map's
emitters.

**Offline check** (`effects.py check`): on all 433 `mapout.vpa` files (272 with emitters), every free emitter is moved
and one placed, the first is taken as bound; each must read back where it should, and no other byte may change. All
pass. Through Blender, a scene exported without changes writes no emitters.

**Test location `calm_effects`:** the plain Calm Lands with nagi00's two always-running emitters placed in Blender
where the agency camera (entrance 4) sees them: emitter 6 at (−660, 25, −100), in front of the counter, and emitter 8
at (−605, 20, −75), to Tidus's right. In the plain map neither is in that view (6 is above the top of the screen, 8 far
to the left).

### Results (2026-12-12, save 87, nothing saved)

- `calm_effects` serves its own `mapout.vpa`. At entrance 4, steam rises above the counter to Tidus's left (emitter 6)
  and two glowing blue lights float at the right edge of the screen (emitter 8), where they were placed. The plain
  map's view has neither.
- `calm_geometry` (map, floor, cameras and now effects raised 20): at entrance 4 the view matches the plain map's, and
  the save sphere's orb (a bound emitter, left as it is) is on the sphere.
- Not seen: a free emitter moved with the raised map. Both of nagi00's are out of view from the places the test
  reached; a short walk west changed the camera and ended in different places in the two maps, so the views could not
  be compared. The move writes the same field the placement does.
- Seen in passing, not from this change: in `calm_geometry` the agency's attendant behind the counter is missing.
  She stands off the floor at a height the script gives, which was not raised with the map, so she was under the
  raised ground. Fixed by "People and places moved with a moved map" below.

## People and places moved with a moved map (C3, eighth part)

Status: built and **tried in game 2026-12-12: works** (results below). Code: tools/maps/cameras.py (`ACTORS`, the
`da` move), tools/maps/location.py (`"actor_move"`), tools/blender/ffxo_entities.py (the reference markers),
tools/maps/ebp.py (`entrances`).

The event script puts people and things in the world with plain numbers too. A location's `"actor_move": [x, y, z]`
(game units, as `"camera_move"`) moves the constants of every call that takes a place in the world:

| Call | What | In all events |
|---|---|---|
| `setPosition`, `warpToPoint` (x, y, z) | where an actor is put | 14,363 calls, 12,343 with constant places |
| `setDestination` (x, y, z) | where it walks to | 15,787, 13,039 |
| `pointToYaw`, `pointToPitch` (x, y, z) | the angle towards a point (to turn to it) | 9,544, 2,974 |
| `setNeckFacePoint` (x, y, z) | where its head looks | 34, 34 |
| `setCollisionEdgePosition` (x1, y1, z1, x2, y2, z2) | an exit or trigger line | 2,035, 2,034 |

and the map's entrances, a table in the script header (`ebp.entrances`). A place the script computes (from an actor's
position or an entrance, mostly) follows what it is computed from, and is reported. The camera and actor moves are
made in one pass, since many workers have both. Workers in `"script"` and new entities are taken as they are (they are
placed for the location already). The Blender scene shows the reference markers (people, exits, entrances) where the
build puts them.

The game snaps a walking actor to the floor, so a raised map with its floor kept people who walk on it on top. Those
who stand off the floor, at the height the script gives, need the move: in `calm_geometry` the agency's attendant
(worker 12, `setPosition(−679.7, 35.6, −38.5)` behind the counter) was under the raised ground.

**Fixed with it:** `ebp.entrances` read a table at offset 0 for the 7 events that have none (test11, sysfp, …).

**Offline check** (`cameras.py check`): in every event, the cameras are moved and edited as before and the actors'
places moved by another vector (−3, 5, 9.5); each moved call must read back moved, each entrance moved with its yaw
the same, and every other line the same. All 396 pass: 97,585 actor coordinates and 956 entrances moved.

**Test location:** `calm_geometry` now has `"actor_move": [0, -20, 0]` as well (1,747 coordinates in 89 workers and
its 5 entrances move; 863 computed ones follow what they are computed from).

### Results (2026-12-12, save 87, nothing saved)

- `calm_geometry` entrance 4: the attendant stands behind the counter again, at the same place in the picture as in
  the plain map, and so do Tidus and the people around the agency.

## A second save sphere orb: new emitters (C3, ninth part)

Status: built and **tried in game 2026-12-12: works** (results below). Code: tools/maps/effects.py (`add_emitters`,
`copy_emitter`), tools/maps/entities.py (`"glow": "own"`), tools/maps/location.py, tools/blender/ffxo_entities.py
(`ffxo_glow` = 2).

A map has one orb: the save sphere's glow is one emitter, and an emitter follows the last actor that binds it ("One
glow per map" above). A save sphere entity with `"glow": "own"` now gets one of its own: the location build adds a
copy of the glow's emitter (the first with the source sphere's effect number) to the map's effects under a free effect
number (one above the highest), and the new sphere's set-up binds and starts that number instead. Several spheres get
one each. In Blender: `ffxo_glow` = 2.

**Adding an emitter** (`effects.add_emitters`): the emitters are a list at +0x20 of the effects section, and the
particle data follows it directly. A new record goes at the end of the list, and what follows moves down by 0x50
bytes (alignment stays 16). The offsets that must follow are those the game relocates on load (`FUN_00711fa0`): the
header's four tables at +0x10..+0x1C, the program list, the 0x20-byte records' three offsets, the third table and
the 8-byte records' offsets. Offsets inside a particle program are relative to the program (`FUN_007120f0`), so they
need nothing. The MAP1 header's later sections move too. The game's list holds 128 emitters, and a list of exactly 40
switches a mode on (`FUN_0072a7f0`), so the tool refuses those counts.

**Offline check** (`effects.py check`): a copy of the first emitter is added to each of the 272 maps with effects;
every offset must point at the same bytes as before, and everything else must be the same bytes, moved. All pass.

**Test location `calm_orb`:** the plain Calm Lands with a second save sphere by the agency, at (−625, 37, −75),
`"glow": "own"`. The build adds emitter 9 (effect 10, a copy of the glow, effect 1) and the sphere binds effect 10.

### Results (2026-12-12, save 87, nothing saved)

- `calm_orb` entrance 4: both spheres have an orb. The game's looks as it does in the plain map; the new one shows
  the same orb on its own pedestal.

Note: a location's files are read from the deployed mod (`fahrenheit/mods/ffxo.core/resources/maps/`), not the repo.
A rebuild needs a deploy, or a copy into that folder and the `maps` command, before the game sees it.

## Additions to game maps (C5, first part)

Status: built and **tried in game 2026-12-12: works** (results below). Code: [src/ffxo.core/maps.cs](../src/ffxo.core/maps.cs)
(`addition`, `addition_for`, `place`), [src/ffxo.core/triggers.cs](../src/ffxo.core/triggers.cs) (`event_name`),
tools/quest/quest.py (`check_location`).

A location so far was only reachable by `warp` or from another location's exit: the game's own maps knew nothing of
them. **An addition** makes a game map lead into them. A location with `"addition": true` is not a place of its own
but the source event's own map with the location's additions (people, exits, chests, encounters, geometry, anything a
location can have), and the mod sets the room up with them **every time the game would set it up plainly**: a walk in
from a neighbouring map, a `warp` to the event's name, an exit into the "plain room", a save loaded there.

```json
{
  "display": "Calm Lands",
  "source": "nagi0000",
  "addition": true,
  "entities": "entities.json"
}
```

An exit in its `entities.json` with `"target": "<location id>"` (docs above, "Exits into mod locations") then leads
from the game's world into that location. Quests' new people (docs/quests.md "New people") go into the addition of
their map too, beside its own entities; `quest.py` makes one (`<event>_people.json`) for a map that has none.

- **It is the game map.** Quests, stages and cutscenes see the event's name (`nagi0000`), not the addition's id, and a
  save made there is an ordinary save of the room (the mod's save block records no location). Without the mod the
  same save loads the map as the game has it.
- **One per map, in its own room.** An addition takes its source's own room (no `host`), and a map has at most one
  (both would replace the same script); the game skips another and `quest.py` reports it.
- **Other locations in the same room stay apart.** `calm_people` (also `nagi0000` in room 223) is still set up as
  itself when asked for; leaving it into the plain room gives the addition.

### Results (2026-12-12, nothing saved)

Test location `calm_gate`: an addition to `nagi0000` with one gate beside entrance 4, where `calm_people`'s "to
besaid" is, into `besaid_in_calm`.
- From `calm_battles` (save 91), `warp nagi0000 4`: "scene 223 set up with the additions of calm_gate"; the quest
  triggers say "left map 223 (calm_battles)", "entered map 223 (nagi0000)".
- Walking over the gate: "an exit leads to besaid_in_calm", "scene 223 set up as besaid_in_calm"; Besaid village shows,
  and the triggers say "left map 223 (nagi0000)".
- After loading save 87 (made in the plain map): "scene 223 set up with the additions of calm_gate", "entered map 223
  (nagi0000): loaded a save", and the gate again leads into `besaid_in_calm`.
- Testing note: the title screen's load list now has saves 88 to 91 above 87 (five places down). `atel 0013 0 x y z`
  puts the party leader at a place, here just beside the gate, to walk over it.

## Airship destinations (C5, second part)

Status: built and **tried in game 2026-12-12: works** (results below). Code: [tools/maps/airship.py](../tools/maps/airship.py),
tools/maps/location.py (`"navmap"`), [src/ffxo.core/map_calls.cs](../src/ffxo.core/map_calls.cs) (call 0xF002),
[src/ffxo.core/maps.cs](../src/ffxo.core/maps.cs) (`AirshipDef`).

**How the NavMap works.** The airship's destination menu is the event `hiku2100` (map `hiku22`, room 382). Its script
(worker 9) builds the list itself: it puts destination codes in an array (`v18`), 15 always and 10 only when a save
flag says they were found, and shows each code's name as a 2D sprite (`0x801d(layer, code)`). Everything that depends
on the destination is a switch on the code: the banner sprite and globe target while the cursor is on it (worker 9,
`j0`), the globe camera (worker 0), the Spiran name and target after choosing it (`j128`) and the jump
(`j255`: `0x0011(room, entrance)`). `python tools/maps/airship.py list` prints the 25 codes with their rooms.
The names are textures of the map's 2D layers, one per code: `ps3data/map/hiku/hiku22/2d/tex/d3d11/0_<layer>_<w>_<h>_<code>.dds.phyre`,
the plain name in each of the 15 list slots (layers 11 to 25, 132x16), the name on a banner (layer 3) and in Spiran
script (layers 8 and 9). They are stored bottom row first. There are textures for 27 codes; **code 12 (Bevelle
Temple) has them but is never listed and has no jump**, so a mod location can take it. Adding a code 27 would need
new layer entries in the 2D layout (`2d/hiku22.ahwin32`); one destination is enough for now.

**A location as a destination.** The location gets an `"airship"` key, and the NavMap gets an addition with
`"navmap": true` (content/maps/navmap.json); `tools/maps/location.py build navmap` builds it from whichever location
has the key:

```json
"airship": {"name": "Calm Basin", "entrance": 4, "near": "Calm Lands", "listed": "always"}
```

| Key | Meaning |
|---|---|
| `name` | The name in the list and on the banner, made from the game's own letters (below) |
| `entrance` | The entrance of the location's room the airship lands at (here nagi0000's 4, the Calm Lands' own landing) |
| `near` | A game destination whose globe position and camera the location uses (default Calm Lands) |
| `listed` | `"always"` (the default), or a mod save value's name: listed while it is not 0 (a quest sets it) |
| `label`, `banner`, `spiran` | PNGs (512x64, beside the location file) for the list name, the banner and the Spiran name |

The build adds to `hiku2100`: the location's code at the end of the list, behind `0xF002(key)` (the mod answers from
`listed`); in every switch that has a case for `near`, a case for code 12 copied from it (where the switch has a case
for 12 already, Bevelle's, its test goes to the copy), with code 12's sprites, and in the jump case `0xF001(key)`
before `0x0011(host room, entrance)`, as an exit into a location does. It writes code 12's 18 name textures.

**Names from the game's own letters.** `name` is written with letters cut, at build time, from the game's other 25
names: in the list textures a letter's core is its opaque pixels brighter than 120, in the banners its pixels 100
brighter than the empty bar, and 25 of the names have every core apart. Each letter is cut halfway to its neighbours,
keeping its outline and shadow, and set at the game's own spacing (median gaps). The letters known are
`'.12BCDFGHIKLMOPRSTZabcdeghijklmnoprstuz`; a name with others (no `w`, `f`, `v`, `y`, ...) needs `label` and
`banner` PNGs. The banner's empty bar is code 0's with its alpha raised to the named banners' (their bar is less
see-through). The Spiran script is cursive (its letters join), so it cannot be cut: without `spiran` that name is
blank. `python tools/maps/airship.py label "<name>" out.png` writes both images to look at. Nothing of the game's
goes into git.

Limits: one destination (code 12); the list shows it last; a name longer than the texture is refused, as is a second
location with `"airship"`, an entrance the room does not have and an unknown key.

### Results (2026-12-12, save 87, nothing saved)

Test: `calm_backdrop` as "Calm Basin" (`listed: "always"`, entrance 4, near the Calm Lands).
- `warp hiku2100 0`: "scene 382 set up with the additions of navmap"; the game read our 18 code-12 textures.
- Opening List: "the NavMap lists calm_backdrop". "Calm Basin" is the last entry, its name indistinguishable from the
  game's; with the cursor on it the globe turns to the Calm Lands. Choosing it asks "Proceed?" as for any destination;
  the bar's Spiran name for it is blank.
- Yes: "an exit leads to calm_backdrop (room 223)", "scene 223 set up as calm_backdrop (files of nagi0000)"; the
  party stands at the Calm Lands agency.

## Next (C2, C3)

- **Blender entities.** People (kind 1, lines of their own in any of the game's languages), exits (kind 2), save
  spheres and chests (in 101 of the 107 maps with chests; items, gil, key items and equipment) can be placed in
  Blender now, and an exit can lead into another mod location.
- **Geometry (C3).** Done: geometry and textures of a location's own, new objects with textures of their own (new
  segments and materials), swaying segments, cameras and effects moved with a moved map or placed in Blender (lights
  have no place to move), the places the script gives (people, exits, entrances) moved with a moved map, and new
  emitters (a second save sphere orb). C3's list is done.
- **Unused host rooms.** The exe still has unused developer rooms (`test01`…`test39`, `sample01`, `camtest0`) that
  could host locations without sharing a real map's room.
