# Character assets

Status: 2026-12-01. Models decoded with our own tools (below); game files extracted with `tools/vbf/vbf.py extract` into `F:\FFX_Lab\re\extract` (outside the repo).

## Files per character
| Path | Size | What it is |
|---|---|---|
| `ps3data/chr/pc/c001/mdl/d3d11/c001.dae.phyre` | 1.0 MB | HD model: PhyreEngine D3D11 cluster (magic `RYHP`, platform tag `11XD`) |
| `ps3data/chr/pc/c001/tex/d3d11/c001.dds.phyre` | 1.4 MB | Main texture |
| `ps3data/chr/pc/c001/tex/d3d11/c001_anim_n{0..22}_p0.dds.phyre` | ~13 KB each | 23 small textures for texture animation |
| `ps3data/chr/pc/c001/mdl/d3d11/textureanimationchar.ags.phyre` | 4 KB | Texture animation set driving the `_anim_` textures |
| `ps3data/chr/pc/c001/c001.ahwin32` (`.ah` identical) | 8.7 KB | Auto-generated C header listing the asset's 38 dependent files and object indices |
| `ps3data/chr/pc/c001/c001.cdf` | 8.3 KB | Not decoded yet |
| `master/jppc/chr/pc/c001/mdl/c001.chr`, `_c001.chr` | 264 KB | Original PS2 model/skeleton data |
| `master/jppc/chr/pc/c001/mot/resident{0..3}.mgrp` | 20-570 KB | Motion groups (animation clips) |


## Tools
| Tool | What it does |
|---|---|
| [tools/phyre/phyre.py](../../tools/phyre/phyre.py) | Cluster reader: `info` (header, lists, user fixups), `classes [name…]` (layouts with inherited members), `fixups` (decode and check the streams) |
| [tools/phyre/model.py](../../tools/phyre/model.py) | Skeleton, segments, vertex streams, indices, bone palettes and material slots from a `.dae.phyre` |
| [tools/phyre/export_gltf.py](../../tools/phyre/export_gltf.py) | `.dae.phyre` → `.glb` (Y-up, metres; `--raw` keeps game units), one node per segment with cloth and palette data in node extras; `--json` writes a summary |
| [tools/blender/render_preview.py](../../tools/blender/render_preview.py) | Headless Blender: overview (front, side, back) and a grid with each segment highlighted |

```
.venv\Scripts\python.exe -I tools\phyre\export_gltf.py <model.dae.phyre> F:\FFX_Lab\re\export\c001.glb --json F:\FFX_Lab\re\export\c001.json
"C:\Program Files\Blender Foundation\Blender 5.3\blender.exe" -b --factory-startup -P tools\blender\render_preview.py -- F:\FFX_Lab\re\export\c001.glb F:\FFX_Lab\re\export\preview
```
Python tools run from the repo's `.venv` (`python -m venv .venv`, `pip install -r tools/requirements.txt`). Exports are derived from game data and stay in `F:\FFX_Lab\re\export`.

**Coverage: all 872 `chr/**/*.dae.phyre` files decode** (2026-12-01 sweep). In each, all three fixup streams are consumed to the byte, the buffers end exactly at the end of the file, and a glTF builds. 15 are empty placeholder clusters with no objects. Party models (`pc`, 48 files): 77–200 joints, 3k–28k vertices. PhyreEngine cloth segments appear in 32 `pc`, 51 `npc`, 15 `mon`, 9 `wep`, 3 `sum` and 1 `obj` models.

## Phyre D3D11 cluster format
All little-endian. Verified against every character model (see Coverage).

| Section | Layout |
|---|---|
| Header (0x54) | 21 × u32: magic `RYHP`, header size, packed namespace size, platform `11XD`, instance list count, array fixup size/count, pointer fixup size/count, pointer-array fixup size/count, pointers-in-arrays count, user fixup count, user fixup data size, total data size, header class instance count, header class child count, physical size, index buffer size, vertex buffer size, max texture buffer size |
| Namespace | 8 × u32 (endian marker `0x01020304`, size, type/class/member counts, string table size, default buffer count/size); type names (u32 string offsets); class descriptors (36 bytes: super = 1-based class index or 0, `size \| log2(align) << 28`, name, member count, 5 × u32 unused here); members (24 bytes: name, type, offset in object, size, flags, fixed array count; type < type count = primitive, otherwise class index + 16); string table |
| Instance lists | 36 bytes each: class (1-based), object count, total size, objects size, arrays size, pointers in arrays, array / pointer / pointer-array fixup counts |
| Object data | For each list in order: its objects (count × class size), then its array region. Sizes add up to the header's total data size |
| User fixups | Data blob (strings, big-endian import indices), then records of 12 bytes: type, size, offset. Used for class-name references, `PAssetReferenceImport` indices and render data type names (`SkinnableVertex`, `ST`, `SkinIndices`, …) |
| Header class ids, children | i32 × header class instance count; 16 bytes × header class child count (not needed for models) |
| Fixup streams | Pointer-array, pointer, array, each packed (below) |
| Buffers | Index buffer (header size), then vertex buffer (header size), to the end of the file |

**Packed fixups** (algorithm from reading [ed8pkg2glb](https://github.com/uyjulian/ed8pkg2glb), MIT; our own implementation). Each stream is decoded list by list, for each list's record count. Values are LEB128 varints. A group starts with a byte: bits 0–2 select the pack type, and bits 3–7 say which per-record fields are shared or omitted. Then comes the source (varint: bit 0 set = byte offset in the object, clear = global member index; the rest is the value).

Pack types:
- 0: all objects
- 2: inclusive id list
- 3: exclusive id list
- 4: bitmask
- 5: explicit list
- 6: strided
- 1: nested. Shared target fields, then sub-groups of ids, until the list's object count of records.

Ids are one byte when the list has fewer than 256 objects.
- **Pointer records:** a user fixup (`value − 1`), or a target (object index, list index, offset), plus an array index.
- **Array records:** count and byte offset into the list's array region.

How the links resolve:
- `PArray<T>` of objects: a pointer record at `m_els` gives the first object, and its array index is the element count.
- `PArray` of primitives: an array record at `m_els` gives the data offset, and `m_count` gives the count.
- `PSharray<T*>`: one pointer record per slot, with the array index as the slot number.
- `PString`: an array record pointing at NUL-terminated text.

## Model contents
- `PMesh`: `m_meshSegments`, `m_skeletonMatrices` (inverse bind matrices of the skinning joints), `m_skeletonBounds` (per skinning joint: bounds plus its hierarchy index), `m_defaultPose` (local matrices), `m_matrixNames`, `m_matrixParents`, `m_defaultMaterials`.
- Skeleton check: composing `m_defaultPose` along `m_matrixParents` and inverting reproduces `m_skeletonMatrices` to within 2.5e-6 (Tidus). The bind pose is a T/A-pose.
- `PMeshSegment`: material slot, matrix index (−1 when skinned), `m_skinBones` palette (`PSkinBoneRemap`: hierarchy index, skeleton index), primitive type 2 = triangle list, `m_clothmodelIndex`/`m_clothIndex` (−1 = none), 8 `PDataBlock` vertex blocks, and an inline index block (`u16` indices).
- Vertex streams:
  - Skinned: `SkinnableVertex`, `SkinnableNormal`, `ST`, `SkinnableTangent`, `SkinnableBinormal`, `Color` (float4), `SkinWeights` (float4), `SkinIndices` (4 × u8 into the segment palette).
  - Static: `Vertex`, `Normal`, `ST`, `Tangent`, `Binormal`.
- Joint names are numbers (`SkeletonNode_N`). Tidus's mesh uses 79 hierarchy nodes, including 53 skinning joints, out of the 136 numbered `PNode`s in the file. The numbers probably match the PS2 `.chr` joint indices (to check).
- Units and axes: Y-down, about 10 cm per unit (Tidus is 18.1 units tall). The exporter rotates to Y-up and scales to metres.
- **Material names do not describe the part.** They are leftover tool names: the full-body segment uses `c001_hair2`, and there are `cloth_colladafxShader*` names. Identify parts by position (see below), not by name.

### Tidus (`c001`): 13 segments, 8,769 vertices, 9,862 triangles
| Segment | Part | Vertices | Bones in palette | Cloth (model, index) |
|---|---|---|---|---|
| 0, 1, 2, 3 | **Hair**, four layers of cards | 3078 / 530 / 730 / 588 | 1 each | — |
| 5 | Main body: outfit, limbs, boots | 2431 | 53 | — |
| 9 | Face and head skin | 553 | 5 | — |
| 8 | Inner collar | 164 | 10 | — |
| 4 | Accents: necklace, arm band, pocket trim, shorts patch | 497 | 26 | — |
| 10 | **Hood** | 68 | 6 | (0, 0) |
| 6 | Small pieces under the arms | 28 | 9 | (0, 1) |
| 11 | Vest corners | 22 | 6 | (0, 2) |
| 12 | Hip strap | 16 | 3 | (1, 1) |
| 7 | Shorts flap | 64 | 5 | (1, 2) |

What this means for workstream A:
- **The hair has no physics today.** Each hair segment is bound rigidly to a single bone. Better hair is entirely ours to add.
- **PhyreEngine cloth is used**, on the hood and small flaps. The new renderer must either drive these pieces itself or leave the originals in place.
- Segments can be hidden one at a time, so a partial replacement is possible (new hair only, say).

Yuna (`c002`): 80 joints and 22 segments. Her large sleeves export sticking out flat behind the arms, probably the cloth rest shape before simulation (not confirmed).

## Faces: texture animation, not bones
The 23 `c001_anim_*` textures plus `textureanimationchar.ags.phyre` strongly suggest that eyes and mouth are animated by **swapping texture regions**, as on PS2, rather than by face bones. To confirm: decode the `.ags.phyre` and watch which texture index is active while Tidus talks.

Consequence for workstream A (plan §5.2, "Faces"): our face rig is driven by the game's current texture-animation frame indices (e.g. mouth shape n, eye state m) mapped to blendshape weights, plus our own blinking/eye motion. Retargeting face bones may not apply.


## Next steps
1. Decode `.ags.phyre` and the per-frame texture-animation state on the live actor.
2. Relate `.chr`/`.mgrp` (PS2 skeleton + motion) to the HD skeleton: do the `SkeletonNode_N` numbers match PS2 joint indices?
3. Decode `.dds.phyre` textures so exports carry their textures.
4. Find where the cloth models (`m_clothmodelIndex`) are defined (likely another file next to the model).
