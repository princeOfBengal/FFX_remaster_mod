"""Headless Blender preview of an exported character .glb.

    blender -b --factory-startup -P tools/blender/render_preview.py -- <model.glb> <out_dir>

Writes <name>_overview.png (front, side and back, one colour per segment) and <name>_segments.png (a grid with
each segment highlighted in turn), and prints a summary of the imported objects and armature.
"""
import math
import os
import sys

import bpy
import numpy as np
from mathutils import Vector

argv = sys.argv[sys.argv.index("--") + 1:]
glb, out_dir = argv[0], argv[1]
os.makedirs(out_dir, exist_ok=True)
name = os.path.splitext(os.path.basename(glb))[0]

bpy.ops.wm.read_factory_settings(use_empty=True)
bpy.ops.import_scene.gltf(filepath=glb)

meshes = sorted([o for o in bpy.data.objects if o.type == "MESH" and o.name.startswith("seg")], key=lambda o: o.name)
for o in bpy.data.objects:
    if o.type == "MESH" and o not in meshes:
        o.hide_render = True
arms = [o for o in bpy.data.objects if o.type == "ARMATURE"]
print(f"PREVIEW objects: {len(meshes)} meshes, {len(arms)} armatures, bones {[len(a.data.bones) for a in arms]}")

# world-space bounds of the evaluated (skinned, rest pose) meshes
dg = bpy.context.evaluated_depsgraph_get()
lo, hi = Vector((1e9,) * 3), Vector((-1e9,) * 3)
for o in meshes:
    ev = o.evaluated_get(dg)
    m = ev.to_mesh()
    pts = [o.matrix_world @ v.co for v in m.vertices]
    ev.to_mesh_clear()
    if not pts:
        continue
    a = Vector((min(p.x for p in pts), min(p.y for p in pts), min(p.z for p in pts)))
    b = Vector((max(p.x for p in pts), max(p.y for p in pts), max(p.z for p in pts)))
    print(f"PREVIEW {o.name:52s} verts {len(pts):5d}  min {tuple(round(x, 3) for x in a)}  max {tuple(round(x, 3) for x in b)}")
    lo = Vector(map(min, lo, a))
    hi = Vector(map(max, hi, b))
print(f"PREVIEW total bounds min {tuple(round(x, 3) for x in lo)} max {tuple(round(x, 3) for x in hi)}")

PALETTE = [(0.90, 0.30, 0.25), (0.25, 0.60, 0.90), (0.35, 0.80, 0.35), (0.95, 0.75, 0.20), (0.70, 0.40, 0.85),
           (0.20, 0.80, 0.75), (0.95, 0.50, 0.70), (0.55, 0.55, 0.20), (0.90, 0.55, 0.20), (0.40, 0.40, 0.90),
           (0.60, 0.25, 0.25), (0.25, 0.45, 0.30), (0.80, 0.80, 0.80)]

scene = bpy.context.scene
scene.render.engine = "BLENDER_WORKBENCH"
scene.display.shading.light = "STUDIO"
scene.display.shading.color_type = "OBJECT"
scene.display.shading.show_backface_culling = False
scene.render.film_transparent = False
scene.world = bpy.data.worlds.new("bg")
scene.display.shading.background_type = "VIEWPORT"
scene.display.shading.background_color = (0.08, 0.08, 0.1)
scene.render.resolution_x, scene.render.resolution_y = 360, 640

center = (lo + hi) / 2
size = hi - lo
cam_data = bpy.data.cameras.new("cam")
cam_data.type = "ORTHO"
cam_data.ortho_scale = max(size.x, size.y, size.z) * 1.1
cam = bpy.data.objects.new("cam", cam_data)
scene.collection.objects.link(cam)
scene.camera = cam


def aim(direction: Vector) -> None:
    dist = max(size) * 3
    cam.location = center + direction.normalized() * dist
    cam.rotation_euler = (center - cam.location).to_track_quat("-Z", "Y").to_euler()


def render(path: str) -> np.ndarray:
    scene.render.filepath = path
    bpy.ops.render.render(write_still=True)
    img = bpy.data.images.load(path)
    px = np.array(img.pixels[:], dtype=np.float32).reshape(img.size[1], img.size[0], 4)
    bpy.data.images.remove(img)
    return px


def save_grid(tiles: list, cols: int, path: str) -> None:
    h, w = tiles[0].shape[:2]
    rows = math.ceil(len(tiles) / cols)
    grid = np.zeros((rows * h, cols * w, 4), dtype=np.float32)
    grid[..., 3] = 1
    for i, t in enumerate(tiles):
        r = rows - 1 - i // cols  # Blender images are bottom-up
        grid[r * h:(r + 1) * h, (i % cols) * w:(i % cols + 1) * w] = t
    img = bpy.data.images.new("grid", cols * w, rows * h, alpha=True)
    img.pixels = grid.ravel()
    img.filepath_raw = path
    img.file_format = "PNG"
    img.save()
    print(f"PREVIEW wrote {path}")


# Blender's glTF import is Z-up: the model's front faces -Y or +Y; render from both sides and the side.
views = {"front": Vector((0, -1, 0)), "side": Vector((1, 0, 0)), "back": Vector((0, 1, 0))}
for i, o in enumerate(meshes):
    o.color = (*PALETTE[i % len(PALETTE)], 1)
tiles = []
for vname, d in views.items():
    aim(d)
    tiles.append(render(os.path.join(out_dir, f"_tmp_{vname}.png")))
save_grid(tiles, 3, os.path.join(out_dir, f"{name}_overview.png"))

aim(views["front"])
tiles = []
for i, o in enumerate(meshes):
    for j, other in enumerate(meshes):
        other.color = (0.9, 0.2, 0.2, 1) if j == i else (0.35, 0.35, 0.38, 1)
    tiles.append(render(os.path.join(out_dir, f"_tmp_seg{i}.png")))
save_grid(tiles, 7, os.path.join(out_dir, f"{name}_segments.png"))
print("PREVIEW segment order:", ", ".join(o.name for o in meshes))

for f in os.listdir(out_dir):
    if f.startswith("_tmp_"):
        os.remove(os.path.join(out_dir, f))
