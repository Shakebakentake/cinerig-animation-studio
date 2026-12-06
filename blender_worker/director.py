"""Scene director: assembles the whole film in one Blender scene from a render
plan and renders it.

    blender --background --factory-startup --python-exit-code 1 \
            --python blender_worker/director.py -- --plan plan.json \
            --mode stills|frames [--shots id1,id2] [--no-save]

The plan is produced by core/plan.py (see there for its shape). Naming
conventions every module relies on:

    collection  SET_<set name>     set geometry + fog volume
    collection  CAST_<character>   one character (root empty, rig, meshes)
    collection  RIG_<shot id>      that shot's light rig
    object      CAM_<shot id>      that shot's camera (bound to a timeline marker)
    world       WORLD_<set name>   sky / HDRI of a set

`activate_shot` switches all of them, so each shot is lit and dressed on its own
while living in a single timeline.
"""
from __future__ import annotations

import argparse
import json
import sys
import traceback
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import bpy  # noqa: E402

from blender_worker import animator, camera_rig, compat, life_layer, lighting, renderer  # noqa: E402


def activate_shot(scene, plan: dict, shot: dict) -> None:
    """Show exactly what belongs to `shot`: its set, cast, light rig, world, camera."""
    present = {c["name"] for c in shot["characters"]}
    for coll in bpy.data.collections:
        kind, _, name = coll.name.partition("_")
        if kind == "SET":
            hide = name != shot["set"]
        elif kind == "CAST":
            hide = name not in present
        elif kind == "RIG":
            hide = name != shot["id"]
        else:
            continue
        coll.hide_render = coll.hide_viewport = hide
    world = bpy.data.worlds.get(f"WORLD_{shot['set']}")
    if world:
        scene.world = world
    cam = bpy.data.objects.get(f"CAM_{shot['id']}")
    if cam:
        scene.camera = cam
    lighting.on_shot_activated(scene, plan, shot)


def build(plan: dict):
    """Assemble the full scene. Returns (scene, cast handles)."""
    compat.emit("stage", name="scene")
    scene = compat.reset_scene()
    compat.configure_render(scene, plan["render"])
    scene.frame_start, scene.frame_end = plan["frame_start"], plan["frame_end"]

    compat.emit("stage", name="sets")
    for name in dict.fromkeys(shot["set"] for shot in plan["shots"]):
        lighting.build_set(scene, name, plan["sets"][name], plan)

    compat.emit("stage", name="cast")
    cast = animator.stage_cast(scene, plan)
    animator.animate_cast(scene, plan, cast)
    animator.bake_lipsync(scene, plan, cast)

    compat.emit("stage", name="cameras")
    cameras = camera_rig.build_cameras(scene, plan, cast)
    # after the cameras: eye/head look-at may aim at the shot camera
    life_layer.apply(scene, plan, cast, cameras)

    compat.emit("stage", name="lighting")
    lighting.build_shot_rigs(scene, plan, cast, cameras)
    lighting.apply_look(scene, plan)
    return scene, cast


def main() -> None:
    argv = sys.argv[sys.argv.index("--") + 1:] if "--" in sys.argv else []
    ap = argparse.ArgumentParser()
    ap.add_argument("--plan", required=True)
    ap.add_argument("--mode", choices=("stills", "frames"), default="stills")
    ap.add_argument("--shots", default="")
    ap.add_argument("--no-save", action="store_true")
    args = ap.parse_args(argv)

    plan = json.loads(Path(args.plan).read_text(encoding="utf-8"))
    wanted = [s for s in args.shots.split(",") if s]
    shots = [s for s in plan["shots"] if not wanted or s["id"] in wanted]
    try:
        scene, _cast = build(plan)
        activate_shot(scene, plan, shots[0])
        if not args.no_save:
            compat.save_blend(str(Path(plan["out_dir"]) / "scene.blend"))
        compat.emit("stage", name="render")

        def activate(shot):
            activate_shot(scene, plan, shot)

        if args.mode == "stills":
            renderer.render_stills(scene, plan, shots, activate)
        else:
            renderer.render_frames(scene, plan, shots, activate)
        compat.emit("done")
    except Exception as ex:
        traceback.print_exc()
        compat.emit("error", message=f"{type(ex).__name__}: {ex}")
        raise


if __name__ == "__main__":
    main()
