"""Paths and external tool discovery (Blender, FFmpeg, Rhubarb). Stdlib only."""
from __future__ import annotations

import functools
import glob
import os
import re
import shutil
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
ASSETS = Path(os.environ.get("CINERIG_ASSETS") or ROOT / "assets")
PROJECTS = Path(os.environ.get("CINERIG_PROJECTS") or ROOT / "projects")
CACHE = Path(os.environ.get("CINERIG_CACHE") or ROOT / "cache")
TOOLS = ROOT / "tools"  # optional drop-in binaries, e.g. tools/rhubarb/rhubarb.exe
WORKER = ROOT / "blender_worker"
ASSET_FOLDERS = ("characters", "sets", "animations", "audio", "hdri")
MIN_BLENDER = (4, 2)
EXE = ".exe" if os.name == "nt" else ""


def ensure_dirs() -> None:
    for d in [PROJECTS, CACHE, *(ASSETS / f for f in ASSET_FOLDERS)]:
        d.mkdir(parents=True, exist_ok=True)


@functools.lru_cache(maxsize=None)
def blender_version_of(exe: str) -> tuple[int, int, int] | None:
    try:
        out = subprocess.run([exe, "--version"], capture_output=True, text=True, timeout=60).stdout
    except (OSError, subprocess.SubprocessError):
        return None
    m = re.search(r"Blender (\d+)\.(\d+)(?:\.(\d+))?", out)
    return (int(m[1]), int(m[2]), int(m[3] or 0)) if m else None


def _blender_candidates() -> list[str]:
    found: list[str] = []
    on_path = shutil.which("blender")
    if on_path:
        found.append(on_path)
    if os.name == "nt":
        roots = [os.environ.get(k) for k in ("ProgramFiles", "ProgramFiles(x86)", "ProgramW6432")]
        for root in filter(None, roots):
            found += glob.glob(os.path.join(root, "Blender Foundation", "Blender*", "blender.exe"))
            found += glob.glob(os.path.join(root, "Steam", "steamapps", "common", "Blender", "blender.exe"))
        local = os.environ.get("LOCALAPPDATA")
        if local:
            found += glob.glob(os.path.join(local, "Programs", "Blender*", "blender.exe"))
    elif sys.platform == "darwin":
        found += glob.glob("/Applications/Blender*.app/Contents/MacOS/Blender")
    else:
        found += ["/usr/bin/blender", "/usr/local/bin/blender", "/snap/bin/blender"]
        found += glob.glob(os.path.expanduser("~/blender*/blender"))
    return list(dict.fromkeys(p for p in found if os.path.isfile(p)))


@functools.lru_cache(maxsize=None)
def find_blender() -> tuple[str, tuple[int, int, int]] | None:
    """(executable, version) of the Blender to use, or None.

    CINERIG_BLENDER wins; otherwise the newest installed Blender >= 4.2.
    """
    override = os.environ.get("CINERIG_BLENDER")
    if override:
        v = blender_version_of(override)
        return (override, v) if v else None
    best = None
    for exe in _blender_candidates():
        v = blender_version_of(exe)
        if v and v[:2] >= MIN_BLENDER and (best is None or v > best[1]):
            best = (exe, v)
    return best


def require_blender() -> tuple[str, tuple[int, int, int]]:
    found = find_blender()
    if not found:
        raise RuntimeError(
            "Blender 4.2 or newer was not found. Install it from blender.org, "
            "or set the CINERIG_BLENDER environment variable to blender.exe."
        )
    return found


def find_tool(name: str) -> str | None:
    """Locate ffmpeg / ffprobe / rhubarb: env override, tools/ folder, then PATH."""
    override = os.environ.get(f"CINERIG_{name.upper()}")
    if override and os.path.isfile(override):
        return override
    for local in (TOOLS / name / f"{name}{EXE}", TOOLS / f"{name}{EXE}"):
        if local.is_file():
            return str(local)
    if name == "rhubarb":  # release zips unpack to a versioned folder
        hits = glob.glob(str(TOOLS / "*hubarb*" / f"rhubarb{EXE}"))
        if hits:
            return hits[0]
    return shutil.which(name)


def require_tool(name: str) -> str:
    exe = find_tool(name)
    if not exe:
        raise RuntimeError(f"'{name}' was not found. Install it and make sure it is on PATH.")
    return exe


def resolve_asset(value: str | os.PathLike) -> Path:
    """Asset references are absolute, or relative to the assets/ folder."""
    p = Path(value)
    return p if p.is_absolute() else ASSETS / p


def blender_cmd(script: str | Path, *args: str) -> list[str]:
    """Command line for one headless worker run. Non-zero exit on a Python error."""
    exe, _ = require_blender()
    return [exe, "--background", "--factory-startup", "--python-exit-code", "1",
            "--python", str(script), "--", *map(str, args)]
