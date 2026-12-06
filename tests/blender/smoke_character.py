"""Headless smoke test for blender_worker/animator.py + life_layer.py.

    blender --background --factory-startup --python-exit-code 1 \
            --python tests/blender/smoke_character.py -- <out_dir>

Builds the demo film's cast (real demo assets) several times - .blend, .glb, a
Mixamo-style hierarchy with namespaced bones + a clip file, jaw-bone lip-sync,
a stand-in Audio2Face action, a camera to look at - and checks scale, floor
contact, travel, NLA crossfades / cuts, the COMBINE overlay, lip-sync, blinks,
emotion and determinism. Small stills stay in <out_dir> for a human to look at.
"""
import copy
import hashlib
import math
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import harness  # noqa: E402  (puts the project root on sys.path)

import bpy  # noqa: E402
from mathutils import Matrix, Quaternion, Vector  # noqa: E402

from blender_worker import animator, compat, life_layer  # noqa: E402
from core import rig_map  # noqa: E402

out = harness.out_dir_arg()
warnings = []
_emit = compat.emit
compat.emit = lambda event, **d: (warnings.append(d["message"]) if event == "warning" else None, _emit(event, **d))[1]

base = harness.load_dev_plan(out)
base["render"].update(width=640, height=360, samples=8)
S1, S2, S3 = base["shots"]
assert (S1["frame_start"], S1["frame_end"], S2["frame_end"], S3["frame_end"]) == (1, 96, 192, 288), "demo plan changed"
CUES = S2["dialogue"]["visemes"]
OPEN = next(c["frame"] for c in CUES if c["viseme"] == "D")  # widest mouth shape


def build(plan, make_cameras=None):
    scene = compat.reset_scene()
    compat.configure_render(scene, plan["render"])
    scene.frame_start, scene.frame_end = plan["frame_start"], plan["frame_end"]
    cameras = make_cameras(scene) if make_cameras else {}
    cast = animator.stage_cast(scene, plan)
    animator.animate_cast(scene, plan, cast)
    animator.bake_lipsync(scene, plan, cast)
    life_layer.apply(scene, plan, cast, cameras)
    return scene, cast


def digest() -> str:
    """Hash of every keyframe, NLA strip, constraint and driver in the file."""
    h = hashlib.sha1()
    for a in sorted(bpy.data.actions, key=lambda a: a.name):
        for fc in sorted(compat.action_fcurves(a), key=lambda fc: (fc.data_path, fc.array_index)):
            h.update(f"{a.name}|{fc.data_path}|{fc.array_index}".encode())
            for kp in fc.keyframe_points:
                h.update(f"{kp.co.x:.4f},{kp.co.y:.6f},{kp.interpolation};".encode())
    for ob in sorted(bpy.data.objects, key=lambda o: o.name):
        h.update(f"{ob.name}|{[round(v, 6) for row in ob.matrix_basis for v in row]}".encode())
        ad = ob.animation_data
        for track in ad.nla_tracks if ad else []:
            for s in track.strips:
                h.update(f"{track.name}|{s.name}|{s.action.name}|{s.frame_start}|{s.frame_end}|{s.repeat:.5f}|"
                         f"{s.blend_in}".encode())
        for fc in ad.drivers if ad else []:
            h.update(f"{fc.data_path}|{fc.driver.expression}".encode())
        for con in ob.constraints:
            h.update(f"{con.type}|{con.target and con.target.name}".encode())
    return h.hexdigest()


def bone(h, name):
    """Pose bone by its demo name, whatever namespace the rig variant uses."""
    return next(pb for pb in h["armature"].pose.bones if rig_map.norm(pb.name) == rig_map.norm(name))


def evaluated(scene, ob, frame):
    scene.frame_set(frame)
    return ob.evaluated_get(bpy.context.evaluated_depsgraph_get())


def rot(scene, h, name, frame) -> Quaternion:
    """Animated local rotation (clips + overlay, before constraints)."""
    return evaluated(scene, h["armature"], frame).pose.bones[bone(h, name).name].rotation_quaternion.copy()


def angle(a: Quaternion, b: Quaternion) -> float:
    return a.rotation_difference(b).angle


def curve(id_block, path, index=0):
    return next((fc for fc in compat.fcurves_of(id_block) if fc.data_path == path and fc.array_index == index), None)


def key_curve(h, name):
    key = next(k for k in animator.shape_keys(h) if name in k.key_blocks)
    return curve(key, f'key_blocks["{name}"].value')


def check(plan, scene, cast, label, lipsync=True):
    h = cast["hero"]
    root, arm, spec, fps = h["root"], h["armature"], h["spec"], plan["fps"]
    assert {"name", "spec", "root", "armature", "meshes", "head", "height"} <= set(h), label
    assert root.name == "CAST_hero_root" and h["head"].name == "CAST_hero_head"
    assert all(o.users_collection[0].name == "CAST_hero" for o in (root, arm, h["head"], *h["meshes"]))
    assert not any(o.type in ("CAMERA", "LIGHT") for o in bpy.data.collections["CAST_hero"].objects)

    # --- scale + floor contact (rest pose), wherever the root is
    scene.frame_set(1)
    arm.data.pose_position = "REST"
    bpy.context.view_layer.update()
    lo, hi = animator._bounds(h["meshes"])
    arm.data.pose_position = "POSE"
    centre = (lo + hi) / 2 - root.matrix_world.translation
    assert abs((hi.z - lo.z) - 1.7) < 0.017, f"{label}: height {hi.z - lo.z:.4f}"
    assert abs(lo.z) < 0.01 and Vector(centre[:2]).length < 0.01, f"{label}: floor {lo.z:.4f}, centre {centre[:2]}"
    head_z = evaluated(scene, h["head"], 1).matrix_world.translation.z
    assert 1.3 < head_z < 1.62, f"{label}: head empty at {head_z:.3f}"

    # --- travel in s01_wide, heading along the path, hard cut to shot 2
    def at(frame):
        m = evaluated(scene, root, frame).matrix_world
        return m.translation.copy(), m.to_euler().z
    (p0, yaw0), (pm, _), (p1, _), (_, yaw2) = at(1), at(49), at(96), at(97)
    assert (p0 - Vector((-2.2, 0.8, 0))).length < 1e-4 and p1.length < 1e-4, f"{label}: travel {p0} -> {p1}"
    assert (pm - p0.lerp(p1, 48 / 95)).length < 1e-4, f"{label}: travel is not linear"
    assert abs(yaw0 - math.atan2(2.2, 0.8)) < 1e-4 and abs(yaw2) < 1e-4, f"{label}: heading {yaw0}, {yaw2}"

    # --- NLA: the walk loops (24 f) for 72 f, fades into idle over 8 f, hard cuts between shots.
    # Reference poses come from other windows of the same clips (idle = 48 f loop, talk = 72 f).
    arm_bone = "UpperArm.L"
    walk, idle, mix = rot(scene, h, arm_bone, 53), rot(scene, h, arm_bone, 281), rot(scene, h, arm_bone, 77)
    a, b, c = angle(mix, walk), angle(mix, idle), angle(walk, idle)
    assert angle(rot(scene, h, arm_bone, 30), rot(scene, h, arm_bone, 90)) > 0.05, f"{label}: walk == idle"
    assert c > 0.05 and a > 0.1 * c and b > 0.1 * c and a + b < 1.2 * c, f"{label}: crossfade {a:.3f} {b:.3f} {c:.3f}"
    assert angle(rot(scene, h, arm_bone, 81), rot(scene, h, arm_bone, 285)) < 1e-3, f"{label}: fade not finished"
    assert angle(rot(scene, h, arm_bone, 96), rot(scene, h, arm_bone, 252)) < 1e-3, f"{label}: idle wrong before cut"
    assert angle(rot(scene, h, arm_bone, 97), rot(scene, h, arm_bone, 169)) < 1e-3, f"{label}: clip leaks over the cut"

    # --- overlay: COMBINE really layers on the NLA result (smug chin-up on the fighting head)
    frame, ad, pb = 215, arm.animation_data, bone(h, "Head")
    assert ad.action.name == "CAST_hero_overlay" and ad.action_blend_type == "COMBINE"
    full = rot(scene, h, "Head", frame)
    ad.action_influence = 0.0
    clip = rot(scene, h, "Head", frame)
    ad.action_influence = 1.0
    delta = Quaternion([curve(arm, pb.path_from_id("rotation_quaternion"), i).evaluate(frame) for i in range(4)])
    err = angle(full, clip @ delta)
    assert delta.angle > 0.05 and angle(full, clip) > 0.05, f"{label}: no overlay delta on the head"
    assert err < 2e-3, f"{label}: overlay is not clip x delta (off by {err:.4f} rad)"
    scales = [kp.co.y for kp in curve(arm, bone(h, "Chest").path_from_id("scale"), 0).keyframe_points]
    assert min(scales) == 1.0 and abs(max(scales) - 1.015) < 1e-6, f"{label}: breathing {scales[:4]}"
    peak = next(kp.co.x for kp in curve(arm, bone(h, "Chest").path_from_id("scale"), 0).keyframe_points
                if kp.co.y > 1.01 and kp.co.x > 1)
    chest = evaluated(scene, arm, int(peak)).pose.bones[bone(h, "Chest").name]
    assert abs(chest.scale.x - 1.015) < 1e-4 and abs(chest.scale.y - 1.0) < 1e-4, f"{label}: chest {chest.scale[:]}"

    # --- lip-sync
    poses = spec["face"]["viseme_poses"]
    if lipsync and spec["lipsync"]["mode"] == "shape_keys":
        for name in sorted({k for p in poses.values() for k in p}):
            fc = key_curve(h, name)
            for i, cue in enumerate(CUES):
                want = poses.get(cue["viseme"], {}).get(name, 0.0)
                assert abs(fc.evaluate(cue["frame"]) - want) < 1e-6, f"{label}: {name} at cue {cue}"
                if i + 1 < len(CUES) and CUES[i + 1]["frame"] - cue["frame"] >= 3:  # held, not drifting
                    assert abs(fc.evaluate(cue["frame"] + 1) - want) < 1e-6, f"{label}: {name} not held after {cue}"
            assert max(abs(fc.evaluate(f)) for f in (1, 96, 97, CUES[0]["frame"], CUES[-1]["frame"], 192, 193)) < 1e-6
        face = next(m for m in h["meshes"] if m.data.shape_keys)
        assert abs(evaluated(scene, face, OPEN).data.shape_keys.key_blocks["viseme_D"].value - 1.0) < 1e-6
    elif lipsync:
        jaw = bone(h, "Jaw")
        axes = animator.rest_axes(h, jaw.name)
        opened = axes @ (rot(scene, h, "Jaw", OPEN) @ Vector((0, 1, 0)))
        closed = axes @ (rot(scene, h, "Jaw", CUES[0]["frame"]) @ Vector((0, 1, 0)))
        drop = math.degrees(opened.angle(closed))
        assert opened.z < closed.z - 0.1 and abs(drop - spec["lipsync"]["jaw_max_deg"]) < 0.5, \
            f"{label}: jaw {closed[:]} -> {opened[:]} ({drop:.1f} deg)"
        assert key_curve(h, "viseme_D") is None, f"{label}: shape keys animated in jaw mode"

    # --- blinks: there, plausibly spaced, never across a cut
    blink = key_curve(h, "Blink")
    kps = [(kp.co.x, kp.co.y) for kp in blink.keyframe_points]
    closes = [f for (f, v), (_, before) in zip(kps[1:], kps) if v == 1.0 and before == 0.0]
    gaps = [(b - a) / fps for a, b in zip(closes, closes[1:])]
    assert len(closes) >= 2 and all(g < 0.6 or 2.4 < g < 10.5 for g in gaps), f"{label}: blinks at {closes}"
    assert all(blink.evaluate(f) == 0.0 for f in (1, 96, 97, 192, 193, 288)), f"{label}: blink over a cut"

    # --- emotion: eased in, alive, CONSTANT over the cut, lip-sync keys untouched
    smile = key_curve(h, "smile")
    assert abs(smile.evaluate(97) - 0.6 * 0.85) < 1e-6 and abs(smile.evaluate(150) - 0.85) < 0.06, f"{label}: smile"
    assert smile.evaluate(96) == 0.0 and abs(smile.evaluate(250) - 0.5) < 0.04, f"{label}: smile over the cuts"
    assert len({round(kp.co.y, 4) for kp in smile.keyframe_points if 110 < kp.co.x < 192}) > 1, f"{label}: no drift"
    return closes


# ------------------------------------------------------------------ plan variants
def variant(**cast_changes):
    plan = copy.deepcopy(base)
    for key, value in cast_changes.items():
        plan["cast"]["hero"][key] = value
    return plan


def make_mixamo_like() -> Path:
    """The demo hero re-saved the way Mixamo FBX files arrive: armature object scaled 0.01
    and rotated 90 degrees, bones named 'mixamorig:<Bone>'. Its embedded clips keep the
    plain bone names, so they only play through the name-based retarget."""
    compat.reset_scene()
    known = set(bpy.data.actions)
    objects = compat.import_asset(base["cast"]["hero"]["asset"])
    arm = next(o for o in objects if o.type == "ARMATURE")
    m = Matrix.Rotation(math.radians(-90), 4, "X") @ Matrix.Scale(100, 4)
    arm.data.transform(m)
    for ob in objects:
        if ob.type == "MESH":
            ob.data.transform(m, shape_keys=True)
    arm.matrix_world = m.inverted()
    for b in arm.data.bones:
        b.name = "mixamorig:" + b.name
    path = out / "mixamo_like.blend"
    bpy.data.libraries.write(str(path), set(objects) | {a for a in bpy.data.actions if a not in known},
                             fake_user=True)
    return path


def make_a2f() -> Path:
    """Stand-in for an Audio2Face export: an action opening viseme_D at its 6th frame."""
    compat.reset_scene()
    mesh = bpy.data.meshes.new("a2f")
    mesh.from_pydata([(0, 0, 0)], [], [])
    ob = bpy.data.objects.new("a2f", mesh)
    ob.shape_key_add(name="Basis")
    kb = ob.shape_key_add(name="viseme_D")
    for frame, value in ((1, 0.0), (6, 1.0), (11, 0.0)):
        kb.value = value
        kb.keyframe_insert("value", frame=frame)
    path = out / "a2f_standin.blend"
    bpy.data.libraries.write(str(path), {mesh.shape_keys.animation_data.action}, fake_user=True)
    return path


# ------------------------------------------------------------------ stills
def shoot(scene, cast, frame, name, distance, yaw_deg=0.0, lens=50, wide=False):
    """A plain camera in front of the hero (swung by yaw), a sun, a fill and a floor."""
    if "smoke_floor" not in bpy.data.objects:
        bpy.ops.mesh.primitive_plane_add(size=14)
        bpy.context.object.name = "smoke_floor"
        mat, bsdf, _ = compat.new_material("smoke_floor")
        bsdf.inputs["Base Color"].default_value = (0.32, 0.33, 0.36, 1)
        bpy.context.object.data.materials.append(mat)
        for kind, energy, euler in (("SUN", 3.0, (0.9, 0.1, 0.6)), ("SUN", 1.0, (1.1, 0.0, -1.2))):
            light = bpy.data.objects.new(f"smoke_{kind}", bpy.data.lights.new(f"smoke_{kind}", kind))
            light.data.energy, light.rotation_euler = energy, euler
            scene.collection.objects.link(light)
        world, bg, _ = compat.new_world("smoke_world")
        bg.inputs["Color"].default_value, bg.inputs["Strength"].default_value = (0.55, 0.6, 0.7, 1), 0.6
        scene.world = world
        cam = bpy.data.objects.new("smoke_cam", bpy.data.cameras.new("smoke_cam"))
        scene.collection.objects.link(cam)
        compat.set_view(scene)
    cam = scene.camera = bpy.data.objects["smoke_cam"]
    cam.data.lens = lens
    scene.frame_set(frame)
    h = cast["hero"]
    root = h["root"].matrix_world
    aim = root.translation + Vector((0, 0, 0.9)) if wide else h["head"].matrix_world.translation.copy()
    front = root.to_3x3() @ (Matrix.Rotation(math.radians(yaw_deg), 3, "Z") @ animator.FORWARD)
    cam.location = aim + front * distance + Vector((0, 0, 0.05 * distance))
    cam.rotation_euler = (aim - cam.location).to_track_quat("-Z", "Y").to_euler()
    compat.render_still(scene, out / f"{name}.png")
    assert 0.05 < harness.image_mean(out / f"{name}.png") < 0.95, f"{name}.png is blank"


def open_frame(cast) -> int:
    """A wide-open mouth cue that no blink happens to cover (nicer to look at)."""
    blink = key_curve(cast["hero"], "Blink")
    return next(c["frame"] for c in CUES if c["viseme"] == "D" and blink.evaluate(c["frame"]) == 0.0)


# ------------------------------------------------------------------ run
scene, cast = build(base)
first = digest()
blinks = check(base, scene, cast, "blend")
shoot(scene, cast, 40, "walk_mid_stride", 4.2, yaw_deg=-55, lens=35, wide=True)
shoot(scene, cast, 77, "crossfade_walk_to_idle", 4.2, yaw_deg=-25, lens=35, wide=True)
shoot(scene, cast, open_frame(cast), "closeup_mouth_open", 1.5, yaw_deg=18)
shoot(scene, cast, 205, "fight_slash", 4.2, yaw_deg=25, lens=35, wide=True)
scene, cast = build(base)
assert digest() == first, "two fresh builds differ: the scene is not deterministic"

plan = variant(lipsync={**base["cast"]["hero"]["lipsync"], "mode": "jaw_bone"})
scene, cast = build(plan)
check(plan, scene, cast, "jaw_bone")
shoot(scene, cast, open_frame(cast), "closeup_jaw_bone_open", 1.5, yaw_deg=18)

glb = Path(base["cast"]["hero"]["asset"]).with_suffix(".glb")
plan = variant(asset=str(glb))
scene, cast = build(plan)
check(plan, scene, cast, "glb")
shoot(scene, cast, open_frame(cast), "closeup_glb_mouth_open", 1.5, yaw_deg=-18)

mixamo = make_mixamo_like()
bones = ["mixamorig:" + b for b in ("Hips", "Spine", "Chest", "Neck", "Head", "Jaw", "Eye.L", "Eye.R")]
actions = {**base["cast"]["hero"]["actions"], "walk": {"name": "walk", "file": str(glb)}}  # walk from a clip file
plan = variant(asset=str(mixamo), actions=actions, rig={"type": "mixamo", "landmarks": rig_map.landmarks(bones)})
scene, cast = build(plan)
arm = cast["hero"]["armature"]
assert abs(arm.scale.x - 0.01) < 1e-6 and abs(arm.rotation_euler.x - math.radians(90)) < 1e-4, "hierarchy flattened"
assert cast["hero"]["actions"]["walk"].name != "walk" and all(cast["hero"]["actions"].values()), "retarget failed"
check(plan, scene, cast, "mixamo-like")
shoot(scene, cast, 40, "walk_mixamo_like", 4.2, yaw_deg=-55, lens=35, wide=True)

plan = copy.deepcopy(base)
plan["shots"][1]["dialogue"]["a2f_action"] = str(make_a2f())
scene, cast = build(plan)
start = S2["dialogue"]["audio_start_frame"]
fc = animator.key_curves(cast["hero"], ["viseme_D"])["viseme_D"][0]
assert fc.evaluate(start + 5) == 1.0 and fc.evaluate(start - 1) == 0.0 and fc.evaluate(start + 11) == 0.0, "a2f"
assert len(fc.keyframe_points) == 5 and "viseme_B" not in cast["hero"]["lip_keys"], "a2f did not replace the cues"
check(plan, scene, cast, "a2f", lipsync=False)


def camera_for_s02(scene):
    cam = bpy.data.objects.new("CAM_s02_closeup", bpy.data.cameras.new("CAM_s02_closeup"))
    scene.collection.objects.link(cam)
    cam.location = (1.1, -1.9, 1.5)  # ~30 degrees to the hero's left
    return {"s02_closeup": cam}


def gaze(scene, cast, frame):
    """(look-at strength on the head, world-space face direction of the head, of an eye)"""
    h = cast["hero"]
    arm = evaluated(scene, h["armature"], frame)
    out_ = [arm.pose.bones[bone(h, "Head").name].constraints["CineRig look-at"].influence]
    for name in ("Head", "Eye.L"):
        pb = arm.pose.bones[bone(h, name).name]
        rest = (arm.matrix_world @ pb.bone.matrix_local).to_3x3().inverted() @ animator.FORWARD
        out_.append(((arm.matrix_world @ pb.matrix).to_3x3() @ rest).normalized())
    return out_


scene, cast = build(base, camera_for_s02)
cam, to_cam = bpy.data.objects["CAM_s02_closeup"], Vector((1.1, -1.9, 0)).normalized()
strength, head_dir, eye_dir = gaze(scene, cast, 150)
assert abs(strength - 0.35) < 1e-3, f"look-at strength {strength}"
assert 0.08 < head_dir.x < to_cam.x * 0.7 and eye_dir.x > head_dir.x + 0.1, f"look-at: head {head_dir[:]} eye {eye_dir[:]}"
shoot(scene, cast, 150, "look_at_camera", 1.5, yaw_deg=30)
assert gaze(scene, cast, 40)[0] < 1e-4, "looking at something in a shot without dialogue"
cam.location = (0.4, 3.0, 1.5)  # behind the hero: no broken neck
strength, behind, _ = gaze(scene, cast, 150)
assert strength < 1e-4 and abs(behind.x) < 0.2, f"look-at not faded behind: {strength} {behind[:]}"

# a clip that could not be resolved (None): the walk fades out to the rest pose
plan = variant(actions={**base["cast"]["hero"]["actions"], "idle": None})
scene, cast = build(plan)
identity = Quaternion()
fading, rest = rot(scene, cast["hero"], "UpperArm.L", 77), rot(scene, cast["hero"], "UpperArm.L", 90)
assert angle(rest, identity) < 1e-4 and angle(fading, identity) > 0.01, f"rest pose: {fading} -> {rest}"
assert angle(rot(scene, cast["hero"], "UpperArm.L", 240), identity) < 1e-4, "rest pose in shot 3"

# a clip made for another skeleton is refused with a warning, not played wrong
alien = cast["hero"]["actions"]["walk"].copy()
for fc in compat.action_fcurves(alien):
    fc.data_path = fc.data_path.replace('pose.bones["', 'pose.bones["Bip01 ')
assert animator._fit_action(alien, cast["hero"]["armature"], "hero") is None
assert "different skeleton" in warnings.pop(), "no warning for a foreign clip"

# two characters from the SAME file, facing each other: listener <-> speaker look-at
plan = copy.deepcopy(base)
plan["cast"]["buddy"] = {**copy.deepcopy(base["cast"]["hero"]), "height_m": 1.2}
plan["shots"][1]["characters"].append({
    "name": "buddy", "start": [0.9, -1.1], "end": [0.9, -1.1], "facing_deg": -90.0, "emotion": "shocked",
    "clips": [{"action": "idle", "frame_start": 97, "frame_end": 192, "blend_frames": 0}]})
scene, cast = build(plan)
hero, buddy = cast["hero"], cast["buddy"]
assert buddy["armature"] is not hero["armature"] and buddy["actions"]["idle"] is not None
assert abs(evaluated(scene, buddy["head"], 150).matrix_world.translation.z / hero["head_rest"].z - 1.2 / 1.7) < 0.03
strength, head_dir, _ = gaze(scene, cast, 150)
assert abs(strength - 0.35) < 1e-3 and head_dir.x > 0.08, f"speaker does not look at the listener: {head_dir[:]}"
listener = evaluated(scene, buddy["armature"], 150).pose.bones["Head"]
facing = ((listener.id_data.matrix_world @ listener.matrix).to_3x3() @ Vector((0, 0, 1))).normalized()
assert listener.constraints["CineRig look-at"].influence > 0.3 and facing.x < -0.9, f"listener faces {facing[:]}"
assert key_curve(buddy, "viseme_D") is None and key_curve(buddy, "eyeWide").evaluate(150) > 0.9
assert [kp.co.x for kp in key_curve(buddy, "Blink").keyframe_points] !=        [kp.co.x for kp in key_curve(hero, "Blink").keyframe_points], "everyone blinks in sync"
shoot(scene, cast, 150, "two_shot_look_at", 3.2, yaw_deg=-35, lens=35, wide=True)

stand_ins = harness.fake_cast(compat.reset_scene(), base)  # rigs without bones / keys are skipped quietly
life_layer.apply(bpy.context.scene, base, stand_ins, {})

for emotion in rig_map.EMOTIONS:
    plan = copy.deepcopy(base)
    for shot in plan["shots"]:
        shot["characters"][0]["emotion"] = emotion
    scene, cast = build(plan)
    shoot(scene, cast, 186, f"emotion_{emotion}", 1.5, yaw_deg=18)

assert not warnings, f"unexpected warnings: {warnings}"
print(f"blink closes at frames {blinks}; digest {first}")
print("SMOKE_CHARACTER_OK")
