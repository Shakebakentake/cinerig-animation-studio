"""Character staging, NLA animation and lip-sync (runs inside Blender).

Per cast member (handle contract: tests/blender/harness.py, plus the private
keys "actions", "head_rest" and "lip_keys" used by this module and life_layer):

    CAST_<name>_root   empty on the floor; travel + heading are keyed here
      CAST_<name>_fit  empty carrying the auto-scale / centring; the imported
                       hierarchy hangs under it untouched (Mixamo FBX armatures
                       keep their 0.01 scale and 90 degree rotation)
    CAST_<name>_head   empty riding on the head bone

Animation is layered per armature:
    NLA tracks clip0..n   the storyboard clips (REPLACE, looped, crossfaded)
    active action         "CAST_<name>_overlay", blend type COMBINE: deltas on
                          top of the clips (jaw lip-sync, breathing, emotion
                          offsets). Verified on Blender 5.3 by smoke_character.
Overlay keys are written straight into F-curves (`channel` + `put`): a
keyframe_insert() on top of an NLA stack would remap the value through the
stack instead of storing the delta.
"""
from __future__ import annotations

import math
import os
import re

import bpy
import numpy as np
from mathutils import Matrix, Quaternion, Vector

from core import rig_map

from . import compat

FORWARD = Vector((0.0, -1.0, 0.0))  # a character's native facing, in its root space
EASE = 2  # frames a mouth shape takes to form
_BONE_PATH = re.compile(r'pose\.bones\["(.+)"\](\..+)')
_KEY_PATH = re.compile(r'key_blocks\["(.+)"\]\.value$')


# ------------------------------------------------------------------ keyframe helpers (shared with life_layer)
def channel(id_block, data_path: str, index: int = 0):  # compat-candidate
    """The F-curve for a property in the ID's active action (both made on demand)."""
    ad = id_block.animation_data or id_block.animation_data_create()
    if ad.action is None:
        ad.action = bpy.data.actions.new(f"{id_block.name}_anim")
    action = ad.action
    if hasattr(action, "fcurve_ensure_for_datablock"):  # layered actions, 4.4+
        return action.fcurve_ensure_for_datablock(id_block, data_path, index=index)
    return action.fcurves.find(data_path, index=index) or action.fcurves.new(data_path, index=index)


def put(fcurve, frame: float, value: float, interp: str = "BEZIER") -> None:
    """Insert (or replace) one key. `interp` rules the segment AFTER the key."""
    kp = fcurve.keyframe_points.insert(frame, value)
    kp.interpolation = interp
    kp.handle_left_type = kp.handle_right_type = "AUTO_CLAMPED"


def pose_bone(handle: dict, landmark: str):
    """Pose bone of a rig landmark ('head', 'chest', ...) or None when the rig lacks it."""
    arm = handle["armature"]
    name = arm and handle["spec"]["rig"]["landmarks"].get(landmark)
    pb = arm.pose.bones.get(name) if name else None
    return pb if pb and pb.rotation_mode != "AXIS_ANGLE" else None


def rest_axes(handle: dict, bone: str) -> Matrix:
    """3x3 rest orientation of a bone in the character's root space (Z up, forward -Y).
    Reads matrix_world: valid any time after stage_cast (root and rig move together)."""
    arm = handle["armature"]
    m = handle["root"].matrix_world.inverted() @ arm.matrix_world @ arm.data.bones[bone].matrix_local
    return m.to_3x3().normalized()


def key_bone(handle: dict, pb, frame: float, rot: Quaternion | None = None, scale=None,
             interp: str = "BEZIER") -> None:
    """Key a DELTA (bone-local rotation / scale factor) in the overlay action."""
    arm = handle["armature"]
    if rot is not None:
        quat = pb.rotation_mode == "QUATERNION"
        values = rot if quat else rot.to_euler(pb.rotation_mode)
        path = pb.path_from_id("rotation_quaternion" if quat else "rotation_euler")
        for i, v in enumerate(values):
            put(channel(arm, path, i), frame, v, interp)
    if scale is not None:
        for i, v in enumerate(scale):
            put(channel(arm, pb.path_from_id("scale"), i), frame, v, interp)


def shape_keys(handle: dict) -> list:
    """The distinct shape-key datablocks of a character's meshes."""
    return list(dict.fromkeys(m.data.shape_keys for m in handle["meshes"] if m.data.shape_keys))


def key_curves(handle: dict, names) -> dict:
    """{shape key name: [its value F-curve on every mesh that has the key]}."""
    out = {}
    for n in names:
        fcs = [channel(k, k.key_blocks[n].path_from_id("value")) for k in shape_keys(handle) if n in k.key_blocks]
        if fcs:
            out[n] = fcs
    return out


# ------------------------------------------------------------------ staging
def _bounds(meshes) -> tuple[Vector, Vector]:
    """World-space bounds of the evaluated (deformed, modified) meshes."""
    dg = bpy.context.evaluated_depsgraph_get()
    lo, hi = np.full(3, np.inf), np.full(3, -np.inf)
    for ob in meshes:
        ev = ob.evaluated_get(dg)
        co = np.empty(len(ev.data.vertices) * 3)
        if not len(co):
            continue
        ev.data.vertices.foreach_get("co", co)
        m = np.array(ev.matrix_world)
        world = co.reshape(-1, 3) @ m[:3, :3].T + m[:3, 3]
        lo, hi = np.minimum(lo, world.min(axis=0)), np.maximum(hi, world.max(axis=0))
    return Vector(lo), Vector(hi)


def _unanimate(id_block) -> None:
    """Drop imported playback (active action, NLA) but keep drivers."""
    ad = id_block.animation_data
    if ad:
        ad.action = None
        for track in list(ad.nla_tracks):
            ad.nla_tracks.remove(track)


def _find_action(pool, name: str):
    """By name; a second import of the same file arrives as 'walk.001'."""
    return next((a for a in pool if a.name == name), None) or \
        next((a for a in pool if re.sub(r"\.\d{3}$", "", a.name) == name), None)


def _fit_action(action, armature, who: str):
    """Name-based retarget: point the clip's bone channels at this rig's bones when they
    only differ by namespace / case / punctuation ('mixamorig:Head' -> 'Head').
    # limit: no cross-skeleton retargeting (different rest poses or bone names play
    # wrong or are skipped); upgrade path = a bone-map table per rig type."""
    bones = armature.pose.bones
    by_norm = {}
    for b in bones:
        by_norm.setdefault(rig_map.norm(b.name), b.name)
    curves = [(fc, m) for fc in compat.action_fcurves(action) if (m := _BONE_PATH.match(fc.data_path))]
    used = {bpy.utils.unescape_identifier(m[1]) for _, m in curves}
    hit = {b: b if b in bones else by_norm.get(rig_map.norm(b)) for b in used}
    mapped = sum(1 for b in used if hit[b])
    if used and mapped * 2 < len(used):
        compat.warn(f"{who}: animation clip '{action.name}' was made for a different skeleton "
                    f"({mapped} of {len(used)} bones match) and is skipped")
        return None
    if all(hit[b] in (b, None) for b in used):
        return action
    action = action.copy()  # the clip may be shared with a rig that uses the original names
    for fc in compat.action_fcurves(action):
        m = _BONE_PATH.match(fc.data_path)
        new = m and hit.get(bpy.utils.unescape_identifier(m[1]))
        if new:
            fc.data_path = f'pose.bones["{bpy.utils.escape_identifier(new)}"]{m[2]}'
    return action


def stage_cast(scene, plan: dict) -> dict:
    cast, clip_files = {}, {}
    for name, spec in plan["cast"].items():
        path, height = spec["asset"], float(spec["height_m"])
        if not os.path.isfile(path):
            raise RuntimeError(f"Character '{name}': the file {path} does not exist. Put the model in "
                               "assets/characters or fix its 'asset' path in the storyboard.")
        known = set(bpy.data.actions)
        try:
            objects = compat.import_asset(path)
        except Exception as ex:
            raise RuntimeError(f"Character '{name}': could not import {path} ({ex})") from ex
        embedded = [a for a in bpy.data.actions if a not in known]

        # cameras, lights and the importer's bone-shape widgets are not part of the character
        widgets = {pb.custom_shape for o in objects if o.type == "ARMATURE" for pb in o.pose.bones}
        for ob in [o for o in objects if o.type in ("CAMERA", "LIGHT") or o in widgets]:
            objects.remove(ob)
            bpy.data.objects.remove(ob, do_unlink=True)
        meshes = [o for o in objects if o.type == "MESH"]
        if not meshes:
            raise RuntimeError(f"Character '{name}': {path} contains no mesh to show.")
        rigs = [o for o in objects if o.type == "ARMATURE"]
        armature = max(rigs, key=lambda o: len(o.data.bones), default=None)
        for ob in objects:
            _unanimate(ob)
            if ob.type == "MESH" and ob.data.shape_keys:
                _unanimate(ob.data.shape_keys)

        root = bpy.data.objects.new(f"CAST_{name}_root", None)
        fit = bpy.data.objects.new(f"CAST_{name}_fit", None)
        head = bpy.data.objects.new(f"CAST_{name}_head", None)
        root.empty_display_size = head.empty_display_size = 0.2
        fit.parent = root
        for ob in objects:
            if ob.parent is None:
                ob.parent = fit
        compat.move_to_collection([root, fit, head, *objects], compat.collection(scene, f"CAST_{name}"))

        # real-world scale: measure the rest pose, then fit under the root
        for rig in rigs:
            rig.data.pose_position = "REST"
        bpy.context.view_layer.update()
        lo, hi = _bounds(meshes)
        for rig in rigs:
            rig.data.pose_position = "POSE"
        if not hi.z - lo.z > 1e-6:
            raise RuntimeError(f"Character '{name}': {path} has no height (empty or flat mesh).")
        s = height / (hi.z - lo.z)
        fit.scale = (s, s, s)
        fit.location = (-(lo.x + hi.x) / 2 * s, -(lo.y + hi.y) / 2 * s, -lo.z * s)
        bpy.context.view_layer.update()

        marks = spec["rig"]["landmarks"]
        bone = armature.data.bones.get(marks.get("head") or "") if armature else None
        if bone:
            # Middle of the head, at eye level when the rig has eye bones. A bone child sits
            # at the bone's tail in the bone's axes: undo that so the empty is root-aligned.
            mid = (bone.head_local + bone.tail_local) / 2
            eyes = [armature.data.bones.get(marks.get(k) or "") for k in ("eye_l", "eye_r")]
            if all(eyes):
                axis = (bone.tail_local - bone.head_local).normalized()
                eye = (eyes[0].head_local + eyes[1].head_local) / 2
                mid = bone.head_local + axis * (eye - bone.head_local).dot(axis)
            to_root = root.matrix_world.inverted() @ armature.matrix_world
            head_rest = to_root @ mid
            head.parent, head.parent_type, head.parent_bone = armature, "BONE", bone.name
            tail = to_root @ bone.matrix_local @ Matrix.Translation((0, bone.length, 0))
            head.matrix_basis = tail.inverted() @ Matrix.Translation(head_rest)
        else:
            head_rest = Vector((0, 0, 0.92 * height))
            head.parent, head.location = root, head_rest

        actions = {}
        for logical, ref in spec["actions"].items():
            action = None
            if ref and armature:
                pool = embedded
                if ref["file"]:
                    if ref["file"] not in clip_files:
                        try:
                            clip_files[ref["file"]] = compat.import_actions(ref["file"])
                        except Exception as ex:
                            compat.warn(f"animation file {ref['file']} could not be loaded ({ex})")
                            clip_files[ref["file"]] = []
                    pool = clip_files[ref["file"]]
                action = _find_action(pool, ref["name"])
                if action is None:
                    compat.warn(f"{name}: animation clip '{ref['name']}' was not found in "
                                f"{ref['file'] or path}; holding the rest pose instead")
                else:
                    action = _fit_action(action, armature, name)
            actions[logical] = action

        cast[name] = {"name": name, "spec": spec, "root": root, "armature": armature, "meshes": meshes,
                      "head": head, "height": height, "actions": actions, "head_rest": head_rest,
                      "lip_keys": set()}
    bpy.context.view_layer.update()
    return cast


# ------------------------------------------------------------------ travel + NLA
def _clip_strip(armature, track, action, name: str, start: int, end: float, blend_in: int, blend_out: int) -> None:
    a0, a1 = compat.action_range(action)
    span, length = end - start, max(a1 - a0, 1.0)
    strip = compat.nla_strip(armature, track, name, start, action)
    strip.extrapolation, strip.blend_type = "NOTHING", "REPLACE"
    strip.use_auto_blend = strip.use_sync_length = False
    # loop to fill the window; a window shorter than the clip plays its beginning
    strip.action_frame_start, strip.action_frame_end = a0, a0 + min(length, span)
    strip.repeat = max(1.0, span / length)
    strip.frame_end = end
    strip.blend_in, strip.blend_out = blend_in, blend_out


def animate_cast(scene, plan: dict, cast: dict) -> None:
    for name, h in cast.items():
        root, arm = h["root"], h["armature"]
        shots = [(s, c) for s in plan["shots"] for c in s["characters"] if c["name"] == name]

        # Travel: LINEAR inside a shot, CONSTANT from its last frame to the next shot.
        # limit: clips are in-place cycles slid along the path, no stride matching (feet
        # can slide); upgrade path = scale strip speed from the clip's foot travel.
        for shot, c in shots:
            (x0, y0), (x1, y1) = c["start"], c["end"]
            if c["facing_deg"] is not None:
                heading = math.radians(c["facing_deg"])
            else:  # walk where you look; facing 0 = -Y, counter-clockwise from above
                heading = math.atan2(x1 - x0, y0 - y1) if math.hypot(x1 - x0, y1 - y0) > 1e-3 else 0.0
            for frame, (x, y), interp in ((shot["frame_start"], (x0, y0), "LINEAR"),
                                          (shot["frame_end"], (x1, y1), "CONSTANT")):
                for i, v in enumerate((x, y, 0.0)):
                    put(channel(root, "location", i), frame, v, interp)
                put(channel(root, "rotation_euler", 2), frame, heading, interp)

        if not arm:
            continue
        ad = arm.animation_data or arm.animation_data_create()
        tracks = []  # clip i of every shot lives on track i: a later clip always sits above the one it fades from
        for shot, c in shots:
            clips = c["clips"]
            for i, clip in enumerate(clips):
                action = h["actions"].get(clip["action"])
                if action is None:
                    continue  # nothing playing = rest pose
                while len(tracks) <= i:
                    tracks.append(ad.nla_tracks.new())
                    tracks[-1].name = f"clip{i}"
                # Stay alive under the next clip's fade-in (fading out to the rest pose itself when
                # that clip has no action). Otherwise end half a frame after the window: enough for
                # the motion-blur shutter, never reaching the next shot's first frame.
                fade = clips[i + 1]["blend_frames"] if i + 1 < len(clips) else 0
                end = clips[i + 1]["frame_start"] + fade if fade else clip["frame_end"] + 0.5
                to_rest = fade and h["actions"].get(clips[i + 1]["action"]) is None
                _clip_strip(arm, tracks[i], action, f"{shot['id']}:{clip['action']}", clip["frame_start"], end,
                            clip["blend_frames"] if i else 0, fade if to_rest else 0)

        overlay = bpy.data.actions.new(f"CAST_{name}_overlay")
        compat.assign_action(arm, overlay)
        ad.action_blend_type, ad.action_extrapolation, ad.action_influence = "COMBINE", "HOLD", 1.0


# ------------------------------------------------------------------ lip-sync
def _mouth_track(cues: list, shot_start: int) -> list:
    """[{frame, viseme}] -> [(frame, viseme, interpolation)]: each shape is HELD from its cue
    and the next one forms over the EASE frames before its own cue (mouth closed before
    the first). A shape due on the first frame of the shot is cut to, not eased across the cut."""
    keys = []
    for i, cue in enumerate(cues):
        before = cues[i - 1] if i else {"frame": -math.inf, "viseme": "X"}
        start = max(cue["frame"] - EASE, before["frame"])
        if start < shot_start:
            keys.append((shot_start - 1, before["viseme"], "CONSTANT"))
        elif start > before["frame"]:
            keys.append((start, before["viseme"], "LINEAR"))
        keys.append((cue["frame"], cue["viseme"], "LINEAR"))
    return keys


def _place_a2f(handle: dict, path: str, shot: dict) -> bool:
    """Copy the shape-key curves of an Audio2Face action onto the face, starting at the audio.
    UNTESTED against the real Audio2Face extension: assumes a .blend holding an Action with
    key_blocks["<name>"].value curves named like this character's shape keys, baked at the
    plan's frame rate. Anything else falls back to the viseme cues."""
    loaded = []
    try:
        with bpy.data.libraries.load(path, link=False) as (src, dst):
            dst.actions = list(src.actions)
        loaded = [a for a in dst.actions if a]
        curves = [(fc, m) for a in loaded for fc in compat.action_fcurves(a)
                  if (m := _KEY_PATH.match(fc.data_path)) and len(fc.keyframe_points)]
        if not curves:
            raise ValueError("it has no shape-key animation")
        start = shot["dialogue"]["audio_start_frame"]
        shift = start - min(fc.keyframe_points[0].co.x for fc, _ in curves)
        placed = set()
        for fc, m in curves:
            name = bpy.utils.unescape_identifier(m[1])
            for out in key_curves(handle, [name]).get(name, []):
                put(out, start - 1, 0.0, "LINEAR")
                frames = [(kp.co.x + shift, kp.co.y) for kp in fc.keyframe_points
                          if kp.co.x + shift <= shot["frame_end"]]
                for frame, value in frames:
                    put(out, frame, value, "LINEAR")
                # close the mouth after the line; CONSTANT when that lands on the next shot
                last = frames[-1][0]
                out.keyframe_points[-1].interpolation = "CONSTANT" if last >= shot["frame_end"] else "LINEAR"
                put(out, last + 1, 0.0, "LINEAR")
                placed.add(name)
        if not placed:
            raise ValueError("none of its shape keys exist on this character")
        handle["lip_keys"] |= placed
        return True
    except Exception as ex:
        compat.warn(f"{handle['name']}: Audio2Face animation {path} not used ({ex}); using mouth cues instead")
        return False
    finally:
        for a in loaded:
            bpy.data.actions.remove(a)


def bake_lipsync(scene, plan: dict, cast: dict) -> None:
    for shot in plan["shots"]:
        d = shot["dialogue"]
        h = cast.get(d["speaker"]) if d else None
        if not h:
            continue
        a2f, lip = d.get("a2f_action"), h["spec"]["lipsync"]
        if a2f and os.path.isfile(a2f) and _place_a2f(h, a2f, shot):
            continue
        track = _mouth_track(d["visemes"], shot["frame_start"])
        if lip["mode"] == "shape_keys":
            poses = h["spec"]["face"]["viseme_poses"]
            curves = key_curves(h, sorted({k for pose in poses.values() for k in pose}))
            if not curves:
                compat.warn(f"{h['name']}: none of the mouth shape keys exist on the model; no lip-sync")
            for key, fcs in curves.items():
                for fc in fcs:
                    for frame, viseme, interp in track:
                        put(fc, frame, poses.get(viseme, {}).get(key, 0.0), interp)
            h["lip_keys"] |= set(curves)
        elif lip["mode"] == "jaw_bone":
            arm = h["armature"]
            pb = arm.pose.bones.get(lip["jaw_bone"] or "") if arm else None
            if not pb or pb.rotation_mode == "AXIS_ANGLE":
                compat.warn(f"{h['name']}: jaw bone '{lip['jaw_bone']}' not usable; no lip-sync")
                continue
            # the chin is in front of the hinge: turning about +X moves it along X x forward
            sign = 1.0 if rest_axes(h, pb.name).col[0].cross(FORWARD).z < 0 else -1.0
            for frame, viseme, interp in track:
                angle = sign * math.radians(lip["jaw_open"].get(viseme, 0.0) * lip["jaw_max_deg"])
                key_bone(h, pb, frame, rot=Quaternion((1, 0, 0), angle), interp=interp)
