---
name: make-cutscene
description: Create or revise an in-game cutscene for the FFX overhaul mod from a dialogue script and a plain-language description of how the scene plays (camera, positions, movement, animations, emotions, look-at, choices and branches, music and voice files). Writes a beat script in content/cutscenes/src, builds and validates the timeline with tools/cutscene/cutscene.py, and explains how to watch it in game. Use when the user asks to make, write, stage, direct, block out or change a cutscene or scene, or gives dialogue they want played in game.
---

# Make a cutscene

The cutscene system and its full format are in `docs/cutscenes.md`. Read it before writing anything; it is the reference
for every field. This skill turns a creator's dialogue script and description into a playable cutscene.

## Inputs to gather

From the user's message (ask only for what is missing and cannot be defaulted):

1. **Map**: the event name (e.g. `nagi0000`). If they name a place instead, find the stage file whose note matches; if
   none exists, say a stage file must be made in game first (F10, Stage tab) and stop.
2. **Dialogue script**: who says what, in order. Keep the creator's words exactly; only add `{LF}` line breaks.
3. **Direction**: how it plays: where people stand and move, what the camera does, gestures, feelings, looks, pauses,
   choices and what each option leads to, music and sounds.
4. **Id**: snake_case name; derive one if not given.

## Steps

1. Read what the stage offers:
   `python tools/cutscene/cutscene.py stage <map>`
   This lists cast names, marks, camera presets, emotions, named motions and faces per character, and audio files with
   their lengths. Use only these names. If the direction needs a place or actor the stage lacks, use `[x, y, z]`
   relative to known marks (game space, Y down: smaller Y is higher; ground in the note) and tell the user which marks
   or cast entries to add in the Stage tab to make it exact.
2. Write `content/cutscenes/src/<id>.beats.json` (format: "Beat scripts" in docs/cutscenes.md). Translate the direction
   beat by beat:
   - **Open and close cleanly.** Start with a fade out, set positions and the first shot while black, fade in. End by
     handing the camera back (`reset`) under a fade, or with a wide shot, and stop music with a fade.
   - **Camera.** Prefer `shot` framing on actors (they follow positions and heights): `close`/`extreme_close` for
     emotional lines, `medium` for conversation, `over_shoulder` for exchanges (on = the speaker, with = the listener),
     `two_shot` to show both, `wide`/`full` or stage presets for establishing shots. Vary `angle` (about ±15 to ±40)
     between consecutive lines so cuts read. Use `shot_frames`/`frames` for slow pushes and pans (30 to 120 frames);
     cut (1 frame) between speakers.
   - **Blocking.** `pos` at marks while the screen is black; `walk_to` for on-screen movement (waits for arrival in
     beats), `move_to` with `frames` for small adjustments, `face` toward whoever they address, `look_at` for glances.
     Release looks (`"look_at": "none"`) when the moment passes. Everyone in the scene starts it standing in their
     idle motion; if the direction has someone stay as the map has them (seated, working), add them to the beat
     script's top-level `keep_motion` list, or play a named sitting motion on them. Anyone in the stage cast who walks
     a route near the scene but has no part in it goes in the top-level `hold` list, so they stay out of the shots.
   - **Feeling.** Map the description's emotional words to the stage's emotions (`happy`, `sad`, `angry`, `surprised`,
     `worried`, `thoughtful`, `embarrassed`, `determined`, `laughing`, `tired`, `neutral`, plus any per-character
     ones). Put the emotion on the line where it changes, not on every line; return to `neutral` at the end of a mood.
     The default emotions work on every character (head, neck, chest and spine are found from the skeleton) but are
     small: head and upper-body angles. Use named motions (`anim`) for bigger gestures, only if the stage lists them
     for that character. For a one-off gesture, a `pose` with `"pose_space": "body"` (X bows forward, negative leans
     back, Y turns, Z tilts) on `head`, `neck`, `chest` or `spine`, or on the arms, also found on every skeleton:
     `l_`/`r_` + `shoulder`, `upper_arm`, `forearm`, `hand` (`l_` is the character's own left). On an arm, negative X
     swings it forward and up, +Z lifts the right arm out to the side and −Z the left.
   - **Timing.** Dialogue waits for the player, so pace with `hold` (frames) for silences and reactions: about 10 to 20
     for a beat, 30 to 60 for a meaningful pause. 30 frames = 1 second.
   - **Choices.** `choice` with `branches` labels; lay each branch out after it, each ending in `goto` a common label
     (the last branch can fall through). Use `store`/`set_flag` with a `<id>.<name>` key when later scenes or quests
     should remember the outcome.
   - **Audio.** Only files listed by `stage`. Music: `play` on `music` with `loop`, a fade in (`frames` 30 to 60) and a
     modest `volume` (0.4 to 0.7). Voice lines: `voice` on the `say` beat. If the user mentions audio that is not in
     `content/audio`, leave it out and tell them the file name to add.
   - **Text.** About 45 characters per line, 3 lines per page; split longer lines with `{LF}` at natural breaks and
     pages with `{BREAK}{LF}`. Give speakers display names in `names`.
3. Build and check:
   `python tools/cutscene/cutscene.py build content/cutscenes/src/<id>.beats.json`
   It writes `content/cutscenes/<id>.json`, prints the timeline and lists errors and warnings. Fix every error and every
   warning that is not deliberate, and rebuild until clean.
4. Read the printed timeline against the user's description, line by line: every line of their script appears in
   order, every direction is represented, branches lead where they should. Fix and rebuild if not.
5. Report to the user:
   - the files written;
   - the scene as a short numbered outline in plain words (shots, movement, feelings, choices), not JSON;
   - anything approximated or left out and why (missing marks, characters without named motions or bone aliases so
     emotions only partly show, missing audio);
   - how to watch it: with a Debug deploy and the game in that map, write `cs <id>` to the command file
     (`fahrenheit/ffxo_quest.cmd`) or open the editor (F10), choose it and press Play. Edits saved in the editor go
     to `content/cutscenes/<id>.json`; rebuilding the beat script overwrites them.

## Revising

For "make the camera closer on her line", "add a pause", "make him angry here": edit the beat script, rebuild, and show
only what changed in the timeline. If the user has edited the timeline in game since (the timeline file is newer than
the beat script, or its keys are no longer in one `script` track), edit the timeline JSON instead and run
`cutscene.py check` on it, so their in-game work is kept.

## Rules

- Never invent cast names, marks, camera presets, motion names or audio files; use what `stage` lists, or coordinates.
- Keep the creator's dialogue verbatim apart from line breaks.
- Do not copy dialogue or audio from the game or from other games into new cutscenes unless the user supplies it and
  says it is theirs to use.
- Do not deploy, launch the game or commit unless the user asks.
