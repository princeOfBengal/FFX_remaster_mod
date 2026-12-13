# Cutscenes

The mod plays cutscenes by driving the game's own event-script functions: fades, the real camera, actors, motions, the
neck look-at, native message and choice windows, and sound. A cutscene is a JSON file. There are three ways to make one:

1. **Describe it in words.** In Claude Code in this repository, run `/make-cutscene` and give it the dialogue script and
   a description of how the scene plays. It writes a beat script, builds and checks the timeline, and tells you how to
   watch it.
2. **Write a beat script** (`content/cutscenes/src/<id>.beats.json`): the scene as a list of steps in order. Build it
   with `python tools/cutscene/cutscene.py build <file>`.
3. **Edit in game** with the cutscene editor (F10). It edits timelines directly and saves into the repository on Debug
   deploys.

The runtime only reads timelines (`content/cutscenes/<id>.json`). Beat scripts are the source for option 1 and 2;
editing a timeline in game does not change its beat script, so rebuild only if you want to discard in-game edits.

## Files

| Folder | What | Made with |
|---|---|---|
| `content/cutscenes/<id>.json` | Timelines the game plays | editor, `cutscene.py build` |
| `content/cutscenes/src/<id>.beats.json` | Beat scripts (sequential source) | by hand, `/make-cutscene` |
| `content/stages/<map>.json` | A map's cast (names for its actors), marks (named places) and camera presets | editor, Stage tab |
| `content/characters/*.json` | Per character model: named motions, bone aliases, named faces, emotion presets | editor, Characters tab |
| `content/characters/default.json` | Emotions every character can use | by hand |
| `content/audio/` | Audio supplied ahead of time: `.wav`, `.mp3`, `.wma` | you |

Debug deploys make the game read and write these folders in the repository (`fahrenheit/ffxo_content_dir.txt`), and
changed files are reloaded within two seconds. Release builds copy them into the mod's `resources` folder.

Never put files ripped from the game (or from other games) in `content/`. Audio must be yours or licensed for the mod.

## Units and space

- Time is in **frames, 30 per second**. Every key has a time `t`. Keys that **wait** (fades, dialogue, choices, and any
  key with `"wait": true`) hold the clock: `t` counts only frames in which nothing is waited on. A dialogue line can
  take as long as the player likes without moving anything else.
- Positions are **game space**, as the inspector shows them: `[x, y, z]`, **Y points down** (a smaller Y is higher).
- Yaws are radians. Facing yaw `a` looks along `(cos a, 0, sin a)`.
- Places can be written three ways wherever a place is expected: a name (a stage mark, or someone in the cast, meaning
  where they stand now), `[x, y, z]`, or (only for `face`) a yaw number.

## Timeline format

```json
{
  "id": "hello_farewell",
  "note": "what it is for",
  "map": "nagi0000",
  "lock_control": true,
  "cast": { "clerk": 31 },
  "tracks": { "script": [ { "t": 0, "fade": "out", "frames": 15 }, ... ] }
}
```

`cast` adds names for workers (`-1` is the party leader); the stage's cast applies too, and `player` always means the
party leader. `keep_motion` (optional) lists cast names whose own scripts keep animating them, and `hold` (optional) cast names held still for the scene without being directed (see "Actors" below). Track names only group keys for people; keys at the same frame run in the order they are listed within a
track. One key may do several things; a waiting action holds the keys after it.

### Key fields

**Common:** `t` (frame), `frames` (duration of whatever the key starts: fade, camera move, glide, pose blend, audio
fade), `wait` (hold the clock until the key's action finishes), `note`.

**Screen:** `fade`: `"out"` (to black) or `"in"`. Waits by default.

**Camera** (one of these per key; the map's camera comes back at `reset` and at the end):

| Field | Meaning |
|---|---|
| `eye`, `target` | Camera position and the point it looks at |
| `camera` | A stage camera preset by name |
| `shot` | Framed on actors as they stand when the key runs: `extreme_close` (the face), `close` (head and shoulders), `medium` (waist up), `full` (the whole body), `wide` (small in the surroundings) (on `on`; the distance follows the map's lens), `over_shoulder` (behind `with`, looking at `on`), `two_shot` (`on` and `with` side by side) |
| `on`, `with` | Cast names for the shot |
| `angle` | Degrees around the subject from the way it faces: 0 in front, 180 behind, ±90 its sides. For the two-actor shots, the sign picks the side |
| `height` | Camera height above the framed point, in subject heights (default 0.05) |
| `distance` | Override the shot distance (game units) |
| `follow` | Keep framing the subject every frame until the next camera key |
| `reset` | Hand the camera back to the map |

`frames` > 1 moves the camera there smoothly; 0 or 1 cuts.

**Actors:** `actor` (cast name) or `worker` (index), then any of:

| Field | Meaning |
|---|---|
| `pos` | Place the actor (a mark also turns it to the mark's facing) |
| `face` | Turn to a yaw, or toward a place or actor |
| `walk_to` | Walk there with its own walk motion. `"wait": true` holds the clock until it arrives |
| `move_to` | Glide there in a straight line over `frames` (no walk motion) |
| `look_at` | Turn the head toward an actor or place (the game's neck control); `"none"` lets go |
| `motion` | Play a motion id, `(owner chr id << 16) \| number`; `"wait": true` waits until it ends |
| `anim` | Play a motion by its name in the character library |
| `motion_speed` | Motion playback speed (1 normal) |
| `idle` | Back to the standing idle (for an actor in `keep_motion`: back to its own script's motions) |
| `emotion` | Apply an emotion preset (character library first, then `default.json`) |
| `expression` | A named face from the character library |
| `face_tex` | Raw face texture animation `[a, b]` (script call 0x5078) |
| `pose` | Extra bone rotations on top of the motion: `{ "head": [x, y, z] }` in degrees, by alias or joint number, blended over `frames`. `head`, `neck`, `chest`, `spine` and the arms (`l_`/`r_` + `shoulder`, `upper_arm`, `forearm`, `hand`, `l_` = the character's own left) work on every character (found from the skeleton) |
| `pose_space` | `"joint"` (default): about each joint's own axes, which point differently on every joint; `"body"`: X bows forward (negative leans back), Y turns, Z tilts sideways, the same on every character. On an arm, negative X swings it forward and up, +Z lifts the right arm out to the side and −Z the left |
| `pose_clear` | Blend all bone rotations of the actor away over `frames` |
| `hide` | Hide or show the actor |

Actors named in a cutscene are held while it plays: their own scripts cannot walk, turn or animate them. When the
cutscene starts, each one (other than the party leader) stops where it is and stands in its idle motion, so a wandering
NPC does not walk in place or sit down mid-scene. To have someone stay as their map script has them (seated at a table,
working), list them in the cutscene's `keep_motion`; or play the motion you want with `motion`/`anim`. People the
cutscene does not direct go on with their own scripts; a bystander who walks a route nearby can wander into a shot
partway through a line, so list them in `hold` to stop them where they are for the scene (quest cutscenes hold the
quest's characters in that map automatically).

Motion ids for an actor: `motions <worker>` in the command file logs what it can play. Most townspeople share one
bundle; for the nagi0000 man in green (bundle `0x6004`) `0x60041001` is standing, `0x6004101C` a gesture, `0x6004106B`
arms crossed, `0x6004107D` sitting on the ground, `0x600410BA`/`0x600410DC` kneeling and getting up. Name the ones you
use in the character library so beat scripts can say `"anim": "sit"`.

**Dialogue:** `text` (`{LF}` new line, `{BREAK}{LF}` new page; about 45 characters per line, 3 lines per page),
`speaker` (shown as a coloured first line), `voice` (audio file played with the line, stopped when it closes), `auto`
(close by itself after this many frames instead of waiting for the player), `win` (window 0..7), `at` (`[x, y, align]`,
default `[256, 448, 4]`). Waits by default. With the Settings screen's Subtitles off, a line with a `voice` shows no
window and lasts as long as its voice (or its `auto` frames); lines without a voice always show.

**Choices:** `choice` (option texts, up to 4), `prompt` (a title line), `branches` (a label per option, or null to carry
on), `store` (a mod save key that receives the chosen index, 0-based), `win`, `at`. Waits until the player picks.

**Flow:** `label` (a name to jump to), `goto` (jump to a label; with `if_flag` only when that mod save key is non-zero,
or equals `equals`), `set_flag` with `value` (default 1), `end` (stop here). Jumps go to the label's own key, so lay
branches out one after another and end each with a `goto` to a common label.

**Audio:** `play` (file in `content/audio`), `channel` (default `music`; playing on a busy channel replaces it; `voice`
uses the game's Voice volume, others the Music volume), `volume` (0..1), `loop`, `frames` (fade in), `stop` (channel or
`all`, fading out over `frames`), `sfx` (a game sound effect id), `bgm_fade` (fade the game's own music out over this
many frames). A `volume` key with a `channel` and no `play` fades that channel to the new volume. All cutscene audio
stops when the cutscene ends.

## Beat scripts

A beat script is the scene in order. Each beat starts when the one before it has finished: waiting keys (fades,
dialogue, choices, walks) hold it, and timed actions (camera moves, glides, pose blends, fades of audio) are waited out
unless the beat says `"overlap": true`. `hold` adds a pause in frames.

```json
{
  "id": "demo_v2",
  "map": "nagi0000",
  "note": "...",
  "names": { "man": "Man in Green", "tidus": "Tidus" },
  "beats": [
    { "do": [ { "fade": "out", "frames": 15 }, { "actor": "man", "pos": "man_spot", "face": "tidus" },
              { "shot": "two_shot", "on": "man", "with": "tidus" }, { "fade": "in", "frames": 20 } ] },
    { "hold": 20 },
    { "say": "man", "line": "You again!", "emotion": "happy", "look_at": "tidus", "shot": "close", "angle": 15 },
    { "choice": ["Sure.", "Sorry."], "branches": ["yes", "no"], "store": "demo.choice" },
    { "label": "yes" },
    { "say": "man", "line": "Thank you!" },
    { "goto": "after" },
    { "label": "no" },
    { "say": "man", "line": "Oh... another time." },
    { "label": "after" },
    { "do": [ { "camera": "agency_wide", "frames": 90 }, { "actor": "man", "walk_to": "east_path", "wait": false } ], "hold": 30 }
  ]
}
```

Top-level fields: `id`, `map`, `note`, `names` (display names for speakers), and the timeline's own `lock_control`,
`cast`, `keep_motion` and `hold`, which are copied into the timeline. A beat is one of:

- `{ "do": [keys...] }`: keys that start together, in order (waiting keys hold the ones after them).
- `{ "say": "<cast name>", "line": "..." }`: a dialogue line. The speaker's display name comes from `names` (or
  `speaker`). Optional in the same beat: `emotion`, `anim`, `motion`, `look_at`, `face`, `expression`, `pose`,
  `walk_to`, `pos` (applied to the speaker first), `shot` with `on` (default the speaker), `with`, `angle`, `height`,
  `distance`, `follow`, `shot_frames` (camera move time), and `voice`, `auto`, `win`, `at`, `wait` for the line.
- Any single key's fields directly (`{ "actor": "man", "walk_to": "door" }`, `{ "choice": [...] }`, `{ "label": "x" }`,
  `{ "goto": "x" }`, `{ "set_flag": "k" }`).

Plus on any beat: `hold`, `overlap`, `note`. Keys in beats have no `t`; the builder computes it and puts everything in
one `script` track in order. A walk in a beat waits for the walker to arrive unless the key says `"wait": false`.

## The tool

```
python tools/cutscene/cutscene.py stage nagi0000          # cast, marks, cameras, emotions, motions, audio
python tools/cutscene/cutscene.py build content/cutscenes/src/demo_v2.beats.json
python tools/cutscene/cutscene.py check content/cutscenes/hello_farewell.json
python tools/cutscene/cutscene.py timeline content/cutscenes/demo_v2.json
```

`check` reports unknown fields and names (cast, marks, cameras, labels, emotions, named motions, bone aliases), missing
audio files, lines too long for the window, dialogue over a black screen and a scene that ends black.

## Playing and testing

- Command file (`fahrenheit/ffxo_quest.cmd`): `cs <id>` plays, `cs stop` stops (closing a page or choice left open), `cs try {key}` plays one key as a
  one-frame cutscene (for camera cuts and placement; motions, poses and looks are undone when it ends),
  `motions <worker>` logs the actor's chr, playing motion and every motion id it can play.
- `content/cutscenes/src/test_v2.beats.json` exercises one feature per dialogue line (motions, joint poses, look-at,
  face textures, hide, every shot type) on the nagi0000 man in green: play it and step with Enter.
- `test_body` turns `head`, `neck`, `chest` and `spine` one body axis at a time on the man in green and Tidus, from
  the side; `test_emotions` plays every default emotion on each of them; `test_fixes` checks a `two_shot` and
  `full` shots that have to move past the agency stall and the other actor, then turns each arm bone on both.
- Editor (F10), Timeline tab: choose, Play, or Play from frame; Check lists the same problems as the tool.
- Quests play cutscenes as actions, and can contain their own beat scripts (docs/quests.md).

## Building the stage and character data

**Stage tab** (in the map): Create stage file; name actors from the "actors here" list (nearest Tidus first); stand
Tidus somewhere and "Mark where Tidus stands"; fly the camera (edit mode) and save presets. Save stage.

**Characters tab:** choose an actor. Create its library (named by character), then:

- **Motions:** "List loaded motions" shows every motion the actor can play now (its own and its shared bundles). Click
  one to play it; type a name and press "name" to keep it. "Name the playing motion" names whatever it plays now, for
  example a gesture the map's own script plays.
- **Bones:** slide through the joints (a ring marks the chosen one on screen), drag the rotation to see it live (tick
  "Body axes" to rotate as `pose_space: "body"` does), and name joints. `head`, `neck`, `chest`, `spine` and the arms
  (`l_`/`r_` + `shoulder`, `upper_arm`, `forearm`, `hand`; `l_` is the character's own left) are found automatically
  (shown under the slider); name them only to point an alias at another joint.
- **Face and head:** try face texture settings (`[a, b]`) and keep the ones that read as expressions; test look-at.
- **Emotions:** "Save from what this actor shows now" stores the playing motion, face and the joint rotation as a
  preset for this character.

Save the library. Emotions in `default.json` use `head`, `neck`, `chest` and `spine` in body axes, so they work on any
character; a library can override an emotion by name.

## What has been seen working, and what not yet

Seen in game (nagi0000, 2026-12-03): placement at marks, turning, the stage camera presets and camera moves, every shot
type (`extreme_close`, `close`, `medium`, `full`, `wide`, `over_shoulder`, `two_shot`), `follow`, dialogue with speaker
names, the native choice window with branches, `store`/`set_flag`/`goto`, cutscene music (loop, fade out) and sound
effects, every listed motion of the man in green, `idle`, `hide`, `walk_to` waiting for arrival, the cast standing still
for the whole scene, the camera handed back and control restored at the end.

Bone poses and the default emotions, seen 2026-12-03 on Tidus and the man in green: every emotion in `default.json` reads
(chin up for happy and surprised, head bowed for sad and tired, a turn or tilt for worried, thoughtful and embarrassed).
They are small movements on top of the motion: for big body language use motions (`motion`/`anim`).

Arm bones and clear shots, seen 2026-12-04 in nagi0000: `r_upper_arm` Z 60 lifts the right arm out (Tidus and the man),
`l_upper_arm` X −60 swings the left arm forward, `l_forearm` X −70 bends the left elbow. The `two_shot` of the man and
Tidus moves to the other side of the stall and frames both; `full` shots on each swing past the other actor and the
fence (by 20° on Tidus, 60° on the man).

Not yet confirmed: the face texture call (0x5078) on an NPC (no visible change on the man in green, which may simply
lack face animation) and the neck look-at (tested only where the actor already faced its target).

Shots keep clear of scenery and people. Before a shot is used, the line of sight to everyone in it is checked against
the map's walkable floor (a stretch with no floor under it is taken to be a prop or wall) and against the other actors
standing nearby. If anything is in the way, the shot moves to the other side (`two_shot`, `over_shoulder`) or swings
around its target, by up to 120° (15° for `over_shoulder`; `extreme_close`, `close` and `medium` stay within 75° of
the subject's front, so they never show the back of a head). The least-changed clear view wins, and the log says what
moved (`moved to see past scenery or people`). A shot that follows its subject keeps the side it started on. The floor is
only a stand-in for scenery: a thin prop over walkable ground (a rope, a banner, a post) is not seen, so check the shot
in game and set `angle`, or use a stage camera, where it still shows a prop. `two_shot` sets its distance from the
game's lens so both people fit.
