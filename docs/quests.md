# Side quests

A side quest is one JSON file. It names the people involved, the cutscenes it plays, and a list of stages. Each stage
says what the player should do next (the quest log objective) and what happens when they do it: talk to someone, reach
a place, pick up an item, win a boss fight. The mod runs quests by itself; no C# is needed for a new quest.

There are two ways to make one:

1. **Describe it in words.** In Claude Code in this repository, run `/make-quest` and describe the quest in as much
   detail as you like: the story, who is involved and where, the dialogue, how each scene plays, what the player has
   to do, choices, the voice files you will supply, new models, boss fights, rewards. It writes the quest file with
   its cutscenes, builds and checks it, and tells you what is still needed (audio files, models, stage marks).
2. **Write the quest file** (`content/quests/src/<id>.quest.json`) and build it with
   `python tools/quest/quest.py build <file>`.

Cutscenes inside a quest use the cutscene system unchanged (docs/cutscenes.md): the same beat scripts, the same
`/make-cutscene` conventions, the same editor. A quest can also play any cutscene in `content/cutscenes/` by id.

## Files

| Folder | What | Made with |
|---|---|---|
| `content/quests/src/<id>.quest.json` | Quest source: characters, cutscene beat scripts, stages, rewards | by hand, `/make-quest` |
| `content/quests/<id>.json` | Built quest the game reads | `quest.py build` |
| `content/cutscenes/<id>_<name>.json` | The quest's cutscenes, built from its beat scripts | `quest.py build` |
| `content/bosses/<id>.json` | Boss fights | by hand, `/make-quest` |
| `content/audio/<quest id>/` | The quest's voice lines and sounds | you |
| `content/models/<name>/` | New character and boss models (not drawn yet, see below) | you |
| `content/stages/<map>.json` | A map's cast, marks and cameras: what quests and cutscenes refer to | editor (F10), Stage tab |
| `tools/quest/items.json` | Item names for `give`, `take`, `has`, `item` | generated |

Rebuilding a quest overwrites its built cutscenes: change them in the beat scripts inside the quest file, not in the
editor (or move a cutscene out of the quest into `content/cutscenes/src` and refer to it by id).

## How a quest runs

- The quest's state is one number in the mod save block (`quest.<id>`): its current stage, saved by the stage's `id`,
  so stages can be added or reordered in a released quest without moving players. **Renaming or removing a stage id**
  sends players who saved at that stage back to "not started" (the mod log says so when the save loads). Saves made
  before 2026-12-04 hold the stage's position instead; they still load.
- The first stage is **not started**: the quest is not in the quest log yet. Leaving it starts the quest; the log then
  shows the current stage's `objective`. A stage marked `complete` (or `failed`) ends the quest; reaching a complete
  stage runs the quest's `rewards`.
- `requires` is a condition the quest needs before it can start (story progress, another quest done, a flag). Until it
  holds, the first stage's handlers do not run.
- While the quest is at a stage, the stage's **handlers** wait for their event. When it happens and the handler's `if`
  holds, its actions (`do`) run in order. Actions that take time (a cutscene, a message, a fight, a wait) hold the
  rest until they finish. All quests share one queue, so two quests never play at once.
- Choices and flags connect cutscenes and quests: a cutscene's `choice` with `store`, or a `set_flag` beat, writes a
  save value; quest conditions read it (`flag`, `value`). Name save values `<quest id>.<name>`.

## The quest file

```jsonc
{
  "id": "lost_pendant",                        // snake_case; the save key is quest.lost_pendant
  "title": "The Lost Pendant",                 // quest log
  "summary": "You took back the pendant ...",  // quest log, once complete
  "note": "what the quest is about",           // for authors
  "order": 10,                                 // when two quests want the same NPC, the lower order is asked first
  "map": "nagi0000",                           // default map for characters and cutscenes
  "requires": { "quest_done": "hello" },       // optional
  "voice_dir": "lost_pendant",                 // optional: audio subfolder (default: the quest id)
  "characters": { ... },
  "cutscenes": { ... },
  "stages": [ ... ],
  "rewards": [ ... ]
}
```

### Characters

```jsonc
"characters": {
  "man":  { "cast": "man", "display": "Man in Green" },
  "mira": { "map": "nagi0000", "display": "Mira", "model": "mira", "stand_in": "man" }
}
```

| Field | Meaning |
|---|---|
| `map` | Where they are (default: the quest's `map`) |
| `cast` | Their name in that map's stage file (default: the character's own name) |
| `worker` | Or a worker index in that map |
| `display` | The name shown over their lines (in quest cutscenes and messages) |
| `model` | A new model, `content/models/<model>/`, supplied by the creator |
| `stand_in` | Who plays them until new models can be drawn (a cast name in their map) |
| `new` | A new person of the quest's own, not in the map at all (below, "New people") |

Quest characters can be used by name in the quest's cutscenes (`say`, `actor`, `on`, `with`, places). A character
played by a stand-in is added to those cutscenes' cast automatically.

**New models are not drawn yet.** Drawing new character models needs the renderer work (plan workstream A). Until then
a character with a `model` is played by their `stand_in`, and the build lists the model folders it expects.

### New people

A character with `"new"` is someone the map does not have at all. The quest build adds them to the map's script as a
person of their own (plan B4), so the game treats them as it does the map's people: they block the way, turn to the
player, and the quest's talk handlers and cutscenes direct them like anyone in the stage cast.

```jsonc
"mira": {
  "display": "Mira",
  "new": {
    "model": 8280,                          // one of the map's people's models (entities.py models <event>)
    "pos": [-660.0, 39.026, -82.0],         // game units, as `where` prints them
    "yaw": 1.2192,                          // radians; yaw a faces (cos a, 0, sin a)
    "lines": ["{LF}The Calm Lands go on for ever, don't they?"],   // optional: their talk when no handler takes it
    "stages": ["ask", "fetch"],             // optional: there only at these stages (default: always)
    "when": { "story_gte": 2400 }           // optional: and only while this holds
  }
}
```

| `new` field | Meaning |
|---|---|
| `model` | How they look: a model one of the map's people uses (until new models can be drawn) |
| `pos`, `yaw` | Where they stand and face (place them in Blender as an entity person and copy the numbers, or use `where 0` beside the spot) |
| `lines`, `lines_<lang>` | Their own talk, one message box per line, as an entity person's (docs/maps.md "Entities from Blender"). Needed for a swap-mode (`lines`) talk handler |
| `stages` | The quest's stages at which they are there |
| `when` | A condition (as in handlers) that must also hold |

- **The build.** `quest.py build` writes the quest, then builds the location their map's people go in: the map itself
  if it is a mod location, else the addition to the game map (docs/maps.md "Additions to game maps"), which it makes
  (`content/maps/<event>_people.json`) if the map has none. A map's people from every quest and the location's own
  entities all go in. After moving a person to another map, also build the old map's location
  (`python tools/maps/location.py build --all` builds every one).
- **There or not.** Their set-up asks the mod (call 0xF003) whether they are there; if not, they are hidden as the
  game's own people leave a scene (no talk, no collision, not drawn). When the quest moves on, the mod shows or hides
  them within half a second, but only once no quest actions, cutscene or talk are running, so nobody vanishes
  mid-conversation. Code: [src/ffxo.core/quest_people.cs](../src/ffxo.core/quest_people.cs).
- **Their worker** depends on the map's other additions, so the mod learns it in game (when they ask) instead of the
  quest naming it. Cutscenes list them under `"people"` (written by the build); the `people` test command lists the
  ones in the current scene.
- **Limits.** The model must be one the map's people already use. They stand still (no walk route of their own yet).

The older NPC spawner experiment (`spawn`, a figure owned by no script) stays as a test command; new people replace it
for quests.

**Tried in game 2026-12-12: works** (save 87, nothing saved). Test quest `new_face`: Mira, a new person (model 8280)
beside the agency in `nagi0000`, built into `calm_gate` (the map's addition, beside its gate) as worker 72.
- Loading the save: "scene 223 set up with the additions of calm_gate", then "new_face.mira is worker 72, there
  (stage ask)"; `where 72` gives chr 8280 at (−660.0, 39.0, −82.0), and she stands there on screen.
- `talk mira`: the quest's cutscene directs her (she turns to Tidus, a medium shot on her, her two lines with
  "Mira" over them); the quest moves to `fetch` and she stays.
- Walking Tidus up to her and pressing the action button: the game dispatches the talk to worker 72, the quest takes
  it over (a Potion taken, her thanks), the quest completes (a Phoenix Down), and **once the message closes she
  leaves** ("leaves (stage done)"). Tidus then walks through where she stood, and the action button there finds nobody.
- `warp nagi0000 4` with the quest done: "is worker 72, not there (stage done)"; nobody stands there.
- `stage new_face fetch`: she comes back within half a second, and a button press talks to her again. `reset
  new_face` brings her back for stage `ask`.

### Stages and handlers

```jsonc
{ "id": "hunt", "objective": "Find the fiend that stole the pendant ...",
  "on": [
    { "talk": "man", "do": [ { "message": "Please hurry!", "speaker": "man" } ] },
    { "near": "east_path", "radius": 15,
      "do": [ { "cutscene": "ambush" }, { "fight": "plains_shade" }, { "message": "Recovered the pendant!" },
              { "goto": "return" } ] }
  ] }
```

Each handler has exactly one event:

| Event | Happens when |
|---|---|
| `"talk": "<character>"` | The player talks to them. The NPC's own talk is skipped and the actions run (usually a conversation cutscene). With `lines`, the NPC's own talk plays instead but says these lines (`{LF}` line break, `{BREAK}{LF}` new page), and the actions run after it. |
| `"touch": "<character>"` | The player walks into them (only NPCs whose script reacts to touch) |
| `"enter": "<map>"` | The player arrives in the map (event name, e.g. `nagi0000`, or a mod location id); checked a second after arriving |
| `"leave": "<map>"` | The player leaves the map (or mod location) |
| `"near": "<mark>"`, `"radius": 12` | The player comes within `radius` game units (across the ground) of a stage mark of the current map. Fires again only after they have left and come back. |
| `"item": "<item>"` | The player gains the item (any way: a treasure, a shop, a battle) |
| `"treasure": <id>` | The player opens that treasure (ids are in the mod log: "opened treasure N") |
| `"cutscene_end": "<cutscene>"` | That cutscene has run to its end (not when it was stopped, replaced or failed) |
| `"begin": true` | The quest has just arrived at this stage |
| `"when": {condition}` | The condition becomes true (checked twice a second, not during battles or scenes) |

Other handler fields: `if` (a condition), `do` (actions), `once: true` (only the first time; remembered in the save).
Handlers are tried in order; for `talk`, the first one whose `if` holds wins. If no handler takes a talk, the NPC talks
as usual.

### Actions

| Action | Does |
|---|---|
| `{ "cutscene": "<name or id>" }` | Plays the quest's cutscene `<name>` (or any cutscene id) and waits for it to end |
| `{ "message": "text", "speaker": "<character or name>", "voice": "file.wav" }` | One dialogue page; waits for the player to close it |
| `{ "goto": "<stage>" }` | Moves the quest to that stage |
| `{ "give": "<item>", "count": 1 }`, `{ "take": ... }` | Adds or removes items (consumables, up to 99) |
| `{ "gil": 500 }` | Adds gil (negative: takes it) |
| `{ "set": "<key>", "value": 1 }`, `{ "clear": "<key>" }`, `{ "add": "<key>", "value": 1 }` | Save values |
| `{ "fight": "<boss>" }` | Starts the boss fight. The actions after it run only if the player wins; otherwise the list stops and the quest stays at its stage, so the player can try again. |
| `{ "wait": 30 }` | Waits that many frames (30 a second) |
| `{ "warp": "<place>", "entrance": 0 }` | Takes the player to a mod location (`content/maps/<id>.json`, docs/maps.md) or a map (event name), at that entrance of the place's own list. The actions after it wait for the new scene. The warp itself works in game (2026-12-04); not yet tried from a quest. |
| `{ "log": "text" }` | A line in the mod log |

Any action can have an `if` (skipped when false). `rewards` is a list of actions too (no `goto`).

Item names come from `tools/quest/items.json` (`python tools/quest/quest.py items <part of a name>`); case, spaces and
hyphens do not matter. Key items are not supported yet; use a save value (`set`) and a message instead.

### Conditions

Every field given must hold:

| Field | True when |
|---|---|
| `flag`, `not_flag` | The save value is non-zero / zero |
| `value` + `eq` / `gte` / `lte` | Compares a save value (a stored choice: 0 = the first option) |
| `story_gte`, `story_lt` | Story progress (the game's main story counter) |
| `has` + `count`, `lacks` + `count` | The party holds at least / fewer than `count` of an item |
| `gil_gte` | Gil |
| `quest_done` | Another quest is complete |
| `quest` + `at` | Another quest is at that stage |
| `map` | The player is in that map |
| `all`, `any` (lists), `not` | Combine conditions |

### Cutscenes in a quest

`cutscenes` maps a short name to a beat script (the format in docs/cutscenes.md, "Beat scripts"), without `id`. The
build writes each as `content/cutscenes/<quest id>_<name>.json`. It also:

- sets `map` to the quest's map unless the beat script gives one;
- adds the characters' `display` names to `names`;
- adds characters played by stand-ins to the cutscene's cast;
- holds the quest's characters in that map still for the scene (`hold`), so someone walking a route does not wander
  into a shot;
- finds voice and sound files in `content/audio/<voice_dir>/` when the name has no folder (`"voice": "man_01.wav"`
  becomes `lost_pendant/man_01.wav`).

A talk cutscene starts where the player stands: open with the NPC turning to the player (`face`), the first shot set
while the screen is black, and close by handing the camera back (`reset`).

### Voice acting

Voice lines are files the creator supplies: put them in `content/audio/<quest id>/` with the names the quest uses. The
build lists every file still missing ("Audio still needed"); until a file exists its line plays silent. Voices must be
original recordings or licensed for the mod; no AI clones of the original cast.

## Bosses

```jsonc
// content/bosses/plains_shade.json
{
  "id": "plains_shade",
  "name": "Plains Shade",
  "encounter": "nagi:0",            // the stand-in fight: <btl.bin field name>:<formation>
  "transition": 0,                  // screen transition into the battle
  "model": "plains_shade",          // new model (not drawn yet)
  "monsters": [
    { "slot": 0, "name": "Plains Shade", "hp": 6000, "mp": 300, "overkill": 1500,
      "strength": 30, "defense": 20, "magic": 25, "magic_defense": 30, "agility": 18, "luck": 15,
      "evasion": 0, "accuracy": 0,
      "weak": ["holy"], "resist": [], "absorb": ["ice"], "immune": [] }
  ]
}
```

The mod cannot add new monsters yet (new models and AI). A boss is an existing battle formation, the **stand-in
encounter**, whose monsters get the boss's stats, elements and name. The fight starts the way the game's own scripted
battles do (`MsBattleLabelExe`), from the field, after the actions before it have finished.

- **Choosing the stand-in:** every battle writes `Battle: encounter <field>:<formation>` to the mod log, so fight the
  battle you want once and copy the name. The command `battles [prefix]` lists every field and formation.
- `slot` is the monster's place in the formation (0 = the first). Unset stats keep the stand-in's. Elements: fire,
  ice, thunder, water, holy.
- The name override is best effort: the battle menus may read the name from elsewhere.
- Drops, AP and gil from the stand-in are unchanged; give rewards with quest actions after the fight.
- Losing is a game over, as in any battle.

## Testing

With a Debug deploy and a save in the quest's map, write commands to `fahrenheit/ffxo_quest.cmd` (read every second):

| Command | Does |
|---|---|
| `quests` | Logs every quest's stage and what it listens for, and what is running |
| `stage <quest> <stage id or number>` | Jumps a quest to a stage (runs its `begin` handlers and, for a complete stage, the rewards) |
| `reset <quest>` | Back to not started, its own save values (`<quest>.*`) cleared and its queued actions dropped |
| `reset` | All quests back to not started |
| `set <key> [value]` | Sets a save value |
| `talk <character or worker>` | As if the player pressed confirm at that NPC (quest characters by name) |
| `fight <boss>` | Starts a boss fight now |
| `battles [prefix]` | Lists btl.bin fields and formations |
| `battle <field>:<n>` | Starts that fight now (a location's own formation when it has one; docs/battles.md) |
| `encounter <group> [distance]` | Runs the game's random battle check in that group of the current map (docs/battles.md) |
| `btltable <field>` | Logs the live encounter table's bytes for a field |
| `cs <id>` | Plays a cutscene |
| `maps` | Lists the mod locations and the current one |
| `warp <place> [entrance]` | Goes to a mod location or a map |
| `spawn <model hex> [x y z]`, `despawn` | The NPC spawner experiment (works: a figure with no script of its own, beside the party leader or at x y z; docs/re/ffx-exe.md) |
| `people` | The new quest people of this scene: their workers and whether they are there |
| `subtitles on\|off` | The Settings screen's Subtitles row: off hides the text of voiced lines |

The inspector (F9) "Quests" section shows each quest's stage and handlers, with Reset and Next stage buttons. Quest
files are reloaded when they change. The quest log is the "Quests" entry of the main menu.

## Seen working, and not yet

Tested in game on 2026-12-04 (save 87, nagi0000), playing `lost_pendant` start to finish and `hello` again:

- Scene-mode talk: the man in green's own talk is skipped and the quest's conversation plays (speaker names, two-page
  lines, emotions, the native choice window). Declining sets the flag; talking again plays the "ask again" scene, and
  accepting there starts the quest (offer → hunt).
- A reminder `message` at the next stage; `near` a stage mark (fired within half a second of arriving); the ambush
  cutscene; the boss fight started from the field with the stand-in formation (`nagi00:0`), the HP/stat overrides
  written and holding, and the boss name shown in the target window ("Plains Shade"); after the victory, the next
  actions ran (message, goto).
- The return conversation, `complete`, and the rewards (Megalixir, +1500 gil, message).
- `take`, negative `gil`, `when`, `set`, `begin` handlers, a conditional `goto`, rewards on another quest (a probe).
- Swap-mode talk (`hello`): the NPC's own talk with the quest's line, then the Elixir and the stage change once his
  script gave control back.
- Missing voice files are logged and the lines play silent.

Not yet tested: `touch`, `enter`, `leave`, `item`, `treasure`, `cutscene_end` and `once` handlers, a failed stage,
escaping from a boss fight, the quest log page with the new quests, a save and reload in the middle of a quest.
Boss elements and stats other than HP were written but not checked in battle (the test party won in a few hits).
