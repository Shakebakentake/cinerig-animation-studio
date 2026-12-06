"""The built-in "Demo 3D Short": a 12-second, 3-shot film that exercises the
whole pipeline (wide establish -> close-up dialogue with lip-sync -> orbit hero)
using only the procedurally generated demo assets."""
from __future__ import annotations

import subprocess
from pathlib import Path

from . import config
from .plan import build_plan
from .schema import Project, save_project

DEMO_SLUG = "demo_short"
DEMO_CHARACTER = "characters/demo_hero.blend"
DEMO_CHARACTER_GLB = "characters/demo_hero.glb"
DEMO_SET = "sets/demo_studio.blend"

# The contract scripts/create_demo_assets.py builds to (also used for dev plans / tests).
DEMO_BONES = ["Hips", "Spine", "Chest", "Neck", "Head", "Jaw", "Eye.L", "Eye.R",
              "UpperArm.L", "LowerArm.L", "Hand.L", "UpperArm.R", "LowerArm.R", "Hand.R",
              "UpperLeg.L", "LowerLeg.L", "Foot.L", "UpperLeg.R", "LowerLeg.R", "Foot.R"]
DEMO_SHAPE_KEYS = ["Basis", "viseme_A", "viseme_B", "viseme_C", "viseme_D", "viseme_E", "viseme_F",
                   "viseme_G", "viseme_H", "Blink", "browUp", "browDown", "smile", "frown", "eyeWide"]
DEMO_ACTIONS = {"idle": 48, "walk": 24, "talk_explain": 72, "angry_point": 48, "fight_slash": 36}


def demo_project() -> Project:
    return Project.model_validate({
        "project": {"title": "Demo Short", "aspect_ratio": "16:9", "fps": 24,
                    "render_engine": "EEVEE", "color_look": "Warm Pixar-Style", "subtitles": True},
        "cast": {"hero": {"asset": DEMO_CHARACTER, "height_m": 1.7, "rig_type": "custom"}},
        "sets": {"studio": {"asset": DEMO_SET, "sky": "studio_soft", "fog_density": 0.0,
                            "lighting": "three_point_soft"}},
        "shots": [
            {"id": "s01_wide", "set": "studio", "duration_s": 4.0, "emotion": "neutral",
             "characters": [{"name": "hero", "start": [-2.2, 0.8], "end": [0.0, 0.0],
                             "clips": [{"action": "walk", "duration_s": 3.0},
                                       {"action": "idle", "blend_frames": 8}]}],
             "camera": {"move": "wide_establish"}},
            {"id": "s02_closeup", "set": "studio", "duration_s": 4.0, "emotion": "happy",
             "characters": [{"name": "hero", "start": [0.0, 0.0], "facing_deg": 0,
                             "clips": [{"action": "talk_explain"}]}],
             "dialogue": {"speaker": "hero", "text": "Welcome to CineRig Studio. Let's make a movie!"},
             "camera": {"move": "closeup_85mm"}},
            {"id": "s03_orbit", "set": "studio", "duration_s": 4.0, "emotion": "smug",
             "characters": [{"name": "hero", "start": [0.0, 0.0], "facing_deg": 0,
                             "clips": [{"action": "fight_slash", "duration_s": 1.5},
                                       {"action": "idle", "blend_frames": 10}]}],
             "camera": {"move": "orbit_hero"}},
        ],
    })


def demo_assets_ready() -> bool:
    return all((config.ASSETS / p).is_file() for p in (DEMO_CHARACTER, DEMO_SET))


def ensure_demo_assets(force: bool = False) -> None:
    """Build the demo character + studio with headless Blender (about a minute)."""
    if demo_assets_ready() and not force:
        return
    config.ensure_dirs()
    cmd = config.blender_cmd(config.ROOT / "scripts" / "create_demo_assets.py", "--out", str(config.ASSETS))
    run = subprocess.run(cmd, capture_output=True, text=True, encoding="utf-8", errors="replace")
    if run.returncode != 0 or not demo_assets_ready():
        raise RuntimeError("Demo asset generation failed:\n" + (run.stdout + run.stderr)[-3000:])


def install_demo_project() -> Path:
    """Write projects/demo_short/project.json and return the project folder."""
    pdir = config.PROJECTS / DEMO_SLUG
    save_project(demo_project(), pdir / "project.json")
    return pdir


def demo_meta() -> dict:
    """Static asset metadata matching the demo-asset contract (no Blender needed)."""
    hero = {"armatures": [{"name": "HeroRig", "bones": DEMO_BONES}],
            "shape_keys": {"HeroFace": DEMO_SHAPE_KEYS},
            "actions": [{"name": n, "frame_start": 1, "frame_end": 1 + f} for n, f in DEMO_ACTIONS.items()],
            "bbox": {"height": 1.7}}
    return {str(config.resolve_asset(DEMO_CHARACTER)): hero,
            str(config.resolve_asset(DEMO_SET)): {"armatures": [], "shape_keys": {}, "actions": []}}


def dev_plan(out_dir: str | Path, tier: str = "PREVIEW_STILLS") -> dict:
    """A render plan for the demo with synthetic dialogue audio info: lets the
    Blender worker be exercised without running TTS / the asset inspector."""
    cues = [{"start": 0.0, "end": 0.1, "value": "X"}]
    for i, v in enumerate("BCDAEFGHCDBAFEDCB"):
        cues.append({"start": 0.1 + i * 0.15, "end": 0.25 + i * 0.15, "value": v})
    cues.append({"start": 2.65, "end": 2.9, "value": "X"})
    audio = {"s02_closeup": {"wav": None, "duration": 2.9, "cues": cues, "engine": "synthetic"}}
    found = config.find_blender()
    return build_plan(demo_project(), tier, out_dir, audio=audio, meta=demo_meta(),
                      blender_version=found[1] if found else None)
