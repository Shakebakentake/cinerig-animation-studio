"""Headless smoke test for blender_worker/camera_rig.py and renderer.py.

    blender --background --factory-startup --python-exit-code 1 \
            --python tests/blender/smoke_camera_render.py -- <out_dir>

1. Every camera move, in 16:9 and 9:16, on the demo blocking with stand-in
   characters: the target stays in frame, the camera stays legal, markers and
   depth of field are wired, and each move does what its name says.
2. The frame renderer resumes, skips, re-renders stale shots and never leaves
   a temporary file behind.
"""
import copy
import math
import os
import shutil
import statistics
import sys
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import harness  # noqa: E402  (puts the project root on sys.path)

import bpy  # noqa: E402
from bpy_extras.object_utils import world_to_camera_view  # noqa: E402
from mathutils import Vector  # noqa: E402

from blender_worker import camera_rig, compat, renderer  # noqa: E402

# core.plan.LENS_BY_MOVE (core.plan needs pydantic, which Blender's Python lacks)
LENS = {"wide_establish": 24, "over_shoulder": 50, "closeup_85mm": 85,
        "slow_dolly_in": 35, "orbit_hero": 35, "handheld_tension": 35}
MARGIN = 0.08  # of the frame, on every side

out = harness.out_dir_arg()
events = []
_emit = compat.emit
compat.emit = lambda event, **d: (events.append({"event": event, **d}), _emit(event, **d))[1]
base_plan = harness.load_dev_plan(out)
t0 = time.time()


def stage(move, portrait=False, tweak=None):
    """Fresh scene: the dev plan with `move` on every shot, stand-in cast, cameras."""
    plan = copy.deepcopy(base_plan)
    plan["render"].update(width=180 if portrait else 320, height=320 if portrait else 180, samples=4)
    for shot in plan["shots"]:
        shot["camera"].update(move=move, lens_mm=LENS[move], handheld=False)
    if tweak:
        tweak(plan)
    scene = compat.reset_scene()
    compat.configure_render(scene, plan["render"])
    scene.frame_start, scene.frame_end = plan["frame_start"], plan["frame_end"]
    cast = harness.fake_cast(scene, plan)
    return plan, scene, cast, camera_rig.build_cameras(scene, plan, cast)


def add_friend(plan):
    plan["cast"]["friend"] = dict(plan["cast"]["hero"], height_m=1.6)
    for shot, spot in zip(plan["shots"], ([1.5, -0.6], [1.3, 0.2], [-1.2, -0.4])):
        shot["characters"].append({"name": "friend", "start": spot, "end": spot, "facing_deg": 90.0})


def face_backdrop(plan):
    for shot in plan["shots"]:
        shot["characters"][0]["facing_deg"] = 180.0


def empty_stage(plan):
    for shot in plan["shots"]:
        shot["characters"], shot["camera"]["target"] = [], None


def subtle_handheld(plan):
    for shot in plan["shots"]:
        shot["camera"]["handheld"] = True


def at(scene, frame):
    scene.frame_set(frame)
    bpy.context.view_layer.update()


def view(scene, cam, point):
    return world_to_camera_view(scene, cam, point)


def flat_angle(a, b):
    """Angle between two vectors seen from above, degrees."""
    return math.degrees(a.to_2d().angle(b.to_2d()))


def check(label, plan, scene, cast, cameras):
    """Contract checks for every shot; returns {shot id: [head screen (x, y) per frame]}."""
    assert list(cameras) == [s["id"] for s in plan["shots"]], label
    coll = bpy.data.collections["CAMERAS"]
    tracks = {}
    for shot in plan["shots"]:
        sid, spec = shot["id"], shot["camera"]
        where = f"{label} {sid}"
        cam, data = cameras[sid], cameras[sid].data
        assert cam.name == f"CAM_{sid}" and cam.type == "CAMERA", where
        assert list(cam.users_collection) == [coll], where
        assert data.lens == spec["lens_mm"] and data.sensor_width == 36.0, where
        assert abs(data.clip_start - 0.05) < 1e-6 and data.clip_end == 250.0, where
        marker = scene.timeline_markers[sid]
        assert marker.frame == shot["frame_start"] and marker.camera == cam, where
        focus = data.dof.focus_object
        assert data.dof.use_dof == plan["render"]["dof"] and focus is not None, where
        assert abs(data.dof.aperture_fstop - spec["fstop"]) < 1e-6, where

        handle = cast.get(spec["target"])
        f0, f1 = shot["frame_start"], shot["frame_end"]
        tracks[sid] = []
        for f in sorted({f0, shot["still_frame"], f1, *range(f0, f1, 4)}):
            at(scene, f)
            assert scene.camera == cam, f"{where}: marker did not switch the camera at frame {f}"
            pos = cam.matrix_world.translation
            assert pos.z >= 0.25 - 1e-4, f"{where} f{f}: camera under the floor limit (z={pos.z:.3f})"
            assert pos.y <= 1.5 + 1e-4, f"{where} f{f}: camera behind the backdrop limit (y={pos.y:.3f})"
            head = handle["head"].matrix_world.translation if handle else focus.matrix_world.translation
            x, y, z = view(scene, cam, head)
            assert MARGIN <= x <= 1 - MARGIN and MARGIN <= y <= 1 - MARGIN and z > 0.1, \
                f"{where} f{f}: head out of frame at ({x:.2f}, {y:.2f}), depth {z:.2f}"
            if handle:
                off = (focus.matrix_world.translation - head).length
                assert off <= 0.1 * handle["height"], f"{where} f{f}: focus is {off:.2f} m off the head"
            tracks[sid].append((x, y))
    return tracks


def sweep(scene, cam, head, frames):
    """[(camera -> head offset, distance)] at the given frames."""
    rows = []
    for f in frames:
        at(scene, f)
        v = cam.matrix_world.translation - head.matrix_world.translation
        rows.append((v.copy(), v.length))
    return rows


# ---------------------------------------------------------------- 1. choreography
for portrait in (False, True):
    tag = "9:16" if portrait else "16:9"

    for move in LENS:
        staged = stage(move, portrait)
        plan, scene, cast, cameras = staged
        screen = check(f"{move} {tag}", *staged)
        hero, h = cast["hero"], cast["hero"]["height"]
        walk, talk = plan["shots"][0], plan["shots"][1]  # hero walks in / stands facing the audience
        cam = cameras[talk["id"]]
        ends = (talk["frame_start"], talk["frame_end"])

        if move == "wide_establish":
            cam = cameras[walk["id"]]
            at(scene, walk["frame_start"])
            first = cam.matrix_world.copy()
            for point in ((*walk["characters"][0]["start"], 0), (*walk["characters"][0]["end"], 0), (0, 0, 0)):
                x, y, _ = view(scene, cam, Vector(point))
                assert 0.05 <= x <= 0.95 and 0.05 <= y <= 0.95, f"wide {tag}: {point} not held ({x:.2f}, {y:.2f})"
            at(scene, walk["frame_end"])
            assert cam.matrix_world == first, f"wide {tag}: the establishing frame moves"
            assert cam.matrix_world.translation.y < -3, f"wide {tag}: not shot from the audience side"
            eye = hero["head"].matrix_world.translation.z
            assert eye - 0.5 < cam.matrix_world.translation.z < eye, f"wide {tag}: lens not just below eye level"

        elif move == "closeup_85mm":
            at(scene, talk["still_frame"])
            head = hero["head"].matrix_world.translation
            half = Vector((0, 0, 0.0675 * h))  # a head is ~13.5% of the body height
            fill = view(scene, cam, head + half).y - view(scene, cam, head - half).y
            assert 0.38 <= fill <= 0.52, f"closeup {tag}: head fills {fill:.0%} of the frame height"
            offset = cam.matrix_world.translation - head
            assert flat_angle(offset, Vector((0, -1, 0))) < 3, f"closeup {tag}: not from the front"
            assert abs(offset.z) < 0.1 * h, f"closeup {tag}: not at eye level"

        elif move == "slow_dolly_in":
            dist = [d for _, d in sweep(scene, cam, hero["head"], range(ends[0], ends[1] + 1))]
            assert dist[-1] < 0.7 * dist[0], f"dolly {tag}: only {dist[0]:.2f} -> {dist[-1]:.2f} m"
            assert all(b <= a + 1e-4 for a, b in zip(dist, dist[1:])), f"dolly {tag}: not a steady push-in"
            steps = [a - b for a, b in zip(dist, dist[1:])]
            assert steps[0] < 0.4 * max(steps) and steps[-1] < 0.4 * max(steps), f"dolly {tag}: not eased"

        elif move == "orbit_hero":
            rig = cam.parent
            frames = range(ends[0], ends[1] + 1)
            arc = sweep(scene, cam, rig, frames)
            radii = [d for _, d in arc]
            assert max(radii) - min(radii) < 1e-3, f"orbit {tag}: radius varies {min(radii):.3f}..{max(radii):.3f}"
            angle = flat_angle(arc[0][0], arc[-1][0])
            assert 74 <= angle <= 86, f"orbit {tag}: swept {angle:.0f} degrees"
            turn = [flat_angle(a[0], b[0]) for a, b in zip(arc, arc[1:])]
            assert turn[0] < 0.4 * max(turn) and turn[-1] < 0.4 * max(turn), f"orbit {tag}: not eased"
            for f in frames:
                at(scene, f)
                assert cam.matrix_world.translation.z < 0.4 * h, f"orbit {tag}: not a low angle"
                assert cam.matrix_world.translation.y < rig.matrix_world.translation.y, f"orbit {tag}: left the audience side"
                x, y, _ = view(scene, cam, rig.matrix_world.translation)
                assert abs(x - 0.5) < 1e-3 and abs(y - 0.5) < 1e-3, f"orbit {tag}: not aimed at the target"

        elif move == "handheld_tension":
            xs, ys = zip(*screen[talk["id"]])
            jitter = max(statistics.pstdev(xs), statistics.pstdev(ys))
            assert 0.004 < jitter < 0.05, f"handheld {tag}: shake of {jitter:.4f} is not 'obvious but controlled'"
            at(scene, talk["still_frame"])
            z = cam.matrix_world.translation.z
            assert 0.7 * h < z < 0.9 * h, f"handheld {tag}: lens at {z:.2f} m is not shoulder height"
            shaky = cam.matrix_world.copy()
            # same plan -> same shake, in a brand new scene
            _, scene2, _, cameras2 = stage(move, portrait)
            at(scene2, talk["still_frame"])
            assert cameras2[talk["id"]].matrix_world == shaky, f"handheld {tag}: shake is not deterministic"

        elif move == "over_shoulder":  # alone: 3/4 from behind
            at(scene, talk["still_frame"])
            offset = cam.matrix_world.translation - hero["head"].matrix_world.translation
            behind = flat_angle(offset, Vector((0, 1, 0)))
            assert 30 <= behind <= 70, f"over_shoulder solo {tag}: {behind:.0f} degrees off the back"

    # two characters: the friend's head sits between lens and target, on the other half of the frame
    staged = stage("over_shoulder", portrait, add_friend)
    plan, scene, cast, cameras = staged
    check(f"over_shoulder duo {tag}", *staged)
    for shot in plan["shots"]:
        cam = cameras[shot["id"]]
        at(scene, shot["still_frame"])
        tx, _, tz = view(scene, cam, cast["hero"]["head"].matrix_world.translation)
        fx, fy, fz = view(scene, cam, cast["friend"]["head"].matrix_world.translation)
        where = f"over_shoulder duo {tag} {shot['id']}"
        assert 0.2 < fz < 0.75 * tz, f"{where}: friend at depth {fz:.2f}, target at {tz:.2f}"
        assert (tx - 0.5) * (fx - 0.5) < 0 and abs(fx - 0.5) > 0.2, f"{where}: target x {tx:.2f}, shoulder x {fx:.2f}"
        assert -0.2 < fx < 1.2 and 0 < fy < 1.3, f"{where}: shoulder not in the picture ({fx:.2f}, {fy:.2f})"

    # limits: a close-up of someone facing the backdrop may not go behind it (checked inside check())
    check(f"closeup facing backdrop {tag}", *stage("closeup_85mm", portrait, face_backdrop))
    for move in LENS:  # no characters at all: every move frames the set centre
        check(f"{move} empty stage {tag}", *stage(move, portrait, empty_stage))

    # the handheld flag on another move: noise is there, and it is subtle
    plan, scene, cast, cameras = stage("closeup_85mm", portrait)
    talk_id = plan["shots"][1]["id"]
    assert not any(len(fc.modifiers) for fc in compat.fcurves_of(cameras[talk_id])), "shake without the flag"
    staged = stage("closeup_85mm", portrait, subtle_handheld)
    assert any(len(fc.modifiers) for fc in compat.fcurves_of(staged[3][talk_id])), f"handheld flag {tag}: no noise"
    xs, ys = zip(*check(f"closeup handheld {tag}", *staged)[talk_id])
    jitter = max(statistics.pstdev(xs), statistics.pstdev(ys))
    assert 0.0005 < jitter < 0.02, f"handheld flag {tag}: jitter {jitter:.4f} is not subtle"

t_cameras = time.time() - t0

# ---------------------------------------------------------------- 2. rendering
plan, scene, cast, cameras = stage("slow_dolly_in")
plan["out_dir"] = str(out / "r")
shutil.rmtree(plan["out_dir"], ignore_errors=True)
world, bg, _ = compat.new_world("WORLD_test")
bg.inputs["Strength"].default_value = 0.6
scene.world = world
sun = bpy.data.objects.new("sun", bpy.data.lights.new("sun", "SUN"))
sun.data.energy, sun.rotation_euler = 3.0, (0.9, 0.0, 0.5)
scene.collection.objects.link(sun)
bpy.ops.mesh.primitive_plane_add(size=30)

activated = []


def activate(shot):
    activated.append(shot["id"])
    scene.camera = cameras[shot["id"]]


def run(shots):
    del events[:], activated[:]
    result = renderer.render_frames(scene, plan, shots, activate)
    return result, [e for e in events if e["event"] == "progress"]


src = plan["shots"][1]
shot = dict(src, frame_end=src["frame_start"] + 5)
wanted = [f"frame_{f:06d}.png" for f in range(shot["frame_start"], shot["frame_end"] + 1)]
folder = Path(plan["out_dir"]) / "frames" / shot["id"]


def on_disk():
    return sorted(p.name for p in folder.iterdir())


result, progress = run([shot])
assert result == {"rendered": 6, "skipped": 0, "frames_dir": str(folder.parent)}, result
assert on_disk() == [".fingerprint"] + wanted, on_disk()
assert (folder / ".fingerprint").read_text(encoding="utf-8") == shot["fingerprint"]
assert all((folder / name).stat().st_size > 500 for name in wanted)
assert harness.image_mean(folder / wanted[0]) > 0.02, "rendered frame is black"
assert activated == [shot["id"]], activated
assert [(e["shot"], e["frame"], e["done"], e["total"], e["skipped"], e["stage"]) for e in progress] == \
    [(shot["id"], shot["frame_start"] + i, i + 1, 6, False, "render") for i in range(6)], progress

# a killed render: one frame missing, one half-claimed (empty) -> exactly those two are redone
(folder / wanted[1]).unlink()
(folder / wanted[4]).write_bytes(b"")
kept = {name: (folder / name).stat().st_mtime_ns for name in wanted if name not in (wanted[1], wanted[4])}
result, progress = run([shot])
assert (result["rendered"], result["skipped"]) == (2, 4), result
assert [e["skipped"] for e in progress] == [True, False, True, True, False, True], progress
assert [e["done"] for e in progress] == [1, 2, 3, 4, 5, 6], progress
assert on_disk() == [".fingerprint"] + wanted, f"leftover files: {on_disk()}"
assert all((folder / name).stat().st_size > 500 for name in wanted)
assert kept == {name: (folder / name).stat().st_mtime_ns for name in kept}, "a finished frame was rewritten"

# nothing to do
result, progress = run([shot])
assert (result["rendered"], result["skipped"]) == (0, 6) and len(progress) == 6, result

# the shot changed: all of its frames are stale
(folder / renderer.TMP_NAME).write_bytes(b"junk from a crashed run")
changed = dict(shot, fingerprint="0123456789abcdef")
result, progress = run([changed])
assert (result["rendered"], result["skipped"]) == (6, 0), result
assert on_disk() == [".fingerprint"] + wanted, f"leftover files: {on_disk()}"
assert (folder / ".fingerprint").read_text(encoding="utf-8") == changed["fingerprint"]

# two shots: totals and done run across both
other = dict(plan["shots"][2], frame_end=plan["shots"][2]["frame_start"] + 1)
result, progress = run([changed, other])
assert (result["rendered"], result["skipped"]) == (2, 6), result
assert [e["done"] for e in progress] == list(range(1, 9)) and {e["total"] for e in progress} == {8}, progress
assert activated == [changed["id"], other["id"]], activated

# stills
del events[:]
stills = renderer.render_stills(scene, plan, plan["shots"][:2], activate)
assert stills == [str(Path(plan["out_dir"]) / "stills" / f"{s['id']}.png") for s in plan["shots"][:2]], stills
assert all(Path(p).stat().st_size > 500 and harness.image_mean(p) > 0.02 for p in stills)
assert sorted(p.name for p in Path(stills[0]).parent.iterdir()) == sorted(Path(p).name for p in stills)
assert [(e["shot"], e["path"], e["done"], e["total"]) for e in events if e["event"] == "still"] == \
    [(s["id"], p, i + 1, 2) for i, (s, p) in enumerate(zip(plan["shots"], stills))], events
assert scene.frame_current == plan["shots"][1]["still_frame"]

# a render that writes nothing must fail loudly, not report success
_render_still = compat.render_still
compat.render_still = lambda scene, filepath: None
try:
    renderer.render_stills(scene, plan, plan["shots"][:1], activate)
    raise AssertionError("render_stills accepted a render that produced no file")
except RuntimeError as ex:
    assert "no image" in str(ex), ex
finally:
    compat.render_still = _render_still

# Windows: Blender cannot write 260+ character paths. Frames in a deep folder are
# rendered through the folder's short alias, or refused with advice where there is none.
deep = out / "long"
deep = deep / ("x" * max(1, 236 - len(str(deep)) - 1))
deep.mkdir(parents=True, exist_ok=True)
plan["out_dir"] = str(deep)
alias = renderer._short
has_alias = os.name == "nt" and alias(deep) != deep
for stub, expected in ((lambda path: path, "refused"), (alias, "rendered" if has_alias else "refused")):
    renderer._short = stub
    one = dict(shot, frame_end=shot["frame_start"], fingerprint=f"{expected}-{time.time()}")
    try:
        result, _ = run([one])
        assert (result["rendered"], result["frames_dir"]) == (1, str(deep / "frames")), result
        assert run([one])[0]["skipped"] == 1, "the deep frame did not survive"
        long_paths = "rendered"
    except RuntimeError as ex:
        assert "too long" in str(ex) and "shorter path" in str(ex), ex
        long_paths = "refused"
    assert long_paths == expected or os.name != "nt", f"deep folder: {long_paths}, expected {expected}"
shutil.rmtree(alias(deep), ignore_errors=True)  # via the alias: this Python cannot reach that deep either
shutil.rmtree(out / "long", ignore_errors=True)

assert not [e for e in events if e["event"] == "warning"], events
print(f"SMOKE_CAMERA_RENDER_OK blender={bpy.app.version_string} cameras_s={t_cameras:.1f} "
      f"render_s={time.time() - t0 - t_cameras:.1f} deep_folder={long_paths}")
