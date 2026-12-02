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
- **The actor's `PMeshInstance` lives inside that arena:** `+0` = `PMesh*`, `+8` = `m_currentPose` count (= joint count), `+0xC` = pose pointer. Its offset depends on allocation order: `+0x34`, `+0x54`, `+0x74` (most), `+0x694`, and up to `+0x36604` for Tidus. `GameAddrs.actor_mesh_instance` finds it by scanning for a pointer to a valid `PMesh` followed by a matching count, stopping at the next actor's model object, and caches the offset per model object (cleared on room change).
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
| 40–43 | **World = diag(−1, −1, 1)**, with no translation |
| 44–47 | View × World |
| 52–55 | Projection × View × World |
| later | Bone palette (runs of up to ~57 rigid 4×4 matrices) |

**So:** `clip = Projection · View · diag(−1, −1, 1) · p`, where `p` is a joint position from the live pose (game units, Y down).
- Each character's world matrix is a fixed axis flip. Its placement in the scene comes entirely from the pose root.
- Checked: projecting all party skeletons from a memory snapshot of the same frame ([tools/debug/ext_read.py](../../tools/debug/ext_read.py)) through these matrices puts Wakka, Auron, Lulu and Rikku on their own figures.

**The game's copy of the camera:**

| Module offset | What |
|---|---|
| `0x88FC08` | Projection (16 floats, column-major) |
| `0x88FCFC` | Camera-to-world |
| `0x88FD3C` | View |

These are **shared scratch**: later passes (UI, post-processing) overwrite them within the frame, and other passes also leave valid-looking perspective cameras there. Sampling them on the game thread (`GameCamera.sample`) is only a fallback.

**Live camera = what the GPU receives.** [GpuCameraHook](../../src/ffxo.core/gpu_camera_hook.cs) hooks `ID3D11DeviceContext::UpdateSubresource` (vtable slot 48; device context from Fahrenheit's `FhImguiModule._ptr_device_ctx`).
- It accepts only constant buffers with at least 44 rows whose rows 8–11 are a perspective projection and rows 40–43 are the character world matrix diag(−1, −1, 1).
- From those it copies the view and projection into `GameCamera`.
- Throughput: about 50,000 constant-buffer uploads per second, a quarter of which are accepted; no visible cost.

**Verified live (2026-12-02, campfire opening):** the bone overlay draws every party member's skeleton onto their figure across several shots (Tidus standing; Auron, Wakka, Rikku, Lulu and Kimahri seated). Known gaps:
- Yuna gets no lines, neither as a small seated figure nor in her close-ups.
- Close-up shots show no skeletons at all; those draws probably use another shader/constant layout, so the camera stays at the previous shot's.
- A few long stray bones on Rikku and Lulu (cloth or helper joints).

Ruled out along the way:
- Phyre `PCameraPerspective` objects.
- `MsCameraMoveFrame`/`MsCameraMoveAcc` (event camera interpolation).
- The mesh instance's `m_localToWorldMatrix` pointer.
- An x-scale "fix" from an early, mislabelled fit.

### RenderDoc with Fahrenheit
- Launch: `x86
- Launch: `x86\renderdoccmd.exe capture --opt-hook-children -d <game>\fahrenheit\bin -c <out>\ffx <game>\fahrenheit\bin\fhstage0.exe ..\..\FFX.exe --extdbg`. F12 captures a frame.
- Under RenderDoc, Fahrenheit's stage 1 is **not** loaded: no mods, and the vanilla auto-save notice appears. Memory has to be read from outside with `tools/debug/ext_read.py <pid> <out.json>`, which is read-only.
- Paused frames are drawn from a cached image (about 90 draws, no characters). Capture during play.
- Convert with `renderdoccmd convert -f x.rdc -o x.zip.xml -c zip.xml`. Constants are in the `UpdateSubresource` (`pSrcData`) and `Unmap` (`MapWrittenData`) chunks, and the blobs are zip entries named by their number. `thumb.jpg` is the captured frame.

## Fahrenheit ImGui does not draw on this PC: RTSS
- `render_imgui` ran **once**, at startup, and never again (logged rate: 0 calls per 600 updates, focused or not). So the inspector, Fahrenheit's mod list and the bone overlay never draw.
- Cause: RivaTuner Statistics Server (`RTSS.exe`, `RTSSHooksLoader64.exe`) injects `RTSSHooks.dll`. Its inline hooks sit on `IDXGISwapChain::Present` (`dxgi.dll+B6D20`), `ResizeBuffers` and `Present1`, and they bypass Fahrenheit's `Present` hook. Fahrenheit's swapchain vtable entries all begin with `E9 …` jumps into `RTSSHooks.dll`. The Steam overlay (`gameoverlayrenderer.dll`) and NVIDIA's `nvspcap.dll` are loaded too but are not the ones hooking.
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
- The lab boots **straight into a new game** (no title menu), and the pause menu's Quit exits the game. So saves can't be loaded from the game's own menus here; that would take Fahrenheit's save UI (ImGui, see RTSS above).
- WinDrive clicks use logical pixels: the display runs at 150% scaling, so multiply capture coordinates by 2/3.
- `scripts/probe-campfire.sh`, with the lab game launched: starts a new game from the title, waits for the campfire scene, drops the trigger file and prints the probe log. Your real saves (`Documents\SQUARE ENIX\…\FINAL FANTASY X`) were copied to `fahrenheit\saves\0\default\FINAL FANTASY X` in the lab for later use.
- Game settings (resolution, borderless/fullscreen, quality, MSAA, voice and text language, key bindings) are in `Documents\SQUARE ENIX\FINAL FANTASY X&X-2 HD Remaster\GameSetting.ini`. That answers part of the plan's "Settings and audio" question.
