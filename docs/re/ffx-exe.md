# FFX.exe findings

Status: started 2026-12-01. Target: `FFX.exe` SHA-256 `0537B2A1…686D` (see [baseline-hashes.json](../baseline-hashes.json)),
image base `0x400000`. Offsets below are **module-relative** (what `FhUtil.get_at` and `FhCallLocation` take);
Ghidra addresses (`FUN_…`, `DAT_…`) are those plus `0x400000`.

## Tooling
- Ghidra 12.2 (`F:\FFX_Lab\tools\ghidra_12.2_PUBLIC`), JDK: Temurin 21. Project: `F:\FFX_Lab\re\ghidra\ffx` (outside the repo).
- [tools/ghidra/XrefDecomp.java](../../tools/ghidra/XrefDecomp.java): lists references to addresses and decompiles the referencing
  functions (or, with `f:<addr>`, the function itself) into one text file:
  ```
  analyzeHeadless.bat F:\FFX_Lab\re\ghidra ffx -process FFX.exe -noanalysis -readOnly ^
      -scriptPath tools\ghidra -postScript XrefDecomp.java out.c 0x23C44E4 f:0x7BDE50
  ```
- Decompiled output stays in `F:\FFX_Lab\re\decomp` (derived from the game; not committed).

How each finding is known: **[decomp]** read in Ghidra's decompiler, **[runtime]** observed in the running game via `ffxo.core`.

## Actors (CHR work)
| Offset | Type | Meaning | How known |
|---|---|---|---|
| `0x1FC44E0` | `int` | Actor slot count | [decomp] [runtime] |
| `0x1FC44E4` | `Actor*` | Actor table (Fahrenheit's `Globals.actors`) | [decomp] |

- `FUN_00825670(count)` allocates the table: `count * 0x1100` bytes (twice 0x880 per slot, so possibly a second block after the table; not checked), stores `count` at `0x1FC44E0`, clears each slot's in-use byte (+2), +4 and +0x830, and tags the block `"[CHR WORK]"`. [decomp]
- Slot size `0x880`: the game prints `"sizeof(CHR)=%x\n", 0x880` in `FUN_00826ea0` (CHR system reset; also loads `/ffx/proj2/chr/common/%s.tbl` for 7 tables). [decomp]
- `FUN_00824f90` is `Ch_Allocate` (debug string `"SG:Ch_Allocate %s:%s\n"`): takes the first slot whose byte +2 is 0, zeroes it, sets +2 = 1, stores the model record pointer at **+0x1C4** (name strings at record +0x71 and +0x91), then sets defaults (scale 1.0 etc.). [decomp]
- `FUN_008261f0(id)`: finds the in-use actor whose `chr_id` (+0) equals `id`. [decomp]
- `FUN_008268e0`: frees all in-use actors, then the table, and zeroes the pointer and count. [decomp]
- Runtime, room 349 (game start): 36 slots, 10 in use. Slot 0 = chr 1 (Tidus) at (-20.5, 17.0, 209.5); chr 2–7 loaded at the origin; three with IDs `0x4001`, `0x4029`, `0x400B`. [runtime] The high bits of `chr_id` probably select the asset folder (`pc` vs `npc`…) and the low bits the model number (`c001` = Tidus). To confirm against `chr/npc/n001` etc.

### Live pose: actor → runtime model → mesh instance [runtime]
Found by searching memory in the campfire opening (room 349 after New Game, whole party on screen) with the
probes in `ffxo.core` ([pose_probe.cs](../../src/ffxo.core/pose_probe.cs), triggered by
[scripts/probe-campfire.sh](../../scripts/probe-campfire.sh)). Code: [game_addrs.cs](../../src/ffxo.core/game_addrs.cs),
[skeleton.cs](../../src/ffxo.core/skeleton.cs).

- **Runtime PArray counts carry a flag in bit 31.** The engine reads `count & 0x7FFFFFFF` (seen in `FUN_00643cc0`). Loaded Phyre objects otherwise keep the file layout (see [character-assets.md](character-assets.md)).
- **`actor + 0x830` → runtime model object** (the field `FUN_00825670` clears). It is a small arena of debug-heap sub-blocks (`ABCDEF12`, size, alignment, …).
- **The actor's `PMeshInstance` lives inside that arena:** `+0` = `PMesh*`, `+8` = `m_currentPose` count (= joint count), `+0xC` = pose pointer. Its offset depends on allocation order: `+0x34`, `+0x54`, `+0x74` (most), `+0x694`, and up to `+0x36604` for Tidus. `GameAddrs.actor_mesh_instance` finds it by scanning 512 KB from the model object for a pointer to a valid `PMesh` followed by a matching count. It caches the offsets per model object (cleared on room change).
  - **The arenas are shared, so an actor's instance can lie past the start of the next actor's model object.** Measured 2026-12-13 after loading the Calm Lands autosave: Tidus's instance (79 joints, placed by its world matrix at his position) sat at his model object +0x68D4, which is 0x4124 into Yuna's model object, 0x27B0 after his.
  - The scan used to stop at the next model object, so Tidus had no pose after that load. Loading save 91 laid memory out differently, and there it worked.
  - Now instances past the actor's own block are taken only when their world matrix stands where the actor stands. The fallbacks (last match, moved root joint, first) consider only the actor's own block.
  - A scan that finds no valid instance (one made during a load) is repeated, at most twice a second.
  - **The model object links its own instances** (found 2026-12-13): model object `+0` = instance count, `+4` → an array of `PMeshInstance` pointers. On all 28 actors of the Calm Lands (save 91) the first entry stood where its actor stands. The scan had picked a 99-joint instance for Tidus there. `GameAddrs.linked_instance` now reads this link first, and the scan is only the fallback.
- **A mesh's segments and their D3D buffers** (found 2026-12-13 on Tidus, by searching memory for the index buffers his draws bind): PMesh `+0` = segment count (bit-31 flag), `+4` → 0x6C-byte segment records. In each record, `+0x38` = index count (8790 for segment 0, as drawn), `+0x48` = the segment's `ID3D11Buffer*` index buffer, and `+0x4C` = another D3D object (likely the vertex buffer). `GameAddrs.mesh_index_buffers` reads them.
- **`m_currentPose` holds local joint matrices** in the file's convention (column-major, translation in elements 12–14). Joint 0 is the identity; joint 1 carries the actor's placement in the scene, in game units, Y down. Over 30 frames the joints move a little (0.01–0.014 units: idle animation). During this cutscene the actor's own `chr_pos_vec` stays (0,0,0); the placement comes from the pose.
- World joint matrices: `world[j] = local[j] * world[parent[j]]` (row-vector form), with parents from `PMesh.m_matrixParents`. Implemented in `Skeleton.world_pose`.
- Every loaded mesh also has the file's own `PMeshInstance` 0x174 bytes after it, always at the default pose. It is a template, not what is drawn.
- Observed in the campfire scene:

| Slot | chr | Mesh (joints/segments) | Notes |
|---|---|---|---|
| 0 | 1 Tidus | 79/13 (`c001`) | instance far into the arena (`+0x31DD4`, `+0x36604` in two runs) |
| 1 | 2 Yuna | 80/22 (`c002`) | default pose while she is off screen |
| 2 | 5 | 79/9 | |
| 3 | 4 | 114/18 | |
| 4 | 3 | 94/17 | |
| 5 | 6 | 121/24 | arena also holds two more instances |
| 6 | 7 | 104/19 | |
| 7–9 | 0x4001, 0x4029, 0x400B | 0–3 joints | props; 0- and 1-joint meshes are static |

- The game also keeps a registry of loaded meshes: an array of `(PMesh*, joints, segments)` triples, plus 0x3C-byte records that point at each mesh. Its owner is not identified yet.

## Camera and world-to-screen mapping (solved, from a RenderDoc capture)
**FFX.exe is relocated at load time** (ASLR): it loaded at `0x00CE0000` in every run checked. Module offsets come
from `FhUtil.ptr_at` (real base). An earlier note gave `0x116FC08`; that offset was wrong.

**Character draw constant buffer** (VS, about 7 KB, updated with `UpdateSubresource` before each skinned draw;
read from capture `F:\FFX_Lab\re\rdc\ffx_frame7779.rdc`, analysed with
[tools/debug/rdc_constants.py](../../tools/debug/rdc_constants.py)). Rows are float4:

| Rows | Content |
|---|---|
| 3 | Camera position (eye), w = 1 |
| 4–7 | **View** (row-major 3×4 + `0 0 0 1`; column-vector convention, translation in column 4) |
| 8–11 | **Projection**: x-scale, y-scale, `-1 -1` / `-1 0` (w = −z, near 1, infinite far) |
| 12–15 | Projection × View |
| 16–19 | Projection (again) |
| 20–23 | Camera-to-world |
| 24+ | Render parameters (viewport 1920×1080 and its reciprocals, fog/colour terms, …) |
| 40–43 | **World = diag(−1, −1, 1)**, with no translation (in this cutscene capture; in the field and in battle, diag(−1, −1, 1) times the character's placement) |
| 44–47 | View × World |
| 52–55 | Projection × View × World |
| later | Bone palette (runs of up to ~57 rigid 4×4 matrices) |

**So:** `clip = Projection · View · diag(−1, −1, 1) · p`, where `p` is a joint position from the live pose (game units, Y down).
- In that capture (a cutscene) each character's world matrix is a fixed axis flip, and its placement in the scene comes entirely from the pose root. In the field and in battle the world matrix carries the placement instead (see "Live camera" below).
- Checked: projecting all party skeletons from a memory snapshot of the same frame ([tools/debug/ext_read.py](../../tools/debug/ext_read.py)) through these matrices puts Wakka, Auron, Lulu and Rikku on their own figures.

**The game's copy of the camera:**

| Module offset | What |
|---|---|
| `0x88FC08` | Projection (16 floats, column-major) |
| `0x88FCFC` | Camera-to-world |
| `0x88FD3C` | View |

These are **shared scratch**: later passes (UI, post-processing) overwrite them within the frame, and other passes also leave valid-looking perspective cameras there. Sampling them on the game thread (`GameCamera.sample`) is only a fallback.

**Live camera = what the GPU receives.** [GpuCameraHook](../../src/ffxo.core/gpu_camera_hook.cs) hooks `ID3D11DeviceContext::UpdateSubresource` (vtable slot 48; device context from Fahrenheit's `FhImguiModule._ptr_device_ctx`).
- It accepts only constant buffers with at least 44 rows whose rows 8–11 are a perspective projection and rows 40–43 are a character world matrix.
- **The world matrix has two forms** (measured 2026-12-13):
  - In cutscenes such as the campfire opening it is the bare flip diag(−1, −1, 1), and the placement is in the bone palette.
  - In the field and in battle (Calm Lands) it is the flip times the character's placement: `[c 0 s tx] [0 −1 0 ty] [s 0 −c tz] [0 0 0 1]`, where the xz block is a reflection and the translation is (−x, −y, z) of the actor's position. There, no buffer has the bare flip.
  - Either way game space → clip is Projection · View · diag(−1, −1, 1), so the filter accepts any upright placement (flipped Y, unit xz block with determinant −1, any translation).
- Rejected uploads are mostly the ~1 KB buffers (1072 and 1232 bytes) and the character buffers of the shadow passes. Those have an orthographic projection: rows 8–11 `[s 0 0 a] [0 s 0 b] [0 0 −0.0167 −0.00167] [0 0 0 1]`.
- Character buffer sizes seen: 6992, 7056, 7072, 7104 and 7136 bytes.
- From the accepted buffers it copies the view and projection into `GameCamera`.
- Throughput: about 50,000 constant-buffer uploads per second, 15–25% of which are accepted; no visible cost.
- A Debug build logs the counts every 20 seconds ("Camera buffers: …"), with one sample of a rejected buffer of each kind.

**Verified live (2026-12-02, campfire opening):** the bone overlay draws every party member's skeleton onto their figure across several shots (Tidus standing; Auron, Wakka, Rikku, Lulu and Kimahri seated). Known gaps:
- Yuna gets no lines, neither as a small seated figure nor in her close-ups.
- Close-up shots show no skeletons at all; those draws probably use another shader/constant layout, so the camera stays at the previous shot's.
- A few long stray bones on Rikku and Lulu (cloth or helper joints).

Ruled out along the way:
- Phyre `PCameraPerspective` objects.
- `MsCameraMoveFrame`/`MsCameraMoveAcc` (event camera interpolation).
- The mesh instance's `m_localToWorldMatrix` pointer.
- An x-scale "fix" from an early, mislabelled fit.

### Render hook (plan A2)
Our own geometry drawn inside the game's scene pass, hidden by whatever is nearer.
- **Native drawing:** [src/native/ffxo_render](../../src/native/ffxo_render) builds `ffxo_render.dll`.
  - Win32, static CRT, C++20, links `d3d11` and `d3dcompiler`.
  - MSVC toolset v145 (VS Build Tools 2026, Windows SDK 10.0.26100).
  - `scripts/deploy.ps1` finds MSBuild with `vswhere -all` (the 2026 install reports itself incomplete, so `-latest` finds nothing) and builds it. The csproj copies it into the mod folder.
- **Exports:**
  - `ffxo_render_draw(ctx, clip_from_game, objects, count)`: each object has a model matrix (row-vector form, game space) and a colour.
  - `ffxo_render_status()`.
  - Shaders are compiled at first draw with `D3DCompile` (vs_4_0/ps_4_0).
- **Draw point:** [RenderHook](../../src/ffxo.core/render_hook.cs) is called from GpuCameraHook at the first accepted character constant buffer of each presented frame. At that moment the game's scene target, depth buffer and viewport are bound.
- **Targets (measured):**
  - Render target: 1920×1080, format 28 (`R8G8B8A8_UNORM`), 8× MSAA.
  - Depth: view format 45 (`D24_UNORM_S8_UINT`).
  - The game's depth-stencil state: depth on, write on, func 4 (`LESS_EQUAL`), stencil off.
  - We draw with depth test and write, using the comparison func read from the game's bound depth-stencil state (one cached state per func).
- **State save and restore** (as imgui_impl_dx11 does):
  - rasterizer, blend (factor and mask), depth-stencil (and ref);
  - VS/PS/GS/HS/DS with their class instances (GS/HS/DS are nulled for our draw);
  - VS/PS constant buffer slot 0, topology, index buffer, vertex buffer 0, input layout.
  - The draw is skipped when no RTV or DSV is bound.
- **Verified live (2026-12-13):**
  - A 50 cm magenta box beside Tidus is drawn in the Calm Lands field, hidden cleanly behind rocks and slopes.
  - It is drawn in battle and in the campfire opening.
  - The credits text and UI draw over it, as they should.
  - No damage to the game's own drawing was seen.
- **Test object:** off by default since A3. `testmesh on|off|here|follow` in `fahrenheit/ffxo_quest.cmd` controls it.
- **Gaps:**
  - Cutscene close-ups are untested; their draws may not pass the camera filter.
  - After some loads, `GameAddrs.actor_mesh_instance` found no mesh instance for Tidus, because his instance lay in the next actor's block. This is fixed (see "actor + 0x830" above), and the box is again placed from his pose (checked with the Calm Lands autosave, 2026-12-13). If a pose still can't be read, the box falls back to his actor position plus half his height (9 units).

### Skinned replacement (plan A3)
Tidus's own draws are skipped, and our model is drawn in their place, skinned from the game's live pose.
- **Model file (`.fxm`)**, built by [tools/render/fxm.py](../../tools/render/fxm.py) from a spec in `content/models/render/*.json` into `content/models/render/build/` (gitignored: it is made from game data). The csproj copies both into the mod's `resources/models/`.
  - The spec names the actor (`"chr": 1`), the source model (`c001`), its textures and material map, and its parts (segment lists with flags); see "Character shading" below.
  - Layout (`FXM4`, since A6), little-endian:
    - header `FXM4`, version 4, joints, vertices, indices, submeshes, textures, game joints (32 bytes): the first "game joints" joints are the game's skeleton, the rest our hair and cloth chains;
    - per joint: name[32], parent (i32), inverse bind (16 floats, column-major, so read straight into `Matrix4x4` it is the row-vector form);
    - per submesh (48 bytes): first index, index count, source segment, flags (1 two-sided, 2 hair strands along u); base, material and normal texture index (i32, −1 none); alpha cutoff; tint RGBA;
    - physics (see "Hair and cloth physics"): group, chain and collider counts and 0 (u32 each); a 32-byte name per group; per chain (64 bytes) first joint, joint count, anchor joint, group, collider mask (u32 each) and stiffness, damping, gravity, follow, radius, limit, wind (floats); per collider (32 bytes) joint (i32), radius, two points in the joint's bind-local space;
    - face (see "Faces"): frame count (u32, 0 = none), face segment (i32), eye rectangle (4 floats, base-texture UVs), open, half and closed frame (i32 each, −1 none); per frame a 16-byte name, the FNV-1a hash of its largest level (u32) and its texture index (i32);
    - per texture: DXGI format, width, height, mip levels, byte size, 0, then the mip chain (padded to 4 bytes). The base texture is the game's own block data with an sRGB format (DXT5 → 78); PNGs become RGBA8 with box-filtered mips;
    - vertices of 72 bytes: position, normal, tangent + handedness, UV, 4 joint indices (u16, hierarchy order), 4 weights;
    - u32 indices.
  - Weightless vertices go to the segment's first palette joint, and rigid segments to their matrix. `fxm.py build` checks that the bind pose moves no vertex more than 1e-3 units.
- **Native:** `ffxo_render_load_model(path)` registers a file (loaded at first draw into immutable buffers). `ffxo_render_draw_skinned(ctx, clip_from_game, id, bones, count)` draws it.
  - Skinning runs on the GPU from a 256-matrix cbuffer at b1 (`row_major`, row-vector form): `skin[j] = inverse_bind[j] · world[j]`, where `world` is `Skeleton.game_pose` in game space.
  - It saves and restores VS constant buffer slots 0–1 as well as the A2 state.
- **Which draws are Tidus's** ([gpu_camera_hook.cs](../../src/ffxo.core/gpu_camera_hook.cs), [render_hook.cs](../../src/ffxo.core/render_hook.cs)): `ID3D11DeviceContext::DrawIndexed` (vtable 12) is hooked.
  - **The game uploads a batch of character constant buffers and only then draws.** Each draw binds its buffer at VS slot 0, so the last upload says nothing about the next draw. Measured: the buffer bound at a draw was almost never the one uploaded last.
  - So each character-sized upload (4 KB or more) records what that buffer now holds: a scene pass (perspective projection, upright world), placed or with the cutscene bare flip. Shadow passes (orthographic) and anything else are not recorded.
  - At a draw, the buffer bound at VS slot 0 is looked up (`VSGetConstantBuffers`). If it holds a scene pass and the bound index buffer is one of the replaced actor's segment buffers (read from his mesh every update), the draw is skipped.
  - This works the same in the field, in battle and in cutscenes, where the world matrix has no placement. Shadow passes bind the same index buffers but are not recorded, so the game's shadow of Tidus stays.
  - Our model is drawn at the first skipped draw of each frame. If no pose can be read, nothing is skipped that frame.
  - A re-entrancy flag lets our own native draws through the hook.
- **Dead ends:**
  - Matching the placed world translation to the actor's position: it hid other things drawn after his upload, and it can't see cutscenes.
  - Matching the cutscene bone palette against our skin matrices: never closer than ~11 units.
  - Learning index ranges from placed draws: no use in a room that is only a cutscene.
- **Verified live (2026-12-13):** exactly 13 draws hidden per frame (his 13 segments), with no pose failures.
  - Calm Lands field, standing, walking and running: our model in every frame, the game's Tidus never shown.
  - Battle: stance, attacks and the victory pose. His sword is a separate model the game still draws, and it follows our model's hand.
  - The campfire opening (a cutscene with the bare flip): our model sits in his place in the seated pose.
- **Gaps:**
  - The pose is read on the render thread at draw time from the live instance. When the game thread has already posed the next frame, our model is a frame ahead of the game's shadow.
  - Two instances sharing one mesh (two copies of Tidus) would both be hidden, with only one drawn.
  - Draws whose world matrix fails the upright filter (a tilted placement) are not hidden.
  - Untested: other cutscene styles, swimming, and other outfits (another mesh, so not replaced).
- `replace on|off` in `fahrenheit/ffxo_quest.cmd`; on by default in Debug builds. The log shows "Replacement: …" every 20 seconds.

### Character shading (plan A4)
**The game's character shaders are not in FFX.exe.** The exe's 79 DXBC blobs are the 2D and PS2-style ones. The 3D character shaders are `ffx_data/gamedata/ps3data/shaders/d3d11/phyrechrlitshader.fx#<hash>.phyre` in `FFX_Data.vbf` (220 files, 8,576 VS/PS blobs; `tools\vbf\vbf.py extract … 'ffx_data/gamedata/ps3data/shaders/d3d11/phyrechrlitshader*' <dir>`). Each blob carries its reflection, so `D3DReflect`/`D3DDisassemble` give names and offsets.
- **`$Globals` layout.** One cbuffer per stage; the vertex and pixel shader of a draw bind different buffers (Tidus in the field: VS 6,992 bytes, PS 7,072), both filled with the same scene values. Rows (16 bytes) that are the same in every blob:
  - 0–1 globalColorMask, 2 PhyreMaterialSwitches; 3 EyePosition, 4–7 View (rotation rows with the translation in w), 8–11 Projection, 12–15 ViewProjection, 16–19 ViewProjection2, 20–23 ViewInverse; 24 near/far, 25 viewport;
  - 26 GlobalAmbientColor; 27 FogColor + FogNear (w); 28 FogFar, FogCurve, FogLimit, GlobalTime; 29 BGColor;
  - 30 CharacterAmbientLight; 31 CharacterShadeColor + CharacterShadeCoeff (w); 32–35 LgtMatVec, 36–39 LgtMatClr (a vertex key light; its intensity is row 39);
  - 40 World, 44 WorldView, 48 WorldInverse, 52 WorldViewProjection, 56 WorldViewInverse; 60–65 specular and colour-scale extras; 71 clipPlane; 84 onward BoneTransforms (80 matrices in the layouts characters use).
  - After 80 bones: 404 MaterialColour, 407 fgEff, 408–409 VertexColorOrigin / Modify. **Light0** (`m_direction` towards the light, `m_colorIntensity`) is at byte 6,640 (rows 415–416) in the layouts that have it: always for sizes 7,008, 7,072, 7,136, 7,168 and 7,200; never for 6,912, 6,992 and 7,056; in some layouts of 7,040 and 7,104 (bone-less layouts have it at byte 1,520).
  - The FFX light rig (ffxLvMatrix, ffxLcMatrix, ffxcharlight/ffxshade, LvMatrix point lights, LcMatrix, charlight) sits at a fixed distance from the end: ffxLvMatrix at size − 288, charlight at size − 16. It held identity and zero in every scene measured.
- **The game's main pixel shader** (gamma space throughout, no lighting model beyond this):
  - level = GlobalAmbient + CharacterAmbient + ShadeColor × ShadeCoeff + Light0.colour × (dot(Light0.dir, n) × 0.5 + 0.5)², with `n` the skinned normal in render space (VS TEXCOORD2);
  - lit = texture × vertex colour × MaterialColour × level × max(vertex key light, 1);
  - fog: f = min(pow(saturate((|view depth| − FogNear) / (FogFar − FogNear + 0.01)), FogCurve), FogLimit), towards clamp(FogColor, .4, .58) × 1.08 + min(FogColor, .4) × 2.1 − .47, scaled by fgEff; then a grey-scale lerp by GrayScaleParam;
  - second target: the view-space normal with alpha 0.5 (read by the ambient occlusion).
- **Measured** ("shade dump"): the Calm Lands field: ambient (0.245, 0.318, 0.342) + shade 0.208, Light0 (0.784, 0.815, 0.81) from (−0.55, 0.70, −0.46). A Calm Lands battle: ambient (0.30, 0.33, 0.38) + 0.208, Light0 (0.68, 0.67, 0.66). The vertex key light was zero in both; MaterialColour and the vertex colours were 1. Without Light0 the formula is half as bright as the screen; with it, our copy of the formula matches the original Tidus pixel for pixel (median ratio 1.00 per channel).
- **Our shader** ([ffxo_render.cpp](../../src/native/ffxo_render/ffxo_render.cpp), `SKINNED_SHADER`) binds the game's PS buffer for the replaced draw at b2 (its VS buffer if the PS one is not an 80-bone layout) and keeps the game's light as the baseline, in linear space:
  - diffuse irradiance = lin(level × shape + Light0.colour × wrap), with Light0's half-Lambert squared as the game has it; skin uses a lower power in red so red light reaches further into the shadow; `shape` adds some extra direction to the ambient (half as much when Light0 is there);
  - GGX highlights from Light0 (a second, wider lobe on skin), two Kajiya-Kay highlights along hair strands, a catch light on wet (eye) surfaces, and an environment reflection that only smooth surfaces show (non-metals a quarter as much: these textures paint black far darker than anything that reflects, and an even reflection turns the dark leather grey);
  - alpha cutout (hair strips, lattice, chains), two-sided parts, the game's fog, and the view-space normal on the second target.
  - Field result: brightness within about 10% of the original, with shape and highlights; dark leather is lifted a little by its sheen (0.15 against 0.10).
- **Command:** `shade` in `ffxo_quest.cmd` lists the settings (shape, specular, subsurface, hair, exposure, key, view, fog); `shade <setting> <value>`, `shade reset`; `shade view shaded|albedo|material|light|normals|game|facing` (`game` = the game's own formula); `shade dump [vs|ps]` logs the game's light for the replaced character ("Game light: …").

### Hair and cloth physics (plan A5)
The game binds Tidus's hair rigidly to his head joint, and moves his hood and cloth flaps with PhyreEngine cloth (per vertex, not decoded). Our model swings them itself, on chains of joints added after the game's skeleton.
- **Chains** ([tools/render/chains.py](../../tools/render/chains.py), called by `fxm.py build`): the spec's `physics.groups` name the segments that swing, the game joint they hang from (anchor), and either a centre (strands spread out from it: hair) or a direction (strands hang along it: cloth). The group's vertices are split into strands by k-means (by direction from the centre, or by position across the direction), and each strand becomes a chain of new joints placed along it. Vertices are weighted between the chain joints around them and between their strand and the next nearest one, and back onto their original joints near the root. New joints have no rotation at the bind pose, so the bind check still holds.
  - `physics.colliders`: capsules (or spheres) on game joints, given in model space at the bind pose. A chain only collides with the ones its group lists. The build stops if a chain joint rests inside one of its colliders.
  - `fxm.py chains <name> [group]` draws the chains and colliders over the model from the front and side (`build/<name>_chains*.png`).
- **Tidus** (`content/models/render/tidus.json`): 140 joints, the game's 79 plus 61 in 22 chains: hair (segments 0–3, 10 strands of 3 joints on the head joint `SkeletonNode_61`), hood (segment 10, 3 × 4 on the chest `SkeletonNode_6`), vest corners (11, 4 × 2 on the hips `SkeletonNode_75`), hip strap (12, 1 × 3), shorts flap (7, 4 × 2 on the right thigh `SkeletonNode_78`). Eight colliders: head, neck, back, pelvis, thighs and shins. Model space faces −Z, with +X to his left.
- **Solver** ([physics.h](../../src/native/ffxo_render/physics.h), no Direct3D): position-based dynamics at a fixed 60 steps a second (up to 8 a frame; the anchor's motion is spread over the frame's steps). Per step: Verlet with damping, gravity (98 game units/s² along +Y) and wind; `follow` carries part of the anchor's movement along rigidly (so running does not fling the hair); `stiffness` pulls each joint towards where the animation alone puts it; then twice: out of the colliders, no more than `limit` degrees from the animated direction, and back to its length from the joint above. Each chain joint is then turned so its child lands where the simulation put it.
  - It starts again (chains snap to the animated pose) at the first frame, after a gap of more than 0.25 s, when an anchor moves more than 8 units in a frame (teleport), at a camera cut (the eye moves more than 8 units or turns more than 30° in a frame), at a room change, and on request.
  - `tests/physics_test.cpp`, run by [scripts/test-render.ps1](../../scripts/test-render.ps1): a chain hangs straight under gravity with its lengths kept, stops at its swing limit, rests on a collider, restarts at a teleport and a camera cut, and ends up within 0.04 units at 30 and 144 frames a second. With `tidus.fxm`, a minute of made-up motion (walking, turning, the head shaking, uneven frame times) keeps every length, never enters a collider, and a still model with no gravity keeps its bind pose (6e-5 units).
- **Runtime:** [render_hook.cs](../../src/ffxo.core/render_hook.cs) reads the game's pose for the game joints, calls `ffxo_render_simulate(id, world, count, clip, eye)` for the rest, and skins all 140. If that fails, the chain joints follow their parents rigidly (counted as "frames with rigid chains" in the Replacement line).
  - `ffxo_render_physics_set(group, name, value)` changes settings live, `ffxo_render_physics_reset()` restarts, `ffxo_render_physics_status()` reports (added to the "Replacement: …" log line).
- **Command:** `physics` in `ffxo_quest.cmd` shows the settings and counts; `physics on|off`; `physics reset`; `physics debug on|off` (boxes at the chain joints, a colour per group, and red boxes inside the colliders); `physics wind <x> <y> <z>` (game units/s²); `physics gust|hz|teleport|cut_distance|cut_degrees <value>`; `physics <group|all> <stiffness|damping|gravity|follow|radius|limit|wind> <value>`.
- **In game (2026-12-15, Calm Lands field and a battle, about 5,400 frames):**
  - Every frame was replaced and simulated: no pose or draw failures, no frames with rigid chains, stretch at most 0.01%.
  - The debug view put the joints and colliders on the body as built: hair at the scalp, flap joints on the right thigh, colliders on the neck and shins.
  - Running, the shorts flap swings with the leg and nothing stretches or pokes through.
  - Restarts were counted for each cause: loading and battle transitions (gaps), the field camera snapping to a new angle, battle camera cuts, and `physics reset`.
  - A strong side wind (`physics wind 60 0 0`) barely moves the hair: its 15° swing limit keeps the spiky shape. Raise `hair limit` for looser hair.
  - Not yet checked in game: a real room change (it calls the same reset as `physics reset`), cutscenes, and how the motion reads in video rather than stills.

### Faces (plan A6)
**How the game animates faces.** Eyes are texture frames; the mouth is bones.
- **Mouth:** Tidus's face segment (9) is skinned to the head (`SkeletonNode_61`), the neck and chest, and two joints under the head: `SkeletonNode_63` (joint 40, at the jaw, weight on 118 of its 553 vertices) and `SkeletonNode_64` (joint 41, in front of the mouth). Our skin follows them already, as it follows every game joint.
- **Eyes:** the 23 `c001_anim_n*_p0` textures are 128 × 64 eye-and-brow pictures (open, shut, half shut, squints, frowns, raised brows); six of them (n2, n6, n9, n13, n17, n20) are the same picture. Both eyes share one UV region (the face mesh is mirrored), so one picture covers both. On the atlas the open eye (n0) sits in a 94 × 60 pixel rectangle at (358, 699), UV (0.3496, 0.6826)–(0.4414, 0.7412) (found by matching n0 against the atlas).
- **The face shader** (`phyrechrlitshader` variants with `AnimSampler`…`AnimSampler6` at t1–t6, 340 of them): for each layer k, `uv' = (uv − AnimTranslate_GAME_k) / AnimScale_GAME_k`; where `uv'` is inside (0.001, 0.999)², the colour becomes `lerp(colour, anim_k(uv') × vertex colour, layer_k)`. The textures are bound per draw at t1–t6, and the rectangles and weights are in the pixel shader's `$Globals`.
  - Anim block offset: **buffer size − 464** in every pixel-shader layout that has one (2192, 7104, 7120, 7136, 7152, 7168, 7184, 7200, 7216, 7248, 7280, 7312 bytes), except 7040 (at 6568). Within it, layer k's translate is at +16k and its scale at +16k+8 (float2 each); `AlphaThreshold` is at +96; the weights `layer1..6` are at +100+4k. The vertex shaders declare the block but never read it.
  - `.ags.phyre` (`textureanimationchar`) is the texture animation set that drives these frames. It is not decoded: we read the result at the draw instead.
- **Our copy** ([face.h](../../src/native/ffxo_render/face.h), [ffxo_render.cpp](../../src/native/ffxo_render/ffxo_render.cpp), [render_hook_face.cs](../../src/ffxo.core/render_hook_face.cs)):
  - The spec's `face` names the face segment, the frames (`c001_anim_n{}_p0`, 23), the eye rectangle and the open, half and closed frames (n0, n3, n1). `fxm.py build` stores the frames as textures with an FNV-1a hash of each largest level.
  - At each hidden draw, ffxo.core passes the draw's segment to `ffxo_render_face_capture(ctx, id, segment)`. For the face segment, the game's PS buffer is copied to one of three staging buffers, with the textures at t1–t6 referenced. A copy the GPU has finished is read a frame or two later, so the GPU is never waited on. Its layers (rectangle, weight, texture) become the ones laid over our face, which is the same sum the game's shader does, in linear space.
  - Each texture the game binds is read back once (a short wait, once per texture) and hashed row by row. That tells us which frame it is, so the eyes' state is known (open, half, closed, other).
  - **Our blink** ([face.h](../../src/native/ffxo_render/face.h) `Blink`): in `auto` mode (the default), if the game has not shut the eyes for 6–10 s (random), our model blinks: half, closed, half over 0.2 s, using our copies of the game's half and closed frames, laid over the rectangle the game's eye frame uses (else the spec's). A blink of the game's cancels ours and restarts the wait. Wet-surface shine (the eye catch light) is turned off where the eyes are shut.
  - **Look-at** ([render_hook_face.cs](../../src/ffxo.core/render_hook_face.cs) `Look`): off by default. It turns the neck (35% of the turn) and head (the rest) so that the eye point (`face.look.eyes`, in the head's frame) faces the camera or another actor. This is only done within a cone (60°) around where the animation points the face, easing in and out (rate 5/s), and before the chains are simulated, so the hair follows. A scratch check with a toy neck and head ended 0.2–4.5° from the target within reach, did not turn out of reach, and gave the same result on a mirrored body like the game's.
- **Command:** `face` shows the settings, the game's layers (frame, weight, rectangle), the eyes' state and the blink counts. The other forms:
  - `face mirror on|off`;
  - `face blink game|auto|always`, `face blink_every <min> <max>`, `face blink_time <s>`;
  - `face look off|camera`, `face look actor <slot>`, `face look_max <degrees>`, `face look_neck <0..1>`, `face look_speed <per s>`.
- **Offline:** `tests/face_test.cpp` (run by `scripts/test-render.ps1`) checks:
  - the anim-block offsets, reading layers, which layer sets the eyes' state;
  - our blink against a game that never blinks (15 in 2 minutes), blinks every 2 s (none of ours), or every 9 s (ours in between, never at the same time);
  - with `tidus.fxm`, that every frame's hash is found again when its texture is read row by row with padded rows.
- **In game (2026-12-15, Calm Lands field):**
  - **The game's face draw:** it uses a pixel shader with the anim block (`$Globals` of 7,200 bytes). Layer 1 holds `c001_anim_n0_p0` (open) at weight 1, at (0.3510, 0.6840), size (0.0890, 0.0580), next to the offline rectangle. All 3,694 face draws were read back; two of the game's textures were seen (open and shut).
  - **Blinks:** the game blinks by itself in the field, 17 times a minute (about every 3.7 s). With a 2.5–6 s wait ours added 9 a minute, too many. With 6–10 s (now the default) ours fired none in 93 s.
  - **Our blink shows:** with long forced blinks (`face blink always`, 1 s), 12 of 30 shots of the face had the eyes shut. That is 23–28 dark pixels in the eye band against 35–42 when open; with only the game's blinks, every shot was open. Close-ups show the shut-eye picture.
  - **Look-at:** turned 45° away, Tidus turned his head 50° to the camera, with the hair following. `face look off` eased back to the game's pose.
    - Looking at actor slot 8, 108° away, needed `look_max 120`, and the head then twisted back over the shoulder. So `look_max` is now capped at 90°.
    - The camera's eye from `GameCamera` is in render space; it is flipped back to game space (`WORLD`, its own inverse) for the look-at. Without that the head never turned.
  - No pose, draw or chain failures over 3,664 frames.
  - Not yet checked: cutscenes and talking (other eye frames), battles, and the game's own blink on our face (a 0.1 s blink is too quick for one shot a second). The field camera never came close: the face was about 25 pixels wide.

### RenderDoc with Fahrenheit
- Launch: `x86\renderdoccmd.exe capture --opt-hook-children -d <game>\fahrenheit\bin -c <out>\ffx <game>\fahrenheit\bin\fhstage0.exe ..\..\FFX.exe --extdbg`. F12 captures a frame.
- Under RenderDoc, Fahrenheit's stage 1 is **not** loaded: no mods, and the vanilla auto-save notice appears. Memory has to be read from outside with `tools/debug/ext_read.py <pid> <out.json>`, which is read-only.
- Paused frames are drawn from a cached image (about 90 draws, no characters). Capture during play.
- Convert with `renderdoccmd convert -f x.rdc -o x.zip.xml -c zip.xml`. Constants are in the `UpdateSubresource` (`pSrcData`) and `Unmap` (`MapWrittenData`) chunks, and the blobs are zip entries named by their number. `thumb.jpg` is the captured frame.

## Fahrenheit ImGui does not draw on this PC: RTSS
- `render_imgui` ran **once**, at startup, and never again (logged rate: 0 calls per 600 updates, focused or not). So the inspector, Fahrenheit's mod list and the bone overlay never draw.
- Cause: RivaTuner Statistics Server (`RTSS.exe`, `RTSSHooksLoader64.exe`) injects `RTSSHooks.dll`. Its inline hooks sit on `IDXGISwapChain::Present` (`dxgi.dll+B6D20`), `ResizeBuffers` and `Present1`, and they bypass Fahrenheit's `Present` hook. Fahrenheit's swapchain vtable entries all begin with `E9 …` jumps into `RTSSHooks.dll`. The Steam overlay (`gameoverlayrenderer.dll`) and NVIDIA's `nvspcap.dll` are loaded too but are not the ones hooking.
- Seen again on 2026-12-03: with RTSS hooked, the screen went black after the title screen while the game logic kept running (`render_imgui` 1 call, then 0). Closing RTSS fixed it with no mod change. RTSS runs elevated, so it can't be closed from a normal shell.
- Fix (user side): exclude `FFX.exe` in RTSS (application profile, detection level None) or close RTSS while modding. **Confirmed:** with RTSS closed, `render_imgui` runs every frame (900 calls per 600 updates) and the inspector and overlay draw.
- With ImGui active its keyboard navigation can capture keys meant for the game. The inspector window therefore uses `NoFocusOnAppearing | NoNav | NoBringToFrontOnFocus`. Diagnostic: [present_diag.cs](../../src/ffxo.core/present_diag.cs) logs this at frame 300.

## Settings and language [decomp] [runtime]
**Storage:** `%USERPROFILE%\Documents\SQUARE ENIX\FINAL FANTASY X&X-2 HD Remaster\GameSetting.ini`. Plain `Key=Value` lines, shared by the launcher and the game.

**Loading:**
- `FUN_0062ee50` (WinMain-style startup) builds the ini path with `SHGetFolderPathW(CSIDL_PERSONAL)`, allocates a 0x63C-byte settings object and stores it at **`+0x1EFB504`** (module offset; Ghidra VA `0x22FB504`).
- `FUN_00401e00` reads the file line by line.
- `FUN_00401930` stores each key at `object + key_index × 4`. `Resolution` is packed as `width << 16 | height`; the three key-binding lists start at +0x60.

**Keys and encodings**, from the name table at VA `0xC8A248` and the per-key enum names at VA `0xC89F48 + key × 8` pointers:

| Index | Offset | Key | Values |
|---|---|---|---|
| 0 | +0x00 | Language | jp en fr de it es kr ch |
| 1 | +0x04 | Resolution | packed w<<16 \| h |
| 2 | +0x08 | ScreenMode | SM_WINDOW SM_FULLSCREEN SM_BORDERLESS |
| 3 | +0x0C | Quality | VQ_LOW VQ_MEDIUM VQ_HIGH VQ_CUSTOM |
| 4 | +0x10 | Mute | Off On |
| 5–9 | +0x14…+0x24 | MasterVolume, VoiceVolume, MusicVolume, SFXVolume, Brightness | integers |
| 10 | +0x28 | VSync | Off On |
| 11 | +0x2C | Anisotropic | 1 2 4 8 16 |
| 12 | +0x30 | Shadow | 0–3 |
| 13 | +0x34 | TextureQuality | TQ_HIGH TQ_MEDIUM TQ_LOW |
| 14 | +0x38 | MSAA | integer |
| 15 | +0x3C | ColorCorrection | Off On |
| 16 | +0x40 | PostAA | PAA_OFF PAA_FXAA PAA_SMAA1–4 |
| 17 | +0x44 | UnSharpMask | Off On |
| 18 | +0x48 | HDAO | Off Low Medium High |
| 19 | +0x4C | Invincible | Off On (booster) |
| 20 | +0x50 | EncounterRate | ER_OFF ER_NORMAL ER_HIGH (booster) |
| 21–23 | +0x54… | ffx/ffx2/lm KeyBinding | lists |

Verified at runtime: every value read from the object matches the user's ini. Code: [game_settings.cs](../../src/ffxo.core/game_settings.cs); the F9 inspector has a Settings section. The remaster's own pause-menu "System setting" screen (Flash) changes volumes live: `onMasterVolumeChanged` and `onVoiceVolumeChanged` are registered in `FUN_006ffa20`.

**There is no voice-language key; voice follows the region.**
- The language manager singleton is at **`+0x8DED58`** (getter `FUN_006db070`). Its first int is a region: 0 JP (title ID `PCSG00219`), 1 US (`PCSE00293`), 2 EU, and 3/4 further regions. Region 1 with `Language=en` was observed.
- Sound init (`FUN_00707080`) passes the region to **`FUN_0070b3f0`** (`FmodVoice::setRegion`, module offset `+0x30B3F0`). That stores the region at +8 and sets the byte at +4: **JP banks for regions 0, 3, 4**, US banks for 1, 2.
- `FmodVoice::initData` (`FUN_0070aa30`) and `dataChange` (`FUN_0070a630`) then load `Voice/JP/…` or `Voice/US/…` banks by that byte.
- Sound effects use their own flag, set the same way: `SFX/JP/%04d.fev` vs `SFX/US/…`, `FUN_0070cf10`. Videos and their lists also have JP/US variants (`FUN_006d82f0`).

**Voice language override (prototype for plan D4):** [VoiceLanguage](../../src/ffxo.core/game_settings.cs) hooks `FUN_0070b3f0` at mod init and replaces the region with 0 (JP) or 1 (US). The setting is read from `fahrenheit\ffxo_settings.json` as `{ "voice_language": "game" | "jp" | "en" }`.
- Tested: with `jp`, English text stays (region 1) while the voice object switches to JP banks.
- The opening played on through its voiced lines with no loader errors or crash.
- **Confirmed by ear (2026-12-02):** the opening narration plays in Japanese with English text. The SFX flag is not overridden yet: JP effect banks may hold voiced battle grunts.

## Main menu (native) [decomp]
Module offsets are relative to FFX.exe (Ghidra VA = offset + 0x400000). Fahrenheit already defines `TkMenu` (6 callbacks: ctrl, draw, init, open(arg), sleep, deactivate; byte flags at +0x18; state at +0x1C) and `TkWindow`.

**Menu registry** (25 slots):
- `DAT_01840888[0..24]` (`+0x1440888`) holds `TkMenu*` per menu ID.
- `FUN_008aaab0(id, menu)` (`+0x4AAAB0`) registers a menu and calls its init.
- `FUN_008aa100(id, arg)` (`+0x4AA100`) opens it: it calls `menu+0xC(menu, arg)` then the ctrl callback, sets the flags at +0x18 to `0x101`, and sets bit `id` in the active mask `DAT_018408EC`.
- `FUN_008aa780` registers the whole menu set when the menu system opens. The main menu is ID 1 (record at VA `0xC5B2B0`: ctrl `0x8E0350`, draw `0x8E0BA0` = the party panel, init `0x8E1910`). Others: 0, 2, 3, 4, 6, 7, 9, 0xA, 0xB, 0xF, 0x10, 0x13, 0x14, 0x15, 0x17, plus special modes 0xC, 0xD, 0xE, 0x11, 0x16. IDs 5, 8, 0x12 and 0x18 look unused (0x18 is the clamp value).

**Main menu entry list:**
- `FUN_008e1c60(window_flag, mode)` (`+0x4E1C60`) builds it.
- In normal mode it computes a bitmask of available entry types from story progress (`FUN_0086c470`) and other state. It orders them by a per-type position table at VA `0xC5B2D4` (32 bytes) and writes 8-byte entries `{int type; short enabled; short needs_character}` to `DAT_01871568` (`+0x1471568`), with the count at `+0x1471688` (room for 36).
- It then creates the window. The window takes its item count from the list each frame; the widest label is kept at `+0x1471550`.
- Special modes `0xC`–`0x10` and `0x18` build single-entry lists.

**Labels and help text:** `FUN_008ddf80(type)` / `FUN_008ddf60(type)` (`+0x4DDF80` / `+0x4DDF60`) read message table 9 (`FUN_0078fcf0`/`FUN_0078fbb0`) in FFX text encoding. Label width: `FUN_008dc9e0(text)` (`+0x4DC9E0`).

**Selecting an entry:** the main menu ctrl (`FUN_008e0350`) reads the cursor at `DAT_01871548`. If an entry needs a character it runs character selection; otherwise `FUN_008e24c0(index)` (`+0x4E24C0`) maps the type to a submenu and opens it:

| Type | 0 | 1 | 2 | 4 | 5 | 7 | 8 | 10 | 0xF | 0x14 |
|---|---|---|---|---|---|---|---|---|---|---|
| Submenu ID | 3 | 2 | 4 | 6 | 7 | 9 | 0xA | 0xF | 0x15 | 0x14 |

Type 6 is handled inline (states 10+, party order); types 3 and 9 go through states 0x1B/0x1F. Afterwards the main menu enters state 0x19, then waits in **0x1A until `DAT_01871554` (`+0x1471554`) is non-zero**, then resumes (state 2).

**Submenu protocol:**
- Opening: `FUN_008aa100(sub_id, 0)`, then `FUN_008aad70(1)` (`+0x4AAD70`), which deactivates the main menu.
- Closing: `FUN_008aad70(own_id)`, then `FUN_008aa100(1, 0)`. Re-opening the main menu runs its open callback (around `0x8E1950`), which rebuilds the menu and sets the flag at `+0x1471554`.

Setting that flag directly, without deactivating and re-opening, leaves the menu visible but unresponsive. The first prototype did exactly that.

**Some menu must stay active.** If the main menu is deactivated and nothing else is opened, the game drops out of menu mode and the field resumes: the character walked around under the Settings page. The page therefore registers an all-null `TkMenu` (0x20 bytes) in an unused slot (8, else 5 or 0x12) and opens it with `FUN_008aa100` before deactivating the main menu. The registry loops (`FUN_008aa200` ctrl, `FUN_008aa290` draw) and `FUN_008aa100`/`FUN_008aad70`/`FUN_008aab20` null-check every callback, so an empty record is valid. `FUN_008aa570` clears the registry when the menu system resets, so the slot is re-registered on each use.

**Main menu button column** (`FUN_008e22a0(index, x, y, z, anim)`, cdecl, 5 dwords):
- Each button is drawn at `y = 194 + index * 75`, where the float at `+0x75EEC8` is shared with other menus.
- Its frame is cut from a texture at `v = index * 74.7`, where the double at `+0x766878` is used only here. The frame is 67 tall, from `u = 1118` to `1599`.
- The texture has 11 slices and the panel fits 11 rows. A 12th entry gets an empty frame and falls below the panel.
- [main_menu_ext.cs](../../src/ffxo.core/main_menu_ext.cs) hooks the function. Beyond 11 entries it shrinks the row pitch and maps the frame slice back to slice 10, patching both constants only around the call.

**Config screen** (menu 0xA, record at VA `0xC5A5E4`: ctrl `0x8CB0E0`, draw `0x8CB320` → `FUN_008cbab0`, init `0x8CB350`, open `0x8CB3C0`):
- It is a generic option list:
  - pointer array `DAT_0186a44c` (`+0x146A44C`);
  - count `DAT_0186a448` (8 natively, from static arrays at VA `0xC5A554`/`0xC5A578`/`0xC5A598`/`0xC5A5C0`, chosen by platform in init);
  - cursor byte `DAT_0186a444`.
- Option record (0x2C bytes):
  - `+4` value count, `+8` current value, `+0xC` enabled (rows with a value other than 1 are skipped);
  - `+0x10` load(obj) and `+0x14` changed(obj), both cdecl;
  - `+0x18` ushort label text id, `+0x1A` ushort 3;
  - then `{ushort text id, ushort 0}` per value.
- Open calls every load. Left and right step `+8` with wrap, then call changed. Up and down move the cursor. Cancel goes to state 4, which asks to save only if `FUN_007851d0()` changed, then 0xB: `FUN_008aad70(10)`, `FUN_008aa100(1, 0)`.
- Layout: rows share 740 px from y 220. Values are drawn at `x = 750 + i * 420`, so 2–3 fit per row. The selected value gets a marker, and its help text (`FUN_008dc970(value id)`) goes to the HELP bar (`FUN_008aaeb0`).
- Text: labels come from `FUN_008dc9b0(id)` → `FUN_0078fcf0(7, id, lang)`; help from `FUN_008dc970(id)` → table 7 or 0xE.
- Row index `DAT_0186a438` (bss, 0) is drawn with system strings (`FUN_006412d0(0x1CD…)`), a PC-only row.
- [native_settings.cs](../../src/ffxo.core/native_settings.cs) opens this screen for Settings:
  - it swaps in its own list (count, cursor, special row -1) and restores the native list once the menu's active flag clears;
  - it hooks both text lookups for ids from 0x7000;
  - options with more than 2 values use 3 slots with one visible ("<  value  >"): the game sets `+8` to 1 (right) or 2 (left), and the callback steps and resets it;
  - the list scrolls: 8 rows are shown, and hooks on cursor down/up (`FUN_008cba20`/`FUN_008cba60`, cdecl void) move a window over the full list. The game would otherwise just wrap within the rows.

**Quests entry (quest log):** entry type 0x1D, appended before Settings. The position table at VA `0xC5B2D4` is 0 for types 0x15–0x1F, so the game never shows those types; we use 0x1D, 0x1E and 0x1F.
- It opens the same Config screen with a different option list ([native_settings.cs](../../src/ffxo.core/native_settings.cs), `QuestLog`). The first row, "Show", switches between active and completed quests and rebuilds the list in place. Each quest row shows its title and "In Progress" or "Complete"; the HELP bar shows the selected row's help text, set to the current objective or the completion summary.
- The screen spreads its rows over 740 px whatever their number, so short lists are padded to 8 rows. Padding rows and the "No … quests" row have no values (`+4` = 0, nothing drawn), and the cursor hooks keep the cursor on the real rows.

**Quit Game entry:** this is entry type 0x1F, appended after Settings. It opens the game's Yes/No dialog:
- `FUN_008e33a0(text, choice0, choice1)` → `FUN_008e33d0`, which builds a window in `DAT_023cc120` (`+0x1FCC120`, also returned by `FUN_008e3390`). The cursor starts on choice 1 (`+0x48 = 1`).
- The answer: `+0x45` is 0 while open, > 0 when answered, < 0 when cancelled; `+0x48` is the chosen index. Close the dialog with `FUN_008e2de0`. Example user: `FUN_008d7690`.
- The main menu stays active (waiting as for a submenu) while the dialog is up. Answering No re-runs the submenu close protocol (`FUN_008aad70(1)`, `FUN_008aa100(1, 0)`). Answering Yes posts `WM_CLOSE` to the game window (`DAT_00cc9ce8`, +0x8C9CE8). That is the game's own shutdown path: the main loop posts the same message itself, and shutdown rewrites GameSetting.ini.
- FFX text accepts `{LF}` (op 0x03) for a line break.
- **Windows:** the pool is at `+0x1440900`, 0x98 bytes each (`FUN_008aa1a0` allocates). `FUN_008a9690(layer)` draws every window whose byte `+0x3E` equals `layer`, calling `+0x10(window)`. `FUN_008aa290` draws layer 0, then the menus, then layers 1–8. The main menu window is on layer 7 and a choice dialog defaults to 2. So the quit dialog is moved to layer 8, otherwise it draws behind the main menu.
- The dialog is created two frames after selection, once confirm is released. Created at once, it took the selecting press as its answer.
- The main menu keeps handling input after `FUN_008e24c0` returns our type. While the dialog is pending or open, a hook on its ctrl (`FUN_008e0350`) skips it; the menu is still drawn.

**Prototype: "Settings" entry** ([main_menu_ext.cs](../../src/ffxo.core/main_menu_ext.cs)):
- A post-hook on the builder appends type 0x1E, which the game never sets in its mask.
- Hooks on the label and help functions return our FFX-encoded text (`FhEncoding.encode`).
- A hook on `FUN_008e24c0` opens the Config screen with our options (see "Config screen"): `FUN_008aa100(0xA, 0)`, then `FUN_008aad70(1)`. Config's own close path returns to the main menu.
- An earlier ImGui page was replaced. It had to read `FhInput.raw` (+0xF270C0) itself, because ImGui input capture makes Fahrenheit skip `PInput::Update`. It also needed an active placeholder menu: with no menu active, the game leaves menu mode and the field resumes.
- **The game rewrites GameSetting.ini from memory on exit.** `FUN_00401d80` (fastcall, this = settings object) opens `object + 0x430` (the path) with `_wfopen(..., L"wb")` and serializes with `FUN_004022f0`; it runs from the shutdown paths (`FUN_0068fcf0`/`FUN_0068fe60`). The ini's timestamp matched the moment the game exited. So editing only the file has no effect: the game overwrites it at exit.
- **Live apply** mirrors the game's own, unused on PC, graphics-config dialog: `FUN_006fcca0` builds it and `FUN_006ff290` applies it.
  - Set each value with `FUN_00402a00(this, key, value)`, i.e. `object + key*4 = value`.
  - Raise the reload flags on the framework object (`DAT_00cc9cd8`, +0x8C9CD8): +0x17 resolution, +0x18 brightness/VSync, +0x15 texture quality, +0x16 anisotropic.
  - Call `FUN_0062bf00` for screen mode (and resolution in fullscreen), which uses `ChangeDisplaySettings` and the window style.
  - Call `FUN_0042f9b0` → `FUN_0066f010(renderer)`, which re-applies brightness (+0x24), shadows (+0x30), MSAA (+0x38, `FUN_00697e10` accepts 0/2/4/8/16), unsharp (+0x44), HDAO (+0x48) and PostAA (+0x40).
  - Call `FUN_00402a20(this)`, which recomputes the Quality preset (3 presets in the table at 0xB7CBB8, otherwise custom).
  - Audio: `FUN_0067a600` (cdecl, no args) pushes Mute/Master/Voice/Music/SFX to the sound system.
  - No live reader was found for Language, EncounterRate or Invincible.
- Implemented in `GameSettings.set` / `GameSettings.save` ([game_settings.cs](../../src/ffxo.core/game_settings.cs)). The page keeps a one-time `GameSetting.ini.ffxo-backup`.
- **Built, not yet seen in game:** the lab boots straight into a new game, and the main menu is only reachable once a game is under player control.

## Field interactions, treasure and battle state (B1 triggers) [disasm]
- **Interaction request:** `FUN_008764f0(source, worker, kind)` (module +0x4764F0, cdecl) starts a field worker's interaction script.
  - The field code always passes source 0xFFFF.
  - Confirm at an NPC (VA 0x867B13) passes kind 0 or 1 (`controller+0x1E6`). The worker comes from the nearest-talkable scan, which keeps the candidate worker in controller `+0x1E8` (0xFFFF = none) and its distance in `+0x1EC` (VA 0x866C98). The controller is `*(0x1326B28)`.
  - Collision and zone checks (VA 0x866AAC, 0x866F60, 0x867079..0x8670CA, 0x868255, 0x86866C, 0x868771..0x8687C1) pass kinds 3, 4, 5 and 6.
  - **Assumption, not yet checked in game:** the script entry run is kind + 2 (talk, scout, cross, touch, e06, e07, e08).
  - `FUN_00865650(worker, kind)` runs just before, but only for confirm interactions.
  - `FUN_008764a0(x, kind)` is a script-side wrapper.
- **Worker by index:** `FUN_0086a830(worker)` (+0x46A830, cdecl) returns the worker. Its `+0xA8` holds the event chr id.
- **ATEL request list** (+0xD35D70, count +0xD3456C, 16 entries max): filled by `FUN_00797b70(type, a, b, c)` with types 2, 3 and 4 during map setup. It is not the talk path.
- **Treasure:** `MsFieldItemGet(treasure_id)` (+0x398FD0).
- **Battle:** `MsBattleCheck()` (+0x380C90) returns nonzero while in battle. `Btl.battle_end_type` (+0xD2C9F1) is 1 on game over (from Fahrenheit's reset module) and 2 on victory (seen in game). Other values are unconfirmed.
- **Gil** counts up a few per frame on the victory screen, so the trigger reports a change once gil has been still for 20 updates.
- **Interaction kinds seen in game:** confirm at an NPC gives kind 0 (talk). Walking into an NPC's zone gives kind 2 (cross) first. Touch (kind 3) is reported every frame while in contact (party members following the player), so the trigger fires only on the start of contact.

## Encounter level (random battles) [disasm] [runtime]
- `MsBattleEncountExe` (VA 0x780D10) scales the walked distance by the live encounter level at VA 0xC421D8 (module +0x8421D8): 0 none, 1 normal, 2 ×10.
  - VA 0xC421CC is a separate script-controlled "encounters allowed" flag (set by `FUN_00782f70`).
- **Nothing reads `EncounterRate` from the settings object.** The level starts at 1 and changes only through the encounter booster hotkey, which cycles it `(v + 1) % 3` (`FUN_00657300`, messages 0x2F9..0x2FB).
- The main loop resets all boosters every frame while the event id is 0x17, 0x15C or 0x15D (title screen and opening; VA 0x6571E9 → 0x657497). This sets the encounter level to 1, high speed (0x12FB7CC) to 0 and 0x133D6E0 to 0.
- **No Encounters gate:** at level 1, `MsBattleEncountExe` also needs the byte at VA 0x112A9D7 to be 1. `FUN_00785b10` / `FUN_00786900` clear it when an active party member has the No Encounters auto-ability. That is bit 2 of `PlySave + 0x4E` (auto-ability effects map, byte 2, bit 1); the per-character byte is at 0x11320AA + chr * 0x94. Level 2 skips this check. Seen in game: Lulu with No Encounters equipped stopped all random battles at Normal.
- `GameSettings.sync_encounter_level` applies the saved setting when a game starts or loads. After that it copies hotkey changes back into the setting. The Settings menu's Encounters row reads and writes the live value.
- Implemented in [triggers.cs](../../src/ffxo.core/triggers.cs). Map, story progress, inventory (ids +0x3ECC, counts +0x40CC, 256 slots) and gil are polled once per update.

## Message windows and event text (B2 quests) [disasm] [runtime]
- **Windows:** `AtelGetMesWinWork(idx)` (VA 0x86BE90) returns window `group * 8 + idx` of an array at VA 0x1326D70 (stride 0x2C); the group byte is at VA 0x1326B82. Fields:
  - +0 x, +2 y (s16); +4/+6 default 512/416 and never changed by the script calls seen; the drawn box size is worked out later by the renderer;
  - +8 and +0xC the text pointer; +0x14 status (1 opening, 2 shown, 3 closing, 0 idle); +0x16 option word; +0x1C align; +0x1D flags (0x20 set by Std_07D, 0x10 by Std_07C).
- **Std_064** (VA 0x857870, "set window text"): pops the text id, then the window index. It stores the id at VA 0x1325AC0, looks the text up with `FUN_0086bf30(text_id)` (cdecl, returns the pointer; also stores the id at VA 0x1325B70) and writes it to +8/+0xC. It sets +0x16 from `FUN_0086bf10(text_id)`, the entry's option word. Std_065 (VA 0x8580C0) sets x, y and align, with a few hardcoded position fixes per event. Std_066 writes +0x20. Two other script functions (around VA 0x860890 and 0x860C00) do the same text set inline.
- **Event text table** (`new_<lang>pc/event/obj_ps3/<area>/<event>/<event>.bin`; the loaded copy is at `[0x1326B28] + 0x34`): 8-byte entries `u16 offset, u16 options, u16 offset2, u16 options2` (offset2 and options2 were equal to the first pair in every nagi0000 line). Offsets are from the table start; the first entry's offset gives the entry count. The option word is 0x0080 when the text has page breaks and 0x0N00 for N choices.
- **Text conventions** (from decoding all 722 nagi0000 lines with `FhEncoding.decode`):
  - NPC dialogue always starts with `{LF}` (0x03), and each page after `{BREAK}` (0x01) starts with `{LF}` too. Menu and choice boxes start with `{TIME:00}` instead.
  - Text before the first `{LF}` is drawn as a speaker label ("Name: …") in a boxless subtitle style. A quest line without the leading `{LF}` showed its first sentence that way, with no box.
  - `FhEncoding.encode` turns `{LF}` into 0x03 and `{BREAK}` into 0x01. A literal newline character is dropped.
  - The remaster ships a glyph atlas per event (`ps3data/event/new_obj/<area>/<event>/font/`). Ordinary English letters drew fine, but characters an event never uses may be missing from its atlas (untested).
- **Items:** `MsSaveItemUse(item, amount)` (VA 0x790550, cdecl) adds the item when amount > 0. Inventory ids are at VA 0x113095C, counts at VA 0x1130B5C, 0x70 slots, capped at 99. Elixir is 0x2008, Potion 0x2000.
- Implemented in [quests.cs](../../src/ffxo.core/quests.cs). It hooks Std_064 and the lookup: while the quest NPC's worker sets a window's text, the lookup returns the quest line. The original lookup still runs, so its side effects are kept.

## Voiced lines and subtitles (D3) [disasm] [decomp] [runtime]
- **Calls** (group 0 table at VA 0xC50050, 16 bytes per call: init, exec, retf, reti):
  - 0x00D5 playFieldVoiceLine(voice id): init `0x85CD00` queues the voice ("VoiceStandbyInit" in the debug prints; stores the id at VA 0x1325AF0), exec waits until it is loaded, reti `0x85D360`.
  - 0x00D6 init `0x85D6B0` / exec `0x85D9D0` starts it ("VoiceStartInit/Exec").
  - 0x00D8 (reti only) is true while it plays; 0x00D7 (reti only) drops it; 0x00D9 (exec only) waits for its end.
- **The usual form** of a voiced line (survey of the 8,508 playFieldVoiceLine calls in all events): 0x00D5 → set text 0x0064 → show 0x006A → wait until window state 2 → 0x00D6 → loop while 0x00D8 (confirm with 0x008F canTextAdvance drops it with 0x00D7) → 0x00D9 → close 0x006B → 0x0084 waitForText. 5,519 lines have exactly this; 1,688 more leave out the skip loop. About 630 queue the voice with no text after it: either the voice has no text, or (as nagi0000's man in green does) the text was set and shown first and the voice queued right after, in the same frame; the survey did not split the two.
- **Style:** 7,468 of 7,471 voiced texts follow `setMessageBoxTransparent(win, 1)`, the boxless subtitle style.
- **The close follows the voice**, not the text: with the window text emptied (window +8 and +0xC pointing at a zero byte, +0x16 options 0), the window opens, reaches state 2 at once, and the script closes it when the voice ends. Nothing is drawn.
- Implemented in [subtitles.cs](../../src/ffxo.core/subtitles.cs) (setting "subtitles" in `fahrenheit/ffxo_settings.json`, the Settings screen's Subtitles row, quest command `subtitles on|off`). Tried in game 2026-12-12: the new-game opening's narration on the cliff (znkd0600, worker 16: two lines) and Tidus with the kids at the Zanarkand dock (znkd1000, worker 24: four lines) played with nothing on screen and closed after 1–3 s each, as their voices ended; with subtitles on, the same scene showed "No prob!" as usual. Not covered: battle lines (0x7064 and the btl voice calls), FMVs, and the mod's quest `message` lines (never voiced).

## Event-script (ATEL) calls from C# (B3 cutscene director) [disasm] [runtime]
- **Call tables:** `FUN_00877880(group, table)` registers each group's table in an array at VA 0x1328558. Groups: 0 Std (VA 0xC50050), 1 Math, 4 Sg (0xC88D88), 5 Ch (0xC891F8), 6 Cam (0xC43998), 7, 8, 9, 0xB, 0xC, 0xD. The tables are static data, so hooks can be installed at init from the module offsets.
  - Entry = 16 bytes: `init(work, storage, stack)`, `exec(work, storage) -> int` (1 = done; runs every frame while the call waits), `retf -> float`, `reti -> int`. All cdecl.
  - After `exec` finishes, the VM also calls `reti` (with no arguments left).
  - `AtelStack` = int count, 20 × 4-byte values, 20 type bytes (1 int, 2 float). Arguments are pushed in call order; the callee pops the last one first.
  - `FUN_0086a830(i)` returns worker i of the current map's event; the worker index is at +0x2E.
- **Tested live** (nagi0000, called from PostUpdate):

  | Call | Effect |
  |---|---|
  | Sg 0x4005 / 0x4004 (frames) | Fade to black / in. The minimap stays drawn. |
  | Std 0x005E / 0x005D | Take / give back player control. Taking it also hides the minimap. |
  | Std 0x0013 (x, y, z) | Places the worker's actor at once. |

- **Turning and walking** (traced from NPC scripts):
  - Turn: 0x0028 `setRotationTarget1(yaw)`, then 0x0019 `startRotation(0, 0x1003, 0)`.
  - Walk: 0x0015 `setDestination(x, y, z)`, then 0x0028 with the yaw from 0x001F `destinationToYaw()`, then 0x0019 `(0, 0xD002, 0)`, then 0x0018 `startMotion(0, 0xC001, 0)`.
  - Wandering NPCs repeat this every few seconds. A cutscene drops these calls for the actors it holds; the callee is expected to pop the arguments.
- **A dialogue page**, as nagi0000 worker 22 shows one (trace):
  1. 0x005E, take control
  2. 0x0065 (win 0, x 256, y 448, align 4)
  3. 0x0066 (0, 1)
  4. 0x0064 (0, text id)
  5. 0x006A (0, 0) opens the window: status +0x14 = 1
  6. 0x007C (0) waits for confirm (its exec checks the window status and the confirm input)
  7. 0x006B (0) closes the window
  8. 0x0084 (0, 1) waits until it is closed
  9. 0x005D, give control back

  Shown this way, a line uses the same bottom-of-screen subtitle style as the NPC's own lines.
- **Camera (group 6):**
  - Calls come in `cam*` (eye) and `ref*` (look-at) pairs. A `SetPos` stores a destination; `camMove` / `refMove` (frames) start the move.
  - The calls drive the real camera only from the map's camera worker. `FUN_007bb6a0` gives a worker the main camera object when its index equals `[[VA 0x1325BE8] + 0x18]` (nagi0000: worker 70); any other worker gets a private camera that is never shown.
  - At map load the camera worker sets its own camera, e.g. `refSetAct(0, -1, -13)` and `camSetPos(-637, 1.4, -201)`. `camReset` / `refReset` (0x6088 / 0x6087) do not bring that back, so the director records the camera worker's own calls and replays them.
  - **World positions in the arguments** [decomp] (handlers from the table at VA 0xC43998; each `cam` call passes 1 and its `ref` twin 0 to the same helper). Arguments are popped last first; an int argument is read as a float (`FUN_0086de50`). Used by tools/maps/cameras.py:
    - `cam/refSetPos (x, y, z)` → `FUN_007bb6a0` → `FUN_007bf940`.
    - `cam/refSetFilter`, `…Filter2 (x1, z1, x2, z2, k)` → `FUN_007bb2b0` → `FUN_007bf0b0`: stores the line (x2 − x1, z2 − z1), its start, and its length squared.
    - `cam/refSetFilterY`, `…FilterY2 (y1, y2, k)` → `FUN_007bb370` → `FUN_007bf1f0`.
    - `cam/refSetHypot (x, z, angle in degrees, p4, p5, p6)` → `FUN_007bb410(…, −1)` → `FUN_007bf330`: x and z go to +0x30 and +0x38 of the target block. `…Hypot2`/`…Hypot3 (x, y, z, p4, p5, p6)` → `FUN_007bb410(…, 0 / 1)` → `FUN_007bf420`: +0x30..+0x38. p4..p6 are not positions (values such as −1900, 38, 4).
    - `camSetDataPointHypot`, `…2 (data, angle, x, z)` → `FUN_007bf600`; `camSetDataPoint`, `…2 (data, f)` → `FUN_007bf520`.
    - `refSetSplineFilter (spline, mode)`, `…2 (spline, f, mode)`, `camSetSpline2 (spline, mode)` → `FUN_007bfe70` / `FUN_007bfd90`. A spline of 0 or 1 is one registered with `Reg*Spline` from `SetPos` calls; any other is a script pointer (`FUN_0086c2e0`: bits 25..27 the location, 4 = the worker's shared data, header +0x30).
    - In the shared data, a spline is a u32 count, 12 bytes, then count × (x, y, z, w); data points are a u32 count, 12 bytes, then count records of 0x30 bytes: (x, y, z, w), (a, b, c, 0), (d, 0, 0, 0).
    - `camSetPolar (yaw, pitch, distance)` (0x6004) → `FUN_007bb5d0(…, 1, 0)` → `FUN_007bf700`: absolute, angles in degrees (converted to radians), relative to the look-at point. `camSetPolarOffset` (0x6005, `FUN_007bb5d0(…, 1, 1)` → `FUN_007bf7f0`) adds to the current polar, first computed from the eye by `FUN_007c4990`: d = eye − look-at, yaw = atan2(d.z, d.x), pitch = atan(d.y / √(d.x² + d.z²)), distance = |d|. So eye = look-at + distance × (cos pitch cos yaw, sin pitch, cos pitch sin yaw).
    - `camSetScrDpt (depth)` (0x603B → `FUN_007bfbd0`) stores the screen depth. Measured in game (2026-12-12, nagi0000 entrance 4): the field of view's half height has a tangent of 224 / depth (Tidus's height on screen within 2% of that in two views).
    - The same camera set-up often appears in several workers (nagi0000: workers 63, 70, 144 and 146 hold the agency camera); only the camera worker's copy (70) ran at entrance 4. The mod's ATEL trace (on by default) logs each camera call as `ATEL w<worker> <id>.reti(args)`, with the file's worker numbers.
- **Director v2 calls** [disasm] (names from FFXDataParser's ScriptCallTargetLib; not all tested yet, see docs/cutscenes.md):
  - Workers: the event header at `[VA 0x1326B28]` holds the worker count (word +0x10); `FUN_0086a830` sends an index past it to worker 0. `FUN_0086ae80(work)` = `[work + 0x9C]`, the worker's CHR. The party leader's worker is the one whose CHR is actor slot 0.
  - Yaw: `FUN_0088b430(x0, z0, x1, z1)` (behind 0x001F destinationToYaw) returns `atan2(z1 - z0, x1 - x0)`, ±pi/2 when dx = 0. So yaw `a` faces `(cos a, 0, sin a)`.
  - Neck, on the actor's own worker (`reti` only): 0x5079 setNeck(on) → `FUN_00834f60(chr, on)`; 0x507A setNeckFaceActor(worker index) → `FUN_00835050(chr, target chr)`; 0x507B setNeckFacePoint(x, y, z); 0x5084 setNeckSpeed.
  - Face: 0x5078 textureSetAnim(a, b) → `FUN_0083d040(chr, a, b)`: only when CHR +0x6FC is set, then `FUN_0077e940([chr+0x700], a, b, chr+4, [chr+0x830])`.
  - Motions: 0x5047 playActorMotion(worker, motion) → `FUN_00837ac0(chr, motion)`. Motion id = `(owner << 16) | number`. The owner must be the CHR's own id (+0) or a bundle its model ([CHR+0x1C4]) lists: with model +0x70 bit 0, short count at +0x110 and pointers at [+0x114]; otherwise [+0x10C] → int count at +4, pointers from +0x10; each pointer → short owner. Loaded motions: list at VA 0x13011D8, nodes {+0 set, +4 short owner, +8 next set of that owner, +0xC next node}; a set has a short count at +8 and 0x10-byte entries at [+0xC], the motion number first. CHR +0x72C is the playing motion.
  - 0x5043..0x5046 (worker, motion, 4 more) pop five values then the worker (`FUN_00a7aae0(work, stack, 0, 1)`); probably the actor forms of 0x501A playCharMotionPortion (motion, ?, loops, start frame, end frame). Not used yet.
  - **Choice (works, the game's own pattern):** traced on the load-game confirm: 0x0065(win, x, y, align), 0x0066(win, 1), 0x0064(win, 0) with the text, 0x006A(win, 2), then 0x007D(win) waits for the pick and its `reti` returns the 0-based index (0x00FB, polled by worker 4, is the hovered option). The choice text is `{CHOICE:00}a{LF}{CHOICE:01}b`; the window's option word must be `count << 8` (0x0200, 0x0300, 0x0400 in the nagi text dump), set by `Quests.set_options`. Close with 0x006B(win) and wait with 0x0084(win, 1). 0x013B (below) showed the options but took no input.
  - Stopping a wandering NPC: 0x0077 stopWorkerMotion(worker) and 0x0078 stopWorkerRotation(worker), called from worker 0, end a walk under way; 0x504B resetActorMotion then stands it in its idle. Without the reset, the NPC's own script keeps animating it (the nagi0000 man in green sits down with motion `0x6004107D` between walks).
  - Choice (old attempt): Std 0x013B displayFieldChoice(win, text, p3, p4, x, y, align). init `0x8607A0` pops all seven, positions the window with `FUN_008580c0` (as 0x0065), looks the text up inline with `FUN_0086bf30` (so the text hook supplies it), stores p3 / p4 as bytes at window +0x1E / +0x1F, then `FUN_00858b50` and `FUN_00859710`. exec `0x859C50` waits for the pick. reti `0x85A6F0` returns `(short)storage[+4]`, the pick. Its exec/reti need the same storage as init, so the director keeps one storage per waiting call (`Atel.Waiting.result`).
  - Sound: 0x00DF playSfx(id), 0x0104 playBgm?, 0x0180 changeCurrentBgmVol?(old, new), 0x0188 fadeoutBgm?(frames), 0x00D5 playFieldVoiceLine(voice file).
- **Bone poses (work, seen in game 2026-12-03):** `Poses` writes `R * local` into m_currentPose in PostUpdate; if the game did not re-pose a joint since the last write, the kept original is used, so rotations never accumulate. **That is enough for the pose to be drawn**: on Tidus, joints 1 and 2 at z 45° tip the whole body over, joints 3 and 4 at x 45° bend it further, clearing restores it. No hook inside the update is needed.
  - The first test looked like a failure because it posed joints 2, 4, 6, 8 of the man in green, which are his **leg** chain (Y positive = below the hips in model space), outside a medium shot. Pick joints from the skeleton, not by number: see "Skeleton layout" below.
  - **NPC placement is in the instance's world matrix, not the pose root.** For the man in green (and Tidus in nagi0000) the joints are in model space around the hips, and `PMeshInstance +4` (m_localToWorldMatrix, 12 floats) holds the rotation and the position, axis-flipped: (620, −35.7, −80) for a man at game (−620, 35.7, −80), seen at floats 8–10. The other floats of that block are not a plain 4x3, so the mod does not use the matrix: `Skeleton.game_pose` turns model-space joints to the actor's facing (model space faces −Z, +X is the character's left) and moves them to its position; the editor's joint dots and the bone overlay use it. The campfire opening had the placement in joint 1 instead. `height_of` handles both.
  - `PMeshInstance +0x10` → {count = segments, pointer} → one buffer per segment holding a 52-entry matrix array (identity) and material parameters: not a bone palette. `+0x24`/`+0x28` = segment count and per-segment records.
  - **Skeleton layout** [runtime]: PMesh `+0x10`/`+0x14` m_skeletonBounds = one 32-byte entry per skinned joint, the hierarchy joint index at `+0xC` (26 of 60 joints on the man in green, 53 of 79 on Tidus); `+0x18`/`+0x1C` m_defaultPose (local, the rest pose); `+0x20`/`+0x24` m_matrixNames (generic `SkeletonNode_N`, useless as aliases); `+0x28`/`+0x2C` m_matrixParents. Many joints sit at the same point as their parent (chains of zero-length links), and each joint's local axes point differently (the man's chest has local X along the body's −Y, his neck local Z along +X), so a rotation "about X" means something else on every joint. `Skeleton.auto_aliases` finds `chest` (where the two arm chains meet), `spine`, `neck`, `head` and each arm (`shoulder`, `upper_arm`, `forearm` at the elbow, `hand` where the fingers branch; +X in model space is the character's left, checked on Tidus and the man) from the rest pose; `pose_space: "body"` turns body-axis rotations into each joint's own axes (`W R W^-1` with W the joint's rest orientation).
  - Man in green (60 joints): hips 1, spine 1→3→5→7 (chest hub), neck and head 7→11→16→21 (head top at Y −5.1), arms 7→10→15→20→25→30→36→41 and 7→12→18→24→29→34→35→40, legs 2→4→6→8/9→…. Tidus (79 joints): hips 1, spine 2→4→6→8→12 (chest), neck 19, head 35.
  - How the frame runs [runtime, decomp]: the whole frame, drawing list included, runs inside Sg_MainLoop (`FUN_00820ae0`) before Fahrenheit's PostUpdate (`FUN_00821a40(n)` is only a profiler accumulator). The render thread (managed thread 10) plays back a recorded command list (`FUN_00615550`, 0x48-byte commands: 1/2 draw, 3 state, 0x2C callback) and composes each character constant buffer right before its `UpdateSubresource` (`FUN_0061c400` → `FUN_005934c0` → `FUN_005932b0`/`FUN_00593510`). Bone palette: rows 84 + 4k, up to 80 matrices, row-major 3×4 plus `0 0 0 1`, unused rows 0xCDCDCDCD; these are skinning matrices (PMesh `+8` m_skeletonMatrices = inverse binds), not joint world matrices.
  - A hardware write watchpoint (DR0 plus a vectored handler) on a pose never fired, not even for a `RaiseException` self-test, so that route was dropped. The debug tools used in the hunt (`CbCapture`, `PoseTrace`, `HwWatch`) are kept outside the repository.

## Walkmesh (map floor) [runtime]

The current map's walkable triangles (the "hit" data of its `.vpa`). Fahrenheit's `Globals.Map` (commented out) lists
them at 0xF01A44..0xF01A54; in this build those hold other data and the real globals are 0x40 further:

| Offset | Holds |
|---|---|
| 0xF01A84 | pointer to the triangles, 16 bytes each: three unsigned vertex indices, three neighbour indices, then flags (collision group in bits 0..6) |
| 0xF01A88 | triangle count (nagi0000: 12,307) |
| 0xF01A8C | pointer to the vertices, four shorts each (x, y, z, unused) |
| 0xF01A90 | scale: a vertex divided by it gives game units (nagi0000: 15.65) |
| 0xF01A94 | pointer to the VpaNavMesh header (vertex count at +0xA; vertices follow at +0x20; its float at +0xC is ten times the scale, not the one to use) |

Checked 2026-12-04 in nagi0000: 20 of 21 placed actors stand on a triangle at their own height, Tidus within 0.01.
Collision groups seen there: 0 on 9,633 triangles, 49 on 2,611, 50..54 on a few dozen. `Walkmesh` (ffxo.core) reads
it for the cutscene camera: shots move to the other side or swing around their target when the line of sight runs over
no floor (scenery) or past another actor. The quest command `walkmesh` reads it again and logs the triangles under the
first actor.

### The floor in `mapout.vpa` [file, decomp]

Each field map has `ffx_ps2/ffx/master/jppc/map/<area>/<map>/bin/mapout.vpa` in FFX_Data.vbf (491 files, battle maps
included). `tools/maps/vpa.py` reads and writes the floor. Its `roundtrip` command rewrites the floor of all 327 field
maps that have one byte for byte, and also passes them through OBJ and back unchanged (checked 2026-12-05).

- **Header:** "MAP1", then 31 u32 section offsets (0 = absent). A section runs to the next larger offset. nagi00 has
  sections 5 (0x80, the bulk), 6 (the floor), 14 and 15. Offsets inside a section are relative to its own start, so
  a section can grow if the header offsets of the sections after it move with it.
- **Section 6, the floor** (`VpaNavMesh`):
  - `+0x04` u16 0x1203, `+0x06` u16 1, `+0x0A` u16 vertex count, `+0x0C` f32 scale × 10, `+0x18` u32 vertex offset
    (0x20), `+0x1C` u32 footer offset;
  - vertices: 4 × s16 (x, y, z, 0), then padding to 16 bytes (the padding holds leftover bytes; ignored);
  - triangles, 16 bytes: u16 v0, v1, v2; u16 neighbour across edge v0–v1, v1–v2, v2–v0 (0xFFFF: none); u32 flags;
  - footer: u32 0, u32 0, u32 triangle count, u32 triangle offset. The section ends 16 bytes after the footer starts.
- **Neighbours** are the other triangle on the same edge (same vertex indices) on 323 of 327 maps. Four maps (klyt02,
  guad02, guad07, dome02) also link triangles across seams that share no vertex, or pick one of three triangles on an
  edge; the tool keeps those links while both triangles are unchanged.
- **The game reads only section 6 for the floor.** `FUN_0083ea00(nav)` sets the globals above from it: triangle count
  = the short at `footer + 8`, triangles at the footer's offset, vertices at `+0x18`, scale = `+0xC` / 10. It also
  resets every actor's floor triangle (`+0x824` = 0xFFFF). No grid or other index is built from the floor elsewhere in
  the file, as far as the decomp shows; in game, a floor replaced in section 6 alone is the one actors stand and walk on.
- Game y grows downwards: an actor higher up has a smaller y (confirmed in game with the `calm_raised` floor, raised
  20 units by subtracting 20 × scale from every vertex's y).
- Vertex coordinates are shorts, so a floor can reach ±32767 / scale game units (±2093 at nagi00's scale).

### Opening game files [Fahrenheit source, decomp]

Every game file is opened through Phyre's `PStreamFile` constructor (offset 0x207BC0, thiscall `(this, path,
read_only, p3, p4, p5)`), and the CD layer's size query (`CDfileSize_PC` → `sceOpen`/`sceFileSize`) goes through it
too. The struct begins with the OS handle (`+0`) and the VBF file pointer (`+4`). Fahrenheit's EFL loader serves a
loose file by opening it with CreateFileW, storing that handle and clearing the VBF pointer; `Maps` (map_files.cs)
does the same for a location's own files. Fahrenheit chains several hooks on one function, so both coexist.

## Map effects (`mapout.vpa`) [decomp] [runtime]
- A field map's `mapout.vpa` starts "MAP1" and 31 u32 offsets; `FUN_00907f00(map, k)` returns the section at
  `map + u32[map + 0x10 + 4k]`. The map loaders (`FUN_009093b0`, `FUN_009097c0`) give k = 0 and 11 (+0x10, +0x3C) to
  `FUN_0091aa60` (the PS2 background, `rcBg`), k = 1 (+0x14) to `FUN_0090f8e0`, k = 2 + n (+0x18: the floor) to
  `FUN_00844bc0`, and **k = 10 (+0x38): the effects** to `FUN_0072a7f0`, which keeps the pointer at VA 0xD2C258.
- Effects section: +1 u8 particle buffers (8 KB each), +2 u8 packet memory size, +4 u16 emitter count, +0x10.. offsets of
  the particle data ("pppAccele" etc., relocated by `FUN_00711fa0`), emitters of 0x50 bytes from +0x20: place (x, y, z,
  1), rotation (4 × s32), scale (x, y, z, 1), +0x30 start (0 running, −4096 stopped), +0x34 particle program, +0x38 three
  floats (draw distances, for effect 0), +0x44 u16 effect number, +0x4A mode, +0x4B rotation order.
- `FUN_0072a2e0` makes an emitter's matrix from its rotation, scale and place (the place is the translation).
  `FUN_00728ac0` composes it with what the emitter follows when the script bound it (flags in the runtime record at VA
  0xD30260, stride 0x4C: 1 an actor's bone, 2 and 8 other targets), so a bound emitter's place is an offset.
- Script calls (group 8, table VA 0xC5DC90, 16-byte entries, handler the 4th dword): `bindGfxToTarget` (0x8009 →
  0x91B070) and the others find the first emitter with the effect number (`FUN_0072a530`: flag 1); `setGfxPosition`
  (0x805B → 0x91C410 → `FUN_0072a630`) and `bindGfxPosition` (0x800A → 0x91B0A0 → `FUN_00862920`, an actor's effect
  slots) set offsets.
- Seen in game (2026-12-12): emitters placed elsewhere in a location's own `mapout.vpa` draw at the new places.

## Event scripts (`.ebp`) [file, decomp]

`ffx_ps2/ffx/master/jppc/event/obj/<xx>/<event>/<event>.ebp` (396 events, plus `dbg_` copies of some). Layout from
Karifean's FFXDataParser (MIT; `atel/EventFile.java`, `AtelScriptObject.java`, `model/ScriptWorker.java`, read
2026-12-05) and checked on every event by `tools/maps/ebp.py roundtrip` (2026-12-05: all 396 events and their 11,574
workers list as text and assemble back byte for byte).

- **File:** "EV01", then a table of u32 chunk offsets from `+4`, ended by the file length and 0xFFFFFFFF (5 or 6
  entries). Chunk 0 is the script; `+8` (Japanese text), `+0xC` and `+0x14` (English text) are read by
  `AtelEventSetUp` through this table. The HD game does not show chunk 4: it shows the
  event text table file (see "Event text table" above; confirmed in game 2026-12-05). The game reads the whole file into one buffer (`FUN_0088d2c0`), checks "EV" and
  finds the script at `file + [file+4]`, so a script chunk that grows only needs the later table entries moved.
- **Script chunk header** (offsets relative to the chunk): `+0x00` code length, `+0x04` map entrances (0x20 bytes
  each, up to `+0x08`), `+0x08` creator tag, `+0x0C` script name, `+0x10` "jumps end", `+0x14`/`+0x16`/`+0x1C` worker
  counts by kind (`FUN_0086a290` sizes memory from them), `+0x18` main worker, `+0x1E` area names, `+0x20` event
  data, `+0x24` a map table, `+0x28` area name indexes, `+0x2C` a 0x40-byte meta struct, `+0x30` code start,
  `+0x34` worker count, `+0x36` actor count, `+0x38` u32 offset of each worker's header.
- **Worker header** (0x34 bytes): u16 kind, variables, ints, floats, functions, jumps; u32 0, private data length,
  then u32 offsets of the variable table, int constants, float constants, function entries, jump entries, 0, private
  data, shared data. The variable, int, float and shared tables are one set shared by every worker.
- **Code:** opcode bytes; an opcode ≥ 0x80 (except 0xFF) has a u16 operand. Jumps (0xB0–0xB2, 0xD5–0xD7) name a slot
  of the worker's jump table; function entries and jump slots are u32 offsets from the code start. 0xAD/0xAF push an
  int/float constant by slot, 0xAE a 16-bit immediate; 0x9F–0xA7 read and write variables by slot; 0xB5/0xD8 call a
  target by ID (0x0013 setPosition). In every event the code of each worker follows the previous one, every entry
  point and jump target falls on an instruction boundary, and no opcode outside FFXDataParser's table occurs.
- **Offsets inside later structures:** the meta struct's words (after the first, 0x40) point into the shared data,
  and some shared data words point within it, so shifting the structures after the code would need those understood.
  The writer therefore never moves them (docs/maps.md, "Script of its own").
- **The code length is not read** by the set-up path (`AtelEventSetUp` → `FUN_00875510` → `FUN_0086ee10`,
  `FUN_0086cb00`, `FUN_0086bb80`); code is reached only through the worker tables. Code placed after the chunk's
  structures runs: confirmed in game 2026-12-05 with the `calm_script` location (a moved worker and a moved float
  table).
- `FUN_0086bd90` takes the field map number ("TK:MapNo") from the first short of map entrance 0 (nagi0000: 425),
  unless the meta struct's `+0x3C` table gives one per country.
- **Workers come in kind groups, and the game relies on it.** In every event the workers are ordered kind 1 (people
  and objects), 4 (scenario), 2/3 (the player's edge and zone triggers), 5/6 (other triggers), then 0 (subroutines).
  The runtime block at `DAT_01325ba0` (per event slot, stride 0x238; the current one at `[DAT_01326b28]`) copies the
  counts: `+0x0C` actors (header 0x36), `+0x10` workers (0x34), `+0x14` kinds 2+3, `+0x16` kind 4, `+0x18` kinds 5+6
  (`FUN_0086ee10`). `FUN_0086a830(worker)` finds a worker's runtime structure **by number, from the group sizes**:
  kind 1 0xB58 bytes each (their count = actors − the three others), then kind 4 0x558, kinds 2/3 0x5B8, kinds 5/6
  0x2E8, subroutines 0x30, from the base at `+0x1C`. The same layout is inlined in `FUN_008630c0` and
  `FUN_0086a470`; `FUN_0086a290` sizes the memory to match. `FUN_0086c510` (actors − the three counts) is the kind-1
  count, and loops such as `FUN_008cfd70` and `FUN_007975c0` walk workers 0 to that count and read person-only
  fields (`+0xAA`, `+0xB14`, `+0xAF4`). So a kind-1 worker numbered after the triggers gets a trigger-sized
  structure: tried 2026-12-05, the game crashed in `FUN_008691d0` (ending a request of worker 149) during the scene
  set-up, writing through a garbage request-list pointer. New people must be numbered right after the last kind-1
  worker ([docs/maps.md](../maps.md), "New workers").
- **Requests** (decomp of `FUN_0086ea00`): `req` and its variants (0x36–0x38, 0x45–0x53) pop level, worker, function;
  the request node goes into the worker's queue (structure `+0x80`), taken from a free list at `+0x88`; the running
  one is at `+0x90`. `reqwait` (0x77) pops worker, function. Stack effects of every opcode: FFXDataParser
  `atel/model/ScriptOpcode.java`, read 2026-12-05.

## Rooms and events (C1 mod locations) [decomp]

Read in Ghidra on 2026-12-04; nothing here is checked in game yet. Used by `Maps` (ffxo.core, docs/maps.md). The
addresses below are VAs; the module offset is VA − 0x400000.

- **Room id = event id.** Each place is a room, and the room id is also the event (map script) loaded there.
  - The current event id is the global `0x12FBC40` (Fahrenheit `Globals.event_id`, offset 0xEFBC40). About 60 places
    in the exe read it.
  - `SaveData` holds current_room_id at +0, last_room_id at +2 and saved_current_room_id at +0xBA.
  - The affection room flags accept room < 0x280. FMOD gets the room through `FUN_006fa2a0(4 or 9, room)`, and
    `FUN_006fb080` checks room < 500.
- **Event names.** `/ffx/proj/event/header/eventid.bin` has 402 entries of 8 bytes (offset, length):
  - `nagi0000` = 223;
  - ids 101 and 111 are empty;
  - developer rooms such as `test01`…, `sample01` and `camtest0` remain.

  `AtelGetEventName(id)` is `FUN_00879760`. The Host0 developer override chooses rooms 393–399 (`scene1`–`scene7`)
  through `FUN_0067ab50`, `FUN_0067aac0` and `FUN_0067aae0`.
- **Scene set-up.** "TK:Init Scene" (`FUN_0088e070`) is called with the saved room by `FUN_0088d3d0`. It copies the
  room into the save's room fields (`FUN_0088e800`) and calls `AtelEventSetUp(room)` (`FUN_00872ef0`).
- **Event files.**
  - `AtelEventSetUp` loads the event from archive group 0xC, slot `event × 0x12`, through `FUN_0088d2c0(0xC, slot)`;
    the file must start with `EV`.
  - It gets the file's path from `FUN_008ab7d0(0xC, slot)`, then cuts the event path (`na/nagi0000`) from that path
    after `/event/obj/`.
  - The text is loaded by that path: `new_<lang>pc/event/obj_ps3/<path><name>.bin` and `.ftc`.
  - Nothing but `AtelEventSetUp` calls these two functions, so a hook on them changes only event loading.
  - A map's files: `event/obj/na/nagi0000` (`.ebp`, `.mgrp` and the text per language) and `map/nagi/nagi00`
    (`.dae.phyre` and the PS2 `mapout.vpa`).
  - The field geometry path is `/ffx/proj/map/master/%s/%s/bin` (`FUN_00844d10`). The names come from `0x1303580`
    and `0x13034c0` + index × 0x40.
- **Transitions.** `AtelSetEventJump2(room, entrance, fade)` (`FUN_0086ff40`) starts a map change. Its
  `FUN_0088ea60` writes the room into the save struct.
- **Loading a save.** Fahrenheit reads its local state after the save is copied to save RAM (`TkRefreshHdd`), then
  fires PostLoadGame. Whether the scene is set up before or after that is not yet measured. `Maps.after_load` handles
  both cases.

## Actors from C# (B4 NPC spawner experiment) [decomp]

Built in `Npcs` (ffxo.core, quest command `spawn <model hex> [x y z]`). **Works (2026-12-05), as a figure without a script.**
Quests now get people with scripts another way: new workers added to the map's script at build time, which ask the
mod whether they are there (call 0xF003; docs/quests.md "New people"). The game's own hide/show for a person, used
there, is `disableFieldInteraction` 0 and 1, `0x500F(1)` (collision off), `0x5008(1)` (hidden), and the reverse
(the pattern in about 1,500 places across the game's scripts).
`spawn 202E` in nagi0000 made an actor (actor slot 28, chr 0x202E, with a mesh instance), but it stood at y = 0.0
instead of the y = 36.8 it was given, under the floor and out of sight.
- **Why it sank [decomp]:** every frame the actor pass (after `FUN_00835bb0`/`FUN_00835d30`) treats an actor in floor
  mode 0 (`chr+0x182`) without bit 0x80 in `chr+0x194` like this: when its floor height `chr+0x16C` is above it
  (smaller y), y becomes that floor height. Mode 1 always sets y to the floor height. NPCs placed by a script get `+0x16C`
  through their worker; a spawned actor never does, so it stays 0. `Npcs` now writes `+0x16C` = the spawn height on
  spawn and every frame. Checked 2026-12-05: `spawn 202E` stands at y = 36.8 beside Tidus, drawn and idle; the game ran
  on; `despawn` removed it ("removed 1 of 1") and left the map's own man in green.
- `FUN_0082b480` (set position) also copies the position to `+0x1C..+0x28`, sets `+0x194 |= 0x2000000` and resets the
  floor triangle `+0x824` to 0xFFFF. `FUN_00824650` ("settle") is `FUN_00835730` (`+0x194 |= 0x10` unless bit 0 is set)
  plus `FUN_00824670` (re-poses the mesh segments when `+0x194 & 0x200000`); neither touches the height.
  `Ch_Allocate` (`FUN_00824f90`) takes the first actor slot with byte +2 clear, zeroes 0x880 bytes, sets defaults, and
  calls set position (0,0,0) and settle itself. The script's loadModel is `FUN_00872210`, which adds per-model tweaks
  for chr 3, 7, 0x10A0, 0x1075 and 0x1153.
- **The crash was not the spawner.** The game closed about 20 s after the spawn, and Fahrenheit's dump
  (`fahrenheit/crash/04122026_203117.dmp`) shows an access violation in JIT-compiled mod code: the whole-memory
  `PMesh` scan of the F8 probe (`PoseProbe.find_meshes`), started a moment earlier, read a page another thread had just
  freed. The scans now read copies made with `ReadProcessMemory`, which fails instead of faulting.
- The map's own 0x202E man (worker 22, actor 17) moved at the same moment. He wanders on his own, so this is probably
  unrelated.

| Function | Does |
|---|---|
| `FUN_00825650(model, owner)` | `Ch_Allocate` (`FUN_00824f90`), then stores the owner worker at chr +0x190 |
| `FUN_00825a40` | The model lookup. It loads the model synchronously; a model that is not found falls back to model 1 |
| `FUN_0082b480(chr, x, y, z)` | Sets the position |
| `FUN_00824650(chr)` | Settles the actor after it is placed |
| `FUN_0082b080(chr)` | Plays the default motion |
| `FUN_00837ac0(chr, motion)` | Plays a motion |
| `FUN_008266f0` | Disposes of the actor |

- **Model ids.** NPC models are 0x2NNN, from `chr/npc/nNNN`; the man in green is 0x202E.
- **Script calls.** The ATEL names come from FFXDataParser's ScriptCallTargetLib:
  - 0x0001 loadModel, 0x0005 unloadActor, 0x0013 setPosition, 0x0061 setTalkRange, 0x5047 playActorMotion.
- **Worker arrays.** The workers that run an actor's script cannot be added this way. They are grouped by size in an
  array at event state +0x1C (0xB58, then 0x558, 0x5B8 and 0x2E8). Inserting one would shift every later index.

## Debug probes in `ffxo.core`
- **F8**, or creating `<game>\fahrenheit\ffxo_probe.trigger` (checked every 30 frames), runs these on the game thread and logs the results:
  - the actor list;
  - the pose chain per actor;
  - a whole-memory `PMesh` search;
  - live instances per mesh;
  - camera candidates.

  F10 does not reach the game: Windows treats it as a system key. The whole run takes 2–17 s; it is a debug tool.
  - On the timer thread the big scans read memory through `ReadProcessMemory` copies, because the render thread frees memory mid-scan; a direct read crashed the game once. The pointer-chasing `PMesh` search is skipped there.
  - Each run writes `fahrenheit\ffxo_proj.json` (top camera candidates' projected skeletons) and `fahrenheit\ffxo_raw.json` (candidate matrices, joints) for offline fitting.
- `scripts/probe-paused.sh [delay_ms] [out]`: lets the opening play, pauses with Esc, runs the probe, screenshots and plots the candidates ([tools/debug/plot_proj.py](../../tools/debug/plot_proj.py)).
- The title menu's Load opens the save list (autosave first, then slots, newest first). Enter on the intro movie and credits skips to the title.
- `<game>ahrenheitfxo_quest.cmd` (read every 30 updates, then deleted) runs quest test commands, one per line: `reset` (all quests back to not started), `enc 0|1|2` (live encounter level), `line <stage> <text>` (replace a quest step's first line). Writing the player's position directly moved Tidus but left the camera behind, so test by loading a save near the NPC instead.
- WinDrive clicks use logical pixels: the display runs at 150% scaling, so multiply capture coordinates by 2/3.
- `scripts/probe-campfire.sh`, with the lab game launched: starts a new game from the title, waits for the campfire scene, drops the trigger file and prints the probe log. Your real saves (`Documents\SQUARE ENIX\…\FINAL FANTASY X`) were copied to `fahrenheit\saves\0\default\FINAL FANTASY X` in the lab for later use.
- Game settings (resolution, borderless/fullscreen, quality, MSAA, voice and text language, key bindings) are in `Documents\SQUARE ENIX\FINAL FANTASY X&X-2 HD Remaster\GameSetting.ini`. That answers part of the plan's "Settings and audio" question.
