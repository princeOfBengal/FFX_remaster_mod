# VBF archives and asset layout

Status: verified 2026-12-01 against depot manifest `1235377778411650212`.
Tool: [tools/vbf/vbf.py](../../tools/vbf/vbf.py). Full file listings are kept outside the repo
(`F:\FFX_Lab\re\lists\*.tsv`) because they are derived from game data.

## VBF on-disk format
Little-endian. Confirmed by `vbf.py verify` (every MD5 slot matches) and a byte-exact multi-block extract.

| Offset | Type | Meaning |
|---|---|---|
| 0x00 | `char[4]` | Magic `SRYK` |
| 0x04 | `u32` | Header length; file data starts at or after this |
| 0x08 | `u64` | File count N |
| 0x10 | `N × 16` | MD5 of the lower-cased UTF-8 path, one per entry (same order as entries) |
| … | `N × 32` | Entry: `u32 first_block`, `u32 unknown (== first_block so far)`, `u64 size`, `u64 data_offset`, `u64 name_offset` |
| … | `u32` + bytes | Name table: size (including the u32), then NUL-terminated paths; `name_offset` is relative to the byte after the u32 |
| … | `u16[]` | Per-block stored size, one per 64 KiB block, `0` = 0x10000. Stored size smaller than the block's real size means zlib |

## Archive contents

| Archive | Files | Uncompressed |
|---|---|---|
| `FFX_Data.vbf` | 71,979 | 28.7 GiB |
| `FFX2_Data.vbf` | 137,386 | not summarized yet |
| `metamenu.vbf` | 150 | launcher/title menu images, credits |

### `FFX_Data.vbf` top level
| Folder | Files | Contents |
|---|---|---|
| `ffx_data/gamedata/ps3data/` | 54,045 | HD remaster assets: Phyre models/textures/shaders, sound, video, Flash UI |
| `ffx_ps2/ffx/master/` | 14,904 | Original game logic data: event scripts, map data, motion, battle and menu data, text per language |
| `ffx_ps2/ffx/proj`, `yonishi_data`, `eiichi_abmap_data` | ~3,000 | Older/auxiliary data, not yet looked at |

### `ffx_data/gamedata/ps3data/` (HD layer)
| Folder | Files | Size | Notes |
|---|---|---|---|
| `chr/` | 7,364 | 1.0 GiB | 872 `.dae.phyre` models, 427 `.ags.phyre` (texture animation sets), `.ahwin32` asset headers. Subfolders `pc` (party), `npc`, `mon`, `obj`, `sum` |
| `map/` | 26,926 | 7.2 GiB | 382 `.dae.phyre` environment models + textures. **HD fields are 3D Phyre scenes** |
| `btlmap/` | 2,734 | 794 MiB | Battle backdrops, 60 `.dae.phyre` |
| `event/` | 3,180 | 184 MiB | Event textures |
| `magic/` | 6,433 | 1.2 GiB | Spell effect textures |
| `shaders/` | 797 | 117 MiB | Compiled `.fx.phyre` shaders; characters use `PhyreChrLitShader` |
| `menu*/`, `help*/` | ~1,600 | | Menu and help textures, per language |
| `flash/` | 19 | 21 MiB | `.swf` UI (Iggy): `pausemenu`, `escmenu`, `saveload_*`, `autobattle`, `speed_2/4`, `freecamera`, `openingscreen`, `chocobo`, `enemy_0/1`, `box*`, `time_stop`, `invincible` |
| `sound_pc/` | 3,831 | 6.1 GiB | FMOD Ex `.fev`/`.fsb`: `music/`, `music_ps2/`, `sfx/{jp,us}` (1,862 each), **`voice/{jp,us}` (51 each)**, `voice/voiceidmapper.txt` |
| `video/` | 103 | 5.0 GiB | `.webm` FMVs |
| `fonts/` | 1 | | `fgen.phyre` |

### `ffx_ps2/ffx/master/` (logic layer)
| Folder | Contents |
|---|---|
| `jppc/event/` | 397 `.ebp` event scripts (ATEL) + 532 `.mgrp` |
| `jppc/map/` | 433 `.vpa` (map data; Fahrenheit's commented-out `VpaTri`/`VpaNavMesh` suggests walkmesh/navmesh) |
| `jppc/btlmap/` | 58 `.vpa` |
| `jppc/chr/` | 865 `.chr` (PS2 model/skeleton data) + 2,623 `.mgrp` (motion groups) |
| `jppc/battle/` | 1,369 `.bin` battle data |
| `jppc/menu/`, `uspc/menu/` | Menu data (`.dat`, `.fmt`, `.bin`) |
| `new_<lang>pc/{event,battle,menu,help,cloudsave}` | Localized text per language: `ch de fr it jp kr sp us` |

## Implications for the plan
- **Voice language switching (D4) is realistic:** Japanese and English voice banks both ship on PC.
- **New locations (C):** each field is an HD Phyre scene (`ps3data/map`) plus original logic data (`master/jppc/map/*.vpa`, `event/*.ebp`). Cloning a map means cloning both layers.
- **Menus (D):** the remaster-added screens (pause, save/load, booster toggles) are Iggy Flash; the classic in-game menu is native code. Both need hooks; the native one is the main target.
- See [character-assets.md](character-assets.md) for the character model findings.
