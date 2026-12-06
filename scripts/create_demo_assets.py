"""Procedural built-in demo assets: the toon robot "demo_hero" (rig, facial shape
keys, five actions; saved as .blend and .glb) and the film set "demo_studio".

    blender --background --factory-startup --python-exit-code 1 \
            --python scripts/create_demo_assets.py -- --out <assets dir>

Conventions: Z up, 1 unit = 1 m, the character faces -Y with its feet on Z=0.
  Jaw bone   a POSITIVE rotation about its local X axis opens the mouth.
  Eye bones  local Y looks forward, local Z is up (+Z turn = look to the character's left).
Everything is deterministic: there is no randomness in the character and the
set dressing is seeded from fixed strings.
"""
from __future__ import annotations

import argparse
import ast
import random
import sys
import zlib
from math import acos, atan2, cos, pi, radians, sin, sqrt
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

import bmesh  # noqa: E402
import bpy  # noqa: E402
from mathutils import Euler, Matrix, Quaternion, Vector as V  # noqa: E402

from blender_worker import compat  # noqa: E402

# The asset contract lives in core/demo.py, which cannot be imported here
# (it pulls in pydantic, missing from Blender's Python): read its literals.
CONTRACT = {n.targets[0].id: ast.literal_eval(n.value)
            for n in ast.parse((ROOT / "core" / "demo.py").read_text(encoding="utf-8")).body
            if isinstance(n, ast.Assign) and n.targets[0].id.startswith("DEMO_")}
BONE_NAMES, KEY_NAMES, ACTIONS = CONTRACT["DEMO_BONES"], CONTRACT["DEMO_SHAPE_KEYS"], CONTRACT["DEMO_ACTIONS"]
SIDES = (("L", 1), ("R", -1))
MATS: dict = {}


# ------------------------------------------------------------------ small maths
def lin(a, b, n):
    return [a + (b - a) * i / (n - 1) for i in range(n)]


def cosine(n, lim=1.0):
    """n+1 values from -lim to lim, denser at both ends (round outlines)."""
    return [-lim * cos(pi * i / n) for i in range(n + 1)]


def smooth(u):
    u = min(max(u, 0.0), 1.0)
    return u * u * (3 - 2 * u)


def rot(axis, deg):
    return Matrix.Rotation(radians(deg), 4, axis)


def aim(a, b):
    """Matrix with its origin at a and local +Z pointing at b."""
    return Matrix.Translation(a) @ V((0, 0, 1)).rotation_difference(V(b) - V(a)).to_matrix().to_4x4()


# ------------------------------------------------------------------ geometry generators -> (verts, faces)
def grid(rows, wrap=False, loop=False):
    """Quad sheet through rows of points. Rows top to bottom and points left to
    right as seen from -Y give faces that look at -Y."""
    n, m = len(rows[0]), len(rows)
    faces = []
    for j in range(m if loop else m - 1):
        for i in range(n if wrap else n - 1):
            a, b, k = j * n + i, j * n + (i + 1) % n, ((j + 1) % m - j) * n
            faces.append((a, a + k, b + k, b))
    return [V(p) for r in rows for p in r], faces


def lathe(profile, seg=20):
    """Revolve (radius, z) pairs around Z; radius 0 closes the end."""
    ring = [(cos(2 * pi * i / seg), sin(2 * pi * i / seg)) for i in range(seg)]
    return grid([[(r * c, r * s, z) for c, s in ring] for r, z in profile], wrap=True)


def blob(rx, ry, rz, power=2.0, n=10):
    """Superellipsoid: power 2 is an ellipsoid, higher powers approach a rounded box."""
    rows = []
    for j in range(n + 1):
        row = []
        for i in range(2 * n):
            d = (sin(pi * j / n) * cos(pi * i / n), sin(pi * j / n) * sin(pi * i / n), cos(pi * j / n))
            t = sum(abs(c / r) ** power for c, r in zip(d, (rx, ry, rz))) ** (-1 / power)
            row.append((d[0] * t, d[1] * t, d[2] * t))
        rows.append(row)
    return grid(rows, wrap=True)


def tube(path, radius, seg=8):
    """Sweep a circle along a polyline (cables, poles); the ends are closed."""
    pts, rows = [V(p) for p in path], []
    for i, p in enumerate(pts):
        t = (pts[min(i + 1, len(pts) - 1)] - pts[max(i - 1, 0)]).normalized()
        side = t.cross(V((0, 0, 1)))
        side = side.normalized() if side.length > 1e-4 else V((1, 0, 0))
        up = side.cross(t)
        rows.append([p + radius * (cos(2 * pi * k / seg) * side + sin(2 * pi * k / seg) * up) for k in range(seg)])
    return grid([[pts[0]] * seg] + rows + [[pts[-1]] * seg], wrap=True)


def box(sx, sy, sz, bevel=0.006):
    bm = bmesh.new()
    bmesh.ops.create_cube(bm, size=1.0)
    bmesh.ops.scale(bm, vec=(sx, sy, sz), verts=bm.verts)
    if bevel:
        bmesh.ops.bevel(bm, geom=bm.edges[:], offset=bevel, segments=1, affect="EDGES")
    bm.verts.index_update()
    part = [v.co.copy() for v in bm.verts], [[v.index for v in f.verts] for f in bm.faces]
    bm.free()
    return part


class Build:
    """Collects parts into one mesh object with per-face materials and bone weights."""

    def __init__(self):
        self.verts, self.faces, self.mats, self.weights, self.closed = [], [], [], [], []

    def add(self, part, mat, bone=None, at=None, mirror=False, closed=True):
        """mat: one material name or one per face. bone: a bone name, or per
        vertex {bone: weight}. mirror: flip the part to the -X side."""
        verts, faces = part
        m = at if isinstance(at, Matrix) else Matrix.Translation(at or (0, 0, 0))
        base = len(self.verts)
        for v in verts:
            p = m @ V(v)
            self.verts.append(V((-p.x, p.y, p.z)) if mirror else p)
        self.weights += bone if isinstance(bone, list) else [bone] * len(verts)
        for k, f in enumerate(faces):
            f = [base + i for i in f]
            self.faces.append(f[::-1] if mirror else f)
            self.mats.append(mat[k] if isinstance(mat, list) else mat)
            self.closed.append(closed)

    def pair(self, part, mat, bone=None, at=None, closed=True):
        """Add a left-side part and its mirror image; '#' in the bone name becomes L / R."""
        for side, _ in SIDES:
            self.add(part, mat, bone and bone.replace("#", side), at, side == "R", closed)

    def bar(self, a, b, w, d, mat, bevel=0.004):
        """A box-section beam from a to b."""
        a, b = V(a), V(b)
        self.add(box(w, d, (b - a).length, bevel), mat, at=aim((a + b) / 2, b))

    def obj(self, name, coll, rig=None, hard=40.0):
        """hard: crease angle in degrees; None keeps the vertex order untouched
        and everything smooth (shape-key meshes)."""
        me = bpy.data.meshes.new(name)
        me.from_pydata(self.verts, [], self.faces)
        names = list(dict.fromkeys(self.mats))
        for n in names:
            me.materials.append(MATS[n])
        me.polygons.foreach_set("material_index", [names.index(m) for m in self.mats])
        ob = bpy.data.objects.new(name, me)
        coll.objects.link(ob)
        groups: dict = {}
        for i, w in enumerate(self.weights):
            for bone, weight in (w.items() if isinstance(w, dict) else [(w, 1.0)] if w else []):
                if weight > 0:
                    groups.setdefault(bone, {}).setdefault(round(weight, 4), []).append(i)
        for bone, by_weight in groups.items():
            vg = ob.vertex_groups.new(name=bone)
            for weight, idx in by_weight.items():
                vg.add(idx, weight, "REPLACE")
        if hard is None:
            me.shade_smooth()
        else:  # fix the winding of closed shells, weld lathe poles, crease hard edges
            bm = bmesh.new()
            bm.from_mesh(me)
            bmesh.ops.recalc_face_normals(bm, faces=[f for f, c in zip(bm.faces, self.closed) if c])
            bmesh.ops.remove_doubles(bm, verts=bm.verts[:], dist=1e-4)
            for f in bm.faces:
                f.smooth = True
            for e in bm.edges:
                e.smooth = len(e.link_faces) == 2 and e.calc_face_angle() < radians(hard)
            bm.to_mesh(me)
            bm.free()
        if rig:
            ob.parent = rig
            ob.modifiers.new("Armature", "ARMATURE").object = rig
        return ob


# ------------------------------------------------------------------ materials
def material(name, color, rough=0.5, metal=0.0, coat=0.0, glow=0.0, wear=0.0, scale=7.0, bump=0.0004):
    """Principled material; wear > 0 adds procedural grime: a large noise darkens
    and roughens patches, a fine one bumps the surface."""
    mat, bsdf, _ = compat.new_material(name)
    i = bsdf.inputs
    i["Base Color"].default_value = (*color, 1)
    i["Roughness"].default_value, i["Metallic"].default_value = rough, metal
    i["Coat Weight"].default_value, i["Coat Roughness"].default_value = coat, 0.1
    if glow:
        i["Emission Color"].default_value, i["Emission Strength"].default_value = (*color, 1), glow
    if wear:
        tree = mat.node_tree
        new, link = tree.nodes.new, tree.links.new
        coords = new("ShaderNodeTexCoord").outputs["Object"]
        big, fine = new("ShaderNodeTexNoise"), new("ShaderNodeTexNoise")
        for node, s, detail in ((big, scale, 8.0), (fine, scale * 30, 3.0)):
            node.inputs["Scale"].default_value, node.inputs["Detail"].default_value = s, detail
            node.inputs["Roughness"].default_value = 0.65
            link(coords, node.inputs["Vector"])
        mask = new("ShaderNodeMapRange")
        mask.inputs[1].default_value, mask.inputs[2].default_value = 0.42, 0.72
        link(big.outputs[0], mask.inputs[0])
        tint = new("ShaderNodeMix")
        tint.data_type = "RGBA"
        tint.inputs[6].default_value = (*color, 1)
        tint.inputs[7].default_value = (*(c * (1 - 0.5 * wear) for c in color), 1)
        link(mask.outputs[0], tint.inputs[0])
        link(tint.outputs[2], i["Base Color"])
        gloss = new("ShaderNodeMapRange")
        gloss.inputs[3].default_value, gloss.inputs[4].default_value = rough, min(1.0, rough + 0.4 * wear)
        link(mask.outputs[0], gloss.inputs[0])
        link(gloss.outputs[0], i["Roughness"])
        relief = new("ShaderNodeBump")
        relief.inputs["Strength"].default_value, relief.inputs["Distance"].default_value = 1.0, bump
        link(fine.outputs[0], relief.inputs["Height"])
        link(relief.outputs[0], i["Normal"])
    MATS[name] = mat


def striped(name, a, b, scale):
    """Diagonal two-colour stripes (hazard tape, clapper sticks)."""
    mat, bsdf, _ = compat.new_material(name)
    tree = mat.node_tree
    wave, cut, mix = tree.nodes.new("ShaderNodeTexWave"), tree.nodes.new("ShaderNodeMath"), tree.nodes.new("ShaderNodeMix")
    wave.bands_direction, wave.inputs["Scale"].default_value = "DIAGONAL", scale
    cut.operation, cut.inputs[1].default_value = "GREATER_THAN", 0.5
    mix.data_type = "RGBA"
    mix.inputs[6].default_value, mix.inputs[7].default_value = (*a, 1), (*b, 1)
    tree.links.new(tree.nodes.new("ShaderNodeTexCoord").outputs["Object"], wave.inputs["Vector"])
    tree.links.new(wave.outputs["Factor"], cut.inputs[0])
    tree.links.new(cut.outputs[0], mix.inputs[0])
    tree.links.new(mix.outputs[2], bsdf.inputs["Base Color"])
    bsdf.inputs["Roughness"].default_value = 0.55
    MATS[name] = mat


# ================================================================== CHARACTER
# The head is a surface of revolution around the X axis through HC (round from
# the side, a soft squircle from the front), and HC is also the jaw pivot: every
# mouth part can slide over the face by a pure rotation, so the Jaw bone and the
# viseme shape keys open the mouth in exactly the same way.
HC, HR, HX, HP, PLATE = V((0, 0, 1.415)), 0.205, 0.25, 3.2, 0.008


def on_head(x, v, off=0.0):
    """Face coordinates -> armature space: x across, v metres up the head's arc
    from straight ahead, off metres above the skull."""
    r = HR * max(1e-9, 1 - abs(x / HX) ** HP) ** (1 / HP) + off
    return HC + V((x, -r * cos(v / HR), r * sin(v / HR)))


EYE_X, EYE_V, EYE_R, RIM_IN, RIM_OUT, MOUTH_V = 0.088, 0.052, 0.058, 0.060, 0.074, -0.07
_eye = on_head(EYE_X, EYE_V, PLATE)
EYE_Y, EYE_Z = _eye.y - 0.032, _eye.z            # front plane and height of the goggles
EYE_C = V((EYE_X, EYE_Y + 0.008 + EYE_R, EYE_Z))  # eyeball centre
ARM = V((sin(radians(12)), 0, -cos(radians(12))))  # relaxed A-pose
SHOULDER = V((0.215, 0, 1.12))
ELBOW, WRIST = SHOULDER + 0.25 * ARM, SHOULDER + 0.48 * ARM
HIP, KNEE, ANKLE, HIPS = V((0.10, 0, 0.74)), V((0.10, 0, 0.42)), V((0.10, 0, 0.10)), V((0, 0, 0.80))
BONES = {  # left side and centre: name -> (head, tail, parent)
    "Hips": (HIPS, (0, 0, 0.90), None), "Spine": ((0, 0, 0.90), (0, 0, 1.0), "Hips"),
    "Chest": ((0, 0, 1.0), (0, 0, 1.17), "Spine"), "Neck": ((0, 0, 1.17), (0, 0, 1.24), "Chest"),
    "Head": ((0, 0, 1.24), (0, 0, 1.62), "Neck"), "Jaw": (HC, on_head(0, MOUTH_V - 0.035), "Head"),
    "Eye.L": (EYE_C, EYE_C + V((0, -0.08, 0)), "Head"),
    "UpperArm.L": (SHOULDER, ELBOW, "Chest"), "LowerArm.L": (ELBOW, WRIST, "UpperArm.L"),
    "Hand.L": (WRIST, WRIST + 0.13 * ARM, "LowerArm.L"),
    "UpperLeg.L": (HIP, KNEE, "Hips"), "LowerLeg.L": (KNEE, ANKLE, "UpperLeg.L"),
    "Foot.L": (ANKLE, (0.10, -0.16, 0.03), "LowerLeg.L"),
}

# Face parameters; every shape key is the same face rebuilt with some of them changed.
REST = dict(jaw=0.0, mw=0.075, lift=0.012, up=0.0, lo=0.0, lip=0.0085, pucker=0.0, teeth_u=0.0, teeth_l=0.0,
            bite=0.0, tongue=0.0, lid=0.2, lid_lo=0.07, brow=0.0, brow_tilt=0.0, pupil=1.0)
KEYS = {  # jaw in degrees, the rest in metres on the face
    "viseme_A": dict(mw=0.062, lift=0.002, lip=0.005),                                       # M B P: pressed shut
    "viseme_B": dict(jaw=3.2, mw=0.086, up=0.003, teeth_u=0.006, teeth_l=0.005),              # clenched teeth
    "viseme_C": dict(jaw=8.0, mw=0.078, lift=0.008, up=0.002, teeth_u=0.007, teeth_l=0.003, tongue=0.004),   # eh
    "viseme_D": dict(jaw=15.5, mw=0.074, lift=0.006, up=0.005, teeth_u=0.008, teeth_l=0.004, tongue=0.009),  # ah
    "viseme_E": dict(jaw=9.5, mw=0.05, lift=0.0, up=0.003, pucker=0.5),                       # oh
    "viseme_F": dict(jaw=4.5, mw=0.03, lift=0.0, up=0.002, pucker=1.0),                       # oo
    "viseme_G": dict(jaw=2.0, mw=0.07, lift=0.004, up=0.006, lo=-0.004, teeth_u=0.011, bite=0.012),  # f v
    "viseme_H": dict(jaw=9.0, mw=0.07, lift=0.006, up=0.003, teeth_u=0.006, tongue=0.03),     # l: tongue up
    "Blink": dict(lid=0.86, lid_lo=0.14),
    "browUp": dict(brow=0.028, brow_tilt=-7.0),
    "browDown": dict(brow=-0.016, brow_tilt=17.0),
    "smile": dict(lift=0.034, mw=0.09, lid_lo=0.3),
    "frown": dict(lift=-0.026, mw=0.07),
    "eyeWide": dict(lid=0.0, lid_lo=0.0, pupil=0.72, brow=0.01),
}


def face_parts(p) -> Build:
    """Every part of HeroFace for one parameter set. The topology never changes."""
    b = Build()
    jaw = radians(p["jaw"]) * HR  # jaw swing as arc length on the face
    ring = [2 * pi * i / 20 for i in range(20)]

    # eyeballs (turned by the Eye bones): pupil, glowing iris, white
    ap, ai = radians(22) * p["pupil"], radians(37) * p["pupil"]
    bands = lin(0.03, ap, 4) + lin(ap, ai, 3)[1:] + lin(ai, pi - 0.03, 10)[1:]
    eye = grid([[EYE_C + EYE_R * V((sin(a) * cos(t), -cos(a), sin(a) * sin(t))) for t in ring] for a in bands], wrap=True)
    b.pair(eye, ["Pupil"] * 60 + ["Iris"] * 40 + ["EyeWhite"] * 180, "Eye.#")

    # eyelids: shutters inside the goggle rims, squashed against the rim until they close
    r = RIM_IN + 0.004
    for close, sign, y in ((p["lid"], 1, EYE_Y + 0.004), (p["lid_lo"], -1, EYE_Y + 0.003)):
        rows = [[V((EYE_X + r * c, y - 0.003 * (1 - c * c), EYE_Z + sign * r * sqrt(1 - c * c) * (1 - 2 * close * t)))
                 for c in cosine(10, 0.975)] for t in lin(0, 1, 5)]
        b.pair(grid(rows[::sign]), "Paint", "Head", closed=False)

    # brows: rubber bars riding above the goggles
    ct, st = cos(radians(p["brow_tilt"])), sin(radians(p["brow_tilt"]))
    centre = V((EYE_X + 0.004, EYE_Y + 0.012, EYE_Z + RIM_OUT + 0.022 + p["brow"]))
    verts, faces = blob(0.052, 0.013, 0.013, 3.5, 8)
    bent = [(x, y, z - 3.5 * x * x) for x, y, z in verts]
    b.pair(([centre + V((x * ct - z * st, y, x * st + z * ct)) for x, y, z in bent], faces), "Rubber", "Head")

    # mouth: a rubber lip ring around a shallow relief of teeth and tongue
    mw, thick = p["mw"], p["lip"] * (1 + 0.35 * p["pucker"])

    def lip(s, upper):
        """Lip centreline at s = x / half-width -> (v, tube radius)."""
        arch = max(0.0, 1 - s * s) ** 0.6
        seam = MOUTH_V + p["lift"] * (s * s - 0.3)
        return seam + ((thick + p["up"]) if upper else -(thick + p["lo"])) * arch, thick * (0.55 + 0.45 * arch)

    rows, weights = [], []
    for k in range(36):
        s, c = cos(2 * pi * k / 36), sin(2 * pi * k / 36)
        v, rad = lip(s, c >= 0)
        w = min(max(0.5 - 2.0 * c, 0.0), 1.0)
        rows.append([on_head(mw * s + rad * cos(t) * s, v - jaw * w + rad * cos(t) * c,
                             PLATE + 0.45 * rad + 0.014 * p["pucker"] + rad * sin(t)) for t in ring[::2]])
        weights += [{"Head": 1 - w, "Jaw": w}] * 10
    b.add(grid(rows, wrap=True, loop=True), "Lip", weights)

    def patch(mat, cols, top, bottom, off, w_top, w_bottom, n=4, narrow=0.0):
        rows, weights = [], []
        for t in lin(0, 1, n):
            w = w_top + (w_bottom - w_top) * t
            rows.append([on_head(mw * s * (1 - narrow * (1 - t)), top(s) + (bottom(s) - top(s)) * t - jaw * w, off(s, t))
                         for s in cols])
            weights += [{"Head": 1 - w, "Jaw": w}] * len(cols)
        b.add(grid(rows), mat, weights, closed=False)

    def taper(s):
        return sqrt(1 - 0.6 * (s / 0.8) ** 2)

    teeth = lin(-0.8, 0.8, 9)
    patch("Mouth", cosine(12, 0.96), lambda s: lip(s, 1)[0], lambda s: lip(s, 0)[0], lambda s, t: PLATE + 0.002, 0, 1, n=5)
    patch("Teeth", teeth, lambda s: lip(s, 1)[0], lambda s: lip(s, 1)[0] - 0.8 * lip(s, 1)[1] - p["teeth_u"] * taper(s),
          lambda s, t: PLATE + 0.006 + p["bite"] * t, 0, 0)
    patch("Teeth", teeth, lambda s: lip(s, 0)[0] + 0.8 * lip(s, 0)[1] + p["teeth_l"] * taper(s), lambda s: lip(s, 0)[0],
          lambda s, t: PLATE + 0.0055, 1, 1)
    patch("Tongue", lin(-0.5, 0.5, 7), lambda s: lip(s, 0)[0] + 0.6 * lip(s, 0)[1] + p["tongue"] * (1 - 1.6 * s * s),
          lambda s: lip(s, 0)[0], lambda s, t: PLATE + 0.0028 + 0.0022 * (1 - 4 * s * s) * sin(pi * min(1, t + 0.35)),
          1, 1, n=5, narrow=0.3 * min(1.0, p["tongue"] / 0.03))
    return b


def build_rig(coll):
    arm = bpy.data.objects.new("HeroRig", bpy.data.armatures.new("HeroRig"))
    coll.objects.link(arm)
    bpy.context.view_layer.objects.active = arm
    bpy.ops.object.mode_set(mode="EDIT")
    for name in BONE_NAMES:
        head, tail, parent = BONES[name.replace(".R", ".L")]
        flip = V((-1, 1, 1)) if name.endswith(".R") else V((1, 1, 1))
        eb = arm.data.edit_bones.new(name)
        eb.head, eb.tail = V(head) * flip, V(tail) * flip
        if parent:
            eb.parent = arm.data.edit_bones[parent.replace(".L", name[-2:]) if parent.endswith(".L") else parent]
        if name == "Jaw":
            eb.align_roll((0, 0, -1))  # local X = armature +X: positive X rotation drops the chin
        elif name.startswith("Eye"):
            eb.align_roll((0, 0, 1))
    bpy.ops.object.mode_set(mode="OBJECT")
    if [b.name for b in arm.data.bones] != BONE_NAMES:
        raise SystemExit("demo rig does not match DEMO_BONES in core/demo.py")
    return arm


def build_body(coll, rig):
    b = Build()
    side_on = Matrix.Translation(HC) @ rot("Y", 90)  # lathe axis -> head X axis
    # head: skull, face plate, goggles, ear hubs, antenna
    b.add(lathe([(HR * max(0.0, 1 - abs(x / HX) ** HP) ** (1 / HP), x) for x in cosine(28, HX)], 48), "Paint", "Head", side_on)
    v_top, v_bot, rows = 0.150, -0.200, []
    for u in [-1.03] + cosine(20, 0.985) + [1.03]:  # the outermost rows / columns dive into the skull: a thick plate edge
        half = 0.195 * (1 - min(abs(u), 0.985) ** 3) ** (1 / 3)
        rows.append([on_head(half * c, (v_top + v_bot) / 2 - u * (v_top - v_bot) / 2,
                             -0.004 if max(abs(u), abs(c)) > 1 else PLATE) for c in [-1.04] + cosine(22) + [1.04]])
    b.add(grid(rows), "Cream", "Head", closed=False)
    goggle = Matrix.Translation((EYE_X, EYE_Y, EYE_Z)) @ rot("X", -90)  # lathe axis -> into the head
    b.pair(lathe([(RIM_IN, 0.03), (RIM_IN, 0.003), (RIM_IN + 0.003, 0), (RIM_OUT - 0.004, 0), (RIM_OUT, 0.004),
                  (RIM_OUT, 0.014), (RIM_OUT - 0.006, 0.018), (RIM_OUT - 0.006, 0.09)], 32), "Metal", "Head", goggle)
    b.add(tube([(-0.022, EYE_Y + 0.03, EYE_Z), (0.022, EYE_Y + 0.03, EYE_Z)], 0.009), "Metal", "Head")
    b.pair(grid([[on_head(x, EYE_V + dv, 0.004) for x in lin(0.15, 0.246, 8)] for dv in (0.02, -0.02)]), "Rubber", "Head",
           closed=False)  # goggle strap
    ear = Matrix.Translation(HC + V((HX - 0.03, 0, 0))) @ rot("Y", 90)
    b.pair(lathe([(0.05, -0.03), (0.07, 0), (0.07, 0.02), (0.062, 0.028), (0.042, 0.03), (0.042, 0.046), (0.03, 0.05)], 24),
           "Metal", "Head", ear)
    b.pair(lathe([(0.03, 0.045), (0.03, 0.052), (0.02, 0.057), (0, 0.058)], 24), "Glow", "Head", ear)
    top = HC + V((0, 0, HR))
    b.add(lathe([(0.036, -0.012), (0.03, 0.012), (0.012, 0.022), (0.007, 0.026), (0.007, 0.06)], 16), "Metal", "Head", top)
    b.add(blob(0.022, 0.022, 0.022, 2, 8), "Glow", "Head", top + V((0, 0, 0.063)))
    # neck and torso
    b.add(lathe([(0.05 + 0.012 * (k % 2), 1.25 - 0.015 * k) for k in range(7)], 20), "Rubber", "Neck")
    oval = Matrix.Diagonal((1, 0.82, 1, 1))
    b.add(lathe([(0, 1.215), (0.06, 1.212), (0.115, 1.198), (0.16, 1.165), (0.182, 1.12), (0.188, 1.07), (0.18, 1.02),
                 (0.16, 0.985), (0.125, 0.97), (0, 0.97)], 32), "Paint", "Chest", oval)
    b.add(lathe([(0.068, 1.226), (0.082, 1.218), (0.082, 1.206), (0.068, 1.2)], 24), "Metal", "Chest")
    b.add(blob(0.088, 0.02, 0.062, 3.2, 16), "Cream", "Chest", (0, -0.147, 1.09))
    front = Matrix.Translation((0, -0.164, 1.09)) @ rot("X", 90)  # lathe axis -> forward
    b.add(lathe([(0.04, -0.004), (0.04, 0.004), (0.031, 0.007)], 24), "Metal", "Chest", front)
    b.add(lathe([(0.031, 0.004), (0.022, 0.011), (0, 0.013)], 24), "Glow", "Chest", front)
    for x in (-0.062, 0.062):
        b.add(blob(0.007, 0.007, 0.007, 2, 6), "Metal", "Chest", (x, -0.166, 1.125))
    b.add(lathe([(0.115 + 0.016 * (k % 2), 0.99 - 0.021 * k) for k in range(7)], 24), "Rubber", "Spine", oval)
    b.add(blob(0.17, 0.132, 0.098, 2.8, 12), "Paint", "Hips", HIPS)
    b.add(lathe([(0.138, 0.892), (0.155, 0.884), (0.155, 0.864), (0.138, 0.856)], 32), "Metal", "Hips", oval)
    # arms
    fat = Matrix.Diagonal((1.2, 1.2, 1, 1))  # chunky toy limbs
    upper, lower = aim(SHOULDER, ELBOW) @ fat, aim(ELBOW, WRIST) @ fat
    hand = aim(WRIST, WRIST + ARM) @ Matrix.Scale(1.25, 4)
    b.pair(blob(0.06, 0.06, 0.06, 2, 8), "Rubber", "UpperArm.#", SHOULDER)
    b.pair(blob(0.074, 0.07, 0.058, 2.4, 10), "Paint", "UpperArm.#", SHOULDER + V((0.012, 0, 0.022)))
    b.pair(lathe([(0, 0.03), (0.044, 0.034), (0.052, 0.07), (0.047, 0.19), (0.036, 0.214), (0, 0.217)], 20),
           "Cream", "UpperArm.#", upper)
    b.pair(blob(0.045, 0.045, 0.045, 2, 8), "Rubber", "LowerArm.#", ELBOW)
    b.pair(lathe([(0, 0.02), (0.04, 0.026), (0.05, 0.06), (0.064, 0.16), (0.066, 0.2), (0.05, 0.208), (0, 0.208)], 20),
           "Paint", "LowerArm.#", lower)
    b.pair(lathe([(0.064, 0.166), (0.07, 0.172), (0.07, 0.19), (0.064, 0.196)], 20), "Metal", "LowerArm.#", lower)
    b.pair(blob(0.036, 0.036, 0.036, 2, 8), "Rubber", "Hand.#", WRIST)
    b.pair(blob(0.03, 0.05, 0.062, 2.6, 10), "Cream", "Hand.#", hand @ Matrix.Translation((0, 0, 0.068)))
    b.pair(blob(0.018, 0.02, 0.034, 2.2, 8), "Cream", "Hand.#", hand @ Matrix.Translation((0, -0.05, 0.05)) @ rot("X", -30))
    # legs
    b.pair(blob(0.066, 0.066, 0.066, 2, 8), "Rubber", "UpperLeg.#", HIP)
    b.pair(lathe([(0, 0.02), (0.058, 0.026), (0.072, 0.06), (0.07, 0.12), (0.058, 0.25), (0.046, 0.276), (0, 0.28)], 20),
           "Cream", "UpperLeg.#", aim(HIP, KNEE) @ fat)
    b.pair(blob(0.054, 0.054, 0.054, 2, 8), "Rubber", "LowerLeg.#", KNEE)
    shin = aim(KNEE, ANKLE) @ fat
    b.pair(lathe([(0, 0.03), (0.046, 0.036), (0.056, 0.07), (0.068, 0.19), (0.084, 0.262), (0.084, 0.286), (0.06, 0.292),
                  (0, 0.292)], 20), "Paint", "LowerLeg.#", shin)
    b.pair(lathe([(0.082, 0.256), (0.09, 0.262), (0.09, 0.28), (0.082, 0.286)], 20), "Metal", "LowerLeg.#", shin)
    b.pair(blob(0.045, 0.045, 0.045, 2, 8), "Rubber", "Foot.#", ANKLE)
    b.pair(blob(0.078, 0.13, 0.056, 3, 10), "Paint", "Foot.#", (0.10, -0.05, 0.07))
    b.pair(blob(0.068, 0.056, 0.04, 2.6, 8), "Cream", "Foot.#", (0.10, -0.137, 0.056))
    b.pair(blob(0.084, 0.138, 0.018, 4, 10), "Rubber", "Foot.#", (0.10, -0.05, 0.018))
    return b.obj("HeroBody", coll, rig)


def build_face(coll, rig):
    face = face_parts(REST).obj("HeroFace", coll, rig, hard=None)
    face.shape_key_add(name=KEY_NAMES[0])
    for name in KEY_NAMES[1:]:
        key = face.shape_key_add(name=name)
        key.value = 0.0  # new keys start at 1.0 in recent Blender versions
        key.data.foreach_set("co", [c for v in face_parts({**REST, **KEYS[name]}).verts for c in v])
    return face


# ------------------------------------------------------------------ animation
# A pose maps bone name -> rotation relative to its parent, expressed in
# armature axes (so +X always nods / swings a hanging limb back, whatever the
# bone roll), plus "loc" (hips offset) and the foot targets "ankle.L/R" (offset
# from the rest position) and "pitch.L/R" (degrees, + = heel up). The legs are
# solved from the foot targets, which keeps planted feet planted.
FK = [n for n in BONE_NAMES if n[:3] not in ("Jaw", "Eye") and "Leg" not in n and "Foot" not in n]
THIGH, SHANK = (HIP - KNEE).length, (KNEE - ANKLE).length
DELAY = {"Chest": 0.5, "Neck": 1.5, "Head": 2.5, "UpperArm": 0.5, "LowerArm": 1.5, "Hand": 2.5}  # frames of overlap


def rx(deg):
    return Quaternion((1, 0, 0), radians(deg))


def q(x=0.0, y=0.0, z=0.0):
    return Euler((radians(x), radians(y), radians(z))).to_quaternion()


def arm(side, pitch, out=0.0, yaw=0.0, twist=0.0):
    """Upper-arm rotation: pitch (+ back / - forward), out (away from the body),
    yaw (+ across the body), twist around the arm."""
    m = 1 if side == "L" else -1
    return q(z=-m * yaw) @ q(y=-m * out) @ rx(pitch) @ q(z=m * twist)


def blank():
    pose = {name: Quaternion() for name in FK}
    pose.update({"loc": V(), "ankle.L": V(), "ankle.R": V(), "pitch.L": 0.0, "pitch.R": 0.0})
    return pose


def solve_legs(pose):
    hips = pose["Hips"]
    for side, m in SIDES:
        flip = V((m, 1, 1))
        pitch = pose["pitch." + side]
        heel = 0.13 * sin(radians(max(pitch, 0))) + 0.06 * sin(radians(max(-pitch, 0)))  # the ankle rides up on toe / heel
        hip = HIPS + pose["loc"] + hips @ (HIP * flip - HIPS)
        reach = ANKLE * flip + pose["ankle." + side] + V((0, 0, heel)) - hip
        d = min(reach.length, THIGH + SHANK - 1e-4)
        lean = acos((THIGH ** 2 + d * d - SHANK ** 2) / (2 * THIGH * d))
        knee = pi - acos((THIGH ** 2 + SHANK ** 2 - d * d) / (2 * THIGH * SHANK))
        thigh = V((0, 0, -1)).rotation_difference(reach) @ Quaternion((1, 0, 0), -lean)
        pose["UpperLeg." + side] = hips.inverted() @ thigh
        pose["LowerLeg." + side] = Quaternion((1, 0, 0), knee)
        pose["Foot." + side] = (thigh @ Quaternion((1, 0, 0), knee)).inverted() @ rx(pitch)


def idle(f):
    t = 2 * pi * f / ACTIONS["idle"]
    shift, breath = sin(t), sin(t - 0.9)
    pose = blank()
    pose["loc"] = V((0.014 * shift, 0.004, -0.016 - 0.003 * breath))
    pose["Hips"] = q(0, -1.4 * shift, 0.8 * shift)
    pose["Spine"], pose["Chest"] = q(2 + 0.6 * breath, shift, 0), q(-1.5 * breath, 0.8 * shift, -0.8 * shift)
    pose["Neck"], pose["Head"] = q(breath, -0.5 * shift, 0), q(-2 + 0.5 * breath, -0.8 * shift, 2 * sin(t + 1.1))
    for side, m in SIDES:
        pose["UpperArm." + side] = arm(side, 3 + 1.2 * sin(t - 1.4 + 0.5 * m), 2 - 1.2 * breath)
        pose["LowerArm." + side] = rx(-16 + 2 * sin(t - 2.0 + 0.5 * m))
        pose["Hand." + side] = rx(-6 + 2 * sin(t - 2.6 + 0.5 * m))
    return pose


def step(p, stride=0.23, duty=0.6):
    """One walk cycle of a foot starting at heel strike -> (forward, lift, pitch).
    While planted (p < duty) the foot slides back at constant speed, so a root
    moving at 2 * stride / duty per cycle (0.77 m/s) does not skate."""
    if p < duty:
        u = p / duty
        return stride * (1 - 2 * u), 0.0, -16 * (1 - smooth(u / 0.18)) + 42 * smooth((u - 0.68) / 0.32)
    u = (p - duty) / (1 - duty)
    v = -2 * stride * (1 - duty) / duty  # leave and meet the ground at ground speed (cubic Hermite)
    fwd = stride * (-2 * u ** 3 + 3 * u * u) * 2 - stride + v * (2 * u ** 3 - 3 * u * u + u)
    return fwd, 0.055 * sin(pi * u), 42 - 58 * smooth(u)


def walk(f):
    t = f / ACTIONS["walk"]
    turn, sway = cos(2 * pi * t), sin(2 * pi * (t - 0.04))
    pose = blank()
    pose["loc"] = V((0.022 * sway, 0, -0.036 - 0.016 * cos(4 * pi * (t - 0.06))))
    pose["Hips"] = q(2, -2.5 * sway, -6 * turn)
    pose["Spine"], pose["Chest"] = q(3, 1.5 * sway, 4 * turn), q(2, sway, 5 * turn)
    pose["Neck"], pose["Head"] = q(-2, 0, -turn), q(-4 + 1.2 * cos(4 * pi * (t - 0.12)), 0, -2 * turn)
    for side, m in SIDES:
        swing, elbow, wrist = (m * cos(2 * pi * (t - lag)) for lag in (0.03, 0.10, 0.17))  # overlap down the arm
        pose["UpperArm." + side] = arm(side, 4 + 24 * swing, 5)
        pose["LowerArm." + side], pose["Hand." + side] = rx(-24 + 14 * elbow), rx(7 * wrist)
        fwd, lift, pose["pitch." + side] = step((t + (0 if side == "L" else 0.5)) % 1)
        pose["ankle." + side] = V((-0.02 * m, -fwd, lift))
    return pose


def talk_explain(f):
    t = 2 * pi * f / ACTIONS["talk_explain"]

    def beat(x):  # a sine with a quick attack and a slow settle
        return sin(x + 0.6 * sin(x))

    pose = blank()
    pose["loc"] = V((0.006 * sin(t), 0.002, -0.014 + 0.004 * beat(3 * t)))
    pose["Hips"] = q(0, -0.8 * sin(t), 2 * sin(t))
    pose["Spine"] = q(3 + 1.5 * beat(3 * t - 0.3), 0, 3 * sin(t))
    pose["Chest"] = q(1 + 1.5 * beat(3 * t - 0.6), sin(t), 3 * sin(t - 0.2))
    pose["Neck"] = q(2 * beat(3 * t - 0.9), 0, -2 * sin(t))
    pose["Head"] = q(-3 + 4 * beat(3 * t - 1.2), 2.5 * sin(2 * t + 0.5), -3 * sin(t) + 3 * sin(2 * t))
    pose["UpperArm.R"] = arm("R", -30 + 10 * beat(3 * t), 10 + 6 * beat(3 * t - 0.4), yaw=8, twist=25)
    pose["LowerArm.R"] = rx(-80 + 22 * beat(3 * t - 0.5))
    pose["Hand.R"] = rx(-10 + 18 * beat(3 * t - 0.9))
    pose["UpperArm.L"] = arm("L", -16 + 6 * beat(2 * t + 1.0), 6, yaw=6, twist=20)
    pose["LowerArm.L"] = rx(-64 + 12 * beat(2 * t + 0.6))
    pose["Hand.L"] = rx(8 * beat(2 * t + 0.2))
    return pose


def keyed(keys):
    """Pose-to-pose animation through [(frame, pose)]: eased, with the bones in
    DELAY trailing behind for overlap (the last key repeats so they can arrive)."""
    def at(f):
        pose = {}
        for name in keys[0][1]:
            g = f - DELAY.get(name.split(".")[0], 0)
            i = max((k for k in range(len(keys) - 1) if keys[k][0] <= g), default=0)
            (f0, a), (f1, b) = keys[i], keys[i + 1]
            u = smooth((g - f0) / (f1 - f0))
            pose[name] = a[name].slerp(b[name], u) if isinstance(a[name], Quaternion) else a[name] + (b[name] - a[name]) * u
        return pose
    return at


def stance(loc=(0, 0, 0), **bones):
    """The first idle pose with some bones replaced (UpperArm_R -> 'UpperArm.R')."""
    pose = idle(0)
    pose["loc"] = pose["loc"] + V(loc)
    pose.update({name.replace("_", "."): value for name, value in bones.items()})
    return pose


def angry_point():
    wind = stance((0, 0.035, -0.03), Hips=q(-2, 0, -5), Spine=q(-6, 0, -6), Chest=q(-4, 0, -10), Neck=q(4, 0, 6),
                  Head=q(6, 0, 8), UpperArm_R=arm("R", 25, 28), LowerArm_R=rx(-115), Hand_R=rx(-15),
                  UpperArm_L=arm("L", 8, 14), LowerArm_L=rx(-55), Hand_L=rx(-25))

    def jab(k):  # 1 = arm fully thrust at the target, 0 = pulled back for the next jab
        return stance((0, -0.05 - 0.03 * k, -0.035 - 0.015 * k), Hips=q(3, 0, 5), Spine=q(7 + 3 * k, 0, 6),
                      Chest=q(6 + 2 * k, 0, 9), Neck=q(-7, 0, -8), Head=q(-6 + 7 * k, 0, -9),
                      UpperArm_R=arm("R", -92 - 14 * k, 6, yaw=-14), LowerArm_R=rx(-34 + 30 * k), Hand_R=rx(-8 + 14 * k),
                      UpperArm_L=arm("L", 30, 20), LowerArm_L=rx(-100), Hand_L=rx(-20))

    return keyed([(0, idle(0)), (7, wind), (12, jab(1.15)), (15, jab(1)), (21, jab(0.2)), (25, jab(1)), (30, jab(0.3)),
                  (34, jab(1)), (38, jab(0.9)), (44, idle(0)), (48, idle(0))])


def fight_slash():
    wind = stance((-0.02, 0.05, -0.04), Hips=q(-2, 0, -10), Spine=q(-4, -3, -12), Chest=q(-4, -4, -16), Neck=q(2, 0, 14),
                  Head=q(4, 0, 20), UpperArm_R=arm("R", -160, 40, yaw=-25), LowerArm_R=rx(-70), Hand_R=rx(-20),
                  UpperArm_L=arm("L", -55, 8, yaw=25), LowerArm_L=rx(-55), Hand_L=rx(-10))

    def cut(k):  # 0 = the blow lands, 1 = end of the follow-through
        return stance((0.03, -0.09 - 0.02 * k, -0.06 - 0.02 * k), Hips=q(4, 0, 9 + 2 * k), Spine=q(11 + 2 * k, 3, 12),
                      Chest=q(9, 4, 16 + 6 * k), Neck=q(-8, 0, -16), Head=q(-8, 0, -18 - 4 * k),
                      UpperArm_R=arm("R", -72 + 26 * k, -8, yaw=30 + 22 * k), LowerArm_R=rx(-14), Hand_R=rx(12),
                      UpperArm_L=arm("L", 34, 20), LowerArm_L=rx(-100), Hand_L=rx(-20), pitch_R=22.0)

    return keyed([(0, idle(0)), (9, wind), (13, cut(0)), (17, cut(1)), (23, cut(0.75)), (32, idle(0)), (36, idle(0))])


def bake_actions(rig):
    """One action per clip, a key on every frame 1..1+length for every body bone."""
    rest = {b.name: b.matrix_local.to_quaternion() for b in rig.data.bones}
    rig.animation_data_create()
    clips = {"idle": idle, "walk": walk, "talk_explain": talk_explain, "angry_point": angry_point(),
             "fight_slash": fight_slash()}
    for name, length in ACTIONS.items():
        action = bpy.data.actions.new(name)
        action.use_fake_user = True
        rig.animation_data.action = action
        last: dict = {}
        for f in range(length + 1):
            pose = clips[name](f)
            solve_legs(pose)
            for pb in rig.pose.bones:
                if pb.name not in pose:
                    continue
                value = rest[pb.name].inverted() @ pose[pb.name] @ rest[pb.name]
                if pb.name in last and last[pb.name].dot(value) < 0:
                    value.negate()  # keep the quaternion curves continuous
                last[pb.name] = pb.rotation_quaternion = value
                pb.keyframe_insert("rotation_quaternion", frame=1 + f, group=pb.name)
            hips = rig.pose.bones["Hips"]
            hips.location = rest["Hips"].inverted() @ pose["loc"]
            hips.keyframe_insert("location", frame=1 + f, group="Hips")
    rig.animation_data.action = None
    for pb in rig.pose.bones:
        pb.rotation_quaternion, pb.location = Quaternion(), V()


def hero_materials():
    material("Paint", (0.85, 0.2, 0.012), 0.36, coat=0.25, wear=0.5)
    material("Cream", (0.87, 0.8, 0.66), 0.4, coat=0.3, wear=0.35)
    material("Rubber", (0.022, 0.024, 0.03), 0.7, wear=0.3, scale=30, bump=0.0008)
    material("Metal", (0.62, 0.64, 0.68), 0.26, metal=1.0, wear=0.5, scale=14)
    material("Glow", (0.1, 0.85, 1.0), 0.3, glow=5.0)
    material("EyeWhite", (0.95, 0.95, 0.92), 0.18, coat=1.0)
    material("Iris", (0.01, 0.3, 0.6), 0.15, coat=1.0, glow=0.7)
    material("Pupil", (0.004, 0.004, 0.006), 0.05, coat=1.0)
    material("Lip", (0.3, 0.045, 0.035), 0.45)
    material("Mouth", (0.05, 0.008, 0.012), 0.85)
    material("Teeth", (0.9, 0.9, 0.84), 0.2)
    material("Tongue", (0.75, 0.2, 0.22), 0.4)


def build_hero(blend: Path, glb: Path):
    scene = compat.reset_scene()
    hero_materials()
    coll = compat.collection(scene, "DemoHero")
    rig = build_rig(coll)
    meshes = [build_body(coll, rig), build_face(coll, rig)]
    bake_actions(rig)
    save(blend)
    # glTF only exports actions that are on the rig: park each one on an NLA track (after saving the clean .blend)
    for name in ACTIONS:
        compat.nla_strip(rig, rig.animation_data.nla_tracks.new(), name, 1, bpy.data.actions[name])
    for ob in [rig, *meshes]:
        ob.select_set(True)
    compat.export_glb(str(glb), selected_only=True)


# ================================================================== STUDIO
def studio_materials():
    material("Stage", (0.3, 0.4, 0.52), 0.55, wear=0.35, scale=1.3, bump=0.0008)
    material("Concrete", (0.11, 0.115, 0.12), 0.45, wear=0.8, scale=0.9, bump=0.003)
    material("Wall", (0.035, 0.038, 0.045), 0.85, wear=0.5, scale=0.4, bump=0.004)
    material("Black", (0.012, 0.012, 0.014), 0.45, metal=0.6, wear=0.3, scale=20)
    material("Steel", (0.6, 0.62, 0.65), 0.3, metal=1.0, wear=0.5, scale=12)
    material("Wood", (0.42, 0.25, 0.11), 0.55, wear=0.8, scale=9, bump=0.001)
    material("Canvas", (0.5, 0.05, 0.04), 0.9, wear=0.3, scale=60, bump=0.0006)
    material("Case", (0.03, 0.03, 0.034), 0.6, wear=0.5, scale=25, bump=0.0008)
    material("Cable", (0.015, 0.015, 0.017), 0.6)
    material("CableOrange", (0.85, 0.22, 0.02), 0.5)
    material("TapeWhite", (0.8, 0.8, 0.76), 0.7)
    material("TapeYellow", (0.9, 0.6, 0.03), 0.6)
    material("Slate", (0.02, 0.02, 0.022), 0.35, coat=0.4)
    material("LampWarm", (1.0, 0.78, 0.5), 0.4, glow=6.0)
    material("LampCool", (0.6, 0.8, 1.0), 0.4, glow=6.0)
    striped("Hazard", (0.9, 0.6, 0.03), (0.01, 0.01, 0.01), 14.0)
    striped("Clapper", (0.85, 0.85, 0.82), (0.01, 0.01, 0.01), 55.0)


def area_light(coll, name, matrix, watts, color, size):
    """Low-power practical; it shines along local -Y of `matrix`."""
    data = bpy.data.lights.new(name, "AREA")
    data.shape, data.size, data.size_y, data.energy, data.color = "RECTANGLE", size[0], size[1], watts, color
    ob = bpy.data.objects.new(name, data)
    ob.matrix_world = matrix @ rot("X", -90)  # lights shine along their local -Z
    coll.objects.link(ob)


def light_stand(b, coll, index, x, y, lamp, color):
    place = Matrix.Translation((x, y, 0)) @ rot("Z", atan2(-x, y) * 180 / pi)  # local -Y faces the acting area
    for k in range(3):
        a = 2 * pi * k / 3 + 0.5
        foot = V((0.55 * cos(a), 0.55 * sin(a), 0.015))
        b.add(tube([foot, (0.03 * cos(a), 0.03 * sin(a), 0.62)], 0.012, 6), "Black", at=place)
        b.add(tube([foot * 0.5 + V((0, 0, 0.3)), (0, 0, 0.26)], 0.008, 6), "Black", at=place)
    b.add(lathe([(0, 2.62), (0.014, 2.62), (0.014, 1.7), (0.024, 1.7), (0.024, 1.66), (0.019, 1.66), (0.019, 0.9),
                 (0.03, 0.9), (0.03, 0.86), (0.024, 0.86), (0.024, 0.24), (0, 0.24)], 10), "Steel", at=place)
    head = place @ Matrix.Translation((0, -0.06, 2.62)) @ rot("X", 17)  # tilted down at the actor
    b.add(tube([(-0.36, 0.06, 0), (0.36, 0.06, 0)], 0.012, 6), "Black", at=head)  # yoke
    b.add(box(0.66, 0.08, 0.44, 0.012), "Black", at=head)
    b.add(box(0.6, 0.012, 0.38, 0), lamp, at=head @ Matrix.Translation((0, -0.04, 0)))
    for sx, sz in ((1, 0), (-1, 0), (0, 1), (0, -1)):  # barn doors
        hinge = head @ Matrix.Translation((0.33 * sx, -0.04, 0.22 * sz)) @ rot("Z" if sx else "X", 35 * (sx - sz))
        b.add(box(0.008 if sx else 0.6, 0.2, 0.4 if sx else 0.008, 0.002), "Black", at=hinge @ Matrix.Translation((0, -0.1, 0)))
    area_light(coll, f"Practical.{index}", head @ Matrix.Translation((0, -0.08, 0)), 40, color, (0.6, 0.38))


def build_studio(blend: Path):
    scene = compat.reset_scene()
    studio_materials()
    coll = compat.collection(scene, "DemoStudio")
    rng = random.Random(zlib.crc32(b"demo_studio"))

    # the stage: a painted floor sweeping up into the cyclorama, on the concrete soundstage floor
    b = Build()
    cove = [(2.5 + sin(a), 1 - cos(a)) for a in lin(0, pi / 2, 14)]
    profile = [(-3.5, -0.012), (-3.5, 0)] + cove + [(3.5, 4.6), (3.62, 4.6), (3.62, -0.012)]
    b.add(grid([[(x, y, z) for x in (4.5, -4.5)] for y, z in profile], loop=True), "Stage")
    for x, order in ((4.5, 1), (-4.5, -1)):
        b.add(([(x, y, z) for y, z in profile], [list(range(len(profile)))[::order]]), "Stage")
    b.obj("Stage", coll, hard=30)
    b = Build()
    b.add(([(-30, -30, -0.012), (30, -30, -0.012), (30, 30, -0.012), (-30, 30, -0.012)], [(0, 1, 2, 3)]), "Concrete",
          closed=False)
    for size, at in (((24, 0.3, 7.5), (0, 8.0, 3.75)), ((0.3, 18, 7.5), (-12, -1, 3.75)), ((0.3, 18, 7.5), (12, -1, 3.75))):
        b.add(box(*size, 0), "Wall", at=at)
    b.obj("Soundstage", coll)

    # lighting: an overhead truss with space lights, and four stands in the wings
    b = Build()
    chords = [(0.18, 4.95), (-0.18, 4.95), (0, 4.65)]
    for y, z in chords:
        b.add(tube([(-5.4, y, z), (5.4, y, z)], 0.026), "Steel")
    for (y0, z0), (y1, z1) in zip(chords, chords[1:] + chords[:1]):
        b.add(tube([(-5.4 + 0.45 * k, (y0, y1)[k % 2], (z0, z1)[k % 2]) for k in range(25)], 0.012, 6), "Steel")
    for x in (-3.6, 3.6):
        b.add(tube([(x, 0, 4.95), (x, 0, 7.4)], 0.01, 6), "Black")
    for k, x in enumerate((-2.6, 0.0, 2.6)):
        b.add(tube([(x, 0, 4.65), (x, 0, 4.42)], 0.012, 6), "Black")
        b.add(box(1.0, 1.0, 0.26, 0.02), "Black", at=(x, 0, 4.3))
        b.add(box(0.92, 0.92, 0.02, 0), "LampWarm", at=(x, 0, 4.165))
        area_light(coll, f"SpaceLight.{k}", Matrix.Translation((x, 0, 4.14)) @ rot("X", 90), 90, (1.0, 0.9, 0.78), (0.9, 0.9))
    stands = [(-4.15, -2.3, "LampWarm", (1.0, 0.8, 0.6)), (4.15, -2.3, "LampCool", (0.65, 0.82, 1.0)),
              (-4.1, 2.05, "LampCool", (0.65, 0.82, 1.0)), (4.1, 2.05, "LampWarm", (1.0, 0.8, 0.6))]
    for k, stand in enumerate(stands):
        light_stand(b, coll, k, *stand)
    b.obj("Lighting", coll)

    # grip: director's chair with the clapperboard, apple boxes, a flight case, a distro box
    b = Build()
    chair = Matrix.Translation((3.75, -2.45, 0)) @ rot("Z", -52)
    c = Build()
    for y in (-0.2, 0.2):
        c.bar((-0.27, y, 0.02), (0.27, y, 0.6), 0.034, 0.02, "Wood")
        c.bar((0.27, y, 0.02), (-0.27, y, 0.6), 0.034, 0.02, "Wood")
    for x in (-0.27, 0.27):
        c.bar((x, -0.24, 0.02), (x, 0.24, 0.02), 0.03, 0.03, "Wood")
        c.bar((x, -0.23, 0.6), (x, 0.23, 0.6), 0.03, 0.03, "Wood")
        c.bar((x, -0.2, 0.6), (x, -0.2, 0.83), 0.03, 0.03, "Wood")
        c.bar((x, 0.2, 0.6), (x, 0.2, 1.14), 0.03, 0.03, "Wood")
        c.bar((x, -0.25, 0.84), (x, 0.22, 0.84), 0.022, 0.055, "Wood")
    c.add(grid([[(x, y, 0.61 - 0.035 * (1 - (x / 0.27) ** 2)) for x in lin(-0.27, 0.27, 7)] for y in (0.21, -0.21)]),
          "Canvas", closed=False)
    c.add(grid([[(x, 0.2 + 0.03 * (1 - (x / 0.27) ** 2), z) for x in lin(-0.27, 0.27, 7)] for z in (1.12, 0.92)]),
          "Canvas", closed=False)
    slate = Matrix.Translation((0.02, 0.13, 0.7)) @ rot("X", -14) @ rot("Z", 8)  # clapperboard leaning on the backrest
    c.add(box(0.28, 0.012, 0.2, 0.002), "Slate", at=slate)
    for z in (-0.045, 0.0, 0.045):
        c.add(box(0.26, 0.002, 0.004, 0), "TapeWhite", at=slate @ Matrix.Translation((0, -0.007, z)))
    c.add(box(0.28, 0.014, 0.03, 0.002), "Clapper", at=slate @ Matrix.Translation((0, 0, 0.115)))
    c.add(box(0.28, 0.014, 0.03, 0.002), "Clapper",
          at=slate @ Matrix.Translation((-0.14, 0, 0.13)) @ rot("Y", -16) @ Matrix.Translation((0.14, 0, 0.016)))
    b.add((c.verts, c.faces), c.mats, at=chair)
    z = 0.0
    for h in (0.2, 0.2, 0.1, 0.05, 0.025):  # apple boxes: two fulls, a half, a quarter, a pancake
        b.add(box(0.5, 0.3, h, 0.004), "Wood", at=Matrix.Translation((-3.7, -2.75, z + h / 2)) @ rot("Z", 20 + rng.uniform(-9, 9)))
        z += h
    b.add(box(0.5, 0.3, 0.2, 0.004), "Wood", at=Matrix.Translation((-4.15, -3.05, 0.15)) @ rot("X", 90) @ rot("Y", 8))
    case = Matrix.Translation((-3.75, 1.2, 0.3)) @ rot("Z", 12)
    b.add(box(0.9, 0.55, 0.5, 0.004), "Case", at=case)
    for sx in (-1, 1):
        for sy in (-1, 1):
            b.add(box(0.03, 0.03, 0.52, 0.004), "Steel", at=case @ Matrix.Translation((0.45 * sx, 0.275 * sy, 0)))
            b.add(box(0.92, 0.03, 0.03, 0.004), "Steel", at=case @ Matrix.Translation((0, 0.275 * sy, 0.25 * sx)))
            b.add(box(0.03, 0.57, 0.03, 0.004), "Steel", at=case @ Matrix.Translation((0.45 * sx, 0, 0.25 * sy)))
            b.add(tube([(0, 0, -0.012), (0, 0, 0.012)], 0.035, 10), "Black",
                  at=case @ Matrix.Translation((0.36 * sx, 0.2 * sy, -0.25)) @ rot("Y", 90))  # castors
    b.add(box(0.34, 0.24, 0.14, 0.01), "TapeYellow", at=(4.2, 0.2, 0.07))  # power distro
    b.add(box(0.26, 0.004, 0.06, 0), "Black", at=(4.2, 0.079, 0.08))
    b.obj("Grip", coll)

    # cables from the distro box to the stands, a spare coil, and tape marks
    b = Build()
    for k, (x, y, *_ignored) in enumerate(stands):
        start, end = V((4.2, 0.2 + 0.05 * k, 0.012)), V((x + (0.2 if x > 0 else -0.2), y, 0.012))
        if x < 0:  # run behind the acting area, along the foot of the cyclorama
            path = [start, V((3.6, 2.05, 0.012)), V((0, 2.25 + 0.06 * k, 0.012)), V((-3.4, 2.1, 0.012)), end]
        else:
            path = [start, (start + end) / 2 + V((0.25, 0, 0)), end]
        phase, pts = rng.uniform(0, 6), []
        for i in range(len(path) - 1):
            for u in lin(0, 1, 14)[:-1]:
                p = path[i].lerp(path[i + 1], smooth(u) * 0.5 + u * 0.5)
                wobble = 0.05 * sin(phase + 7 * (i + u)) + 0.03 * sin(2 * phase + 17 * (i + u))
                pts.append(p + V((wobble, wobble * 0.6, 0)))
        b.add(tube(pts + [end], 0.011, 6), "CableOrange" if k == 1 else "Cable")
    b.add(tube([(4.25 + (0.2 + 0.002 * i) * cos(i * 0.4), -0.75 + (0.2 + 0.002 * i) * sin(i * 0.4), 0.012 + 0.0012 * i)
                for i in range(64)], 0.011, 6), "CableOrange")
    b.add(box(9.0, 0.09, 0.002, 0), "Hazard", at=(0, -3.4, 0.001))
    marks = [((0, -1.75), 0), ((-1.6, -1.8), 12), ((1.6, -1.8), -8)]
    for (x, y), turn in marks:  # camera-side T marks, just outside the acting area
        place = Matrix.Translation((x, y, 0.001)) @ rot("Z", turn)
        b.add(box(0.3, 0.048, 0.002, 0), "TapeYellow", at=place)
        b.add(box(0.048, 0.22, 0.002, 0), "TapeYellow", at=place @ Matrix.Translation((0, -0.11, 0)))
    for sx in (-1, 1):
        for y in (-1.62, 1.95):  # corner marks of the acting area
            b.add(box(0.25, 0.048, 0.002, 0), "TapeWhite", at=(3.0 * sx, y, 0.001))
            b.add(box(0.048, 0.25, 0.002, 0), "TapeWhite", at=(3.1 * sx, y + (0.1 if y < 0 else -0.1), 0.001))
    b.obj("FloorDressing", coll)
    save(blend)


# ------------------------------------------------------------------ entry point
def save(path: Path):
    path.parent.mkdir(parents=True, exist_ok=True)
    if not compat.save_blend(str(path)):
        raise SystemExit(f"could not write {path} (is the folder writable / the file open in Blender?)")


def main():
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    ap.add_argument("--out", required=True, help="assets folder (gets characters/ and sets/)")
    args = ap.parse_args(sys.argv[sys.argv.index("--") + 1:] if "--" in sys.argv else [])
    out = Path(args.out).resolve()  # Blender resolves relative paths against the drive root
    build_hero(out / CONTRACT["DEMO_CHARACTER"], out / CONTRACT["DEMO_CHARACTER_GLB"])
    build_studio(out / CONTRACT["DEMO_SET"])
    compat.emit("done", assets=[CONTRACT[k] for k in ("DEMO_CHARACTER", "DEMO_CHARACTER_GLB", "DEMO_SET")])


if __name__ == "__main__":
    main()
