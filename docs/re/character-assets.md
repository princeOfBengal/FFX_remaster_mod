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
| [tools/phyre/character.py](../../tools/phyre/character.py) | Rebuilds a model from an edited glTF file (see "Rebuilding a model"): `info`, `export`, `build`, `models`, `roundtrip [--glb]` |
| [tools/render/fxm.py](../../tools/render/fxm.py) | The mod's own runtime model file (`.fxm`, plans A3–A6) from a spec in `content/models/render/`: `build` (with bind-pose, texture, tangent, chain and face-frame checks), `info <file>`, `preview <name>` (the material map over the base texture: red subsurface, green hair, blue metal), `chains <name> [group]` (the hair and cloth chains and colliders, front and side); format in ffx-exe.md, "Skinned replacement", shading in "Character shading", physics in "Hair and cloth physics", eyes in "Faces" |
| [tools/render/chains.py](../../tools/render/chains.py) | Hair and cloth chains for `fxm.py` (plan A5): splits a group of vertices into strands, places a chain of new joints along each, re-weights the vertices onto them, and packs the chains and colliders |
| [tools/blender/model_test_edit.py](../../tools/blender/model_test_edit.py) | Headless Blender: a test edit of an exported character (body subdivided, hair scaled, a hair layer re-weighted), or `--plain` for a no-edit pass |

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
  - Some segments have a second UV set with its own tangents. The file names it `ST` again (and `SkinnableTangent`, `SkinnableBinormal`); our tools number the second one `ST1`, `SkinnableTangent1`, …. Until 2026-12-13 the exporter kept the second set as the glTF UVs (in n145 nearly every vertex's `ST1` is the same point).
  - Joint bounds (`m_skeletonBounds`, per skinning joint): min (float3, +0) and size (float3, +0x10) of the vertices weighted to that joint above zero, in its bind space (skeleton matrix × position). The mesh instance's bounds are the extents of all vertices. Both checked against Tidus's file to the last digit.
  - A few segments have vertices with no weight at all (f072 seg1: 912 of 1824). They are skinned to nothing, so the game draws them collapsed.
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
- **PhyreEngine cloth is used**, on the hood and small flaps. The new renderer must either drive these pieces itself or leave the originals in place. Our replacement drives them itself (plan A5: chains on the hood, vest corners, hip strap and shorts flap, as well as the hair).
- Segments can be hidden one at a time, so a partial replacement is possible (new hair only, say).

Yuna (`c002`): 80 joints and 22 segments. Her large sleeves export sticking out flat behind the arms, probably the cloth rest shape before simulation (not confirmed).

## Rebuilding a model
Plan milestone A1: an edited character goes back into the game's own file format and is loaded through Fahrenheit's EFL. [tools/phyre/character.py](../../tools/phyre/character.py) does it; the cluster writing is the map tools' ([tools/maps/geometry.py](../../tools/maps/geometry.py), [tools/phyre/cluster_write.py](../../tools/phyre/cluster_write.py)).

```
.venv\Scripts\python.exe -I tools\phyre\character.py export c001 F:\FFX_Lab\re\export\c001.glb
  (edit in Blender; export glTF with skins and custom properties)
.venv\Scripts\python.exe -I tools\phyre\character.py build c001 edited.glb out.dae.phyre
.venv\Scripts\python.exe -I tools\phyre\character.py models
```

`models` builds every `content/models/*.json` (`{"replaces": "c001", "glb": "<file>.glb"}`) into `content/models/build/<archive path>`, which the core project ships as `efl/x/<archive path>`. At launch the log shows `Mod ... replaces file ...\c001.dae.phyre`. The glTF files and the builds come from the game's files, so they are gitignored; only the json is committed.

How a segment is rebuilt:
- **Which segments:** each glTF mesh node names its segment (extras `ffxo_segment`, or a name `seg<number>…`). Several nodes may name one segment and are joined. A segment whose triangles, UVs and weights are all still the game's is left as it is, byte for byte.
- **Positions** come back through the skin (joint world × inverse bind matrix), so moving or re-orienting bones in Blender doesn't matter. A posed armature is refused. Joints that moved are reported, and the game's skeleton is kept.
- **Weights:** joints are matched by name (`SkeletonNode_N`). A node that is not a skinning joint gives its weight to its nearest ancestor that is one. The four largest weights are kept and normalised.
- **Palette:** a joint the segment's palette lacks is appended (new `PSkinBoneRemap` objects, the array grown), up to 101 joints, the largest palette in the game's files (c902 seg1).
- **Other streams:** normals, UVs and colours from the glTF file where it has them, else from the nearest original vertex. Tangents and binormals are recomputed. The second UV set (`ST1`) and its tangents come from the nearest original vertex.
- **Bounds:** the joint bounds of every joint the edit touches, and the instance bounds.

Not editable: PhyreEngine cloth segments (`m_clothmodelIndex`/`m_clothIndex` set: the cloth data is per vertex and not decoded), unskinned segments, and the 173 models with more than one mesh. A cloth segment that changed in the glTF file is reported and left as it is.

Checks (`roundtrip --glb`, every model with one mesh):
- with no edits the file comes back byte for byte;
- each segment written again from its own streams comes back byte for byte;
- through glTF, unchanged segments are seen as unchanged, and forced rebuilds keep positions (within 1e-4), triangles and weights;
- a grown palette passes the cluster checker and reads back with the new joint's weight.

2026-12-13 sweep: all 699 single-mesh models of the 872 pass every check; 630 of them have editable segments and went through glTF.

Tidus test (`content/models/tidus_test.json`, made with [model_test_edit.py](../../tools/blender/model_test_edit.py)): body subdivided once (2,431 → 8,237 vertices, 13,704 triangles), the one-bone hair layers scaled × 1.3, and the lower third of hair layer 0 weighted 0.6 to its own bone and 0.4 to its parent (palette 1 → 2). A Blender pass with no edits rebuilds nothing. In game the replacement loads through EFL (log line above), and Tidus is drawn as edited in the field and in battle (2026-12-13, Calm Lands). The subdivided body shows no spikes in his battle stance. The hair sits off his scalp, but that comes from the test edit: it scaled the hair about the head joint (`SkeletonNode_61`), which is at jaw height, 2.3 units below the top of the hair, so the hair rose by about 0.7 units. A real hair edit keeps the hair's base on the scalp. Not yet looked at closely: running, and the re-weighted hair layer bending with the neck.

## Runtime model spec (`content/models/render/*.json`)
What `fxm.py build` reads (Tidus: [tidus.json](../../content/models/render/tidus.json)):
- `chr`, `source` (the game model, e.g. `c001`);
- `base_texture`: a game texture name from the source's `tex/d3d11/` (kept in its block format) or a PNG; optional `normal_texture`;
- `material_map`: `size`, `default` material, `materials` (roughness, metal, subsurface, hair, each 0–1) and `regions` (`[material, x0, y0, x1, y1]` in base-texture pixels, later ones win), baked into an RGBA8 map;
- `alpha_cutoff`, and `parts`: `segments`, `two_sided`, `strand` (`"v"` or `"u"`, the direction hair strands run in the texture), `tint`, `colour` (used without a texture), `alpha_cutoff`;
- `physics` (A5): `groups` of segments that swing (`anchor` joint; `centre` + `start` radius for strands that spread out, or `direction` + `start` fraction for strands that hang; `strands`, `joints`, `blend`; the simulation settings `stiffness`, `damping`, `gravity`, `follow`, `radius`, `limit`, `wind`; the `colliders` it uses) and `colliders` (`joint`, points `a` and optional `b` in model space, `radius`). Documented in [chains.py](../../tools/render/chains.py).

`c001`'s UVs all sit in 0..1 of the one atlas `c001.dds.phyre` (1024², DXT5, 11 mips, V = 0 at the top). Its alpha cuts out the hair strips, the lattice and the chains, so every part is alpha-tested. The material regions for Tidus were drawn by hand over the atlas: 39% cloth, 28% leather, 12% skin, 7% metal, 6% hair, 4% painted hair, 2.5% mail, 1% teeth, 0.1% eyes.

## Faces: eye frames and two mouth joints
**Eyes are texture frames; the mouth is bones.**
- The 23 `c001_anim_*` textures (128 × 64, DXT5 or DXT1) are **eye and brow pictures** only: open, shut, half shut, squints, frowns, raised brows, with no mouth shapes. Six are the same picture.
- The face shader lays up to six of them over rectangles of the atlas, with a weight each.
- The mouth moves with two joints under the head (`SkeletonNode_63`, `SkeletonNode_64`), which the face segment is skinned to.
- Details, and how our model mirrors them (plan A6), are in [ffx-exe.md](ffx-exe.md), "Faces".

Consequence for workstream A (plan §5.2, "Faces"): a face rig for new art is driven by the game's jaw joints (mouth) and by which eye frame the game shows (each frame is recognised by its pixels), mapped to blendshapes, plus our own blinks and look-at.

- `face` (A6, in the model spec): `segment`, `frames` (a texture name pattern with `{}` for 0..`count`−1), `count`, `eye_rect` (UVs on the base texture), the `open`, `half` and `closed` frames, and `look` (`neck` and `head` joint names, the `eyes` point in model space) for the look-at.


## Next steps
1. Decode `.ags.phyre` (the game's eye animation set) if its timing is needed; the frames it shows are read at the draw instead (plan A6).
2. Relate `.chr`/`.mgrp` (PS2 skeleton + motion) to the HD skeleton: do the `SkeletonNode_N` numbers match PS2 joint indices?
3. Have the glTF exports carry their textures (`fxm.py` already reads them through `tools/phyre/texture.py`).
4. Find where the cloth models (`m_clothmodelIndex`) are defined (likely another file next to the model).
