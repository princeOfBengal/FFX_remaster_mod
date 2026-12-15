# FFX HD Remaster Overhaul Mod: Implementation Plan

Status: draft v1, 2026-12-01
Target: *FINAL FANTASY X/X-2 HD Remaster*, Steam, depot manifest `1235377778411650212` (the October 2026 update)
Foundation: [Fahrenheit](https://github.com/fahrenheit-crew/fahrenheit) `v1.0.0-alpha12`

---

## 0. Summary

This plan covers four workstreams on one shared engine foundation:

| # | Workstream | Core technique | Difficulty |
|---|---|---|---|
| A | Next-gen character models (FF7 Remake-class skin, eyes, hair, hair physics) | An in-process **sidecar renderer** that draws our own models in place of the game's actors, posed from the game's skeleton each frame | Very high |
| B | Side quests and side stories with in-game cutscenes | A C# **quest runtime** plus a **cutscene director** that drives the game's own event-script (ATEL) functions | High |
| C | New locations | **Map cloning** to new map IDs, then custom geometry, walkmesh and scripts from a Blender toolchain | Very high |
| D | Modifiable menus and an in-game Settings menu | Hooks into the native menu system (`TkMenu`/`TkWindow`) plus a mod UI layer and settings store | Medium |

Two facts from the recon shape every decision:

1. **`FFX.exe` is a 32-bit (PE32, i386) executable, and the October 2026 build already has the "4GB patch" (large-address-aware flag) applied.** That patch raises the limit from 2 GB to 4 GB of address space; no patch can take a 32-bit process past 4 GB. What matters is that this limit applies to CPU-side memory. Textures and meshes uploaded to the GPU mostly live in VRAM and don't count against it (to be measured in Phase 1, section 9.1). So model detail is limited by VRAM and GPU speed, and the 4 GB limit only means our code must not keep CPU-side copies of model data.
2. **Fahrenheit already solves the hardest groundwork.** It handles loading, .NET hosting, function hooking, an ATEL call table (1,516 call targets), a save-system reimplementation, a load-order-aware file loader, ImGui overlays, settings, localization and a dialogue compiler. We build on it as a dependency. We do not fork it.

Scale: this is a multi-person, multi-year project, comparable to a total-conversion mod. The order below is chosen so each phase ships something usable and lowers risk for the next phase. Rough sizes are in section 10.

---

## 1. Recon findings (this machine)

| Item | Finding | Consequence |
|---|---|---|
| Install path | `C:\Program Files (x86)\Steam\steamapps\common\FINAL FANTASY FFX&FFX-2 HD Remaster` | Never develop in this folder. Use a lab copy (Phase 0). |
| Build | Steam build `25501027`, depot manifest `1235377778411650212`, `FFX.exe` PE timestamp `0x6AA2219C` | Matches the build Fahrenheit alpha12 supports. |
| Bitness | `FFX.exe` is PE32, LAA flag set (the 4GB patch is already in the official build). The `.Backup` / `_LAUnaware.bak` files are the 2015 build without LAA. | 4 GB address-space ceiling for CPU-side memory. GPU resources mostly sit outside it. |
| Engine | Sony **PhyreEngine** (`*.dae.phyre` meshes, `*.dds.phyre` textures), Direct3D 11, **FMOD Ex** (`fmodex.dll`, `fmod_event.dll`), **Iggy** (Flash UI middleware, `iggy_w32.dll`) | Models, textures and sound all have known container formats. Iggy is probably used only for launcher/meta menus (`metamenu.vbf`); verify this. |
| Data | `data/FFX_Data.vbf` (20.7 GB), `FFX2_Data.vbf`, `metamenu.vbf` | Assets are read from VBF archives. Overrides go through a file loader. |
| Asset paths | Example: `gamedata/ps3data/chr/pc/c001/mdl/d3d11/c001.dae.phyre`, `.../c001/tex/d3d11/c001.dds.phyre`, `.../c001/c001.ahwin32` | `chr/pc/c0xx` = playable characters, `chr/npc`, `chr/mon`, `chr/obj`, `btlmap/...` = battle maps. |
| Existing loaders | `dinput8.dll` + `hook.ini` + `modules/ff10-file-loader.dll` (ffgriever's External File Loader 1.1.2); `dxgi.dll` + `unx.dll` (UnX / Special K); `.ffxmod` texture/model packs under `data/mods` | Conflicts with Fahrenheit. Fahrenheit's own EFL replaces ffgriever's. UnX is unsupported. Special K needs `--extdbg`. Keep these out of the lab copy. |
| Backups present | `data.zip` (39 GB), `UnX_Res.zip`, `*.Backup` executables | Useful as a restore source. Note that `*.Backup` is the old 2015 build and must not be copied over the current exe. |

---

## 2. Target architecture

```
 FFX.exe (32-bit, PhyreEngine, D3D11)
   |
   +-- Fahrenheit Stage 0/1 (native) ----- injects, hosts .NET, hooks entry point
   |
   +-- Fahrenheit Core + Runtime (.NET) -- hooks, ATEL table, saves, EFL, ImGui, settings, i18n
   |
   +-- OUR MODS (Fahrenheit mods, C#, load order below)
        1. ffxo.core        shared utilities, game-struct extensions, event bus, extended save block
        2. ffxo.render      C# side of the sidecar renderer (actor tracking, pose extraction, P/Invoke)
             '-- ffxo_render.dll (native C++ / D3D11): PBR, skin, eyes, hair, physics, model streaming
        3. ffxo.ui          menu hooks, native-styled widgets, Settings menu, quest log
        4. ffxo.quests      quest runtime, triggers, cutscene director, dialogue/voice
        5. ffxo.maps        new-map registry, table extension, transitions, encounters
        6. ffxo.content.*   data-only content packs (each side story / location is its own mod)

 Offline toolchain (tools/ in this repo)
   phyre-inspect   dump .phyre meshes/skeletons/materials to JSON/glTF
   vbf-index       list/extract VBF contents (or use Fahrenheit's vbf.cs)
   fxm-build       glTF -> runtime model format (.fxm): LODs, BC7, skin remap, physics chains
   ffxo-blender    Blender add-on: skeleton import, rig-to-FFX validation, map/walkmesh/entity export
   quest-lint      validates quest + cutscene JSON against schemas
```

Principles:

- **Content as data, engine as code.** Quests, cutscenes, maps and settings are data files validated by schemas. Writing a new side quest should not need a recompile.
- **Every replacement can fall back.** If a model or map asset is missing or fails to load, the original game path runs.
- **Native code only where it pays off.** Rendering, physics and mesh streaming go in C++ for speed and direct D3D11 access. Everything else stays in C#, alongside Fahrenheit.
- **Pinned versions.** Pin Fahrenheit alpha12 and the game manifest. Game updates break address-dependent code, so the lab copy is not auto-updated by Steam.

---

## 3. Phase 0: Lab, toolchain, version control (weeks 1-2)

### 3.1 Lab copy of the game
1. Copy the install to `F:\FFX_Lab\game\`, leaving out `data.zip`, `UnX_Res.zip` and the `.bak`/`.Backup` files (saves about 41 GB).
2. In the lab copy, remove `dinput8.dll`, `hook.ini`, `modules/`, `dxgi.dll`, `dxgi.ini`, `unx.dll` and `UnX*.ini`, and move `data/mods*` out. That leaves a clean game plus Fahrenheit.
3. Record SHA-256 hashes of `FFX.exe`, `FFX-2.exe` and the three VBFs in `docs/baseline-hashes.txt`. A startup check in `ffxo.core` refuses to run against a different binary.
4. Steam: set the game to update only on launch, and always run the lab copy through Fahrenheit's `fhstage0.exe`, not Steam. When Steam does update the real install, the lab copy stays as it is until Fahrenheit supports the new build.

### 3.2 Toolchain
| Tool | Purpose |
|---|---|
| Visual Studio 2026 (C++ desktop + .NET desktop workloads), Windows SDK with Debugging Tools, vcpkg | Building Fahrenheit's stages and `ffxo_render.dll` |
| .NET 11 SDK + x86 and x64 runtimes, VC++ redistributables (x86 and x64) | Fahrenheit requirements |
| Ghidra (with a shared project) and/or IDA, x64dbg/x32dbg, Cheat Engine | Static and live reverse engineering |
| RenderDoc (attached through `--extdbg`/`--wait`), PIX is not available for 32-bit D3D11, so RenderDoc is the main tool | Finding render passes, constant-buffer layouts and camera matrices |
| Karifean's [FFXDataParser](https://github.com/Karifean/FFXDataParser) | Reading event scripts (ATEL), battle and Excel data |
| Fahrenheit DEdit (`fhdedit.exe`) | Compiling and decompiling dialogue in the game's encoding |
| Noesis (Phyre plugin) and community Phyre tools | Early inspection of `.dae.phyre`. Our own `phyre-inspect` replaces them once the format is mapped. |
| Blender 4.x, ZBrush or Blender sculpt, Substance Painter, a hair-card tool | Asset authoring |
| FMOD Designer (the FMOD Ex era tool) or `fsbank` | Building voice and music banks |
| Rhubarb Lip Sync | Generating visemes from voice lines |

### 3.3 Repository layout (this folder)
```
FFX_remaster_mod/
  Directory.Build.props       pins Fahrenheit.Sdk 1.0.0-alpha12
  src/
    ffxo.core/  ffxo.render/  ffxo.ui/  ffxo.quests/  ffxo.maps/   (C#, Fahrenheit mods)
    native/ffxo_render/       (C++ / CMake or vcxproj, Win32 x86 target)
  content/                    (content packs: quests, cutscenes, maps, models; Git LFS)
  tools/                      (phyre-inspect, vbf-index, fxm-build, quest-lint, blender add-on)
  schemas/                    (JSON Schemas for quests, cutscenes, maps, model manifests)
  docs/                       (RE notes, address maps, struct layouts, decisions)
  scripts/                    (build, deploy-to-lab, launch, package)
```
- `git init` with Git LFS for binaries. Add a `.gitignore` that excludes every game-derived file. Extracted game assets never enter the repo.
- `scripts/deploy.ps1` builds everything and copies the output to `F:\FFX_Lab\game\fahrenheit\mods\` and updates `loadorder`.
- `scripts/launch.ps1` runs `fhstage0.exe ..\..\FFX.exe` with an optional `--wait` for debugging.

### 3.4 Exit criteria
- Fahrenheit's template mod loads in the lab copy and shows in the F7 loaded-mods list.
- An `ffxo.core` "hello" mod logs the game state each frame and draws an ImGui window.
- RenderDoc captures a frame from the game.

---

## 4. Phase 1: Reverse-engineering foundation (weeks 2-10)

Everything later depends on knowing these structures. Record each one in `docs/re/` with its address, signature, struct layout and evidence. Where Fahrenheit already defines a struct or function, use its definition and add only what's missing.

| Topic | What to find | How |
|---|---|---|
| Asset catalog | Full file list of `FFX_Data.vbf`; which folders hold field maps, event scripts, animations, menus, sound banks | `vbf-index` built on Fahrenheit's `vbf.cs`; produce `docs/re/vbf-tree.txt` |
| `.dae.phyre` format | Meshes, vertex layouts, index format, skin weights per vertex, bone palette size per draw, materials, shader references | `phyre-inspect` plus Noesis for comparison; confirm with a round-trip test (parse, write, load in game unchanged) |
| Skeletons | Bone names, hierarchy and bind pose for `c001` (Tidus) to `c008`, plus variants (`c1xx`) | Parse `.dae.phyre` and `.ahwin32`. Confirm the purpose of `.ahwin32` (likely animation hierarchy or attachment data). |
| Animations | Where clips live, how they're sampled, whether face motion is bone-based or morph-based | Ghidra on the animation update path; live breakpoints while a character talks |
| Actor/chr object | The runtime object per on-screen character: model ID, world transform, current pose (bone world matrices), visibility, LOD, which scene (field, battle, cutscene) | Cheat Engine: find Tidus's position, trace to the owning struct. Cross-reference Fahrenheit `src/core/ffx/`. |
| Render path | Where Phyre submits each character's draw calls; where the scene depth buffer and HDR target are; the point after opaque geometry but before post-processing and UI | RenderDoc event list plus Ghidra on Phyre's render-list submission |
| Camera | View and projection matrices per frame (field, battle, cutscene) | Constant-buffer inspection in RenderDoc, then the owning camera struct |
| Lighting | Per-map light directions/colours, character light rigs, shadow technique | RenderDoc shader inspection |
| Map system | Map/room ID tables, map loading, walkmesh ("hit") format, entrance/exit tables, encounter tables, per-map event script binding | FFXDataParser plus Ghidra; Fahrenheit's `cd.cs` already overrides fixed-size tables |
| ATEL | Script VM: workers, entry points, how NPC "talk" and touch triggers dispatch, how cutscenes block player control | Fahrenheit `FhCall` (1,516 targets) plus FFXDataParser's decompiler |
| Menus | `TkMenu`/`TkWindow` (already in Fahrenheit), main-menu item list, Config menu, cursor/input handling, font/text drawing | Ghidra from Fahrenheit's definitions |
| Settings and audio | Where launcher settings are stored and read; how FMOD banks load; how voice and text language are chosen | Procmon on launcher and game; Ghidra on FMOD calls |
| Memory | Peak working set and largest free address-space block in the heaviest scenes (Luca, Zanarkand, Sin battle) | VMMap plus a periodic logger in `ffxo.core` |

### Deliverables
- `ffxo.core` defines every struct and function found here, with hook wrappers.
- An ImGui **inspector** (part of `ffxo.core`, debug builds only): lists live actors, shows their skeletons, draws bones in 3D, shows camera matrices, current map ID, ATEL workers and story-progress variables. Every workstream uses it.
- A **memory budget report** that sets hard limits for workstreams A and C (see 9.1).

---

## 5. Workstream A: Next-generation character models

### 5.1 Why we need an engine-side renderer
Swapping `.dae.phyre` files (as the installed "fully refined" mods already do) can raise polygon counts and texture resolution. It cannot reach the target, because the game's fixed Phyre shaders have no subsurface skin, no anisotropic hair shading, no layered eyes, and hair is bound rigidly to the head (only a few small cloth pieces such as Tidus's hood use PhyreEngine's cloth simulation; see [docs/re/character-assets.md](docs/re/character-assets.md)). So there are two tiers:

- **Tier 1, asset swap (low risk, ships early):** higher-poly meshes and 4K textures in Phyre format, skinned to the original skeleton, loaded through Fahrenheit's EFL (`efl\x\gamedata\ps3data\chr\pc\c001\...`). This proves the skeleton pipeline and gives a fallback.
- **Tier 2, sidecar renderer (the real goal):** our own D3D11 renderer inside the game's frame. It draws our models in place of the game's character draws, posed from the game's skeleton every frame, with modern shading and real-time physics.

### 5.2 Sidecar renderer design (`ffxo_render.dll` + `ffxo.render`)

**Frame flow**
```
game animation update  -> [hook] read bone world matrices for each replaced actor (C#)
game render list build -> [hook] drop the replaced actor's draws (or keep them as depth/shadow only)
after opaque pass      -> [hook] ffxo_render: physics step -> skinning (compute) -> draw our actors
                          into the game's own HDR target + depth buffer, using the game's camera
game post-process, UI  -> runs as normal on top, so fog, bloom, fades and menus all still apply
```

**Integration details**
- Get the game's `ID3D11Device` / immediate context from Fahrenheit's platform layer (`platform.cs`) or by hooking `D3D11CreateDevice`.
- Save and restore all D3D11 state around our pass (a state-block helper), so the game never sees our state changes.
- Use the game's view/projection matrices for the current camera. Match its depth convention (standard or reversed Z) and its near/far planes so occlusion with the environment is correct.
- Detect camera cuts (big jump in the view matrix) and scene changes, and reset physics there so hair doesn't fling.

**Actor binding**
- `ModelReplacementTable` (JSON): game model ID (`c001`, `c101`, ...) to our model asset, per context (field, battle, cutscene, special outfits). Unmapped actors render as normal.
- Each frame the C# side sends a compact pose buffer (bone matrices + actor transform + visibility + tint/fade) to native code through one P/Invoke call per frame, not per bone.

**Skeleton strategy**
- New models use an **extended skeleton**: every original FFX bone (same name, hierarchy and bind orientation), plus extra bones the game doesn't know about: hair chains, cloth chains, twist bones, extra face bones.
- Original bones are copied from the game's pose. Extra bones are driven by: physics (hair and cloth), procedural rules (twist bones from limb rotation, corrective bones), or facial systems.
- `ffxo-blender` imports the game skeleton (from `phyre-inspect` output) as the rig template, and its validator rejects a model whose base bones don't match the game's.

**Shading** (aiming at FF7 Remake-class results)
| Feature | Technique |
|---|---|
| Base material | Metallic/roughness PBR (GGX specular, Lambert or Burley diffuse), BC7 textures, BC5 normals |
| Skin | Pre-integrated skin BRDF plus a screen-space subsurface blur pass on a skin stencil mask; detail-normal tiling for pores; micro-occlusion |
| Eyes | Separate cornea/iris meshes, iris parallax refraction, wet-layer specular, limbal ring, contact shadow (eye AO) |
| Hair | Hair cards with alpha; Marschner-approximation shading (dual-lobe Kajiya-Kay); depth prepass + opaque core + sorted alpha-blended edges, or alpha-to-coverage with MSAA |
| Cloth | Sheen lobe (Charlie) for fabric; anisotropic specular for belts and leather |
| Lighting | Lights taken from the game's per-map/per-scene setup, plus per-map image-based lighting probes we pre-capture, so our models match the environment's mood. Shadows: our own shadow-map pass for replaced actors, sampling the game's shadow data if possible. |
| Outline/rim | Optional rim light to match FFX's stylized lighting where needed |

**Hair and cloth physics**
- Default: **position-based dynamics on bone chains** (as used in most current games for hair cards). Each chain has stiffness, damping, gravity and drag. Collision capsules sit on head, neck, shoulders and chest. Wind comes from per-map settings. Fixed 60 Hz substeps, separate from the frame rate. Runs on the CPU in native code (cheap for ~200-400 bones total).
- Physics parameters live in the model manifest so artists can tune them without code. An ImGui panel edits them live.
- Option for later: strand-based hair with AMD **TressFX 3.x** (MIT license, has a D3D11 version). It costs much more memory and GPU time, so treat it as an "Ultra" setting only after cards work.
- Skirts, sashes and Lulu's dress belts use the same chain solver. Lulu's dress may need a coarse cloth grid (PBD triangles) driving bones.

**Faces**
- Phase 1 first look ([docs/re/character-assets.md](docs/re/character-assets.md)): the game animates faces by **swapping texture regions** (23 `cXXX_anim_*` textures plus a texture-animation set per character), not with face bones. So the face rig is driven by the game's current texture-animation frame indices (mouth shape, eye state) mapped to blendshape weights. To confirm on the live actor.
- Add procedural blinking, eye saccades and look-at toward the speaking actor or camera.
- For new voiced lines (workstream B), visemes come from Rhubarb Lip Sync and are blended on top.

**Model format and streaming**
- Author in glTF 2.0. `fxm-build` converts to a runtime `.fxm` binary: pre-split by bone palette, LOD0-LOD3, BC7/BC5 textures with mips, physics-chain and collision data, and a manifest.
- Streaming: load a character's `.fxm` when its actor appears, then free CPU copies right after uploading to the GPU. Use LOD and texture-mip limits picked by the quality setting and the memory budget.

**Detail targets per character**

These are art targets and performance guides, not limits imposed by the 32-bit process. The GPU holds the model data. The only hard rule is that the process keeps no CPU-side copy after upload.

| Item | Field/cutscene LOD0 | Battle LOD0 |
|---|---|---|
| Triangles | 80-150k (hair cards 30-50k of that); higher if GPU time allows | 60-100k |
| Texture sets | Body, face, hair, eyes; 4K face/body, 2K others; BC7 (8K possible on "Ultra") | 2K-4K |
| Physics bones | 100-250 | 100-250 |
| VRAM | Set by the minimum-spec GPU (section 11) | same |
| Process memory after upload | Small (pose buffers, physics state, file handles) | same |

### 5.3 Asset production
- Build original models to the quality target. **Do not rip or redistribute assets from FF7 Remake or other games.** They are copyrighted by Square Enix, and using them would make the mod impossible to publish. FF7 Remake is a style and quality reference only.
- Per character: high-poly sculpt, retopology, UVs, bake, texturing, hair cards, rigging on the extended skeleton, physics-chain setup, face rig, validation in `ffxo-blender`, then `fxm-build`.
- Order: Tidus first (most screen time; the test case for everything), then Yuna, then the others.

### 5.4 Milestones
1. **A1 Tier 1:** Tidus re-export through `phyre-inspect` round trip, loaded via EFL. Proves the skeleton and weights.
   - *Status:* built (`tools/phyre/character.py`, `content/models/`); see docs/re/character-assets.md, "Rebuilding a model".
     - Offline: all 699 single-mesh character models round-trip (byte for byte with no edits; through glTF with positions, triangles and weights kept; palette growth checked).
     - In game: an edited Tidus (subdivided body, bigger hair, a re-weighted hair layer) replaces `c001.dae.phyre` through EFL, per the log. It is drawn as edited in the field and in battle, with no spikes in the body. The hair sits off the scalp because the test edit scaled it about the head joint at jaw height, not because of the rebuild. Not yet checked closely: running, and the re-weighted hair bending with the neck.
     - Not editable: PhyreEngine cloth segments, unskinned segments, and models with more than one mesh.
2. **A2 Render hook:** draw a static debug mesh at Tidus's position with correct depth occlusion in field, battle and cutscene.
   - *Status:* built (`src/native/ffxo_render`, `src/ffxo.core/render_hook.cs`); see docs/re/ffx-exe.md, "Render hook".
     - A native DLL draws a lit box inside the game's scene pass, at the first character draw of each frame, into the game's own render target and depth buffer (1920×1080, 8× MSAA) with the game's depth test. It saves and restores the pipeline state it touches.
     - In game (2026-12-13): the box stands beside Tidus in the Calm Lands field, is hidden cleanly behind rocks and slopes, and shows in battle and in the campfire opening (a cutscene). No damage to the game's own drawing was seen.
     - Not yet checked: cutscene close-ups, whose draws may use another constant layout so no camera is taken.
     - Fixed along the way: after some loads the mesh-instance lookup found no model for Tidus (his instance lay in the next actor's memory block). A3 depends on that lookup.
3. **A3 Skinned replacement:** Tidus's original draw hidden, our skinned model following game animation in every context.
   - *Status:* built (`tools/render/fxm.py`, `content/models/render/`, `ffxo_render_draw_skinned`, a `DrawIndexed` hook); see docs/re/ffx-exe.md, "Skinned replacement".
     - A runtime model file (`.fxm`, made from `c001` for now, flat colours per part) is skinned on the GPU from Tidus's live pose.
     - His draws are found by the index buffers of his mesh's segments, combined with the scene-pass constants bound at each draw. They are skipped, and our model is drawn in their place. Shadow passes are kept.
     - In game (2026-12-13): replaced in the Calm Lands field (standing, walking, running), in battle (stance, attacks, victory pose) and in the campfire opening (a cutscene). 13 draws hidden per frame, no pose failures.
     - Not yet checked: other cutscenes, swimming. Known: our model can be a frame ahead of the game's shadow.
4. **A4 Shading:** skin, eyes, hair; lighting matched per map.
   - *Status:* built as a pipeline, proven on Tidus's own game texture (no original art exists yet; final art is asset production). See docs/re/ffx-exe.md, "Character shading".
     - The model file (`FXM2`) carries tangents, the base texture with its mips, and a material map (roughness, metal, subsurface, hair) drawn as regions over the atlas in `content/models/render/tidus.json`.
     - The game's own lighting was read from its character shaders (`phyrechrlitshader`, in `FFX_Data.vbf`): an ambient level plus a key light (`Light0`) that only the pixel shader's constants carry. Our shader reads those constants for the draw it replaces, so it follows each map, battle and scene with no per-map setup. It adds shape, skin that wraps red light into the shadow, GGX highlights, hair strand highlights, an eye catch light, smooth-surface reflections and alpha cutouts, on top of the game's light.
     - In game (2026-12-13): Calm Lands field and a battle. The game's formula rebuilt in our shader matches the original Tidus exactly; our shading is within about 10% of its brightness, with dark leather lifted slightly by its sheen. 7,000 frames, no draw failures.
     - Not yet checked: cutscenes, night and indoor maps, and scenes whose layout has no `Light0`. Without textures painted for it, the old atlas (which has its own painted shading) limits how far the look can go.
5. **A5 Physics:** hair and cloth chains with collisions; reset on cuts.
   - *Status:* built (`tools/render/chains.py`, `src/native/ffxo_render/physics.h`, the `physics` command); see docs/re/ffx-exe.md, "Hair and cloth physics".
     - The model file (`FXM3`) adds chains of joints, built automatically from the parts that should swing, plus capsule colliders on the body. Settings per group live in `content/models/render/tidus.json`.
     - Tidus has 22 chains: hair, hood, vest corners, hip strap and shorts flap. There are 8 colliders.
     - A position-based solver runs at a fixed 60 steps a second. It restarts on teleports, camera cuts, room changes and pauses. Offline tests check lengths, swing limits, collisions, restarts and frame-rate independence.
     - In game (2026-12-15): Calm Lands field (standing, running, turning) and a battle. About 5,400 frames with no failures and no frames falling back to rigid chains; stretch at most 0.01%. The debug view shows the chains and colliders in place.
     - Not yet checked: a real room change (same reset path as the tested `physics reset`), cutscenes, and tuning by eye in motion. The hair is held tight by its 15° limit and hardly moves in wind.
6. **A6 Faces:** facial retarget plus blinking and look-at.
   - *Status:* built (`src/native/ffxo_render/face.h`, `src/ffxo.core/render_hook_face.cs`, the `face` command); see docs/re/ffx-exe.md, "Faces".
     - The game animates eyes with texture frames laid over the face by its shader (up to six layers), and the mouth with two joints under the head. Our skin already follows the joints. So the "retarget" is: copy the game's eye layers onto our face each frame, and know which frame each is by its pixels (open, half, shut, ...). The model file (`FXM4`) carries the 23 eye frames with their hashes.
     - Our own blink fills in when the game has not blinked for 6–10 s. Look-at (off by default) turns the neck and head toward the camera or an actor, within 60° of where the animation points the face, easing in and out. The hair follows it.
     - In game (2026-12-15), Calm Lands field:
       - The face draw carries the eye layers (the open frame at full weight, on the rectangle found offline). Of 3,694 draws, all were read back, with no pose or draw failures.
       - The game blinks by itself about every 3.7 s, so our blink seldom fires.
       - Forced long blinks show the shut-eye picture on our model, measured in the eye pixels (12 of 30 shots shut, none without our blinks).
       - Looking at the camera turned the head 50° and back. Looking at an actor 108° away turned the head too, but over the shoulder, so the limit is capped at 90°.
     - Not yet checked: cutscenes (talking, other eye frames), battles, and the game's blink frames on our face (too quick to catch at one shot a second). No close camera was available in the field, so the face was about 25 pixels wide in every shot.
7. **A7 Full party** plus outfits; memory and performance pass on the heaviest scenes.

### 5.5 Risks
| Risk | Mitigation |
|---|---|
| Game skeleton too coarse for good deformation | Extended skeleton with corrective and twist bones driven procedurally |
| Some actors (e.g. FMV-adjacent scenes, special cutscene models) use other code paths | Inventory in Phase 1; fall back to the original model there |
| Lighting mismatch makes models look pasted in | Per-map IBL probes and a light-matching tool in the inspector; optional stylization controls |
| CPU-side copies of model data filling the 4 GB address space | Free CPU copies after GPU upload, stream from memory-mapped files, memory logger (section 9.1) |
| Transparency sorting between our hair and game effects | Draw after opaque but before game transparents where possible; Phase 1 must find that point |

---

## 6. Workstream B: Side quests, side stories and cutscenes

### 6.1 Building blocks
| Component | Mod | Responsibility |
|---|---|---|
| Quest runtime | `ffxo.quests` | Loads quest definitions, tracks state, evaluates conditions, fires actions |
| Trigger hooks | `ffxo.core` | Turns game moments into events: map entered/left, NPC talked to, area touched, item obtained, battle won/lost, story progress changed, time of day where relevant, Blitzball result |
| Extended save block | `ffxo.core` | Quest state, flags and counters saved in a mod section of Fahrenheit's save system (`save_impl` reimplements saves, which makes this practical). Old saves without the block load with defaults. |
| Cutscene director | `ffxo.quests` | Plays timeline-based cutscenes that drive the game's own ATEL functions |
| Dialogue | `ffxo.quests` + Fahrenheit `lang` + DEdit + `MessageCue` | Localized lines shown in the game's own message windows |
| Voice and audio | `ffxo.quests` | Plays voice lines and music through FMOD Ex, with lip sync data for new models |
| NPC spawner | `ffxo.quests` | Places existing or new NPC models in a map, with walk paths and talk handlers |
| Quest log UI | `ffxo.ui` | Journal in the main menu (section 8) |

### 6.2 Quest definition (data format sketch)
```jsonc
// content/quests/q_besaid_lost_charm/quest.json
{
  "id": "q_besaid_lost_charm",
  "title": "@lang:q_besaid_lost_charm.title",
  "available_when": { "story_progress": { "gte": 210 }, "flag_not": "q_besaid_lost_charm.done" },
  "stages": [
    { "id": "start",
      "on": { "talk": { "map": "bsil0300", "npc": "ffxo_npc_village_girl" } },
      "do": [ { "cutscene": "cs_lost_charm_intro" }, { "set_stage": "search" } ] },
    { "id": "search",
      "on": { "touch": { "map": "bsil0600", "zone": "beach_rock_3" } },
      "do": [ { "give_item": "ffxo_charm", "count": 1 }, { "set_stage": "return" } ] },
    { "id": "return",
      "on": { "talk": { "map": "bsil0300", "npc": "ffxo_npc_village_girl" } },
      "do": [ { "cutscene": "cs_lost_charm_outro" }, { "give_item": "elixir", "count": 2 }, { "complete": true } ] }
  ]
}
```
Map and NPC IDs here are placeholders until Phase 1 produces the real map ID table. For logic that data can't express, a quest can name a C# handler class in a content mod.

### 6.3 Cutscene director
- Cutscenes are **timelines with tracks**, stored as JSON: camera (keyframed position/target/FOV, or "use map camera"), actors (spawn, move along a path, play an animation clip, face a target, set an expression), dialogue (message window plus voice line), audio (BGM change, SFX), screen (fade, letterbox, shake), flow (wait for input, branch on a choice, set a flag).
- Playback calls the game's own ATEL functions through Fahrenheit's `FhCall` table (moving actors, playing motions, camera control, message windows, locking player control). Cutscenes then behave like native ones: they block input, respect skipping, and work with the save/menu state.
- **In-game authoring tool** (ImGui, debug builds): scrub the timeline, fly the camera and record keyframes, place actors, preview dialogue, save back to JSON. Hot-reload on file change.
- **Animation:** start with the large library of existing FFX motions (catalogued in Phase 1). For new motions, animate on the extended skeleton in Blender. Our renderer can play them on replaced characters, while the base bones are also written back to the game actor so the game's own logic stays in sync. Getting new clips into the game's own animation system is a stretch goal.
- **Choices** use the game's existing choice-window functions where Phase 1 finds them; otherwise a native-styled `ffxo.ui` widget.

### 6.4 Two levels of script integration
1. **Director-driven (first):** our C# runtime runs alongside the map's existing ATEL script and calls into the engine. No ATEL bytecode is changed. Fast to build and safe.
2. **ATEL-native (later, optional):** an ATEL assembler/compiler in `tools/`, built on FFXDataParser's decompiler knowledge, adds new workers or entry points to a map's script. Needed only where director-driven control proves insufficient (for example, if a new NPC must use the map's own interaction system).

### 6.5 Dialogue, voice and localization
- Text lives in Fahrenheit's `lang` folders (one file per language), keyed by ID. DEdit compiles text with the game's control codes (colours, button icons, character names).
- Voice: build FMOD Ex sound banks per language (`content/audio/<lang>/*.fsb`). Play them through the game's FMOD system if it can be reached (Phase 1), or through a second FMOD Ex instance otherwise. Volume follows the game's voice setting.
- Subtitles follow the subtitle toggle in the Settings menu (section 8).
- Voice acting must be original recordings or properly licensed voices. No AI clones of the original cast without permission.

### 6.6 Milestones
- **B1:** trigger hooks plus the extended save block, shown in the inspector.
  - *Status:* built (`triggers.cs`, `mod_save.cs`) and mostly tested in game.
    - Seen working: map, talk, cross and touch (fires only when contact starts), treasure, items, gil, battle start/end (victory = end type 2), story progress.
    - The save block is written by autosaves and read back on load.
    - Not yet tested: a manual save-sphere round trip of the save block, and the escape / game-over end types.
  - Also fixed along the way: the Settings menu's Encounters row now drives the live encounter level, which the game never read from GameSetting.ini.
  - Triggers: map entered/left, NPC interaction (talk and touch kinds), treasure, item gained/lost, gil, battle start/end, story progress.
  - The save block holds named values and quest stages, stored per save slot through Fahrenheit local state.
- **B2:** a "hello quest": talk to an existing NPC, get a dialogue box and an item, quest state survives save/load.
  - *Status:* built (`quests.cs`) and tested in game. The NPC is the man in green at the Calm Lands travel agency (`nagi0000` worker 22).
    - Seen working: the quest's lines replace the NPC's in the game's own dialogue box (two pages), an Elixir is given, and the stage goes 0 → 1 → 2. Stages are saved with each save; slot 86 loaded back at stage 1.
    - The NPC's own script still runs; only the text of its lines is swapped. Quest lines get a leading `{LF}` (see docs/re/ffx-exe.md, "Message windows and event text").
    - Not yet handled: an NPC whose talk shows more windows than the quest has lines (the rest stay original), and characters missing from an event's glyph atlas.
- **B3:** cutscene director with camera, actor and dialogue tracks; in-game editor.
  - *Status:* director built (`cutscene.cs`, `atel.cs`); the editor is not started yet.
    - Cutscenes are JSON timelines in `content/cutscenes/`, shipped to the mod's `resources/cutscenes/` and reloaded before each play.
    - Tracks: screen (fades), camera (eye/target moves, reset), actors (place, turn, walk, motion), dialogue (native message window, waits for confirm), flow (end).
    - Playback calls the game's own event-script functions through their call tables. An ATEL call tracer (`AtelTrace`) records how native scenes do things, so they can be copied.
    - Seen working in `test_agency`: fades, control lock, placing an NPC, camera cut and sweep, native dialogue, the NPC held still during the scene.
    - Seen working in `hello_farewell`, the hello quest's cutscene after the stage 1 → 2 talk:
      - it starts when the NPC's script hands control back;
      - fades;
      - the camera close-up;
      - `walk_to`;
      - the camera returning to the map's own view: the director records the camera worker's whole call sequence (filters included) and replays it.
    - Fades hold the clock for their own length. 0x400D `waitForFade` never finishes after a fade to black.
    - Cutscene frames are game frames (30 per second).
    - Not yet tested: `face` and motions (Ch 0x5047).
  - *Director v2 and editor v2* (built; in-game test 2026-12-03, details in docs/cutscenes.md "What has been seen working"):
    - Keys can now: frame shots on actors (close, medium, over the shoulder, two-shot, follow), use stage camera presets, place and move actors by mark or cast name, glide, turn toward people, look at them (neck), play motions by id or name, set motion speed, apply emotion presets, set faces, pose bones on top of motions, hide actors, show choices with branches, jump to labels, set and test mod save flags, and play audio files (music, voices, sounds) with fades.
    - Stages (`content/stages/<map>.json`) name a map's cast, marks and camera presets; character libraries (`content/characters/`) name motions, bones, faces and emotions.
    - Editor (F10) tabs: Timeline (every key kind, JSON editing, shot preview, play from frame, check), Stage (cast from nearby actors, marks, camera presets), Characters (motion browser and naming, live bone posing with joint markers, faces, look-at, emotion presets).
    - Natural language: the `/make-cutscene` Claude Code skill writes a beat script from a dialogue script and a description; `tools/cutscene/cutscene.py` builds it into a timeline and checks it against the stage, the libraries and the audio folder.
    - Demo: `demo_v2` (nagi0000), with two branches and synthesised test audio in `content/audio`.
    - Seen working: marks, shots (close, medium, full, over the shoulder), stage cameras and camera moves, dialogue with speaker names, the native choice window with branches and flags, music and sound files, motions by id, `idle`, `hide`, a clean end. The editor opens on F10.
    - Fixed during the test: the choice window took no input (now uses the game's own 0x006A/0x007D pattern); F10 crashed (unchecked actor pointer); NPCs kept walking or sat down mid-scene (now stopped and stood in their idle; `keep_motion` opts out); shot heights were wrong for NPCs whose placement is in the mesh world matrix.
    - Bone poses are drawn (written into the live pose after the game's update, seen on Tidus 2026-12-03). `head`, `neck`, `chest`, `spine` and the arms (`l_`/`r_` shoulder, upper_arm, forearm, hand) are found automatically on any skeleton, and the default emotions rotate in body axes, so they work on characters without a library. Shots move past scenery (judged from the map's walkmesh) and other actors, and `two_shot` fits both people to the game's lens (2026-12-04).
    - Open: face texture and neck look-at not yet seen to change anything.
- **B4:** NPC spawner, voice playback, quest log UI.
  - Quest log done early: a native "Quests" main menu entry (Config-style page, "Show: Active / Completed", the objective or summary in the HELP bar). Quests define an `objective` per step and a `summary` for when they are complete.
  - Side quest framework (built 2026-12-04, docs/quests.md): quests are data (`content/quests/`), run by `quests.cs` with no per-quest C#.
    - A quest has characters (cast names, stand-ins for new models), its own cutscenes (beat scripts built by the cutscene tool), stages with objectives, handlers (talk, touch, enter/leave a map, near a stage mark, item, treasure, cutscene end, a condition) and actions (cutscene, message, stage change, items, gil, save values, boss fight, wait), conditions, and rewards.
    - Talk can take over an NPC's interaction (the NPC's own script is skipped) or keep it and swap its lines (the B2 way; `hello` is now a data quest).
    - Boss fights (`bosses.cs`, `content/bosses/`): a stand-in battle formation started with `MsBattleLabelExe`, with the boss's stats, elements and name written over its monsters.
    - Natural language: the `/make-quest` skill writes the quest file from a description; `tools/quest/quest.py` builds and checks it. Example: `lost_pendant`.
    - Seen working in game (2026-12-04): `lost_pendant` start to finish (talk takeover, choice and decline, place trigger, boss fight with stat and name overrides, rewards) and `hello` in swap mode; details in docs/quests.md.
    - Voice playback works through cutscene audio files (`content/audio/<quest>/`). Still open: drawing new models (workstream A). A first spawner experiment (`npcs.cs`, quest command `spawn`) is built on the game's own actor functions; works in game since 2026-12-05 (the first try sank under the floor, now fixed; the crash seen then was a debug probe, also fixed), but its figures have no script (docs/re/ffx-exe.md, "Actors from C#").
  - **New quest people, built and tried in game 2026-12-12: works** (docs/quests.md, "New people"). A quest character with `"new"` (a model of the map's people, a place, the stages at which they are there) is added to the script of their map's location or addition by `quest.py build` (which makes an addition for a game map that has none), so they are real people of the map: the game's talk range, turning, collision and talk dispatch apply, and quest handlers and cutscenes direct them. Their set-up asks the mod (new call 0xF003) whether they are there and hides them if not; the mod learns their worker from that call, and shows or hides them as the quest moves on once no talk or cutscene is running. In game, the test quest `new_face`'s Mira stood by the agency, was directed by a quest cutscene, was talked to with the action button, left when the quest was done, stayed away on re-entering the map, and came back when the quest was set back. Not yet: walk routes of their own, and looks other than the map's people's.
- **B5:** first full side story (from your story outline) as a content pack, including localized text and voice.

---

## 7. Workstream C: New locations

### 7.1 What a FFX location consists of (confirm in Phase 1)
- A **map/room entry** in the game's tables (ID, file references, BGM, area name, encounter table, save/airship flags).
- **Geometry**: the field's 3D environment mesh and textures (Phyre).
- **Walkmesh / collision** ("hit" data): triangles the player can walk on, with flags for zones, encounter regions, exits.
- **Event script** (ATEL): entrances, exits, NPCs, chests, save spheres, triggers, cameras.
- **Camera setup** for the area.
- **Battle maps** (`btlmap/...`) and encounter formations for random battles.
- **Audio**: BGM and ambience.

### 7.2 Approach: clone first, custom second
1. **C1, clone an existing map to a new ID.** Extend the fixed-size map tables (Fahrenheit's `cd.cs` already does this kind of table override), duplicate an existing map's data under the new ID, and add an exit to it from an existing map. This proves the registry, loading, transitions and saves without any new art.
   - **Built 2026-12-04, tried in game the same day** (docs/maps.md): warps, a battle, leaving through the source's exit, and loading an autosave made in a location all work, with the mod and without it (without, the player lands at the host map's entrance). The reverse engineering changed the approach. New room ids would need changes to:
     - the fixed event-file slots and the 402-entry name table;
     - about 60 checks of the current event id in the exe;
     - saves, which the game without the mod could no longer load.
   - Instead, a **mod location is a variant hosted in an existing room**: while the host room is set up, its event file slots are redirected to the source event's. The mod's save block records the location.
   - Quests reach it with a `warp` action; `content/maps/<id>.json` defines it.
   - Tested in full 2026-12-04/05: a different source and host, battles, save and load inside a location.
2. **C2, replace the walkmesh and script.** Generate both from Blender. Place NPCs, chests, a save sphere and exits from Blender entities.
   - **Floor built and tried in game 2026-12-05** (docs/maps.md, "Files of its own"): the test location `calm_raised` (the Calm Lands with its floor raised 20 units) has the party walking on the new floor, and it survives warps and save/load. `tools/maps/vpa.py` reads and writes the floor in `mapout.vpa`; all 327 field floors survive a rewrite byte for byte and an OBJ round trip. A location serves its own copies of game files while it is current (a hook on Phyre's file open, alongside Fahrenheit's EFL). Test location: `calm_raised`.
   - **Script editing built and tried in game 2026-12-05** (docs/maps.md, "Script of its own"). `tools/maps/ebp.py` lists an event's script as text and assembles edited workers back; all 396 events round-trip byte for byte. `tools/maps/location.py build` makes a location's floor and script. Test location: `calm_script`: a person moved by an edited worker whose code no longer fits its old place stands where the edit says, and the rest of the map works.
   - **New workers built and tried in game 2026-12-05** (docs/maps.md, "New workers"). A listing adds a person with `worker new kind 1`; the game lays out workers by number in kind groups, so the person goes after the last kind-1 worker and the first worker of each later group moves to its group's end, with every constant reference renumbered (stack-tracked; references computed at run time are reported). Test location `calm_newnpc`: a new person of our own stands by the agency, talks (an existing line), and the rest of the map works.
   - **People from Blender built and tried in game 2026-12-05** (docs/maps.md, "Entities from Blender"). `tools/blender/ffxo_entities.py` makes a reference scene (the map's floor and its people) and exports the people placed in it to `entities.json`; `location.py build` writes each as a new person who turns to the player and says lines of their own, added to the map's English text file (`tools/maps/text.py`). Test location `calm_people`: two people placed in Blender stand where placed and say their own lines; the map's own lines and save sphere still work.
   - **Exits from Blender built and tried in game 2026-12-05** (docs/maps.md, "Exits from Blender"). New workers can now go in any group (the header's group counts grow with them); an exit is a new kind-2 edge trigger that fades out and calls `0x0011(room, entrance)`, its target an event name and entrance (checked at build time). The Blender scene shows the map's own exits and entrances. Test location `calm_people`: walking over the gate placed in Blender takes the party to `nagi0100`'s entrance 0, from either side; the map's own exits still work.
   - **Save spheres from Blender built and tried in game 2026-12-05** (docs/maps.md, "Save spheres from Blender"). A save sphere entity is made at build time from the source map's own sphere: its set-up, our place, and its plain talk (heal, the map's "save?" choice, the save menu) recording an entrance of ours. Test location `calm_people`: the new sphere stands and opens the save menu; the game's sphere still works. A map's idle glow (which is also the orb) follows one sphere only, so a new sphere leaves it on the game's and stands as an empty pedestal (`"glow": true` takes it, for a location that hides the game's sphere); retried in game. Two orbs in one map would need a second emitter in the map's effect list (not yet known).
   - **Chests from Blender built and tried in game 2026-12-05** (docs/maps.md, "Chests from Blender"). A chest entity is made from the source map's own chest; the mod keeps its "opened" flag in its own save block (by location and name) and the script asks for it through the mod's own ATEL call group 0xF (call 0xF000, registered in a group the game leaves empty), and its contents (an item and count, gil or a key item) go through the game's own treasure code (the treasure hook swaps the chest's entry into the loaded table for that call). 45 of the 107 events with chests have one of the shape a new chest is made from. Test location `calm_people`: a chest placed in Blender stands closed, opens with the game's motion and "Obtained Potion x2!", and stands open (giving nothing) after leaving and coming back.
   - **Exits into mod locations built and tried in game 2026-12-05: all three cases work** (docs/maps.md, "Exits into mod locations"). An exit's target may be a mod location: before `0x0011(host room, entrance)` it calls the mod's `0xF001(location key)` (0 for a game map), so the next scene is set up as that location, or as the plain room even when it hosts the current location. Test location `calm_people`: gates into `besaid_in_calm` and into the plain agency map.
   - **Lines in every language built and tried in game 2026-12-05 (French and Japanese)** (docs/maps.md, "Lines in every language"). A person may have lines in any of the game's eight languages (`lines_fr`, `lines_ja`, ...; `ffxo_lines_<lang>` in Blender); the build adds every person's lines to each language's text file of the map at the same numbers, with the English in place of a language that has none, so no message box is ever empty. Japanese, Korean and Chinese get Latin letters in their fullwidth forms. Test location `calm_people`: the merchant speaks French and Japanese.
   - **Chests in more maps, and equipment, built and tried in game 2026-12-06** (docs/maps.md, "Chests in more maps, and equipment"). A new chest can now be made in 101 of the 107 maps with chests (from 45): the map's own chest, changed (now also when placed with `warpToPoint`, turned towards a point, or flagged in a plain variable), else our template of the game's usual chest with the parts that differ by map taken from one of its chests. A chest can give equipment: one of the game's 86 pieces (`buki_get.bin`), or a piece of our own (character, weapon or armor, slots, auto-abilities), which the mod puts in place of piece 0 for the call. Test locations `desert_chest` (template, our piece) and `ruins_chest` (the game's piece 2). Both give their equipment and stay opened. Open finding: the lid of the `bsil0300` chest never moves. Its script is the game's own, so the cause lies in the map or the engine.
   - C2's Blender entities are done. Still open: the unused developer rooms as hosts.
3. **C3, custom geometry.** Two options, decided after Phase 1:
   - (a) Export new geometry to Phyre format, so the game renders it with its own shaders (lower visual ceiling, but simpler and fully native).
   - (b) Render the environment with `ffxo_render` (same PBR pipeline as workstream A) while the game gets only an empty or minimal Phyre scene plus the real walkmesh. Higher quality, but every rendering feature (fog, lighting, transparency, reflections) is ours to build.
   - Recommendation: (a) for the first locations, (b) only if the art direction needs it.
   - **Geometry of its own, option (a) first part, built 2026-12-09 and tried in game 2026-12-10: works** (docs/maps.md, "Geometry of its own"). `tools/maps/geometry.py` reads a field's HD model (`ps3data/map/<area>/<map>/mdl/d3d11/<map>.dae.phyre`), exports its segments to glTF for Blender, and rebuilds the file with edited segments. Every object is kept; the vertex and index buffers, counts, offsets and bounds are rewritten. All 357 map models round-trip byte for byte. Map space = game space / 10, mirrored in x, y up. The Blender scene (`ffxo_entities.py`) now holds the map's geometry next to its floor and entities. Test location `calm_geometry`: the map and its floor raised 20 units, plus a box made in Blender; in game the map draws from the rebuilt file, Tidus stands on the raised ground, and the box shows.
   - **Textures of its own, built and tried in game 2026-12-10: works** (docs/maps.md, "Textures of its own"). `tools/phyre/texture.py` decodes and encodes the map textures (`.dds.phyre`: DXT1, DXT3, DXT5, ARGB8; all 25,604 round-trip byte for byte). A location's `"textures"` key replaces a map texture with a PNG. The model names each material's textures through its parameter buffer, so the Blender scene shows the geometry textured. In game, `calm_geometry`'s ground and box show a test checker in place of the grass, and the plain map gets its grass back.
   - **New objects with textures of their own, built and tried in game 2026-12-10: works** (docs/maps.md, "New objects with textures of their own"). `tools/phyre/cluster_write.py` writes whole clusters again (all 382 map and 872 character models keep their content). `geometry.add_segments` adds a segment with a material, parameter buffer, import and texture of its own, copied from a template segment. The location build also writes the new texture and the map's asset header listing it. In Blender, an object with an image texture that is no segment becomes one. Finding: a new material's id must start with its template's (the game reads the PS2 texture numbers from it), or the map crashes while loading. In game, `calm_geometry`'s crate shows its own texture, lit like the ground under it.
   - **Single-slot meshes, 2026-12-11:** a mesh with one material slot can now take a new segment (its slot becomes an array of two), so 356 map models have a usable template (was 226); tried in game. Two new objects first crashed the game: it rounds each instance list's start up to its class's alignment (16 for `PModifierNetworkInfoPacket`), and the new objects moved those lists off their boundary. The cluster writer now pads to keep them aligned; two crates load in `calm_geometry`.
   - **Swaying segments, built and tried in game 2026-12-11: works** (docs/maps.md, "Swaying segments"). The grass and foliage that sway are morphs: the game blends between two copies of a mesh's positions kept in the cluster (the segment's own and its undrawn target's). Editing such a segment now rewrites its target (each vertex keeps its sway) and both copies, so every drawn segment of the 357 map models can be edited (2,189 swaying ones in 54 models). In game, `calm_geometry`'s grass is raised with its ground and still sways.
   - **Cameras for a moved map, built and tried in game 2026-12-12: works** (docs/maps.md, "Cameras for a reshaped map"). A location's `"camera_move": [x, y, z]` moves every camera coordinate of the source's event script: the eye and look-at positions, the filters that keep the camera in an area, and the splines and data points in the script's shared data (`tools/maps/cameras.py`, argument layouts from the decompiled call handlers). All 396 events pass the offline check (71,096 coordinates in 289 events; 1,073 computed ones are left as they are). In game, `calm_geometry`, raised 20 units, now frames like the plain map.
   - **Cameras placed in Blender, built and tried in game 2026-12-12: works** (docs/maps.md, "Cameras placed in Blender"). A location's Blender scene shows the source's cameras (eyes as Blender cameras with the game's field of view, look-at points, filter lines, splines); `export` writes the moved ones to the location's `"cameras"` file, and the build sets those calls and blocks outright. In game, `calm_cameras` shows the agency from an eye placed in Blender and rides a raised eye path at its entrance; the preview's field of view matches the game's within about 2%.
   - **Effects for a reshaped map, built and tried in game 2026-12-12: works** (docs/maps.md, "Effects for a reshaped map"). A map's effect emitters (glows, smoke, floating lights) are a section of its `mapout.vpa`; a location's `"effect_move"` moves the free ones with a moved map, and its Blender scene shows them for placing one by one (`"effects"`). Emitters a script binds to an actor stay. Lights need nothing: characters are lit by directional `setActorLight` calls and the map's light is baked into its vertex colours. In game, `calm_effects` shows two emitters where they were placed in Blender.
   - **People and places moved with a moved map, built and tried in game 2026-12-12: works** (docs/maps.md, "People and places moved with a moved map"). A location's `"actor_move"` moves every place the event script gives in plain numbers (where people are put, walk and turn to, exit and trigger lines, the map's entrances), in the same pass as the cameras. In game, `calm_geometry`'s counter attendant, who was under the raised ground, stands behind the counter again.
   - **A second save sphere orb (new emitters), built and tried in game 2026-12-12: works** (docs/maps.md, "A second save sphere orb"). `effects.add_emitters` adds emitters to a map's effect list, moving the particle data after it and every offset the game relocates; a save sphere entity with `"glow": "own"` gets a copy of the map's glow emitter under a new effect number. In game, `calm_orb` shows both the game's sphere and a new one with an orb.
   - C3's list is done.
4. **C4, encounters and battle maps:** new formations from existing monsters, then new battle backdrops. New monster types are a separate, later effort.
   - **Formations of our own, built and tried in game 2026-12-12: works** (docs/battles.md). A location's `"battles"` file gives the game's fights other monsters (`tools/battle/battles.py`: a fight is a file of its own, `battle/btl/<field>_<nn>.bin`, whose formation is eight monster ids). The location serves its own copies while it is current. All 851 fights with monsters rebuild and swap offline. The mod command `battle <field>:<n>` starts any fight. In game, `calm_battles` fought Dingo, Condor and Water Flan, then three Bombs, in place of the Calm Lands' own.
   - **Encounter tables, built and tried in game 2026-12-12: works** (five random battles in the test location gave only its three fights, each with the location's monsters) (docs/battles.md, "Encounter tables"). A location's `"encounters"` file gives its groups other weights and danger; the build writes a whole `btl.bin`, and the mod points the game's table globals at it while the location is current (the game reads `btl.bin` only at start-up). Finding: the game loads a fight's file by its place in the field's table, not its number, so a group keeps its own fights in their places and only the weights change; `"battles"` gives those fights other monsters. Adding fight numbers or places (the PS2 CD tables) is not done.
   - **Battle backdrops, built and tried in game 2026-12-12: works** (docs/battles.md, "Battle backdrops"). A backdrop is a map of its own (`ps3data/btlmap/<area>/<name>`: HD model and textures); a location's `"backdrops"` gives one geometry and textures of its own (the field geometry tools, now also for the 52 backdrop models, which round-trip byte for byte), and an encounter group's `"battlefield"` can name another backdrop. Finding: the battlefield number is 0x401 plus the backdrop's place in the PS2 CD name table (`tools/battle/backdrops.py`); below 0x400 it is a field's map id. In game, `calm_backdrop`'s battles show a checker ground and raised cliffs (and the plain map's the game's own right after), and `calm_battles`' plains fights are on the Mi'ihen Highroad backdrop.
   - C4's list is done (new monster types are a separate, later effort).
5. **C5, world integration:** reachable from existing maps, and listed as an **airship destination** (the airship's destination menu is a natural place to add new locations late in the game).
   - **Additions to game maps, built and tried in game 2026-12-12: works** (docs/maps.md, "Additions to game maps"). A location with `"addition": true` is the source's own game map with the location's additions (people, exits, ...), set up whenever the game sets up that room plainly; quests see the event's name and saves stay ordinary. An exit among them leads into any mod location, so locations are reachable from the game's world. In game, the plain Calm Lands agency map (`calm_gate`) got a gate into `besaid_in_calm`, after a warp and after loading a save made there.
   - **Airship destinations, built and tried in game 2026-12-12: works** (docs/maps.md, "Airship destinations"). A location's `"airship"` key lists it in the NavMap (event `hiku2100`), always or while a mod save value is set; choosing it flies there. Finding: the NavMap's script builds the list itself and every destination-dependent step is a switch on a code; code 12 (Bevelle Temple) has name textures but is never listed, so the build (`tools/maps/airship.py`) gives it to the location: a list entry behind the mod's call 0xF002, cases copied from a nearby destination's (globe position, camera), a jump into the location, and its name in the game's own letters cut from the other names. In game, "Calm Basin" was the last entry, looked like the game's own names, and led into `calm_backdrop`. Limits: one destination; the Spiran name is blank unless given as a PNG.
   - C5's list is done.

### 7.3 Tooling: `ffxo-blender` add-on
- Import an existing map (geometry + walkmesh + entities) for reference and scale.
- Author layers: render geometry, walkmesh (with per-triangle flags), trigger volumes, cameras, entity markers (NPC, chest, save sphere, exit with target map/entrance, encounter zone).
- Export to `content/maps/<map_id>/` as: Phyre geometry (or `.fxm`), walkmesh in the game's binary format, and `map.json` (entities, exits, BGM, encounter table, display name).
- `ffxo.maps` registers maps at startup from those folders.

### 7.4 Milestones
C1 to C5 as listed above. The first new location should be small (one room plus one exit) and serve as the setting of the first side story (B5).

### 7.5 Risks
| Risk | Mitigation |
|---|---|
| Map tables or IDs hard-coded in many places | Phase 1 inventory of every reader of the table; Fahrenheit's table-override pattern |
| Walkmesh format has engine assumptions (connectivity, precomputed adjacency) | Round-trip an existing walkmesh through our exporter before making new ones |
| New maps break saves that are loaded without the mod | Store a safe fallback map ID in the save; on load without the mod, the player is placed at the entrance map |

---

## 8. Workstream D: Menus and the in-game Settings menu

### 8.1 Menu framework (`ffxo.ui`)
- Hook the main menu's item-list construction (from Fahrenheit's `TkMenu`/`TkWindow` definitions plus Phase 1 work) to **add entries**: "Settings" and "Quests". Optionally also on the title screen.
- Native-styled widgets: windows, lists, toggles, sliders, option pickers and tabs, drawn with the game's own window and text primitives so they look like FFX. Controller and keyboard navigation use the game's input layer.
- Prototype each screen in ImGui first (Fahrenheit already has ImGui and an F7 settings menu), then build the native-styled version.
- A **menu extension API** so other mods (quests, maps) can register their own pages.

### 8.2 Settings menu contents
Store settings through Fahrenheit's `FhSettingProvider<T>`. Each setting is marked "live" or "applies after restart".

| Setting | How it's applied | Live? |
|---|---|---|
| Resolution, display mode (windowed / borderless / fullscreen) | Phase 1 finds where the launcher's settings are stored and where the game creates its swap chain and render targets. First version: write the setting and apply on restart. Later: `IDXGISwapChain::ResizeBuffers` plus recreating the game's render targets. | Restart first, live later |
| Internal render scale | Only if the game's render-target sizes can be overridden (Phase 1) | Restart |
| Frame-rate / V-sync | Swap-chain present interval; the game's simulation is tied to frame rate, so cap options carefully | Live |
| Model quality (Original / High / Ultra) | `ffxo_render`: model swap on/off, LOD, texture mip limit | Live (reloads models) |
| Hair physics, cloth physics, subsurface skin, shadow quality, strand hair (if TressFX lands) | `ffxo_render` feature flags | Live |
| Voice language | Found in Phase 1 ([docs/re/ffx-exe.md](docs/re/ffx-exe.md), "Settings and language"): voice follows the region, and a hook on `FmodVoice::setRegion` switches JP/US banks independently of text language (prototype works; applied at sound init, so restart first, live later). | Restart first |
| Text language | The game's existing language selection, plus our `lang` files | Restart (to check) |
| Subtitles on/off | Hook the message window: when a voiced line plays and subtitles are off, suppress the window but keep the timing | Live |
| Volume (music, SFX, voice) | FMOD channel-group volumes | Live |
| Mod features | Turn workstreams on or off (e.g. disable model replacement) | Live where possible |

### 8.3 Milestones
- **D1:** ImGui Settings page that saves and reloads settings (Fahrenheit F7 menu).
- **D2:** "Settings" entry added to the native main menu, with native-styled widgets.
- **D3:** subtitle toggle, volume and model/physics quality working live.
- **D4:** voice language switching.
- **D5:** live resolution and display-mode changes.

**Status (2026-12-02):**
- **D2 done.** "Settings" and "Quit Game" are on the native main menu. Settings opens the game's own Config screen with our option list: 21 settings, scrolling, with values stepped by left/right. Quit Game asks with the game's Yes/No dialog. See [docs/re/ffx-exe.md](docs/re/ffx-exe.md), "Main menu" and "Config screen".
- **Applied live:** brightness and volume, confirmed in game. They go through the game's own apply routines: the unused PC graphics dialog and the sound-volume push.
- **Should apply live, not yet confirmed:** graphics options and resolution/display mode (D5).
- **After a restart:** text language, voice language (D4, confirmed JP with EN text), encounter rate and invincible.
- **Saving:** changes persist through the game's own GameSetting.ini writer. The game rewrites that file from memory on exit.
- **Subtitles (D3), built and tried in game 2026-12-12: works.** A "Subtitles" row (On/Off, live) on the Settings screen, kept in `fahrenheit/ffxo_settings.json` with the voice language. Off: the game's voiced field lines are said with nothing on screen and keep their timing, because the scripts close those windows when the voice ends; the mod's own cutscene lines with a voice show no window and last as long as the voice. Seen in game: the new-game opening (cliff narration, Tidus with the kids at the dock) with nothing on screen, then with subtitles on again; a voiced cutscene line without and with its window. See [docs/re/ffx-exe.md](docs/re/ffx-exe.md), "Voiced lines and subtitles". Not covered yet: battle lines and FMVs. The row itself was not tried on the Settings screen (the `subtitles` command was, and the row calls the same switch).
- **Still open:** the D1 ImGui page was skipped in favour of D2; model/physics quality (D3); a menu extension API for other pages.

---

## 9. Cross-cutting concerns

### 9.1 Memory and performance (32-bit)
- The official build already has the 4GB (LAA) patch, which is the maximum a 32-bit process can address. The limit covers CPU-side memory: the game, the .NET runtime, our code, and any asset data kept in system RAM.
- **Phase 1 test (one day):** a small 32-bit D3D11 test program uploads several GB of textures and meshes while VMMap watches its address space. This confirms how much of a GPU upload the driver maps into the process on our target GPUs. Expected result: little or none, so VRAM, not the 4 GB limit, sets how detailed models can be. If a driver does map large amounts, revisit the detail targets in 5.2.
- Native code keeps no CPU copies of GPU data. Use memory-mapped file reads for model streaming, then unmap.
- `ffxo.core` logs committed memory, largest free virtual-address block and VRAM use every few seconds, and warns in the inspector if address-space headroom gets low.
- The .NET runtime is already in the process. Avoid large managed allocations each frame (use pooled buffers).
- Performance target: hold the game's 60 fps on a mid-range GPU (to be set) with the full party replaced at "High". Profile with RenderDoc and GPU timestamp queries shown in the inspector.

### 9.2 Saves and compatibility
- All mod state goes in the extended save block. A save made with the mod must load without crashing when the mod is removed (fallbacks for new maps and items).
- Each content pack declares its version. The save records which versions were used, and the runtime handles migration.

### 9.3 Localization
- Every user-facing string goes through Fahrenheit's localization (`lang` folders). English first; the structure supports the game's other text languages.

### 9.4 Testing
- **Unit tests** for format parsers (round trips on real files from the lab copy, which never get committed), quest logic and schema validation (`quest-lint` in CI).
- **In-game test scenes:** a debug menu that warps to a map with a set story-progress value and party, so each feature can be checked quickly.
- **Automated smoke test:** a script launches the lab copy, loads a test save, checks the log for errors and takes a screenshot (using the game-automation approach).
- **Regression captures:** RenderDoc captures of fixed scenes, compared before and after renderer changes.

### 9.5 Packaging and distribution
- Each mod ships as a Fahrenheit mod folder (`<id>.manifest.json`, DLLs, `efl/`, `lang/`, `resources/`). Users install Fahrenheit plus our mods and add them to `loadorder`.
- Releases contain **no game files and no extracted or derived game assets**: only our code, our original assets, and data that refers to game assets by ID or path.
- Build mods against the global `Fahrenheit.Sdk` (Fahrenheit says publicly distributed mods must use it).

### 9.6 Legal and community
- FINAL FANTASY X is Square Enix's IP. A free, non-commercial mod that ships only original work is the norm in this community. Don't sell it, and don't include ripped assets from any game, including FF7 Remake.
- Fahrenheit is LGPL-3.0-or-later. Using it as a dependency is fine; any changes we make to Fahrenheit itself must be released under the LGPL.
- **Fahrenheit does not accept AI-assisted issues or pull requests.** If we find bugs or need new hooks in Fahrenheit, a human writes those reports and patches. Keep AI-assisted work in this repo.

---

## 10. Order and rough size

```
Phase 0 Lab/toolchain ---> Phase 1 RE foundation ---+--> D1-D3 Settings + menus
                                                    +--> B1-B4 Quest + cutscene framework --+--> B5 First side story
                                                    +--> C1-C2 Map clone + walkmesh --------+     (in C3's first new location)
                                                    +--> A1-A3 Model pipeline + render hook --> A4-A7 Shading, physics, faces, full party
```

| Phase | Depends on | Rough size (one experienced developer, plus artists for A) |
|---|---|---|
| 0 Lab and toolchain | nothing | 1-2 weeks |
| 1 RE foundation | 0 | 2-3 months (and continues as needed) |
| D Menus and settings (D1-D3) | 1 | 1-2 months; D4-D5 another 1-2 months |
| B Quest framework (B1-B4) | 1 | 3-4 months |
| C Locations (C1-C2) | 1 | 2-3 months; C3-C5 3-6 months more |
| A Render pipeline (A2-A6) | 1 | 6-9 months of engine work |
| A Character art | A1 skeleton export | ~2-4 months per character for one senior character artist at FF7 Remake quality |
| Content (each side story / location) | B, C | depends on scope |

Suggested first public slice: **D1-D3 + B1-B4 + one short side quest in an existing map.** It's the lowest risk, it proves the framework, and it doesn't wait for the character art.

---

## 11. Decisions and inputs needed

1. **Story and quest outlines** (you said these will come later). Needed by B5.
2. **Location designs.** Needed by C3.
3. **Character art source:** your own artists, commissioned artists, or a mix? This decides the schedule for workstream A.
4. **Voice acting:** new voiced lines or text only for the first side stories?
5. **Scope of FFX-2:** this plan targets FFX only. Supporting FFX-2 too would roughly double the Phase 1 work.
6. **Minimum PC spec** to set the performance target.
7. **Existing mods:** are the current `.ffxmod` texture packs and UnX meant to coexist with this mod? Supporting UnX/Special K adds compatibility work (Fahrenheit needs `--extdbg` with Special K).
