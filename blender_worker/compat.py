"""Blender version compatibility layer (4.2 LTS -> 5.3).

Every bpy call whose name, enum value or location changed between releases
lives in this module; the other worker modules go through these wrappers and
never touch a version-sensitive API directly. What moved, and when:

  * EEVEE engine id        'BLENDER_EEVEE_NEXT' (4.2-4.5) -> 'BLENDER_EEVEE' (5.0+)
  * Compositor             scene.node_tree + Composite node (4.x) ->
                           scene.compositing_node_group + Group Output (5.0+);
                           node options became input sockets; MixRGB -> ShaderNodeMix
  * Actions                action.fcurves (<=4.3) -> layered actions with slots /
                           channelbags (4.4+, the legacy accessor is gone in 5.0)
  * Sky texture            'NISHITA' -> 'MULTIPLE_SCATTERING' (5.0+)
  * Image output           image_settings.media_type must be 'IMAGE' (5.0+)
  * Importers              wm.fbx_import (5.0+), wm.spz_import Gaussian splats (5.3+)
  * use_nodes              deprecated on materials / worlds (always node based, 5.0+)

Verified against Blender 5.3.0. Cosmetic features (bloom, vignette, GPU
selection...) fail soft: they emit a warning event and the render carries on.
"""
from __future__ import annotations

import json
import os
import warnings

import bpy

VERSION = tuple(bpy.app.version)
EVENT_PREFIX = "@@CINERIG "


# ------------------------------------------------------------------ events
def emit(event: str, **data) -> None:
    """Progress line for the host process (parsed by core.pipeline.run_blender)."""
    print(EVENT_PREFIX + json.dumps({"event": event, **data}), flush=True)


def warn(message: str) -> None:
    emit("warning", message=message)


def at_least(major: int, minor: int = 0) -> bool:
    return VERSION[:2] >= (major, minor)


def _set(obj, attr: str, value) -> bool:
    """setattr that tolerates a property or enum value missing in this version."""
    if obj is None or not hasattr(obj, attr):
        return False
    try:
        setattr(obj, attr, value)
        return True
    except (TypeError, AttributeError, ValueError):
        return False


def has_op(module: str, name: str) -> bool:
    return name in dir(getattr(bpy.ops, module))


# ------------------------------------------------------------------ scene / render
def reset_scene() -> bpy.types.Scene:
    bpy.ops.wm.read_factory_settings(use_empty=True)
    return bpy.context.scene


def set_engine(scene, engine: str) -> str:
    """engine: 'EEVEE' or 'CYCLES' -> the real engine id that was set."""
    names = ["CYCLES"] if engine.upper() == "CYCLES" else ["BLENDER_EEVEE_NEXT", "BLENDER_EEVEE"]
    for name in names:
        if _set(scene.render, "engine", name):
            return name
    raise RuntimeError(f"render engine '{engine}' is not available in Blender {bpy.app.version_string}")


def set_png_output(scene) -> None:
    s = scene.render.image_settings
    _set(s, "media_type", "IMAGE")  # 5.0+: must be set before file_format
    s.file_format = "PNG"
    s.color_mode = "RGB"
    _set(s, "color_depth", "8")
    _set(s, "compression", 15)


def enable_cycles_gpu(scene) -> str:
    """Pick the best Cycles GPU backend; fall back to CPU. Returns what is used."""
    try:
        prefs = bpy.context.preferences.addons["cycles"].preferences
        for kind in ("OPTIX", "CUDA", "HIP", "ONEAPI", "METAL"):
            if not _set(prefs, "compute_device_type", kind):
                continue
            (getattr(prefs, "refresh_devices", None) or prefs.get_devices)()
            gpus = [d for d in prefs.devices if d.type == kind]
            if gpus:
                for d in prefs.devices:
                    d.use = d.type == kind
                scene.cycles.device = "GPU"
                return kind
    except Exception as ex:  # no cycles add-on, no GPU, driver trouble...
        warn(f"Cycles GPU not available ({ex}); rendering on CPU")
    _set(scene.cycles, "device", "CPU")
    return "CPU"


def configure_render(scene, r: dict) -> str:
    """Apply a plan['render'] block. Returns the engine id in use."""
    engine = set_engine(scene, r["engine"])
    rd = scene.render
    rd.resolution_x, rd.resolution_y, rd.resolution_percentage = int(r["width"]), int(r["height"]), 100
    rd.fps, rd.fps_base = int(r["fps"]), 1.0
    rd.film_transparent = False
    blur = bool(r.get("motion_blur"))
    _set(rd, "use_motion_blur", blur)
    # START: the shutter only looks forward, so a blurred frame never samples
    # the previous shot across a cut.
    _set(rd, "motion_blur_position", "START")
    _set(rd, "motion_blur_shutter", 0.5)
    set_png_output(scene)
    samples = int(r.get("samples", 16))
    if engine == "CYCLES":
        c = scene.cycles
        c.samples = samples
        _set(c, "use_adaptive_sampling", True)
        _set(c, "use_denoising", bool(r.get("denoise", True)))
        _set(c, "denoiser", "OPENIMAGEDENOISE")
        enable_cycles_gpu(scene)
    else:
        e = scene.eevee
        final = bool(r.get("raytracing"))
        _set(e, "taa_render_samples", samples)
        _set(e, "use_raytracing", final)
        _set(e, "use_shadows", True)
        _set(e, "use_volumetric_shadows", bool(r.get("volumetrics", True)))
        _set(e, "volumetric_tile_size", "4" if final else "16")
        _set(e, "volumetric_samples", 96 if final else 32)
        _set(e, "volumetric_end", 80.0)
        _set(e, "motion_blur_steps", 4 if blur else 1)
        _set(e, "use_gtao", True)  # 4.1 and older only; harmless elsewhere
    return engine


def set_view(scene, look: str = "None", exposure: float = 0.0, gamma: float = 1.0,
             temperature: float | None = None, tint: float | None = None) -> None:
    """AgX view transform + a look. `look` is the short name, e.g. 'High Contrast'."""
    vs = scene.view_settings
    for view in ("AgX", "Filmic", "Standard"):
        if _set(vs, "view_transform", view):
            break
    for candidate in (f"AgX - {look}", look, f"{look} Contrast", "None"):
        if _set(vs, "look", candidate):
            break
    vs.exposure, vs.gamma = exposure, gamma
    if temperature is not None and _set(vs, "use_white_balance", True):  # 4.3+
        _set(vs, "white_balance_temperature", temperature)
        _set(vs, "white_balance_tint", tint or 10.0)


def render_still(scene, filepath: str) -> None:
    """Render the current frame to `filepath` (PNG)."""
    scene.render.filepath = os.path.abspath(str(filepath))
    bpy.ops.render.render(write_still=True)


def save_blend(path: str) -> bool:
    try:
        bpy.ops.wm.save_as_mainfile(filepath=os.path.abspath(str(path)), copy=True, compress=True)
        return True
    except Exception as ex:
        warn(f"could not save scene.blend ({ex})")
        return False


# ------------------------------------------------------------------ collections
def collection(scene, name: str) -> bpy.types.Collection:
    """Get or create a top-level collection of the scene."""
    coll = bpy.data.collections.get(name)
    if coll is None:
        coll = bpy.data.collections.new(name)
    if coll.name not in scene.collection.children:
        scene.collection.children.link(coll)
    return coll


def move_to_collection(objects, coll) -> None:
    for ob in objects:
        for old in list(ob.users_collection):
            old.objects.unlink(ob)
        coll.objects.link(ob)


# ------------------------------------------------------------------ nodes: materials / world
def _ensure_nodes(datablock) -> None:
    tree = getattr(datablock, "node_tree", None)
    if tree is None or not tree.nodes:
        with warnings.catch_warnings():  # use_nodes is deprecated (5.0+) but still needed on 4.x
            warnings.simplefilter("ignore")
            _set(datablock, "use_nodes", True)


def new_material(name: str):
    """-> (material, Principled BSDF node, Material Output node)."""
    mat = bpy.data.materials.new(name)
    _ensure_nodes(mat)
    nodes = mat.node_tree.nodes
    return mat, principled(mat), next(n for n in nodes if n.type == "OUTPUT_MATERIAL")


def principled(mat):
    tree = getattr(mat, "node_tree", None)
    return next((n for n in tree.nodes if n.type == "BSDF_PRINCIPLED"), None) if tree else None


def new_world(name: str):
    """-> (world, Background node, World Output node)."""
    world = bpy.data.worlds.new(name)
    _ensure_nodes(world)
    nodes = world.node_tree.nodes
    return (world, next(n for n in nodes if n.type == "BACKGROUND"),
            next(n for n in nodes if n.type == "OUTPUT_WORLD"))


def sky_texture(node_tree, sun_elevation: float = 0.6, sun_rotation: float = 0.0):
    """Physical sky node with whichever model this Blender has. Angles in radians."""
    node = node_tree.nodes.new("ShaderNodeTexSky")
    for kind in ("MULTIPLE_SCATTERING", "NISHITA", "HOSEK_WILKIE"):
        if _set(node, "sky_type", kind):
            break
    _set(node, "sun_elevation", sun_elevation)
    _set(node, "sun_rotation", sun_rotation)
    return node


def set_input(node, name: str, value) -> bool:
    """Set a node option that is an input socket in new versions and a plain
    property ('Glare Type' -> node.glare_type) in old ones. Sockets can share a
    name with different types (Lift float / Lift color): the first that accepts
    the value wins."""
    for sock in node.inputs:
        if sock.name == name and not sock.is_linked and hasattr(sock, "default_value"):
            try:
                sock.default_value = value
                return True
            except (TypeError, ValueError):
                continue
    return _set(node, name.lower().replace(" ", "_"), value)


# ------------------------------------------------------------------ compositor
class Compositor:
    """Builds the post chain: Render Layers -> effects -> output. Each effect is
    optional and fails soft, so a compositor API change can never kill a render."""

    def __init__(self, scene):
        self.scene, self.ok = scene, False
        try:
            scene.render.use_compositing = True
            if hasattr(scene, "compositing_node_group"):  # 5.0+
                tree = bpy.data.node_groups.new("CineRig Look", "CompositorNodeTree")
                tree.interface.new_socket(name="Image", in_out="OUTPUT", socket_type="NodeSocketColor")
                scene.compositing_node_group = tree
                out = tree.nodes.new("NodeGroupOutput")
            else:  # 4.x
                scene.use_nodes = True
                tree = scene.node_tree
                tree.nodes.clear()
                out = tree.nodes.new("CompositorNodeComposite")
            layers = tree.nodes.new("CompositorNodeRLayers")
            _set(layers, "scene", scene)
            self.tree, self.out, self.head = tree, out, layers.outputs["Image"]
            self._link_out()
            # Measured on 5.3 headless @720p: the GPU compositor adds ~2 s per frame
            # (readback), the CPU one ~0.3 s for the whole chain.
            _set(scene.render, "compositor_device", "CPU")
            self.ok = True
        except Exception as ex:
            warn(f"compositor unavailable ({ex}); rendering without post effects")

    def _link_out(self) -> None:
        for link in list(self.out.inputs[0].links):
            self.tree.links.remove(link)
        self.tree.links.new(self.head, self.out.inputs[0])

    def _chain(self, node, socket="Image") -> None:
        self.tree.links.new(self.head, node.inputs[socket])
        self.head = node.outputs[0]
        self._link_out()

    def _effect(self, name: str, build) -> bool:
        if not self.ok:
            return False
        head = self.head
        try:
            build()
            return True
        except Exception as ex:
            self.head = head
            self._link_out()
            warn(f"post effect '{name}' skipped ({ex})")
            return False

    def bloom(self, strength: float = 0.5, threshold: float = 1.0, size: float = 0.5) -> bool:
        def build():
            n = self.tree.nodes.new("CompositorNodeGlare")
            if not set_input(n, "Type", "Bloom"):
                _set(n, "glare_type", "BLOOM") or _set(n, "glare_type", "FOG_GLOW")
            set_input(n, "Quality", "Medium") or _set(n, "quality", "MEDIUM")
            set_input(n, "Threshold", threshold)
            set_input(n, "Strength", strength) or _set(n, "mix", strength - 1.0)
            set_input(n, "Size", size) or _set(n, "size", 8)
            self._chain(n)
        return self._effect("bloom", build)

    def vignette(self, amount: float = 0.3) -> bool:
        """Darken the corners: a blurred ellipse multiplied over the picture."""
        def build():
            nodes, links = self.tree.nodes, self.tree.links
            w, h = self.scene.render.resolution_x, self.scene.render.resolution_y
            mask = nodes.new("CompositorNodeEllipseMask")
            if not set_input(mask, "Size", (0.95, 0.95)):
                mask.width, mask.height = 0.95, 0.95
            blur = nodes.new("CompositorNodeBlur")
            radius = 0.22 * max(w, h)
            if not set_input(blur, "Size", (radius, radius)):
                _set(blur, "filter_type", "FAST_GAUSS")
                blur.size_x = blur.size_y = int(radius)
            links.new(mask.outputs[0], blur.inputs[0])
            try:  # 5.0+: the shader Mix node replaced MixRGB in the compositor
                mix = nodes.new("ShaderNodeMix")
                mix.data_type, mix.blend_type = "RGBA", "MULTIPLY"
                fac, a, b, out = mix.inputs[0], mix.inputs[6], mix.inputs[7], mix.outputs[2]
            except RuntimeError:
                mix = nodes.new("CompositorNodeMixRGB")
                mix.blend_type = "MULTIPLY"
                fac, a, b, out = mix.inputs[0], mix.inputs[1], mix.inputs[2], mix.outputs[0]
            fac.default_value = amount
            links.new(self.head, a)
            links.new(blur.outputs[0], b)
            self.head = out
            self._link_out()
        return self._effect("vignette", build)

    def grade(self, lift=(1, 1, 1), gamma=(1, 1, 1), gain=(1, 1, 1), saturation: float = 1.0) -> bool:
        """Lift/gamma/gain colour balance (RGB triples around 1.0) + saturation."""
        def build():
            n = self.tree.nodes.new("CompositorNodeColorBalance")
            set_input(n, "Type", "Lift/Gamma/Gain") or _set(n, "correction_method", "LIFT_GAMMA_GAIN")
            for name, rgb in (("Lift", lift), ("Gamma", gamma), ("Gain", gain)):
                set_input(n, name, (*rgb, 1.0)) or _set(n, name.lower(), tuple(rgb))
            self._chain(n)
            if abs(saturation - 1.0) > 1e-3:
                sat = self.tree.nodes.new("CompositorNodeHueSat")
                set_input(sat, "Saturation", saturation)
                self._chain(sat)
        return self._effect("grade", build)


# ------------------------------------------------------------------ import / export
def supports_splats() -> bool:
    return has_op("wm", "spz_import")


def import_asset(path: str) -> list:
    """Import any supported asset file; returns the new objects (linked to the
    active scene's root collection for .blend files)."""
    path = os.path.abspath(str(path))  # Blender resolves relative paths against the drive root
    ext = os.path.splitext(path)[1].lower()
    before = set(bpy.data.objects)
    if ext == ".blend":
        with bpy.data.libraries.load(path, link=False) as (src, dst):
            dst.objects = list(src.objects)
            dst.actions = list(src.actions)  # also clips kept alive only by a fake user
        for ob in dst.objects:
            if ob is not None:
                bpy.context.scene.collection.objects.link(ob)
    elif ext in (".glb", ".gltf"):
        bpy.ops.import_scene.gltf(filepath=path)
    elif ext == ".fbx":
        if has_op("import_scene", "fbx"):  # the long-standing importer (Mixamo-proven)
            bpy.ops.import_scene.fbx(filepath=path)
        else:
            bpy.ops.wm.fbx_import(filepath=path)
    elif ext == ".obj":
        bpy.ops.wm.obj_import(filepath=path)
    elif ext in (".usd", ".usda", ".usdc", ".usdz"):
        bpy.ops.wm.usd_import(filepath=path)
    elif ext == ".ply":
        bpy.ops.wm.ply_import(filepath=path)
    elif ext == ".spz":
        if not supports_splats():
            raise RuntimeError("Gaussian splat (.spz) files need Blender 5.3 or newer")
        bpy.ops.wm.spz_import(filepath=path)
    else:
        raise RuntimeError(f"unsupported asset type '{ext}'")
    return [o for o in bpy.data.objects if o not in before]


def import_actions(path: str) -> list:
    """Import an animation clip file and keep only its actions (objects are removed)."""
    before = set(bpy.data.actions)
    for ob in import_asset(path):
        bpy.data.objects.remove(ob, do_unlink=True)
    new = [a for a in bpy.data.actions if a not in before]
    for a in new:
        a.use_fake_user = True
    return new


def export_glb(path: str, selected_only: bool = False) -> None:
    bpy.ops.export_scene.gltf(filepath=os.path.abspath(str(path)), export_format="GLB", use_selection=selected_only,
                              export_animations=True, export_morph=True, export_skins=True)


def export_fbx(path: str, selected_only: bool = False) -> None:
    bpy.ops.export_scene.fbx(filepath=os.path.abspath(str(path)), use_selection=selected_only, add_leaf_bones=False)


def export_usd(path: str, selected_only: bool = False) -> None:
    bpy.ops.wm.usd_export(filepath=os.path.abspath(str(path)), selected_objects_only=selected_only)


# ------------------------------------------------------------------ animation data
def action_fcurves(action, slot=None) -> list:
    """All F-curves of an action (optionally only those of one slot)."""
    if action is None:
        return []
    if hasattr(action, "layers"):  # layered actions, 4.4+
        out = []
        for layer in action.layers:
            for strip in layer.strips:
                if slot is not None:
                    bag = strip.channelbag(slot)
                    out += list(bag.fcurves) if bag else []
                else:
                    for s in action.slots:
                        bag = strip.channelbag(s)
                        out += list(bag.fcurves) if bag else []
        return out
    return list(action.fcurves)


def fcurves_of(id_block) -> list:
    """F-curves currently animating an ID (object, shape-key block, camera data...)."""
    ad = getattr(id_block, "animation_data", None)
    if not ad or not ad.action:
        return []
    return action_fcurves(ad.action, getattr(ad, "action_slot", None))


def assign_action(id_block, action) -> None:
    """Make `action` the active action of an ID, choosing a compatible slot (4.4+)."""
    ad = id_block.animation_data or id_block.animation_data_create()
    ad.action = action
    if action is not None and hasattr(ad, "action_slot") and ad.action_slot is None:
        slots = list(getattr(ad, "action_suitable_slots", []))
        if slots:
            ad.action_slot = slots[0]


def nla_strip(id_block, track, name: str, start: int, action):
    """Add an NLA strip and bind it to a slot of the action that fits this ID."""
    strip = track.strips.new(name, int(start), action)
    if hasattr(strip, "action_slot") and strip.action_slot is None:
        slots = list(getattr(strip, "action_suitable_slots", []))
        if slots:
            strip.action_slot = slots[0]
    return strip


def action_range(action) -> tuple[float, float]:
    start, end = action.frame_range
    return float(start), float(end)


def set_interpolation(id_block, interpolation: str = "LINEAR", path_contains: str | None = None) -> None:
    """Set the interpolation of every keyframe animating an ID."""
    for fc in fcurves_of(id_block):
        if path_contains is None or path_contains in fc.data_path:
            for kp in fc.keyframe_points:
                kp.interpolation = interpolation


def add_noise(fcurve, strength: float, scale: float, phase: float = 0.0, depth: int = 1):
    """Procedural wobble on an F-curve (handheld camera, idle sway)."""
    mod = fcurve.modifiers.new("NOISE")
    mod.strength, mod.scale, mod.phase, mod.depth = strength, scale, phase, depth
    return mod
