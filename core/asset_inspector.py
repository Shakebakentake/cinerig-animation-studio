"""Asset inspector, host side: what is inside a character / set / animation file.

Headless Blender (blender_worker/inspect_asset.py) opens the file once and
writes its raw metadata plus a thumbnail into cache/assets/. The cache key
covers path, size and modification time, so an edited file is re-inspected
automatically and its old entry is simply left behind.
"""
from __future__ import annotations

import hashlib
import json
import subprocess
import threading
from pathlib import Path

from . import config, rig_map
from .schema import ANIMATION_EXTS, CHARACTER_EXTS, SET_EXTS, SPLAT_EXTS

LIBRARY_EXTS = {"characters": CHARACTER_EXTS, "sets": SET_EXTS, "animations": ANIMATION_EXTS}
TIMEOUT_S = 300
_worker_lock = threading.Lock()  # one Blender at a time, and never two runs for the same file


def cache_paths(path: str | Path) -> tuple[Path, Path]:
    """(metadata json, thumbnail png) for the file as it is on disk right now."""
    path = Path(path).resolve()
    st = path.stat()
    key = hashlib.sha1(f"{path}|{st.st_size}|{st.st_mtime_ns}".encode()).hexdigest()[:16]
    folder = config.CACHE / "assets"
    return folder / f"{key}.json", folder / f"{key}.png"


def _failed(path: Path, error: str) -> dict:
    """Same shape as the worker's metadata, for a file it could not report on."""
    ext = path.suffix.lower()
    return {"file": str(path), "ext": ext, "blender_version": None,
            "bbox": {"min": [0.0] * 3, "max": [0.0] * 3, "height": 0.0},
            "armatures": [], "actions": [], "shape_keys": {}, "materials": [],
            "meshes": 0, "polygons": 0, "kind": "splat" if ext in SPLAT_EXTS else "set", "errors": [error]}


def _read(json_path: Path) -> dict | None:
    try:
        return json.loads(json_path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None


def _run_worker(path: Path, json_path: Path, png_path: Path) -> dict:
    try:
        cmd = config.blender_cmd(config.WORKER / "inspect_asset.py", "--asset", path,
                                 "--out", json_path, "--thumb", png_path)
    except RuntimeError as ex:  # Blender is not installed: not this file's fault, so not cached
        return _failed(path, str(ex))
    json_path.parent.mkdir(parents=True, exist_ok=True)
    for old in (json_path, png_path):  # a forced re-run must not keep the previous thumbnail
        old.unlink(missing_ok=True)
    try:
        run = subprocess.run(cmd, capture_output=True, text=True, encoding="utf-8", errors="replace",
                             timeout=TIMEOUT_S)
        tail = "\n".join((run.stdout + run.stderr).strip().splitlines()[-8:])
        problem = f"Blender stopped unexpectedly while opening this file (exit code {run.returncode}).\n{tail}"
    except subprocess.TimeoutExpired:
        problem = f"Blender needed more than {TIMEOUT_S} seconds to open this file; it may be too large."
    except OSError as ex:
        return _failed(path, f"Blender could not be started: {ex}")
    meta = _read(json_path)
    if meta is None:
        # Cached like any other result: a file that crashes or stalls Blender would
        # otherwise cost minutes on every library scan. inspect(force=True) retries.
        meta = _failed(path, problem)
        json_path.write_text(json.dumps(meta, indent=1), encoding="utf-8")
    return meta


def inspect(path: str | Path, force: bool = False) -> dict:
    """Metadata of one asset file (absolute, or relative to assets/). Never raises
    for a broken asset: the problem is described in the result's "errors"."""
    path = config.resolve_asset(path).resolve()
    if not path.is_file():
        meta, png_path, size = _failed(path, f"File not found: {path}"), None, 0
    else:
        json_path, png_path = cache_paths(path)
        meta = None if force else _read(json_path)
        if meta is None:
            with _worker_lock:  # re-check: another thread may have just inspected this file
                meta = (None if force else _read(json_path)) or _run_worker(path, json_path, png_path)
        size = path.stat().st_size
    assets = config.ASSETS.resolve()
    rel = path.relative_to(assets) if path.is_relative_to(assets) else None
    return {**meta, **rig_map.analyze(meta),
            "thumbnail": str(png_path) if png_path and png_path.is_file() else None,
            "name": path.stem, "category": rel.parts[0] if rel and len(rel.parts) > 1 else None,
            "rel": rel.as_posix() if rel else None, "size": size}


def scan_library(category: str | None = None) -> list[dict]:
    """Inspect every supported file under assets/<category> (all three library
    folders when None), sorted by name."""
    if category is not None and category not in LIBRARY_EXTS:
        raise ValueError(f"unknown asset category '{category}' (expected one of {', '.join(LIBRARY_EXTS)})")
    found = []
    for cat in [category] if category else LIBRARY_EXTS:
        # limit: one Blender launch per new or changed file (10-60 s each with the
        # thumbnail); inspect several files per launch if first scans of big libraries hurt.
        found += [inspect(p) for p in sorted((config.ASSETS / cat).rglob("*"))
                  if p.is_file() and p.suffix.lower() in LIBRARY_EXTS[cat]]
    return sorted(found, key=lambda m: (m["name"].lower(), m["file"]))
