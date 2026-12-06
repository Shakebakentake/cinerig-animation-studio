"""Stage & lighting automator: sets, skies, per-shot light rigs and the colour look.

Called by director.build() (see there for the naming conventions):

    build_set(scene, name, spec, plan)            collection SET_<name> + world WORLD_<name>
    build_shot_rigs(scene, plan, cast, cameras)   collection RIG_<shot id> per shot
    apply_look(scene, plan)                       view transform + compositor chain
    on_shot_activated(scene, plan, shot)          per-shot hook (nothing to do, see below)

All numbers in the preset tables were tuned by eye on Blender 5.3 / AgX at
exposure 0, EEVEE and Cycles, against tests/blender/smoke_lighting.py.
"""
from __future__ import annotations

import math

import bmesh
import bpy
from mathutils import Vector

from blender_worker import compat

# ------------------------------------------------------------------ presets
# Sky: either a physical sky {"sun": (elevation, rotation, disc intensity)} or a gradient
# {"ramp": colour stops from straight down (0) over the horizon (0.5) to the zenith (1)},
# optionally multiplied by a left/right "split" tint and joined by a "moon" lamp
# (elevation, rotation, W/m2, colour). Angles in degrees, rotation clockwise from +Y seen
# from above: the suns stand front-left of a camera on the -Y side, the moon behind the
# stage. "strength" is what the sky lights with, "seen" dims what the camera sees of it
# (a night sky bright enough to light a set would look like dusk). "rig" scales the shot
# rigs so that sky + rig land on the same exposure.
SKIES = {
    "studio_soft": {"ramp": [(0.0, (0.10, 0.10, 0.11)), (0.5, (0.22, 0.22, 0.24)), (1.0, (0.70, 0.71, 0.74))],
                    "strength": 0.25, "rig": 1.0},
    "day_clear": {"sun": (45, 220, 0.3), "strength": 0.07, "rig": 0.5},
    "golden_hour": {"sun": (6, 235, 0.25), "strength": 0.25, "rig": 0.6},
    "overcast": {"ramp": [(0.0, (0.25, 0.26, 0.28)), (0.5, (0.55, 0.58, 0.63)), (1.0, (0.80, 0.84, 0.90))],
                 "strength": 0.6, "rig": 0.7},
    "night": {"ramp": [(0.0, (0.004, 0.006, 0.015)), (0.5, (0.015, 0.025, 0.06)), (1.0, (0.008, 0.016, 0.05))],
              "strength": 2.5, "seen": 0.5, "moon": (40, 330, 1.5, (0.55, 0.70, 1.0)), "rig": 0.8},
    "neon_city": {"ramp": [(0.0, (0.01, 0.01, 0.02)), (0.48, (0.05, 0.05, 0.08)), (0.51, (1.0, 1.0, 1.0)),
                           (0.60, (0.25, 0.22, 0.35)), (0.75, (0.08, 0.07, 0.15)), (1.0, (0.03, 0.03, 0.08))],
                  "split": ((0.0, 0.75, 1.0), (1.0, 0.08, 0.65)), "strength": 3.0, "seen": 0.1, "rig": 0.9},
}

WHITE, WARM, COOL = (1.0, 1.0, 1.0), (1.0, 0.93, 0.84), (0.82, 0.90, 1.0)
# Light: (role, degrees off the camera axis seen from above [+ = camera right],
#         elevation in degrees, watts at 1 m from the subject, colour, size / distance)
RIGS = {
    "three_point_soft": (("key", -45, 35, 14, WARM, 0.35), ("fill", 50, 10, 2, COOL, 1.2),
                         ("rim", 150, 40, 24, WHITE, 0.35)),
    "dramatic_rim": (("key", -70, 40, 5, WARM, 0.4), ("fill", 40, 5, 0.5, COOL, 1.2),
                     ("rim", 135, 30, 40, (0.85, 0.92, 1.0), 0.25), ("rim2", -140, 30, 25, (0.85, 0.92, 1.0), 0.25)),
    "noir_hard": (("key", -65, 50, 17, WHITE, 0.06), ("fill", 30, 0, 0.25, WHITE, 1.0),
                  ("rim", 140, 30, 30, WHITE, 0.06)),
    "warm_key": (("key", -40, 30, 13, (1.0, 0.70, 0.42), 0.6), ("fill", 55, 10, 2.5, (0.55, 0.72, 1.0), 1.2),
                 ("rim", 155, 40, 18, (1.0, 0.82, 0.55), 0.35)),
    "neon_split": (("key", -75, 15, 12, (1.0, 0.08, 0.55), 0.5), ("fill", 75, 15, 10, (0.0, 0.75, 1.0), 0.5),
                   ("rim", 180, 55, 14, (0.55, 0.25, 1.0), 0.3)),
}

# Look: AgX look, exposure (stops), white balance (K, None = neutral),
#       bloom (strength, threshold, size), vignette, grade arguments
LOOKS = {
    "AgX High Contrast": ("High Contrast", 0.0, None, (0.25, 1.0, 0.4), 0.25, {}),
    "Dark Fantasy": ("Medium High Contrast", -0.7, 6000, (0.3, 1.0, 0.5), 0.55,
                     {"lift": (0.985, 1.0, 1.03), "gain": (1.02, 1.0, 0.96), "saturation": 0.6}),
    "Noir": ("Very High Contrast", -0.3, None, (0.25, 1.0, 0.4), 0.5, {"saturation": 0.0}),
    "Warm Pixar-Style": ("Medium High Contrast", 0.1, 7000, (0.4, 0.9, 0.6), 0.15, {"saturation": 1.2}),
    "Cyberpunk Neon": ("Punchy", 0.0, None, (1.0, 0.8, 0.6), 0.35,
                       {"lift": (0.975, 1.005, 1.035), "gain": (1.06, 0.96, 1.08), "saturation": 1.25}),
}


# ------------------------------------------------------------------ sets
def build_set(scene, name: str, spec: dict, plan: dict) -> None:
    coll = compat.collection(scene, f"SET_{name}")
    objects = _import_set(name, spec) if spec["kind"] != "builtin" else []
    objects = objects or [_studio(name)]
    if spec.get("fog_density", 0) > 0 and plan["render"].get("volumetrics"):
        objects.append(_fog(name, spec["fog_density"]))
    compat.move_to_collection(objects + _world(name, spec), coll)


def _import_set(name: str, spec: dict) -> list:
    """Objects of the set file without its cameras. A broken mesh set stops the
    render; a splat that does not come in renderable returns [] (built-in studio)."""
    splat = spec["kind"] == "splat"
    try:
        objects = compat.import_asset(spec["asset"])
    except Exception as ex:
        if not splat:
            raise RuntimeError(f"Set '{name}': could not load {spec['asset']} ({ex}). Check that the file "
                               "exists (asset paths are relative to the assets folder) and opens in Blender.") from ex
        compat.warn(f"set '{name}': Gaussian splat import failed ({ex}); using the built-in studio")
        return []
    for ob in [o for o in objects if o.type == "CAMERA"]:  # the film brings its own CAM_<shot id>
        objects.remove(ob)
        bpy.data.objects.remove(ob, do_unlink=True)
    # Blender 5.3 imports 3DGS .ply/.spz as a point cloud of type GAUSSIAN_SPLAT that EEVEE
    # and Cycles render natively (unlit, no material). Anything else out of a splat file
    # (bare points, an older importer) would render as nothing.
    if splat and not any(getattr(o.data, "type", "") == "GAUSSIAN_SPLAT" or
                         (o.type == "MESH" and o.data.polygons) for o in objects):
        compat.warn(f"set '{name}': {spec['asset']} holds no Gaussian splats this Blender can render; "
                    "using the built-in studio")
        for ob in objects:
            bpy.data.objects.remove(ob, do_unlink=True)
        return []
    if not objects:
        raise RuntimeError(f"Set '{name}': {spec['asset']} contains no objects.")
    return objects


def _studio(name: str):
    """Built-in stage: a floor that sweeps up into a seamless backdrop around the
    back and flattens out toward the open -Y side, so orbiting cameras never see an edge."""
    radius, cove, wall, segments = 11.0, 3.0, 7.0, 72
    # profile rings: (radius, height, radius where the backdrop is flattened into floor)
    rings = [(r, 0.0, r) for r in (2.5, 5.0, radius - cove)]
    for i in range(1, 9):
        a = math.radians(i * 11.25)
        rings.append((radius - cove + cove * math.sin(a), cove * (1 - math.cos(a)), radius - cove + 3 * cove * a))
    rings.append((radius, cove + wall, radius + 3 * wall))
    verts, faces, n = [(0.0, 0.0, 0.0)], [], len(rings)
    for s in range(segments):
        theta = 2 * math.pi * s / segments  # 0 = the open side (-Y)
        w = min(1.0, max(0.0, (math.radians(140) - abs(theta - math.pi)) / math.radians(40)))
        w = w * w * (3 - 2 * w)  # 1 = full backdrop, 0 = flat floor
        for r, z, flat in rings:
            r = w * r + (1 - w) * flat
            verts.append((r * math.sin(theta), -r * math.cos(theta), w * z))
        a, b = 1 + s * n, 1 + (s + 1) % segments * n
        faces.append((0, a, b))
        faces += [(a + j, a + j + 1, b + j + 1, b + j) for j in range(n - 1)]
    mesh = bpy.data.meshes.new(f"SET_{name}_studio")
    mesh.from_pydata(verts, [], faces)
    mesh.shade_smooth()
    mat, bsdf, _ = compat.new_material(mesh.name)
    bsdf.inputs["Base Color"].default_value = (0.20, 0.20, 0.215, 1.0)
    bsdf.inputs["Roughness"].default_value = 0.65
    mesh.materials.append(mat)
    stage = bpy.data.objects.new(mesh.name, mesh)
    stage.visible_shadow = False  # a backdrop: a low sun or moon must not be walled off by it
    return stage


def _fog(name: str, density: float):
    """Haze as a volume box around the stage."""
    mesh = bpy.data.meshes.new(f"SET_{name}_fog")
    bm = bmesh.new()
    bmesh.ops.create_cube(bm, size=1.0)
    bm.to_mesh(mesh)
    bm.free()
    mat, bsdf, out = compat.new_material(mesh.name)
    tree = mat.node_tree
    tree.nodes.remove(bsdf)
    scatter = tree.nodes.new("ShaderNodeVolumeScatter")
    scatter.inputs["Density"].default_value = 0.4 * density  # 0.02 = a hint of depth, 0.2 = thick
    scatter.inputs["Anisotropy"].default_value = 0.4
    tree.links.new(scatter.outputs[0], out.inputs["Volume"])
    mesh.materials.append(mat)
    box = bpy.data.objects.new(mesh.name, mesh)
    box.scale, box.location = (60.0, 60.0, 16.0), (0.0, 0.0, 7.0)
    box.display_type = "WIRE"
    return box


def _ramp(tree, factor, stops):
    """Colour ramp over `factor` with the given (position, rgb) stops -> its colour output."""
    node = tree.nodes.new("ShaderNodeValToRGB")
    elements = node.color_ramp.elements
    while len(elements) < len(stops):
        elements.new(1.0)
    for element, (position, rgb) in zip(elements, stops):
        element.position, element.color = position, (*rgb, 1.0)
    tree.links.new(factor, node.inputs[0])
    return node.outputs["Color"]


def _world(name: str, spec: dict) -> list:
    """Creates WORLD_<name>; returns the lamps that belong to the sky (for the set collection)."""
    world, background, _ = compat.new_world(f"WORLD_{name}")
    tree = world.node_tree
    if spec.get("hdri"):
        try:
            env = tree.nodes.new("ShaderNodeTexEnvironment")
            env.image = bpy.data.images.load(spec["hdri"], check_existing=True)
            tree.links.new(env.outputs["Color"], background.inputs["Color"])
            return []
        except RuntimeError as ex:
            tree.nodes.remove(env)
            compat.warn(f"set '{name}': could not load the HDRI {spec['hdri']} ({ex}); "
                        f"using the '{spec['sky']}' sky instead")
    sky = SKIES[spec["sky"]]
    background.inputs["Strength"].default_value = sky["strength"]
    if "seen" in sky:
        path = tree.nodes.new("ShaderNodeLightPath")
        dim = tree.nodes.new("ShaderNodeMapRange")
        dim.inputs["To Min"].default_value = sky["strength"]
        dim.inputs["To Max"].default_value = sky["strength"] * sky["seen"]
        tree.links.new(path.outputs["Is Camera Ray"], dim.inputs["Value"])
        tree.links.new(dim.outputs["Result"], background.inputs["Strength"])
    if "sun" in sky:
        elevation, rotation, intensity = sky["sun"]
        node = compat.sky_texture(tree, math.radians(elevation), math.radians(rotation))
        node.sun_intensity = intensity  # the real sun/sky ratio burns out sunlit floors under AgX
        colour = node.outputs[0]
    else:
        coords = tree.nodes.new("ShaderNodeTexCoord")
        xyz = tree.nodes.new("ShaderNodeSeparateXYZ")
        tree.links.new(coords.outputs["Generated"], xyz.inputs[0])  # world shader: the view direction

        def unit(axis):  # -1..1 -> 0..1
            node = tree.nodes.new("ShaderNodeMapRange")
            node.inputs["From Min"].default_value = -1.0
            tree.links.new(xyz.outputs[axis], node.inputs["Value"])
            return node.outputs["Result"]

        colour = _ramp(tree, unit("Z"), sky["ramp"])
        if "split" in sky:
            left, right = sky["split"]
            mix = tree.nodes.new("ShaderNodeMix")
            mix.data_type, mix.blend_type = "RGBA", "MULTIPLY"
            mix.inputs[0].default_value = 1.0
            tree.links.new(colour, mix.inputs[6])
            tree.links.new(_ramp(tree, unit("X"), [(0.3, left), (0.7, right)]), mix.inputs[7])
            colour = mix.outputs[2]
    tree.links.new(colour, background.inputs["Color"])
    if "moon" not in sky:
        return []
    elevation, rotation, strength, colour = sky["moon"]
    data = bpy.data.lights.new(f"SET_{name}_moon", "SUN")
    data.energy, data.color, data.angle = strength, colour, math.radians(2.0)
    moon = bpy.data.objects.new(data.name, data)
    moon.rotation_euler = _direction(rotation, elevation).to_track_quat("Z", "Y").to_euler()
    return [moon]


def _direction(rotation: float, elevation: float) -> Vector:
    """Unit vector toward a point `rotation` degrees clockwise from +Y, `elevation` degrees up."""
    a, e = math.radians(rotation), math.radians(elevation)
    return Vector((math.sin(a) * math.cos(e), math.cos(a) * math.cos(e), math.sin(e)))


# ------------------------------------------------------------------ shot rigs
def build_shot_rigs(scene, plan: dict, cast: dict, cameras: dict) -> None:
    """One RIG_<shot id> collection per shot: area lights laid out around the
    shot's target as seen from that shot's camera, following the target."""
    frame = scene.frame_current
    for shot in plan["shots"]:
        spec = plan["sets"][shot["set"]]
        handle = cast.get(shot["camera"]["target"])
        height = handle["height"] if handle else 1.7
        for coll in bpy.data.collections:  # only this shot's set may block a light position
            if coll.name.startswith("SET_"):
                coll.hide_viewport = coll.name != f"SET_{shot['set']}"
        pivot = bpy.data.objects.new(f"RIG_{shot['id']}_pivot", None)
        middle = (shot["frame_start"] + shot["frame_end"]) // 2
        for f in (shot["frame_start"], shot["frame_end"], middle):  # the rig is laid out at mid-shot
            scene.frame_set(f)
            pivot.location = handle["head"].matrix_world.translation if handle else (0.0, 0.0, 1.5)
            pivot.keyframe_insert("location", frame=f)
        compat.set_interpolation(pivot, "LINEAR")
        focus = pivot.location.copy()
        cam = cameras.get(shot["id"])
        to_cam = cam.matrix_world.translation - focus if cam else Vector((0.0, -4.0 * height, 0.0))
        heading = math.atan2(to_cam.y, to_cam.x) if to_cam.xy.length > 1e-3 else -math.pi / 2
        # Lights sit at a distance that grows with the framing, and their power with
        # its square, so the subject gets the same exposure in a close-up and a wide.
        reach = min(max(0.55 * to_cam.length, 0.7 * height), 3.0 * height)
        lights = []
        for role, azimuth, elevation, watts, colour, size in RIGS[spec["lighting"]]:
            a, e = heading + math.radians(azimuth), math.radians(elevation)
            direction = Vector((math.cos(a) * math.cos(e), math.sin(a) * math.cos(e), math.sin(e)))
            dist = _clearance(scene, focus, direction, reach, 0.3 * height)
            data = bpy.data.lights.new(f"RIG_{shot['id']}_{role}", "AREA")
            data.shape, data.size, data.color = "DISK", size * dist, colour
            data.energy = watts * dist * dist * SKIES[spec["sky"]]["rig"]
            ob = bpy.data.objects.new(data.name, data)
            ob.parent, ob.location = pivot, direction * dist
            ob.rotation_euler = direction.to_track_quat("Z", "Y").to_euler()  # lights shine along -Z
            ob.visible_camera = False  # Cycles: the lamp itself stays out of the picture
            # The lamps stand in shot inside the haze, where each would show as a glowing
            # blob; haze is lit by the sky, sun, moon and the set's own lamps instead.
            data.volume_factor, ob.visible_volume_scatter = 0.0, False  # EEVEE, Cycles
            lights.append(ob)
        compat.move_to_collection([pivot, *lights], compat.collection(scene, f"RIG_{shot['id']}"))
    scene.frame_set(frame)


def _clearance(scene, origin, direction, reach: float, skip: float) -> float:
    """Distance from `origin` at which a light can sit along `direction`: `reach`,
    or short of the wall / ceiling in between. `skip` steps over the subject itself."""
    hit, where, *_ = scene.ray_cast(bpy.context.evaluated_depsgraph_get(), origin + direction * skip,
                                    direction, distance=reach - skip)
    return max(0.85 * (where - origin).length, skip) if hit else reach


def on_shot_activated(scene, plan: dict, shot: dict) -> None:
    """Nothing to switch here: set, light rig and world are per-shot datablocks
    that director.activate_shot already swaps, and the look is film-wide."""


# ------------------------------------------------------------------ look
def apply_look(scene, plan: dict) -> None:
    look, exposure, kelvin, bloom, vignette, grade = LOOKS[plan["color_look"]]
    compat.set_view(scene, look, exposure=exposure, temperature=kelvin)
    comp = compat.Compositor(scene)
    if plan["render"].get("bloom"):
        comp.bloom(*bloom)
    comp.grade(**grade)
    comp.vignette(vignette)
