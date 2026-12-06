"""Preview stills and the resumable frame renderer.

    <out_dir>/stills/<shot id>.png
    <out_dir>/frames/<shot id>/frame_%06d.png   (global frame numbers)
    <out_dir>/frames/<shot id>/.fingerprint     (shot["fingerprint"] the frames belong to)

A frame only ever appears under its final name once it is complete, so a render
killed at any moment can simply be started again: finished frames are skipped,
and the frames of a shot whose fingerprint changed are thrown away first.
"""
from __future__ import annotations

import os
from pathlib import Path

from . import compat

# limit: one temporary name per folder (shorter than any frame name, see _folder), so
# two workers rendering the same shot folder at once would trample each other. Add the
# process id if the host ever runs parallel workers on one shot.
TMP_NAME = "_tmp.png"


def _short(path: Path) -> Path:  # compat-candidate
    """Windows: the 8.3 alias of an existing folder (the same folder under a
    shorter name), where the drive keeps such aliases; otherwise `path`."""
    if os.name != "nt":
        return path
    import ctypes
    buf = ctypes.create_unicode_buffer(1024)
    n = ctypes.windll.kernel32.GetShortPathNameW("\\\\?\\" + str(path), buf, len(buf))
    return Path(buf.value.removeprefix("\\\\?\\")) if 0 < n < len(buf) else path


def _folder(plan: dict, sub: str, longest_name: str) -> Path:
    """Create <out_dir>/<sub> and return it in a spelling Blender can write to.
    Blender on Windows is not long-path aware (measured on 5.3: a 260-character
    image path fails with 'Render error (No error) cannot save', folders stop at
    247), and deep project folders get there quickly."""
    out = Path(plan["out_dir"]).resolve()

    def fits(folder: Path) -> bool:
        return os.name != "nt" or (len(str(folder)) <= 247 and len(str(folder / longest_name)) <= 259)

    folder = out / sub
    if not fits(folder):
        folder = _short(out) / sub
        if not fits(folder):
            raise RuntimeError(
                f"The render folder path is too long for Windows ({len(str(out / sub / longest_name))} characters, "
                f"the limit is 259): {out / sub}\nMove the CineRig folder to a shorter path, for example C:\\CineRig.")
    folder.mkdir(parents=True, exist_ok=True)
    return folder


def _render(scene, path: Path) -> None:
    """Render the current frame to `path` through a temporary file."""
    # Blender appends the format's extension unless the name already ends in it,
    # so the temporary name has to end in .png to be the file that gets written.
    tmp = path.with_name(TMP_NAME)
    compat.render_still(scene, str(tmp))
    if not tmp.is_file() or tmp.stat().st_size == 0:
        raise RuntimeError(f"Blender rendered frame {scene.frame_current} but no image was written to "
                           f"{path.parent} - check that the disk is not full and the folder is writable.")
    os.replace(tmp, path)


def render_stills(scene, plan: dict, shots: list, activate) -> list[str]:
    """One PNG per shot at its still frame. -> the image paths"""
    folder = _folder(plan, "stills", max((s["id"] for s in shots), key=len, default="") + ".png")
    named = Path(plan["out_dir"]).resolve() / "stills"  # how the plan spells that same folder
    paths = []
    for i, shot in enumerate(shots, 1):
        activate(shot)
        scene.frame_set(shot["still_frame"])
        name = f"{shot['id']}.png"
        _render(scene, folder / name)
        paths.append(str(named / name))
        compat.emit("still", shot=shot["id"], path=paths[-1], done=i, total=len(shots))
    return paths


def render_frames(scene, plan: dict, shots: list, activate) -> dict:
    """Render every missing frame of `shots`. -> {"rendered", "skipped", "frames_dir"}"""
    total = sum(shot["frame_end"] - shot["frame_start"] + 1 for shot in shots)
    rendered = skipped = 0
    for shot in shots:
        folder = _folder(plan, os.path.join("frames", shot["id"]), "frame_000000.png")
        stamp = folder / ".fingerprint"
        if not stamp.is_file() or stamp.read_text(encoding="utf-8").strip() != shot["fingerprint"]:
            # Frames first, stamp last: dying in between leaves the old stamp, so
            # the next run still sees the folder as stale.
            for stale in folder.glob("*.png"):
                stale.unlink()
            stamp.write_text(shot["fingerprint"], encoding="utf-8")
        activate(shot)
        for f in range(shot["frame_start"], shot["frame_end"] + 1):
            path = folder / f"frame_{f:06d}.png"
            skip = path.is_file() and path.stat().st_size > 0
            if skip:
                skipped += 1
            else:
                scene.frame_set(f)
                _render(scene, path)
                rendered += 1
            compat.emit("progress", stage="render", shot=shot["id"], frame=f,
                        done=rendered + skipped, total=total, skipped=skip)
    return {"rendered": rendered, "skipped": skipped,
            "frames_dir": str(Path(plan["out_dir"]).resolve() / "frames")}
