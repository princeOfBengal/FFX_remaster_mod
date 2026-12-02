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

## Camera (partial)
- `MsCameraMoveFrame` (`0x3BDE50`) and `MsCameraMoveAcc` (`0x3BD860`) schedule camera **interpolation** for event camera slots: per-slot state at `0x1137540 + slot * 0xDA0`, with two 0x61C-byte halves and 0x130-byte sub-entries. They do not hold the final view matrix. [decomp]
- Leads for the render camera: the remaster's renderer uses Phyre `PCamera` (`m_viewMatrix`, `m_projectionMatrix`), and the exe has `"GlobalCamera"` (used by `FUN_006518c0`/`FUN_006519f0`, members of a large renderer object; the camera-related pointers sit at +0xDC/+0x238/+0x654), `"Mouse Camera"`, `freecamera.swf`, and the shader parameter `SgSpec_CameraVec` (set in `FUN_00643cc0`). [decomp]
- Next: find the live view matrix at runtime (scan memory for a matrix that changes as the camera moves, or read the constant buffers in RenderDoc), then walk back to its owner.
