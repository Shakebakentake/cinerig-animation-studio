"""Headless smoke test for blender_worker/lighting.py.

    blender --background --factory-startup --python-exit-code 1 \
            --python tests/blender/smoke_lighting.py -- <out_dir>

Renders small stills of the demo plan with stand-in characters for a matrix of
(sky x lighting preset x colour look), plus fog, Cycles, HDRI, mesh-set and
Gaussian-splat cases, and checks names, exposure and the Noir look. The stills
stay in <out_dir> so a human can look at them.
"""
import copy
import math
import struct
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import harness  # noqa: E402  (puts the project root on sys.path)

import bpy  # noqa: E402
import numpy as np  # noqa: E402
from mathutils import Vector  # noqa: E402

from blender_worker import compat, lighting  # noqa: E402

SKIES = ["studio_soft", "day_clear", "golden_hour", "overcast", "night", "neon_city"]
RIGS = ["three_point_soft", "dramatic_rim", "noir_hard", "warm_key", "neon_split"]
LOOKS = ["AgX High Contrast", "Dark Fantasy", "Noir", "Warm Pixar-Style", "Cyberpunk Neon"]
FRAMED_M = {24: 4.2, 35: 2.8, 50: 1.6, 85: 0.65}  # height of the picture at the subject, per lens

out = harness.out_dir_arg()
warnings, problems = [], []
_emit = compat.emit
compat.emit = lambda event, **d: (warnings.append(d["message"]) if event == "warning" else None, _emit(event, **d))[1]

base = harness.load_dev_plan(out)
base["render"].update(width=640, height=360, samples=8)
base["sets"]["studio"].update(kind="builtin", asset=None)  # the demo set file is optional, see the end


def make_cameras(scene, plan, cast) -> dict:
    """CAM_<shot id>: static, on the -Y side, aimed at the target's head (set centre if none)."""
    cams = {}
    for shot in plan["shots"]:
        lens = shot["camera"]["lens_mm"]
        data = bpy.data.cameras.new(f"CAM_{shot['id']}")
        data.lens = lens
        cam = cams[shot["id"]] = bpy.data.objects.new(data.name, data)
        scene.collection.objects.link(cam)
        scene.frame_set(shot["still_frame"])
        target = cast.get(shot["camera"]["target"])
        aim = target["head"].matrix_world.translation.copy() if target else Vector((0, 0, 1.5))
        dist = FRAMED_M[lens] * lens / 20.25  # 36 x 20.25 mm sensor
        swing = math.radians(35 if shot["camera"]["move"] == "orbit_hero" else 0)
        cam.location = aim + Vector((math.sin(swing) * dist, -math.cos(swing) * dist, 0.1))
        cam.rotation_euler = (aim - cam.location).to_track_quat("-Z", "Y").to_euler()
    return cams


def build(plan):
    scene = compat.reset_scene()
    compat.configure_render(scene, plan["render"])
    scene.frame_start, scene.frame_end = plan["frame_start"], plan["frame_end"]
    for name, spec in plan["sets"].items():
        lighting.build_set(scene, name, spec, plan)
    cast = harness.fake_cast(scene, plan)
    lighting.build_shot_rigs(scene, plan, cast, make_cameras(scene, plan, cast))
    lighting.apply_look(scene, plan)
    return scene


def render(scene, plan, shot, name):
    """director.activate_shot in miniature (the director imports every worker module)."""
    for coll in bpy.data.collections:
        kind, _, rest = coll.name.partition("_")
        if kind in ("SET", "RIG"):
            coll.hide_render = coll.hide_viewport = rest != (shot["set"] if kind == "SET" else shot["id"])
    scene.world = bpy.data.worlds[f"WORLD_{shot['set']}"]
    scene.camera = bpy.data.objects[f"CAM_{shot['id']}"]
    lighting.on_shot_activated(scene, plan, shot)
    scene.frame_set(shot["still_frame"])
    path = out / f"{name}.png"
    compat.render_still(scene, str(path))
    img = bpy.data.images.load(str(path))
    px = np.empty(len(img.pixels), dtype=np.float32)
    img.pixels.foreach_get(px)
    bpy.data.images.remove(img)
    rgb = px.reshape(-1, 4)[:, :3]
    mean, clipped = float(rgb.mean()), float((rgb.min(axis=1) > 0.98).mean())
    chroma = float((rgb.max(axis=1) - rgb.min(axis=1)).mean())
    print(f"STILL {name}: mean {mean:.3f} clipped {clipped:.3f} chroma {chroma:.3f}", flush=True)
    if not 0.05 < mean < 0.75:
        problems.append(f"{name}: mean brightness {mean:.3f} (black or blown out)")
    if clipped > 0.05:
        problems.append(f"{name}: {clipped:.0%} of the picture is clipped to white")
    return mean, chroma


def variant(**set_changes):
    plan = copy.deepcopy(base)
    plan["sets"]["studio"].update(set_changes)
    return plan


# ---- names, structure, rig behaviour
plan = variant()
plan["shots"].append({**copy.deepcopy(plan["shots"][0]), "id": "s04_empty", "characters": [],
                      "camera": {**plan["shots"][0]["camera"], "target": None}})
scene = build(plan)
assert "SET_studio" in scene.collection.children and "WORLD_studio" in bpy.data.worlds
assert "SET_studio_fog" in bpy.data.collections["SET_studio"].objects, "fog_density 0.02 should add a fog volume"
power = {}
for shot in plan["shots"]:
    rig = bpy.data.collections[f"RIG_{shot['id']}"]
    assert rig.name in scene.collection.children
    lights = [o for o in rig.objects if o.type == "LIGHT"]
    assert len(lights) >= 3 and all(o.data.type == "AREA" for o in lights), [o.name for o in rig.objects]
    assert {f"RIG_{shot['id']}_{role}" for role in ("key", "fill", "rim")} <= {o.name for o in lights}
    power[shot["id"]] = bpy.data.objects[f"RIG_{shot['id']}_key"].data.energy
assert power["s02_closeup"] < power["s01_wide"], f"key power must grow with the framing distance: {power}"
pivot = bpy.data.objects["RIG_s01_wide_pivot"]
scene.frame_set(1)
x_start = pivot.matrix_world.translation.x
scene.frame_set(96)
assert abs(x_start + 2.2) < 0.05 and abs(pivot.matrix_world.translation.x) < 0.05, "the rig must follow the walk"
key, rim = bpy.data.objects["RIG_s02_closeup_key"], bpy.data.objects["RIG_s02_closeup_rim"]
head = bpy.data.objects["RIG_s02_closeup_pivot"].matrix_world.translation
assert key.matrix_world.translation.y < head.y < rim.matrix_world.translation.y, "key in front, rim behind"
aim = key.matrix_world.to_quaternion() @ Vector((0, 0, -1))
assert aim.angle(head - key.matrix_world.translation) < 0.02, "the key must point at the subject"
assert bpy.data.objects["RIG_s04_empty_pivot"].location.z == 1.5, "no characters: light the set centre"
plan["render"]["volumetrics"] = False
build(plan)
assert "SET_studio_fog" not in bpy.data.objects, "no fog volume without render.volumetrics"

# ---- the look matrix: every pair of (sky, rig), (sky, look), (rig, look) is rendered once
for i, sky in enumerate(SKIES):
    for j, rig in enumerate(RIGS):
        look = LOOKS[(i + j) % len(LOOKS)]
        plan = variant(sky=sky, lighting=rig)
        plan["color_look"] = look
        shot = plan["shots"][(i + 2 * j) % 3]
        # first words only: the stills must fit Windows' 260-character paths from a deep project folder
        name = "-".join(s.replace("_", " ").split()[0].lower() for s in (sky, rig, look, shot["id"]))
        _, chroma = render(build(plan), plan, shot, name)
        if look == "Noir" and chroma > 0.02:
            problems.append(f"{sky}/{rig}: Noir is not greyscale (chroma {chroma:.3f})")

# ---- thick fog, and the same rig in Cycles
plan = variant(fog_density=0.2, lighting="dramatic_rim")
plan["color_look"] = "AgX High Contrast"
render(build(plan), plan, plan["shots"][0], "fog_thick")
plan = variant()
plan["color_look"] = "AgX High Contrast"
eevee, _ = render(build(plan), plan, plan["shots"][1], "engine_eevee")
plan["render"].update(engine="CYCLES", samples=24)
cycles, _ = render(build(plan), plan, plan["shots"][1], "engine_cycles")
if not 0.6 < cycles / eevee < 1.6:
    problems.append(f"Cycles and EEVEE expose differently (mean {cycles:.3f} vs {eevee:.3f})")

# ---- HDRI overrides the sky; a missing one falls back to the sky preset
hdri = bpy.data.images.new("hdri", 16, 8, float_buffer=True)
hdri.pixels.foreach_set(np.tile(np.array([0.9, 0.5, 0.2, 1.0], dtype=np.float32), 16 * 8))
hdri.file_format = "OPEN_EXR"
hdri.filepath_raw = str(out / "tiny_hdri.exr")
hdri.save()
plan = variant(hdri=str(out / "tiny_hdri.exr"))
build(plan)
assert any(n.type == "TEX_ENVIRONMENT" and n.image for n in bpy.data.worlds["WORLD_studio"].node_tree.nodes)
warnings.clear()
build(variant(hdri=str(out / "missing.exr")))
assert any("HDRI" in w for w in warnings), warnings
assert not any(n.type == "TEX_ENVIRONMENT" for n in bpy.data.worlds["WORLD_studio"].node_tree.nodes)

# ---- mesh set: cameras are dropped, lights kept, rig lamps stay under its ceiling;
#      a missing file is a clear error
compat.reset_scene()
bpy.ops.mesh.primitive_plane_add(size=30)
bpy.ops.mesh.primitive_plane_add(size=30, location=(0, 0, 2.6))  # ceiling
for kind, data in (("cam", bpy.data.cameras.new("set_cam")), ("lamp", bpy.data.lights.new("set_lamp", "POINT"))):
    ob = bpy.data.objects.new(f"set_{kind}", data)
    ob.location = (0, 2, 3)
    bpy.context.scene.collection.objects.link(ob)
bpy.ops.wm.save_as_mainfile(filepath=str(out / "tiny_set.blend"))
plan = variant(kind="mesh", asset=str(out / "tiny_set.blend"))
scene = build(plan)
kinds = sorted(o.type for o in bpy.data.collections["SET_studio"].objects if not o.name.endswith("_fog"))
assert kinds == ["LIGHT", "MESH", "MESH"], kinds
lamps = [o for o in bpy.data.objects if o.name.startswith("RIG_") and o.type == "LIGHT"]
scene.frame_set(plan["shots"][0]["still_frame"])
assert all(o.matrix_world.translation.z < 2.6 for o in lamps), "a rig lamp ended up above the set's ceiling"
render(scene, plan, plan["shots"][2], "mesh_set")
try:
    build(variant(kind="mesh", asset=str(out / "missing_set.blend")))
    raise AssertionError("a missing set file must stop the build")
except RuntimeError as ex:
    assert "missing_set.blend" in str(ex) and "studio" in str(ex), ex

# ---- Gaussian splat set (.ply, 3DGS layout) and the fallback for a file that is not one
rnd = np.random.default_rng(7)
n = 600
angle, dist = rnd.uniform(0, 2 * math.pi, n), rnd.uniform(1.5, 6.0, n)
rows = np.zeros((n, 17), dtype="<f4")  # x y z, nx ny nz, f_dc_0..2, opacity, scale_0..2, rot_0..3
rows[:, 0], rows[:, 1], rows[:, 2] = dist * np.cos(angle), dist * np.sin(angle), rnd.uniform(0, 3, n)
rows[:, 6:9] = np.stack([np.sin(angle), np.sin(angle + 2.1), np.sin(angle + 4.2)], axis=1) * 1.7
rows[:, 9] = 4.0
rows[:, 10:13] = np.log(rnd.uniform(0.08, 0.3, (n, 3)))
rows[:, 13] = 1.0
names = "x y z nx ny nz f_dc_0 f_dc_1 f_dc_2 opacity scale_0 scale_1 scale_2 rot_0 rot_1 rot_2 rot_3".split()
header = f"ply\nformat binary_little_endian 1.0\nelement vertex {n}\n" + \
    "".join(f"property float {p}\n" for p in names) + "end_header\n"
(out / "tiny_splat.ply").write_bytes(header.encode("ascii") + rows.tobytes())
plan = variant(kind="splat", asset=str(out / "tiny_splat.ply"), fog_density=0.0)
plan["color_look"] = "AgX High Contrast"
warnings.clear()
scene = build(plan)
splats = [o for o in bpy.data.collections["SET_studio"].objects if o.type == "POINTCLOUD"]
if splats and not warnings:
    _, chroma = render(scene, plan, plan["shots"][0], "splat_set")
    assert chroma > 0.05, "the splat set did not show up in the EEVEE render"
    print("SPLAT: imported as", splats[0].data.type, "point cloud and rendered in EEVEE")
else:
    print("SPLAT: not renderable in this Blender:", warnings)
    assert "SET_studio_studio" in bpy.data.objects, "a failed splat must fall back to the built-in studio"
(out / "not_a_splat.ply").write_bytes(struct.pack("<8f", *range(8)))
warnings.clear()
build(variant(kind="splat", asset=str(out / "not_a_splat.ply")))
assert warnings and "SET_studio_studio" in bpy.data.objects, "a broken splat must warn and use the built-in studio"

# ---- the real demo set, once scripts/create_demo_assets.py has made it
demo = harness.ROOT / "assets" / "sets" / "demo_studio.blend"
if demo.is_file():
    plan = variant(kind="mesh", asset=str(demo))
    scene = build(plan)
    for shot in plan["shots"]:
        render(scene, plan, shot, f"demo_set-{shot['id'][:3]}")
else:
    print("NOTE: assets/sets/demo_studio.blend does not exist yet; demo set not rendered")

assert not problems, "\n".join(problems)
print("SMOKE_LIGHTING_OK")
