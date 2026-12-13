---
name: make-quest
description: Create or revise a side quest for the FFX overhaul mod from a plain-language description of the quest (story, characters and where they are, dialogue and how each scene plays, what the player must do, choices, completion and failure, rewards, voice files the creator will supply, new character models, boss fights). Writes the quest file with its cutscenes in content/quests/src, any boss files in content/bosses, builds and validates with tools/quest/quest.py, and explains how to test it in game. Use when the user asks to make, write, design, add or change a side quest, quest, mission, errand or boss fight for the mod.
---

# Make a side quest

The quest system and its full format are in `docs/quests.md`; quest cutscenes use the cutscene format in
`docs/cutscenes.md` and the scene-writing rules of the `make-cutscene` skill (`.claude/skills/make-cutscene/SKILL.md`).
Read all three before writing anything. This skill turns a creator's description into a playable quest.

## Inputs to gather

From the user's message. Ask only for what is missing and cannot be defaulted, in one short list:

1. **Where:** the maps (event names, e.g. `nagi0000`). For a place name, find the stage file whose note matches
   (`python tools/quest/quest.py maps`). A map without a stage file needs one made in game first (F10, Stage tab).
2. **Who:** every character, where they stand, their display name. Each is in the map's stage cast, stands in for
   someone who is (`stand_in`), or is a **new person** the map does not have (`"new"`, docs/quests.md "New people"):
   a place (`pos` in game units, `yaw`), a look (one of the map's people's models:
   `python tools/maps/entities.py models <event>`), and the stages at which they are there. Ask for the place if the
   creator gave none in words you can map to a stage mark (a mark's position works as `pos`).
3. **What the player does,** step by step: this becomes the stages. Each step needs a way to notice it is done (talk,
   reach a place, get an item, win a fight, a condition).
4. **The story and dialogue** of each scene, and how it plays (camera, movement, feelings, choices).
5. **Completion, failure, rewards.**
6. **Voice:** whether lines are voiced, and file names if the creator has them.
7. **New models** and **bosses** (stats, elements, the stand-in fight if the creator knows it).
8. **When it becomes available** (story point, after another quest).
9. **Id:** snake_case; derive one from the title if not given.

## Steps

1. See what the maps offer:
   `python tools/quest/quest.py maps` and, per map, `python tools/cutscene/cutscene.py stage <map>`
   (cast, marks, cameras, emotions, motions, audio). Use only these names. Places the player must reach become stage
   marks (`near`); if one is missing, tell the user which mark to add in the Stage tab and where.
2. Plan the stages, in order:
   - Stage 0 is "not started": its handlers offer the quest (usually `talk` to the giver, a conversation cutscene with
     a choice). Leaving it puts the quest in the log.
   - One stage per thing the player must do next, each with an `objective` written for the quest log, as an
     instruction ("Bring the pendant back to the man in green at the Calm Lands travel agency.").
   - A final stage with `"complete": true`; a `"failed": true` stage if the quest can be failed.
   - Repeat visits: give each stage a short `talk` handler for the giver (a reminder `message`), so talking again
     does not replay the whole scene. A declined offer sets a flag; a second `talk` handler with `if` on that flag
     plays a shorter "ask again" scene.
3. Write the cutscenes as beat scripts under the quest's `cutscenes`, one per scene, following the make-cutscene rules
   (open and close cleanly, shot variety, emotions where the mood changes, holds for pauses, about 45 characters a
   line). Talk scenes start where the player stands: the NPC turns to the player (`face`) under a fade, the first shot
   is set while black, and the scene ends with `reset`. Use the quest characters' names as actors. Keep the creator's
   dialogue words exactly.
   - Choices: `choice` with `branches`, and a `set_flag` (or `store`) with a `<quest id>.<name>` key in each branch
     whose outcome the quest needs; the stage's actions then test it (`"if": { "flag": ... }`).
   - Voice: `voice` on each voiced line, file names like `<speaker>_<scene>_<nn>.wav` (or the creator's), no folder:
     the build looks in `content/audio/<quest id>/`.
4. Bosses: write `content/bosses/<id>.json` (docs/quests.md, "Bosses"). If the creator did not name the stand-in
   fight, pick a plausible field for the map (the btl.bin field names are usually the map's prefix, e.g. `nagi`) and
   say it must be confirmed in game with the `battles` command or from the log line of a real fight there. Translate
   the creator's description into stats (HP, strength, magic, defenses, agility, elements); say what you assumed.
   Put the fight in an action list with the scene before it and what happens after a win after it.
5. Rewards: items by name (`python tools/quest/quest.py items <name>`; consumables only), gil, and a `message` saying
   what was received.
6. Write `content/quests/src/<id>.quest.json`, then build:
   `python tools/quest/quest.py build content/quests/src/<id>.quest.json`
   It writes the quest and its cutscenes, prints the quest as an outline and every cutscene's timeline, and lists
   errors, warnings and the audio files still needed. With new people it also builds the map they stand in (making
   `content/maps/<event>_people.json` if the game map has no addition yet); run it from the repo's `.venv`. Fix every error and every warning that is not deliberate;
   rebuild until clean.
7. Read the outline and timelines against the description: every step is a stage, every scene and line appears in
   order, every choice leads where it should, the quest can always be finished (no stage without a way on), rewards
   are right.
8. Report to the user:
   - the files written;
   - the quest as a short numbered walkthrough in plain words (what the player does, what they see, choices), not JSON;
   - what the creator still has to supply: the audio files list from the build, model folders
     (`content/models/<name>/`) and that new models are not drawn yet (stand-ins play them), the boss stand-in fight
     to confirm;
   - anything approximated or left out and why (missing marks or cast, a new person's look borrowed from the map's
     people, key items, effects the director cannot do yet);
   - how to test it: Debug deploy, load a save in the map, then the steps (talk to X, walk to Y) or commands in
     `fahrenheit/ffxo_quest.cmd`: `quests`, `talk <character>`, `stage <id> <stage>`, `reset <id>`, `fight <boss>`; the quest log is
     the main menu's "Quests" entry.

## Revising

For "make him angrier when you decline", "add a second fight", "give a Megalixir instead": edit the quest source,
rebuild, and show only what changed in the outline. Do not edit the built files (`content/quests/<id>.json`,
`content/cutscenes/<id>_*.json`): the next build overwrites them.

Do not commit unless asked. Never put game files or files ripped from other games in `content/`.
