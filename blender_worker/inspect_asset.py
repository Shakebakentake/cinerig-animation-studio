"""Asset inspector (runs inside Blender): the raw facts about one asset file,
plus a studio thumbnail.

    blender --background --factory-startup --python-exit-code 1 \
            --python blender_worker/inspect_asset.py -- --asset <file> --out <meta.json> [--thumb <png>]

Always writes the JSON and exits 0: a file Blender cannot open is reported in
"errors", a failed thumbnail is only a warning. Caching and the derived
rig / face info live on the host side (core/asset_inspector.py).
"""
from __future__ import annotations

import argparse
import json
import math
import os
import sys
import traceback
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import bpy  # noqa: E402
from mathutils import Vector  # noqa: E402

from blender_worker import compat  # noqa: E402

SPLAT_EXTS = (".ply", ".spz")  # mirrors core.schema.SPLAT_EXTS (pydantic is not importable here)
THUMB_PX = 512
STAGE = Vector((6.0, 6.0, 5.0))  # half-width, half-depth, height of the acting area shown for sets
# name, azimuth deg (0 = in front, + = toward +X), elevation deg, energy, size, colour
LIGHTS = (("key", -40, 40, 1.0, 1.0, (1.0, 0.96, 0.9)),
          ("fill", 55, 10, 0.3, 2.0, (0.85, 0.92, 1.0)),
          ("rim", 150, 35, 1.2, 0.8, (1.0, 1.0, 1.0)))


# ------------------------------------------------------------------ metadata
def bounds(points) -> tuple[Vector, Vector] | None:
    points = list(points)
    if not points:
        return None
    return Vector(map(min, zip(*points))), Vector(map(max, zip(*points)))


def object_bounds(objects) -> tuple[Vector, Vector] | None:
    deps = bpy.context.evaluated_depsgraph_get()
    evaluated = [o.evaluated_get(deps) for o in objects]
    return bounds(e.matrix_world @ Vector(c) for e in evaluated for c in e.bound_box)


def bone_segments(armatures, posed: bool = False):
    """The skeletons as world-space sticks, in the rest pose or the current pose:
    every joint to its parent joint, plus head-to-tail for the end bones."""
    deps = bpy.context.evaluated_depsgraph_get()
    for arm in armatures:
        bones = arm.evaluated_get(deps).pose.bones if posed else arm.data.bones
        head, tail = ("head", "tail") if posed else ("head_local", "tail_local")
        for b in bones:
            if b.parent:
                yield arm.matrix_world @ getattr(b.parent, head), arm.matrix_world @ getattr(b, head)
            if not b.children:
                yield arm.matrix_world @ getattr(b, head), arm.matrix_world @ getattr(b, tail)


def animates_bones(action) -> bool:
    return any(fc.data_path.startswith("pose.bones") for fc in compat.action_fcurves(action))


def material_info(mat) -> dict:
    nodes = mat.node_tree.nodes if mat.node_tree else []
    images = list(dict.fromkeys(n.image for n in nodes if n.type == "TEX_IMAGE" and n.image))
    missing = [bpy.path.abspath(i.filepath) for i in images
               if i.source == "FILE" and not i.packed_file and not os.path.isfile(bpy.path.abspath(i.filepath))]
    return {"name": mat.name, "textures": len(images), "missing_textures": missing}


def collect(objects: list, ext: str) -> tuple[dict, dict]:
    """-> (metadata fields, what the thumbnail needs)."""
    armatures = [o for o in objects if o.type == "ARMATURE"]
    # bone widgets (the glTF importer's 'Icosphere', rigify WGT-*) are not part of the asset
    widgets = {pb.custom_shape for a in armatures for pb in a.pose.bones}
    meshes = [o for o in objects if o.type == "MESH" and o not in widgets and not o.hide_render]
    clouds = [o for o in objects if o.type == "POINTCLOUD"]  # Gaussian splats (.spz)
    for a in armatures:
        a.data.pose_position = "REST"
    bpy.context.view_layer.update()
    box = object_bounds(meshes + clouds) or bounds(p for seg in bone_segments(armatures) for p in seg)
    lo, hi = box or (Vector(), Vector())
    # skeletal clips first: FBX files also carry a shape-key action per clip ('Key|rig|walk')
    actions = sorted(bpy.data.actions, key=lambda a: (not animates_bones(a), a.name))
    polygons = sum(len(o.data.polygons) for o in meshes)
    if ext in SPLAT_EXTS:
        kind = "splat"
    elif armatures and meshes:
        kind = "character"
    elif armatures and actions:
        kind = "animation"
    else:
        kind = "set"
    materials = dict.fromkeys(s.material for o in meshes for s in o.material_slots if s.material)
    meta = {
        "bbox": {"min": [round(v, 5) + 0.0 for v in lo], "max": [round(v, 5) + 0.0 for v in hi],
                 "height": round(hi.z - lo.z, 5)},  # + 0.0 turns -0.0 into 0.0
        "armatures": [{"name": a.name, "bones": [b.name for b in a.data.bones]} for a in armatures],
        "actions": [dict(zip(("frame_start", "frame_end"), compat.action_range(a)), name=a.name)
                    for a in actions],
        "shape_keys": {o.name: [k.name for k in o.data.shape_keys.key_blocks]
                       for o in meshes if o.data.shape_keys},
        "materials": [material_info(m) for m in materials],
        "meshes": len(meshes), "polygons": polygons, "kind": kind,
    }
    if not (meshes or clouds or armatures):
        meta["errors"] = ["Nothing usable was found in this file (no meshes, rig or point cloud)."]
    return meta, {"box": box, "armatures": armatures, "actions": actions, "meshes": meshes, "clouds": clouds}


# ------------------------------------------------------------------ thumbnail
def orbit(centre: Vector, dist: float, azimuth: float, elevation: float) -> Vector:
    az, el = math.radians(azimuth), math.radians(elevation)
    return centre + dist * Vector((math.sin(az) * math.cos(el), -math.cos(az) * math.cos(el), math.sin(el)))


def aim(ob, target: Vector) -> None:
    ob.rotation_euler = (target - ob.location).to_track_quat("-Z", "Y").to_euler()


def bone_sticks(scene, armatures, actions) -> tuple[Vector, Vector]:
    """Skeleton-only clip: show the pose at mid-action as a stick figure."""
    for arm in armatures:
        arm.data.pose_position = "POSE"
        if not (arm.animation_data and arm.animation_data.action):
            compat.assign_action(arm, actions[0])
    start, end = compat.action_range(armatures[0].animation_data.action)
    scene.frame_set(round((start + end) / 2))
    bpy.context.view_layer.update()
    segments = list(bone_segments(armatures, posed=True))
    lo, hi = bounds(p for seg in segments for p in seg)
    curve = bpy.data.curves.new("thumb_bones", "CURVE")
    curve.dimensions, curve.bevel_depth, curve.use_fill_caps = "3D", max(hi - lo) * 0.014, True
    for segment in segments:
        spline = curve.splines.new("POLY")
        spline.points.add(1)
        for point, co in zip(spline.points, segment):
            point.co = (*co, 1.0)
    mat, bsdf, _ = compat.new_material("thumb_bones")
    bsdf.inputs["Base Color"].default_value = (0.85, 0.78, 0.62, 1)
    curve.materials.append(mat)
    scene.collection.objects.link(bpy.data.objects.new("thumb_bones", curve))
    return lo, hi


def show_vertices(meshes, size: float) -> None:
    """A point-cloud .ply arrives as a mesh without faces: draw its vertices as dots."""
    dots = [o for o in meshes if o.data.vertices and not o.data.polygons]
    if not dots:
        return
    mat, bsdf, _ = compat.new_material("thumb_dots")
    if all("Col" in o.data.attributes for o in dots):  # the PLY importer's vertex colours
        colour = mat.node_tree.nodes.new("ShaderNodeAttribute")
        colour.attribute_name = "Col"
        mat.node_tree.links.new(colour.outputs["Color"], bsdf.inputs["Base Color"])
    # limit: 3DGS .ply colours (f_dc_* harmonics) are not decoded, those dots stay grey;
    # decode them here if splat .ply sets become common (.spz splats render natively).
    group = bpy.data.node_groups.new("thumb_dots", "GeometryNodeTree")
    for in_out in ("INPUT", "OUTPUT"):
        group.interface.new_socket("Geometry", in_out=in_out, socket_type="NodeSocketGeometry")
    chain = [group.nodes.new(t) for t in ("NodeGroupInput", "GeometryNodeMeshToPoints",
                                          "GeometryNodeSetMaterial", "NodeGroupOutput")]
    count = sum(len(o.data.vertices) for o in dots)
    chain[1].inputs["Radius"].default_value = size * min(0.025, max(0.0025, 0.6 / math.sqrt(count)))
    chain[2].inputs["Material"].default_value = mat
    for a, b in zip(chain, chain[1:]):
        group.links.new(a.outputs[0], b.inputs[0])
    for ob in dots:
        ob.modifiers.new("thumb_dots", "NODES").node_group = group


def build_studio(scene, lo: Vector, hi: Vector, is_set: bool) -> None:
    centre, size = (lo + hi) / 2, max(hi - lo)

    # backdrop: a vertical screen-space gradient, so it looks the same from any camera angle
    world, bg, _ = compat.new_world("WORLD_thumb")
    nt = world.node_tree
    coord, split, ramp = (nt.nodes.new(t) for t in
                          ("ShaderNodeTexCoord", "ShaderNodeSeparateXYZ", "ShaderNodeValToRGB"))
    ramp.color_ramp.elements[0].color = (0.035, 0.037, 0.045, 1)
    ramp.color_ramp.elements[1].color = (0.16, 0.17, 0.2, 1)
    nt.links.new(coord.outputs["Window"], split.inputs[0])
    nt.links.new(split.outputs["Y"], ramp.inputs[0])
    nt.links.new(ramp.outputs[0], bg.inputs["Color"])
    scene.world = world

    if not is_set:  # ground the subject: a floor disc that fades out into the backdrop
        mesh = bpy.data.meshes.new("thumb_floor")
        mesh.from_pydata([(-1, -1, 0), (1, -1, 0), (1, 1, 0), (-1, 1, 0)], [], [(0, 1, 2, 3)])
        floor = bpy.data.objects.new("thumb_floor", mesh)
        floor.location, floor.scale = (centre.x, centre.y, lo.z), [size * 1.6] * 3
        mat, bsdf, _ = compat.new_material("thumb_floor")
        mat.surface_render_method = "BLENDED"  # smooth alpha (the default dithering looks grainy)
        fnt = mat.node_tree
        fcoord, grad = fnt.nodes.new("ShaderNodeTexCoord"), fnt.nodes.new("ShaderNodeTexGradient")
        grad.gradient_type = "QUADRATIC_SPHERE"
        fnt.links.new(fcoord.outputs["Object"], grad.inputs[0])
        fnt.links.new(grad.outputs[0], bsdf.inputs["Alpha"])
        bsdf.inputs["Base Color"].default_value = (0.2, 0.21, 0.24, 1)
        bsdf.inputs["Roughness"].default_value = 0.7
        mesh.materials.append(mat)
        scene.collection.objects.link(floor)

    cam = bpy.data.objects.new("thumb_cam", bpy.data.cameras.new("thumb_cam"))
    scene.collection.objects.link(cam)
    scene.camera = cam
    cam.location = orbit(centre, 1.0, 28, 30 if is_set else 10)  # 3/4 front view
    aim(cam, centre)
    right, up, back = cam.rotation_euler.to_matrix().col
    reach = math.tan(cam.data.angle / 2) * 0.86  # leaves a margin around the subject
    corners = [Vector((x, y, z)) - centre for x in (lo.x, hi.x) for y in (lo.y, hi.y) for z in (lo.z, hi.z)]
    dist = max(max(abs(c.dot(right)), abs(c.dot(up))) / reach + c.dot(back) for c in corners)
    cam.location = centre + back * dist
    cam.data.clip_start, cam.data.clip_end = dist / 100, dist * 100

    for name, azimuth, elevation, energy, spread, colour in LIGHTS:
        data = bpy.data.lights.new(f"thumb_{name}", "AREA")
        data.shape, data.size, data.color = "DISK", size * spread, colour
        data.energy = 70 * energy * size * size  # watts scale with area to keep exposure constant
        light = bpy.data.objects.new(f"thumb_{name}", data)
        light.location = orbit(centre, size * 2.2, azimuth, elevation)
        aim(light, centre)
        scene.collection.objects.link(light)


def render_thumbnail(scene, png: str, objects: list, kind: str, view: dict) -> None:
    box = view["box"]
    if kind == "animation":
        box = bone_sticks(scene, view["armatures"], view["actions"])
    elif not (view["clouds"] or any(o.data.vertices for o in view["meshes"])):
        box = None
    if not box or max(box[1] - box[0]) <= 0:
        compat.warn("no thumbnail: this file has nothing that can be shown in a picture")
        return
    if kind in ("set", "splat"):
        # Show the acting area around the origin (the stage convention), not a 60 m ground
        # plane or a scan's stray points. limit: fixed 12 m window; frame vertex-percentile
        # bounds instead if off-centre or huge sets need better pictures.
        lo, hi = box
        cut = (Vector((max(lo.x, -STAGE.x), max(lo.y, -STAGE.y), lo.z)),
               Vector((min(hi.x, STAGE.x), min(hi.y, STAGE.y), min(hi.z, lo.z + STAGE.z))))
        if min(cut[1] - cut[0]) >= 0:
            box = cut
    show_vertices(view["meshes"], max(box[1] - box[0]))
    for ob in objects:  # the asset's own lamps would fight the studio lighting
        if ob.type == "LIGHT":
            ob.hide_render = True
    compat.configure_render(scene, {"engine": "EEVEE", "width": THUMB_PX, "height": THUMB_PX, "fps": 24,
                                    "samples": 32, "volumetrics": False})
    compat.set_view(scene, "Medium High Contrast")
    build_studio(scene, *box, is_set=kind in ("set", "splat"))
    compat.render_still(scene, png)


# ------------------------------------------------------------------ entry point
def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--asset", required=True)
    ap.add_argument("--out", required=True)
    ap.add_argument("--thumb")
    args = ap.parse_args(sys.argv[sys.argv.index("--") + 1:] if "--" in sys.argv else [])

    path = os.path.abspath(args.asset)
    ext = os.path.splitext(path)[1].lower()
    meta = {"file": path, "ext": ext, "blender_version": ".".join(map(str, bpy.app.version)),
            "bbox": {"min": [0.0] * 3, "max": [0.0] * 3, "height": 0.0},
            "armatures": [], "actions": [], "shape_keys": {}, "materials": [],
            "meshes": 0, "polygons": 0, "kind": "splat" if ext in SPLAT_EXTS else "set", "errors": []}
    scene = compat.reset_scene()
    objects, view = [], None
    try:
        objects = compat.import_asset(path)
        found, view = collect(objects, ext)
        meta.update(found)
    except Exception as ex:
        traceback.print_exc()
        detail = str(ex).strip().removeprefix("Error: ") or type(ex).__name__
        meta["errors"].append(f"Blender could not read this file: {detail}. "
                              "Try exporting it again (.glb and .blend work best).")
    if args.thumb and view and not meta["errors"]:
        try:
            render_thumbnail(scene, os.path.abspath(args.thumb), objects, meta["kind"], view)
        except Exception as ex:
            traceback.print_exc()
            compat.warn(f"thumbnail failed ({type(ex).__name__}: {ex})")

    out = os.path.abspath(args.out)
    os.makedirs(os.path.dirname(out), exist_ok=True)
    with open(out + ".tmp", "w", encoding="utf-8") as fh:  # atomic: the host never reads half a file
        json.dump(meta, fh, indent=1)
    os.replace(out + ".tmp", out)


if __name__ == "__main__":
    main()
