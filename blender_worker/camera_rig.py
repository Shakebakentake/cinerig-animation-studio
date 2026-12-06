"""Virtual cinematographer: one physical camera per shot, framed from where the
target really is during that shot.

Per shot, all in the collection CAMERAS:

    CAMRIG_<id>   empty on the aim point. rotation Z = azimuth (0 = camera on the
                  audience side, -Y; positive = counter-clockwise from above),
                  rotation X = -elevation
      CAM_<id>    its child at local (0, -distance, 0), looking at the rig
    FOCUS_<id>    depth-of-field target riding on the target's head

An orbit is therefore one rotation (exactly constant radius, always aimed), a
dolly one distance, and handheld noise sits on the camera's local channels
without fighting the aim. The target is looked up at a few frames of the shot
and every channel is keyed there: Bezier curves through sine-eased values.
"""
from __future__ import annotations

import math
import zlib

import bpy
from mathutils import Vector

from . import compat

SENSOR_MM = 36.0
# limit: the target is looked up (and the rig keyed) at 5 frames per shot - start,
# quarters, mid, end. A target that changes speed more often than that drifts off-centre
# between keys; sample every N frames instead if tight lenses on erratic movers matter.
SAMPLES = 5
# Stay above the floor (z >= 0.25) and in front of the backdrop (y <= 1.5); the keys
# keep a little slack because the curves between them are not straight lines.
MIN_Z, MAX_Y = 0.28, 1.45
# Shot sizes as (frame height, minimum frame width) at the subject, in character
# heights. Chosen so the frame edge never cuts through a joint; the width only
# bites in 9:16, where the height alone would crop the shoulders.
CLOSE, MEDIUM_CLOSE, MEDIUM, MEDIUM_WIDE, FULL = (0.30, 0.19), (0.38, 0.28), (0.52, 0.42), (0.72, 0.50), (1.30, 0.90)


def _wrap(angle: float) -> float:
    return (angle + math.pi) % (2 * math.pi) - math.pi


def _to_camera(az: float, el: float) -> Vector:
    """Unit vector from the aim point to the camera."""
    return Vector((math.cos(el) * math.sin(az), -math.cos(el) * math.cos(az), math.sin(el)))


def _audience_side(az: float, offset: float) -> float:
    """az +/- offset, whichever puts the camera nearer the audience (-Y)."""
    return max(az + offset, az - offset, key=lambda a: round(math.cos(a), 6))


def _tracks(scene, frames, handles) -> dict:
    """{name: [(feet, top of the head, facing) per sample frame]} from the evaluated scene."""
    tracks = {name: [] for name in handles}
    for f in frames:
        scene.frame_set(f)
        bpy.context.view_layer.update()
        for name, h in handles.items():
            m, head = h["root"].matrix_world, h["head"].matrix_world.translation
            forward = m.to_3x3() @ Vector((0, -1, 0))
            # The head handle may sit anywhere between the neck joint and the crown:
            # trust the known height while the character stands, the handle when it ducks.
            top = min(m.translation.z + h["height"], head.z + 0.13 * h["height"])
            tracks[name].append((m.translation.copy(), Vector((head.x, head.y, top)),
                                 math.atan2(forward.x, -forward.y)))
    return tracks


def _look(cam: Vector, aim: Vector):
    """(aim, azimuth, elevation, distance) of a camera standing at `cam`."""
    v = cam - aim
    return aim, math.atan2(v.x, -v.y), math.asin(v.z / v.length), v.length


def _fit(points, aim, az, el, tan_h, tan_v) -> float:
    """Smallest distance from `aim` at which a camera sees all `points` inside
    the given half-angles (as tangents)."""
    out = _to_camera(az, el)
    right = Vector((math.cos(az), math.sin(az), 0.0))
    up = right.cross(-out)
    return max(max(abs(q @ right) / tan_h, abs(q @ up) / tan_v) + q @ out for q in (p - aim for p in points))


def _wide(me, height, others, tan_h, tan_v):
    """Static establishing frame: everybody's whole path and the set centre, from
    the audience side at a slight 3/4, lens a touch below eye level."""
    mid = len(me) // 2
    points = [Vector((0.0, 0.0, 0.0))]
    for track in [me] + [o[0] for o in others]:
        for feet, top, _ in track:
            points += [feet, top]
    xs, ys = [p.x for p in points], [p.y for p in points]
    aim = Vector(((min(xs) + max(xs)) / 2, (min(ys) + max(ys)) / 2, 0.6 * height))
    # stand on the side the target walks (or looks) towards, so we see its front
    lean = me[-1][0].x - me[0][0].x
    if abs(lean) < 0.1:
        lean = math.sin(me[mid][2])
    az = math.radians(-18 if lean < -1e-6 else 18)
    lens_z = me[mid][1].z - 0.17 * height
    el = 0.0
    for _ in range(3):  # distance, tilt and aim height depend on each other; a few rounds settle it
        # the path within 70% of the frame width, figures at most ~30% of its height...
        d = max(_fit(points, aim, az, el, 0.7 * tan_h, 0.8 * tan_v), 1.75 * height / tan_v)
        aim.z = me[mid][0].z + 0.4 * d * tan_v  # ...standing on the lower third
        el = math.asin((lens_z - aim.z) / d)
    return aim, az, el, d


def _legal(aim, az, el, d):
    """(azimuth, elevation) that keep the camera above the floor and in front of the backdrop."""
    el = max(el, math.asin(max(-1.0, min(1.0, (MIN_Z - aim.z) / d))))
    limit = (aim.y - MAX_Y) / (d * math.cos(el))  # camera y <= MAX_Y  <=>  cos(az) >= limit
    if limit > -1.0:
        half = math.acos(min(1.0, limit))
        az = max(-half, min(half, _wrap(az)))
    return az, el


def _choreograph(move: str, me, height, others, tan_h, tan_v) -> list:
    """[(aim point, azimuth, elevation, distance)] per sample for one shot."""
    # limit: framed from the cast alone - a wall or prop between lens and target
    # is not noticed. Closed rooms need a scene.ray_cast from the aim point that
    # pulls the distance in.
    n = len(me)
    facing = me[n // 2][2]  # one reference direction per shot: the camera must not swing with every turn
    wide = _wide(me, height, others, tan_h, tan_v) if move == "wide_establish" else None

    def sized(i, size):
        """(aim, distance) framing sample i at a shot size, ~8% headroom."""
        top = me[i][1]
        return (Vector((top.x, top.y, top.z - 0.42 * size[0] * height)),
                height * max(size[0] / (2 * tan_v), size[1] / (2 * tan_h)))

    other = None
    if move == "over_shoulder" and others:
        other, other_h = others[0]
        gap = (me[n // 2][1] - other[n // 2][1]).to_2d()
        side = -1 if gap.x < -1e-6 else 1  # keeps every reverse shot on the audience side of the line (180-degree rule)
        if min((a[1] - b[1]).to_2d().length for a, b in zip(me, other)) < 0.5 * height:
            other = None  # standing inside each other: no shoulder to look over

    path = []
    for i in range(n):
        ease = (1 - math.cos(math.pi * i / max(1, n - 1))) / 2  # sine ease in-out
        el, nose_room = 0.0, True
        if wide:
            (aim, az, el, d), nose_room = wide, False
        elif move == "closeup_85mm":  # head and shoulders from the front, lens at eye level
            (aim, d), az = sized(i, CLOSE), facing
            el = math.asin((me[i][1].z - 0.07 * height - aim.z) / d)
        elif move == "slow_dolly_in":
            (a0, d0), (a1, d1) = sized(i, MEDIUM_WIDE), sized(i, MEDIUM_CLOSE)
            aim, d, az = a0.lerp(a1, ease), d0 + (d1 - d0) * ease, facing
        elif move == "orbit_hero":  # whole figure dead centre, lens at shin height, 80 degrees on the audience side
            feet, top, _ = me[i]
            aim, d, nose_room = Vector((top.x, top.y, (feet.z + top.z) / 2)), sized(i, FULL)[1], False
            az = max(-math.radians(50), min(math.radians(50), facing)) + math.radians(80) * (ease - 0.5)
            el = math.asin(max(-1.0, (feet.z + 0.18 * height - aim.z) / d))
        elif move == "handheld_tension":  # shoulder-height medium, creeping in and around
            aim, d = sized(i, MEDIUM)
            d *= 1.05 - 0.1 * ease
            az = _audience_side(facing, math.radians(20)) + math.radians(8) * (ease - 0.5)
        elif move == "over_shoulder" and other:
            top, top_o = me[i][1], other[i][1]
            line = (top - top_o).to_2d()
            apart = line.length
            line.normalize()
            across = Vector((line.y, -line.x)) * side
            back = max(0.4 * other_h, 0.05 * other_h / (0.3 * tan_h))  # near head ~1/3 of the frame wide...
            aside = 1.15 * tan_h * back * (apart + back) / apart  # ...and half cut off by the frame edge
            cam = Vector((*(top_o.to_2d() - line * back + across * aside), top_o.z - 0.05 * other_h))
            depth = apart + back
            # target a little off-centre away from the shoulder, eyes on the upper third
            aim, az, el, d = _look(cam, Vector((*(top.to_2d() - across * 0.22 * depth * tan_h),
                                                top.z - 0.07 * height - 0.3 * depth * tan_v)))
            nose_room = False
        elif move == "over_shoulder":  # alone: 3/4 from behind
            (aim, d), az = sized(i, MEDIUM), _audience_side(facing + math.pi, math.radians(40))
        else:
            raise ValueError(f"unknown camera move '{move}'")

        az, el = _legal(aim, az, el, d)
        if nose_room:  # pan off the target towards where it faces (nothing when seen head-on); the lens stays put
            right = Vector((math.cos(az), math.sin(az), 0.0))
            aim, az, el, d = _look(aim + _to_camera(az, el) * d,
                                   aim + right * (0.3 * d * tan_h * math.sin(facing - az)))
        if path:
            az = path[-1][1] + _wrap(az - path[-1][1])  # no 359-degree spins between keys
        path.append((aim, az, el, d))
    return path


def _handheld(cam, shot_id: str, amount: float, fps: float, tan_fov: float) -> None:
    """Operator shake on the camera's local channels: rotation X tilt, Y roll, Z pan.
    The noise swings about +/-20% of its strength, so amount 1 wanders ~2% of the
    frame at any lens (the angle shrinks with the field of view), ~0.35 degrees of
    roll and a centimetre of sway."""
    swing = 0.2 * tan_fov
    strength = {("rotation_euler", 0): swing, ("rotation_euler", 1): math.radians(1.75),
                ("rotation_euler", 2): swing, ("location", 0): 0.05, ("location", 2): 0.05}
    for fc in compat.fcurves_of(cam):
        s = strength.get((fc.data_path, fc.array_index))
        if s:
            phase = zlib.crc32(f"{shot_id}/{fc.data_path}/{fc.array_index}".encode()) % 10000 / 10.0
            compat.add_noise(fc, s * amount, 0.5 * fps, phase, depth=2)


def _build_shot(scene, plan: dict, shot: dict, cast: dict, coll):
    spec, sid = shot["camera"], shot["id"]
    f0, f1 = shot["frame_start"], shot["frame_end"]
    frames = sorted({round(f0 + (f1 - f0) * i / (SAMPLES - 1)) for i in range(SAMPLES)})
    present = {c["name"]: cast[c["name"]] for c in shot["characters"] if c["name"] in cast}
    tracks = _tracks(scene, frames, present)
    target = spec["target"] if spec["target"] in present else None
    if target:
        me, height = tracks[target], present[target]["height"]
    else:  # nobody to frame: a stand-in at the set centre, facing the audience
        height = 1.7
        me = [(Vector((0.0, 0.0, 0.0)), Vector((0.0, 0.0, height)), 0.0)] * len(frames)
    others = [(tracks[name], present[name]["height"]) for name in present if name != target]

    data = bpy.data.cameras.new(f"CAM_{sid}")
    data.sensor_fit, data.sensor_width, data.lens = "AUTO", SENSOR_MM, spec["lens_mm"]
    data.clip_start, data.clip_end = 0.05, 250.0
    cam = bpy.data.objects.new(f"CAM_{sid}", data)
    rig = bpy.data.objects.new(f"CAMRIG_{sid}", None)
    focus = bpy.data.objects.new(f"FOCUS_{sid}", None)
    for ob in (rig, cam, focus):
        coll.objects.link(ob)
    cam.parent = rig
    cam.rotation_euler = (math.pi / 2, 0.0, 0.0)

    # Blender applies sensor_fit and the aspect ratio for us: frame corner at depth 1
    corner = data.view_frame(scene=scene)[0]
    tan_h, tan_v = abs(corner.x / corner.z), abs(corner.y / corner.z)
    path = _choreograph(spec["move"], me, height, others, tan_h, tan_v)
    for f, (aim, az, el, d) in zip(frames, path):
        rig.location, rig.rotation_euler = aim, (-el, 0.0, az)
        cam.location = (0.0, -d, 0.0)
        for ob in (rig, cam):
            ob.keyframe_insert("location", frame=f)
            ob.keyframe_insert("rotation_euler", frame=f)
    for ob in (rig, cam):
        for fc in compat.fcurves_of(ob):
            for key in fc.keyframe_points:
                key.interpolation = "BEZIER"
                key.handle_left_type = key.handle_right_type = "AUTO_CLAMPED"
            fc.update()

    shake = 1.0 if spec["move"] == "handheld_tension" else 0.3 if spec["handheld"] else 0.0
    if shake:
        try:
            _handheld(cam, sid, shake, scene.render.fps, min(tan_h, tan_v))
        except Exception as ex:
            compat.warn(f"shot {sid}: handheld camera shake skipped ({ex})")

    if target:
        head = present[target]["head"]
        focus.parent = head
        # focus on the face, not the middle of the skull: a few cm forward, in the head's own space
        m = present[target]["root"].matrix_world.to_3x3()
        forward = (m @ Vector((0, -1, 0))).normalized() * 0.045 * height
        focus.location = head.matrix_world.to_3x3().inverted_safe() @ forward
    else:
        focus.location = me[0][1] - Vector((0, 0, 0.07 * height))
    data.dof.use_dof = bool(plan["render"].get("dof"))
    data.dof.focus_object = focus
    data.dof.aperture_fstop = spec["fstop"]

    scene.timeline_markers.new(sid, frame=f0).camera = cam
    return cam


def build_cameras(scene, plan: dict, cast: dict) -> dict:
    """One camera per shot, bound to a timeline marker at the shot's first frame
    so the cuts play and render inside the one scene. -> {shot id: camera object}"""
    coll = compat.collection(scene, "CAMERAS")
    frame = scene.frame_current
    cameras = {shot["id"]: _build_shot(scene, plan, shot, cast, coll) for shot in plan["shots"]}
    scene.frame_set(frame)
    return cameras
