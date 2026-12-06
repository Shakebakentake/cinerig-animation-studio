"""Shared helpers for the headless Blender smoke tests (tests/blender/smoke_*.py).

`fake_cast` builds stand-in characters with exactly the handle shape that
animator.stage_cast returns, so the camera, lighting and render modules can be
exercised on their own:

    handle = {
        "name":     str,                 # cast name from the plan
        "spec":     dict,                # plan["cast"][name]
        "root":     Object (EMPTY),      # at floor level; moved/rotated along waypoints.
                                         # Everything of the character is parented under it.
        "armature": Object | None,       # the rig (None for un-rigged props)
        "meshes":   [Object],            # all mesh objects of the character
        "head":     Object (EMPTY),      # follows the head bone (or sits at head height);
                                         # cameras focus on it, lights and eyes aim at it
        "height":   float,               # final height in meters after auto-scale
    }

All objects of a character live in the collection CAST_<name>.
"""
import json
import math
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT))

import bpy  # noqa: E402

from blender_worker import compat  # noqa: E402


def out_dir_arg() -> Path:
    """First argument after '--' = output folder (always made absolute)."""
    out = Path(sys.argv[sys.argv.index("--") + 1]).resolve()
    out.mkdir(parents=True, exist_ok=True)
    return out


def load_dev_plan(out_dir: Path, tier: str = "PREVIEW_STILLS") -> dict:
    """The demo film's render plan with synthetic dialogue audio (core.demo.dev_plan).
    Built by the host Python because Blender's Python has no pydantic."""
    code = ("import json,sys; sys.path.insert(0, r'%s'); from core.demo import dev_plan; "
            "print(json.dumps(dev_plan(r'%s', '%s')))" % (ROOT, out_dir, tier))
    for exe in ("python", "py", "python3"):
        try:
            return json.loads(subprocess.run([exe, "-c", code], capture_output=True, text=True,
                                             check=True).stdout)
        except (OSError, subprocess.CalledProcessError):
            continue
    raise RuntimeError("could not build the dev plan: no host Python with the project deps on PATH")


def fake_cast(scene, plan: dict) -> dict:
    """Stand-in characters: a capsule of the right height that slides along the
    shot waypoints. Same handle contract as animator.stage_cast."""
    cast = {}
    for name, spec in plan["cast"].items():
        h = spec["height_m"]
        coll = compat.collection(scene, f"CAST_{name}")
        root = bpy.data.objects.new(f"CAST_{name}_root", None)
        bpy.ops.mesh.primitive_cylinder_add(radius=0.22 * h / 1.7, depth=h, location=(0, 0, h / 2))
        body = bpy.context.object
        body.name = f"{name}_body"
        mat, bsdf, _ = compat.new_material(f"{name}_mat")
        bsdf.inputs["Base Color"].default_value = (0.8, 0.45, 0.2, 1)
        body.data.materials.append(mat)
        head = bpy.data.objects.new(f"CAST_{name}_head", None)
        head.location = (0, 0, h * 0.92)
        body.parent = head.parent = root
        compat.move_to_collection([root, body, head], coll)
        for shot in plan["shots"]:
            c = next((c for c in shot["characters"] if c["name"] == name), None)
            if c:
                for frame, (x, y) in ((shot["frame_start"], c["start"]), (shot["frame_end"], c["end"])):
                    root.location = (x, y, 0)
                    root.rotation_euler = (0, 0, math.radians(c["facing_deg"] or 0))
                    root.keyframe_insert("location", frame=frame)
                    root.keyframe_insert("rotation_euler", frame=frame)
        compat.set_interpolation(root, "LINEAR")
        cast[name] = {"name": name, "spec": spec, "root": root, "armature": None,
                      "meshes": [body], "head": head, "height": h}
    return cast


def image_mean(path) -> float:
    """Mean brightness (0-1) of an image file: black-frame check."""
    img = bpy.data.images.load(str(Path(path).resolve()))
    px = list(img.pixels)
    bpy.data.images.remove(img)
    return (sum(px[0::4]) + sum(px[1::4]) + sum(px[2::4])) / (len(px) / 4 * 3)
