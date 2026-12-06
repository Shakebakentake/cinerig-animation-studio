"""Headless smoke test for blender_worker/compat.py.

    blender --background --factory-startup --python-exit-code 1 \
            --python tests/blender/smoke_compat.py -- <out_dir>

Exercises every wrapper once on the running Blender version and renders one
small EEVEE frame through the compositor chain. Exits non-zero on any failure.
"""
import math
import os
import sys
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))

import bpy  # noqa: E402

from blender_worker import compat  # noqa: E402

out_dir = Path(sys.argv[sys.argv.index("--") + 1]).resolve()
out_dir.mkdir(parents=True, exist_ok=True)
warnings = []
_emit = compat.emit
compat.emit = lambda event, **d: (warnings.append(d) if event == "warning" else None, _emit(event, **d))[1]

scene = compat.reset_scene()
engine = compat.configure_render(scene, {"engine": "EEVEE", "width": 320, "height": 180, "fps": 24,
                                         "samples": 8, "volumetrics": True})
assert "EEVEE" in engine, engine

# world + sky
world, bg, _out = compat.new_world("WORLD_test")
sky = compat.sky_texture(world.node_tree, 0.5, 1.0)
world.node_tree.links.new(sky.outputs[0], bg.inputs["Color"])
bg.inputs["Strength"].default_value = 0.4
scene.world = world

# geometry, material, light, camera
bpy.ops.mesh.primitive_cube_add(size=1, location=(0, 0, 0.5))
cube = bpy.context.object
mat, bsdf, _ = compat.new_material("M_test")
bsdf.inputs["Base Color"].default_value = (0.9, 0.3, 0.1, 1)
bsdf.inputs["Emission Color"].default_value = (1, 0.4, 0.1, 1)
bsdf.inputs["Emission Strength"].default_value = 4.0
cube.data.materials.append(mat)
coll = compat.collection(scene, "SET_test")
compat.move_to_collection([cube], coll)
assert cube.users_collection[0] is coll

light = bpy.data.objects.new("key", bpy.data.lights.new("key", "AREA"))
light.data.energy = 300
light.location = (2, -2, 3)
scene.collection.objects.link(light)
cam = bpy.data.objects.new("CAM_test", bpy.data.cameras.new("CAM_test"))
cam.location = (3, -3, 2)
cam.rotation_euler = (math.radians(68), 0, math.radians(45))
scene.collection.objects.link(cam)
scene.camera = cam

# animation: keyframes -> fcurves, interpolation, noise, NLA
cube.keyframe_insert("location", frame=1)
cube.location.x = 1
cube.keyframe_insert("location", frame=24)
curves = compat.fcurves_of(cube)
assert len(curves) == 3, curves
compat.set_interpolation(cube, "LINEAR")
assert all(k.interpolation == "LINEAR" for fc in curves for k in fc.keyframe_points)
compat.add_noise(curves[2], 0.05, 6.0, phase=1.0)
action = cube.animation_data.action
assert compat.action_range(action) == (1.0, 24.0), compat.action_range(action)
assert len(compat.action_fcurves(action)) == 3

other = bpy.data.objects.new("other", None)
scene.collection.objects.link(other)
compat.assign_action(other, action)
assert len(compat.fcurves_of(other)) == 3, "assign_action did not bind a slot"
cube.animation_data.action = None
track = cube.animation_data.nla_tracks.new()
strip = compat.nla_strip(cube, track, "move", 1, action)
scene.frame_set(24)
assert abs(cube.matrix_world.translation.x - 1.0) < 1e-4, "NLA strip is not driving the object"

# shape-key animation lives on the Key datablock
cube.shape_key_add(name="Basis")
key = cube.shape_key_add(name="smile")
key.value = 1.0
key.keyframe_insert("value", frame=1)
assert len(compat.fcurves_of(cube.data.shape_keys)) == 1

# look + compositor
compat.set_view(scene, "High Contrast", exposure=0.2, temperature=5200)
assert scene.view_settings.view_transform == "AgX", scene.view_settings.view_transform
assert "High Contrast" in scene.view_settings.look, scene.view_settings.look
comp = compat.Compositor(scene)
assert comp.ok
assert comp.bloom(0.6) and comp.vignette(0.35) and comp.grade((1.0, 0.98, 0.95), saturation=1.1)

# export / import round trip
glb = str(out_dir / "roundtrip.glb")
compat.export_glb(glb)
n = len(bpy.data.objects)
new = compat.import_asset(glb)
assert new, "glb import returned nothing"
for ob in new:
    bpy.data.objects.remove(ob, do_unlink=True)
blend = str(out_dir / "roundtrip.blend")
assert compat.save_blend(blend)
appended = compat.import_asset(blend)
assert any(o.type == "MESH" for o in appended)
for ob in appended:
    bpy.data.objects.remove(ob, do_unlink=True)
assert isinstance(compat.supports_splats(), bool)

# render
scene.frame_set(1)
png = str(out_dir / "smoke_compat.png")
t = time.time()
compat.render_still(scene, png)
assert os.path.getsize(png) > 1000, "render produced no image"
img = bpy.data.images.load(png)
px = list(img.pixels)
mean = sum(px[0::4]) / (len(px) / 4)
assert mean > 0.02, f"render is black (mean {mean})"

# cycles config must not crash either
compat.configure_render(scene, {"engine": "CYCLES", "width": 160, "height": 90, "fps": 24,
                                "samples": 4, "denoise": True, "motion_blur": True})
assert scene.render.engine == "CYCLES"

assert not warnings, f"compat emitted warnings: {warnings}"
print(f"SMOKE_COMPAT_OK blender={bpy.app.version_string} engine={engine} render_s={time.time() - t:.1f} "
      f"mean={mean:.3f} splats={compat.supports_splats()}")
