# FFX Overhaul (working title)

A set of [Fahrenheit](https://github.com/fahrenheit-crew/fahrenheit) mods for *FINAL FANTASY X HD Remaster* (Steam):
next-generation character models, side quests and cutscenes, new locations, and an in-game settings menu.
See [IMPLEMENTATION_PLAN.md](IMPLEMENTATION_PLAN.md) for the full plan.

## Rules for this repo
- **No game files.** Nothing extracted or derived from the game's VBF archives or executables is ever committed.
  `.gitignore` blocks the common formats; double-check anything new.
- **Original assets only.** No assets ripped from FF7 Remake or any other game.
- **Fahrenheit does not accept AI-assisted issues or pull requests.** Keep AI-assisted work in this repo;
  anything sent upstream must be written by a person.

## Lab setup
All development runs against a clean copy of the game, never the Steam install.

| Step | Command |
|---|---|
| 1. Copy the game to the lab folder (`lab.config.json`) | `scripts\setup-lab.ps1` |
| 2. Record binary hashes (once per game build) | `scripts\verify-baseline.ps1 -Record` |
| 3. Install Fahrenheit into the lab | `scripts\install-fahrenheit.ps1` |
| 4. Build and deploy our mods | `scripts\deploy.ps1` |
| 5. Launch | `scripts\launch.ps1` (`-Wait` to attach a debugger, `-ExtDbg` for RenderDoc) |

Requirements: Windows, Steam running with the game owned, a .NET 10+ SDK, the **.NET 10 x86 runtime**
(Fahrenheit alpha12 targets `net10.0` / `win-x86`, even though its install guide mentions .NET 11),
VC++ redistributables (x86 and x64). The repo's `nuget.config` points at nuget.org so the `Fahrenheit.Sdk`
package restores even when no user-level NuGet source is configured.

Offline tools (Python 3.12+): `python -m venv .venv`, then `.venv\Scripts\python.exe -m pip install -r tools\requirements.txt`,
and run them with `.venv\Scripts\python.exe -I`. The model exporter and previews are described in
[docs/re/character-assets.md](docs/re/character-assets.md); Ghidra notes are in [docs/re/ffx-exe.md](docs/re/ffx-exe.md).

The inspector window (`ffxo.core`) toggles with **F9**. Fahrenheit's own mod list shows on the title menu and its
settings menu opens with F7. Logs: `<gameDir>\fahrenheit\logs\<timestamp>\`.

Target build: Steam depot manifest `1235377778411650212` (October 2026 update); hashes in
[docs/baseline-hashes.json](docs/baseline-hashes.json). Fahrenheit `1.0.0-alpha12`.

## Layout
```
src/        C# Fahrenheit mods (ffxo.*) and src/native (C++ renderer, later)
content/    data-only content packs (quests, cutscenes, maps, models)
tools/      offline tools (VBF index, Phyre inspector, Blender add-on, ...)
schemas/    JSON Schemas for content files
docs/       reverse-engineering notes, baseline hashes, decisions
scripts/    lab setup, build, deploy, launch
```
