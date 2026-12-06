"""The "real life" layer: blinks, breathing, look-at and emotion on every character.

Everything is procedural and deterministic (seeded with zlib.crc32 of stable
strings, so a re-run in a new process builds the identical scene) and every part
skips quietly when a rig lacks the bones or shape keys it needs.

    blinks, emotion faces   shape-key F-curves (never the keys lip-sync uses)
    breathing, body language deltas in the armature's COMBINE overlay action (see animator)
    look-at                 Damped Track constraints on head + eyes aimed at the empty
                            CAST_<name>_lookat, which Copy-Locations whatever the
                            character looks at in each shot (switched CONSTANT at cuts)
"""
from __future__ import annotations

import math
import random
import zlib

import bpy
from mathutils import Quaternion, Vector

from . import compat
from .animator import FORWARD, channel, key_bone, key_curves, pose_bone, put, rest_axes

RIGHT = Vector((1.0, 0.0, 0.0))
# emotion -> (head chin-up, neck lean-back, head tilt) in degrees
BODY = {"happy": (2.0, 0.0, 3.0), "smug": (6.0, 0.0, -4.0), "angry": (-7.0, -5.0, 0.0), "shocked": (-4.0, 8.0, 0.0)}
LOOK = (("head", 0.35), ("eye_l", 0.8), ("eye_r", 0.8))  # landmark, share of the way to the target


def _rng(*parts) -> random.Random:
    return random.Random(zlib.crc32(":".join(map(str, parts)).encode()))


def _local_axis(h: dict, pb, axis: Vector) -> Vector:
    """A root-space direction expressed in the bone's rest frame."""
    return rest_axes(h, pb.name).transposed() @ axis


def _blinks(plan: dict, h: dict, shots: list) -> None:
    curves = [fc for fcs in key_curves(h, [k for k in h["spec"]["face"]["blink"]
                                           if k not in h["lip_keys"]]).values() for fc in fcs]
    if not curves:
        return
    fps, rng = plan["fps"], _rng(h["name"], "blink")
    close, hold, reopen = max(1, round(fps / 12)), max(1, round(fps / 24)), max(2, round(fps / 8))
    length = close + hold + reopen
    t = plan["frame_start"] + rng.uniform(0.5, 2.5) * fps
    while t < plan["frame_end"]:
        starts = [round(t)]
        if rng.random() < 0.2:  # the occasional double blink
            starts.append(starts[0] + length + 1)
        # only when the whole blink fits inside one of this character's shots
        if any(s["frame_start"] <= starts[0] and starts[-1] + length <= s["frame_end"] for s, _ in shots):
            for f in starts:
                for fc in curves:
                    for frame, value in ((f, 0.0), (f + close, 1.0), (f + close + hold, 1.0), (f + length, 0.0)):
                        put(fc, frame, value)
        t += rng.uniform(2.5, 5.0) * fps


def _breathing(plan: dict, h: dict) -> None:
    pb = pose_bone(h, "chest")
    if not pb:
        return
    rng = _rng(h["name"], "breath")
    period = rng.uniform(3.6, 4.6) * plan["fps"]
    axis = _local_axis(h, pb, RIGHT)
    f, inhaled = plan["frame_start"] - rng.random() * period, False
    while f < plan["frame_end"] + period:  # runs through the cuts: nothing jumps
        k = 1.0 if inhaled else 0.0
        # the ribcage widens (not along the spine, bone Y) and tips back a degree
        key_bone(h, pb, round(f), rot=Quaternion(axis, math.radians(-1.0 * k)),
                 scale=(1 + 0.015 * k, 1.0, 1 + 0.015 * k))
        f += period * (0.58 if inhaled else 0.42)  # breathing out takes longer
        inhaled = not inhaled


def _emotions(plan: dict, h: dict, shots: list) -> None:
    face, fps = h["spec"]["face"], plan["fps"]
    taken = h["lip_keys"] | {k for pose in face["viseme_poses"].values() for k in pose} | set(face["blink"])
    exprs = face["expressions"]
    curves = key_curves(h, sorted({k for _, c in shots for k in exprs.get(c["emotion"], {})} - taken))
    head, neck = pose_bone(h, "head"), pose_bone(h, "neck")
    for shot, c in shots:
        rng = _rng(h["name"], shot["id"], "emotion")
        f0, f1 = shot["frame_start"], shot["frame_end"]
        ease, step = round(0.6 * fps), round(1.5 * fps)
        frames = sorted({f0, min(f0 + ease, f1), *range(f0 + ease + step, f1 - step // 2, step), f1})
        pose = exprs.get(c["emotion"], {})
        chin, lean, tilt = BODY.get(c["emotion"], (0.0, 0.0, 0.0))
        for i, f in enumerate(frames):
            # eased in from 60 %, then a slow living drift of a few percent; held across the cut
            level = 0.6 if i == 0 and len(frames) > 1 else 1.0 + rng.uniform(-0.05, 0.05)
            interp = "CONSTANT" if f == f1 else "BEZIER"
            for key, fcs in curves.items():
                for fc in fcs:
                    put(fc, f, min(1.0, pose.get(key, 0.0) * level), interp)
            if head:  # positive turn about the character's right dips the nose
                rot = Quaternion(_local_axis(h, head, RIGHT), math.radians(-chin * level)) @ \
                      Quaternion(_local_axis(h, head, FORWARD), math.radians(tilt * level))
                key_bone(h, head, f, rot=rot, interp=interp)
            if neck:
                key_bone(h, neck, f, rot=Quaternion(_local_axis(h, neck, RIGHT), math.radians(-lean * level)),
                         interp=interp)


def _look_at(h: dict, shots: list, cast: dict, cameras: dict, faces: dict) -> None:
    name = h["name"]
    wanted = []  # per shot: the object to look at, or None
    for shot, _ in shots:
        d, present = shot["dialogue"], [c["name"] for c in shot["characters"] if c["name"] in cast]
        target = None
        if d and d["speaker"] in present:
            others = [n for n in present if n != name]
            if name != d["speaker"]:
                target = faces[d["speaker"]]
            else:
                target = faces[others[0]] if others else cameras.get(shot["id"])
        wanted.append(target)
    bones = [(pb, share) for mark, share in LOOK if (pb := pose_bone(h, mark))]
    if not bones or not any(wanted):
        return

    # Parked BEHIND the head while there is nothing to look at: the fade below then
    # switches the look-at off without any extra on/off channel.
    aim = bpy.data.objects.new(f"CAST_{name}_lookat", None)
    aim.parent, aim.location = h["root"], h["head_rest"] + Vector((0, 4, 0))
    aim.empty_display_size = 0.1
    h["root"].users_collection[0].objects.link(aim)
    cons = {}
    for target in filter(None, wanted):
        if target not in cons:
            cons[target] = aim.constraints.new("COPY_LOCATION")
            cons[target].target = target
    for (shot, _), target in zip(shots, wanted):
        for obj, con in cons.items():
            put(channel(aim, con.path_from_id("influence")), shot["frame_start"], float(obj == target), "CONSTANT")

    hz = h["head_rest"].z
    for pb, share in bones:
        fwd = _local_axis(h, pb, FORWARD)
        i = max(range(3), key=lambda i: abs(fwd[i]))
        if abs(fwd[i]) < 0.9:
            # limit: Damped Track aims one of the bone's own axes, so a bone whose axes
            # are not roughly aligned with the face is left alone; upgrade path = aim an
            # extra helper bone built along the face direction.
            continue
        con = pb.constraints.new("DAMPED_TRACK")
        con.name, con.target = "CineRig look-at", aim
        con.track_axis = ("TRACK_" if fwd[i] > 0 else "TRACK_NEGATIVE_") + "XYZ"[i]
        # No broken necks: full strength up to ~50 degrees off the character's facing, gone
        # at ~100. x/y/z = the target in root space. A "simple expression": runs without
        # Python auto-execution.
        driver = con.driver_add("influence").driver
        driver.type = "SCRIPTED"
        for axis in "xyz":
            var = driver.variables.new()
            var.name, var.type = axis, "TRANSFORMS"
            var.targets[0].id = aim
            var.targets[0].transform_type = "LOC_" + axis.upper()
            var.targets[0].transform_space = "LOCAL_SPACE"
        driver.expression = (f"{share}*smoothstep(-0.17,0.64,"
                             f"-y/sqrt(x*x+y*y+(z-{hz:.4f})*(z-{hz:.4f})+0.0001))")
        if not driver.is_simple_expression:
            raise RuntimeError("look-at driver is not a simple expression")


def apply(scene, plan: dict, cast: dict, cameras: dict) -> None:
    bpy.context.view_layer.update()  # rest_axes reads world matrices
    faces = {}  # what the others look at: root-parented, so two characters can face each
    for name, h in cast.items():  # other without a dependency cycle through their head bones
        face = faces[name] = bpy.data.objects.new(f"CAST_{name}_face", None)
        face.parent = h["root"]
        h.setdefault("head_rest", Vector((0, 0, 0.92 * h["height"])))  # stand-in casts (tests)
        h.setdefault("lip_keys", set())
        face.location = h["head_rest"]
        face.empty_display_size = 0.05
        h["root"].users_collection[0].objects.link(face)
    for name, h in cast.items():
        shots = [(s, c) for s in plan["shots"] for c in s["characters"] if c["name"] == name]
        if not shots:
            continue
        for label, step in (("blinks", lambda: _blinks(plan, h, shots)),
                            ("breathing", lambda: _breathing(plan, h)),
                            ("emotion", lambda: _emotions(plan, h, shots)),
                            ("look-at", lambda: _look_at(h, shots, cast, cameras, faces))):
            try:
                step()
            except Exception as ex:  # cosmetic: never worth losing the render
                compat.warn(f"{name}: {label} skipped ({type(ex).__name__}: {ex})")
