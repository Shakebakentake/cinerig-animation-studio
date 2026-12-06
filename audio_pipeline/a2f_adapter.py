"""Optional hook for NVIDIA Audio2Face-3D facial animation.

CineRig does not run Audio2Face itself. If you bake a line's facial animation
by hand and save it where this module looks, the animator uses that baked
shape-key Action for the shot instead of the Rhubarb / amplitude visemes.

UNTESTED: this path has not been run against the real Audio2Face-3D extension.
Only the file lookup below is exercised; treat the steps as the intended
workflow, not a verified one.

Step by step, for one dialogue line (shot id `s03`, speaker `hero`):

 1. The character needs ARKit-style shape keys (jawOpen, mouthFunnel,
    mouthSmileLeft, ...). The asset inspector reports them as face readiness
    "arkit".
 2. Render the project once at PREVIEW_STILLS so the line's audio exists:
    <project>/audio/s03_<hash>.wav (48 kHz mono, silence trimmed).
 3. Open the character in Blender (same fps as the project) and, with the
    Audio2Face-3D extension, generate the animation from that WAV and bake it
    onto the character's shape keys. The audio must start on frame 1.
 4. Leave exactly one baked shape-key Action in the file (F-curves on
    key_blocks["<name>"].value) and save it as
        <project>/a2f/s03_hero.blend        ->  a2f/<shot id>_<character>.blend
 5. Render again. The plan now carries that path as dialogue["a2f_action"] for
    the shot; delete the file to go back to automatic lip-sync.

Re-bake whenever the line's text, voice or recording changes: the baked curves
are tied to the old audio and nothing here can detect that they are stale.
"""
from __future__ import annotations

from pathlib import Path


def find_baked_action(project_dir: str | Path, shot_id: str, character: str) -> Path | None:
    path = Path(project_dir) / "a2f" / f"{shot_id}_{character}.blend"
    return path if path.is_file() else None
