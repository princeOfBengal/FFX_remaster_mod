"""Headless Blender: the test edit of plan milestone A1 (docs/re/character-assets.md "Rebuilding a model"), made on a
character exported by tools/phyre/character.py, and exported again for character.py to rebuild.

    blender -b --factory-startup -P tools/blender/model_test_edit.py -- <in.glb> <out.glb> [--plain]

The edit shows in game whether the model is ours and whether its skinning holds:
- the body (the segment with the largest palette) is subdivided once: four times the triangles, each new vertex
  with weights Blender interpolates from its neighbours;
- the hair (the one-bone segments) is made 30% larger about its bone, so the model is plainly ours;
- the lower third of the largest hair segment takes 40% of its weight from the hair bone's parent (the neck): a joint
  that segment's palette lacks, so the palette grows, and the hair's lower edge bends with the neck.
--plain exports the file as it was imported (the Blender round trip alone).
"""
import sys

import bmesh
import bpy
from mathutils import Vector

argv = sys.argv[sys.argv.index("--") + 1:]
src, dst = argv[0], argv[1]
plain = "--plain" in argv

bpy.ops.wm.read_factory_settings(use_empty=True)
bpy.ops.import_scene.gltf(filepath=src)

segs = sorted([o for o in bpy.data.objects if o.type == "MESH" and o.name.startswith("seg")], key=lambda o: o.name)
arm = next(o for o in bpy.data.objects if o.type == "ARMATURE")


def used_groups(o):
    w = {}
    for v in o.data.vertices:
        for g in v.groups:
            if g.weight > 0:
                w[o.vertex_groups[g.group].name] = w.get(o.vertex_groups[g.group].name, 0) + 1
    return w


if not plain:
    groups = {o.name: used_groups(o) for o in segs}
    body = max(segs, key=lambda o: len(groups[o.name]))
    hair = [o for o in segs if len(groups[o.name]) == 1 and not o.get("ffxo_note")]
    print(f"TEST body {body.name} ({len(groups[body.name])} joints), hair {[o.name for o in hair]}")

    # body: subdivide once (edit-mode subdivision interpolates UVs and vertex weights)
    bpy.context.view_layer.objects.active = body
    for o in bpy.context.selected_objects:
        o.select_set(False)
    body.select_set(True)
    bpy.ops.object.mode_set(mode="EDIT")
    bpy.ops.mesh.select_all(action="SELECT")
    bpy.ops.mesh.subdivide(number_cuts=1)
    bpy.ops.object.mode_set(mode="OBJECT")
    print(f"TEST body now {len(body.data.vertices)} vertices, {sum(len(p.vertices) - 2 for p in body.data.polygons)} triangles")

    # hair: 30% larger about its bone's head (in the mesh's own space)
    for o in hair:
        bone = arm.data.bones[next(iter(groups[o.name]))]
        centre = o.matrix_world.inverted() @ (arm.matrix_world @ bone.head_local)
        for v in o.data.vertices:
            v.co = centre + (v.co - centre) * 1.3
    # the largest hair segment's lower third: 40% to the bone's parent
    big = max(hair, key=lambda o: len(o.data.vertices))
    bone = arm.data.bones[next(iter(groups[big.name]))]
    parent = bone.parent.name
    g_par = big.vertex_groups.get(parent) or big.vertex_groups.new(name=parent)
    g_own = big.vertex_groups[bone.name]
    zs = [(big.matrix_world @ v.co).z for v in big.data.vertices]
    cut = min(zs) + (max(zs) - min(zs)) / 3
    moved = [v.index for v, z in zip(big.data.vertices, zs) if z < cut]
    g_own.add(moved, 0.6, "REPLACE")
    g_par.add(moved, 0.4, "REPLACE")
    print(f"TEST {big.name}: {len(moved)} vertices weighted 40% to {parent}")

bpy.ops.export_scene.gltf(filepath=dst, export_format="GLB", export_extras=True, export_yup=True,
                          export_animations=False, export_skins=True)
print(f"TEST wrote {dst}")
