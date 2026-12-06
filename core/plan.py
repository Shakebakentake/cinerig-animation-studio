"""Storyboard -> render plan.

The render plan is the single plain-JSON document handed to headless Blender
(blender_worker/director.py). Everything is resolved here on the host side:
absolute paths, frame ranges, per-frame mouth shapes, which action clip a name
like "walk" really means for each character, and the render-tier settings.
Blender never sees pydantic, audio files or guesswork.
"""
from __future__ import annotations

import hashlib
import json
import re
from pathlib import Path

from . import config, rig_map, timing
from .schema import SPLAT_EXTS, Project, ProjectSettings, slugify

TIERS = ("PREVIEW_STILLS", "DRAFT_VIDEO", "FINAL_CINEMA")
LENS_BY_MOVE = {"wide_establish": 24, "over_shoulder": 50, "closeup_85mm": 85,
                "slow_dolly_in": 35, "orbit_hero": 35, "handheld_tension": 35}
FSTOP_BY_MOVE = {"wide_establish": 5.6, "over_shoulder": 2.8, "closeup_85mm": 2.0,
                 "slow_dolly_in": 2.8, "orbit_hero": 4.0, "handheld_tension": 2.8}


def render_settings(tier: str, s: ProjectSettings) -> dict:
    """The three render tiers. Stills and drafts are always fast EEVEE at 720p."""
    if tier not in TIERS:
        raise ValueError(f"unknown render tier '{tier}' (expected one of {TIERS})")
    wide = s.aspect_ratio == "16:9"
    if tier == "FINAL_CINEMA":
        cycles = s.render_engine == "CYCLES"
        w, h = (1920, 1080) if wide else (1080, 1920)
        return {"engine": s.render_engine, "width": w, "height": h, "fps": s.fps,
                "samples": 128 if cycles else 64, "motion_blur": True, "dof": True,
                "raytracing": not cycles, "denoise": True, "volumetrics": True, "bloom": True}
    w, h = (1280, 720) if wide else (720, 1280)
    draft = tier == "DRAFT_VIDEO"
    return {"engine": "EEVEE", "width": w, "height": h, "fps": 24 if draft else s.fps,
            "samples": 8 if draft else 16, "motion_blur": False, "dof": True,
            "raytracing": False, "denoise": False, "volumetrics": True, "bloom": True}


def _stamp(path: Path) -> list | None:
    try:
        st = path.stat()
        return [st.st_size, st.st_mtime_ns]
    except OSError:
        return None


def match_action(wanted: str, names: list[str]) -> str | None:
    """Find the clip a storyboard name refers to: exact, then a '|'-separated
    part ('Armature|walk|BaseLayer'), then the shortest name containing it."""
    w = rig_map.norm(wanted)
    if not w:  # '-', '!!': nothing to compare, and '' is "contained" in every name
        return wanted if wanted in names else None
    for n in names:
        if rig_map.norm(n) == w:
            return n
    for n in names:
        if w in [rig_map.norm(p) for p in re.split(r"[|/]", n)]:
            return n
    contains = [n for n in names if w in rig_map.norm(n)]
    return min(contains, key=len) if contains else None


def resolve_action(wanted: str, char_meta: dict, library: list[dict]) -> dict | None:
    """-> {"name": action datablock name, "file": None (embedded) | path of a clip file}."""
    hit = match_action(wanted, [a["name"] for a in char_meta.get("actions") or []])
    if hit:
        return {"name": hit, "file": None}
    # One pool of clip names and file names over assets/animations/*.fbx|glb|blend, so an
    # exact 'walk.fbx' beats a loose 'sword_walk.fbx' whatever order the files come in.
    pool: dict[str, dict] = {}
    for clip in library:
        actions = clip.get("actions") or []
        for a in actions:
            pool.setdefault(a["name"], {"name": a["name"], "file": clip["file"]})
        if actions:  # e.g. Mixamo 'walk.fbx' holding 'Armature|mixamo.com|Layer0': its longest clip
            longest = max(actions, key=lambda a: a.get("frame_end", 0) - a.get("frame_start", 0))["name"]
            pool.setdefault(Path(clip["file"]).stem, {"name": longest, "file": clip["file"]})
    hit = match_action(wanted, list(pool))
    return pool[hit] if hit else None


def _lipsync_mode(mode: str, has_poses: bool, jaw: str | None) -> tuple[str, str | None]:
    if mode == "none":
        return "none", None
    if mode == "jaw_bone":
        if jaw:
            return "jaw_bone", None
        return ("shape_keys", "no jaw bone found, using shape keys") if has_poses else \
               ("none", "no jaw bone found, lip-sync disabled")
    if has_poses:
        return "shape_keys", None
    if jaw:
        return "jaw_bone", "no viseme shape keys found, using the jaw bone" if mode == "shape_keys" else None
    return "none", "no facial shape keys or jaw bone found, lip-sync disabled"


def _fingerprint(base: dict, shot: dict) -> str:
    """Hash of everything that can change this shot's pixels and nothing else, so
    editing one shot does not throw away the rendered frames of the others."""
    scene_set = base["sets"][shot["set"]]
    cast, files = {}, [scene_set["hdri"], (shot["dialogue"] or {}).get("a2f_action")]
    for c in shot["characters"]:
        member = base["cast"][c["name"]]
        used = {w["action"]: member["actions"][w["action"]] for w in c["clips"]}
        cast[c["name"]] = {**member, "actions": used}
        files += [a["file"] for a in used.values() if a]
    stamps = [_stamp(Path(f)) for f in files if f]  # files the plan names without a stamp
    blob = json.dumps([base["render"], base["color_look"], scene_set, cast, stamps, shot],
                      sort_keys=True, default=str).encode()
    return hashlib.sha1(blob).hexdigest()[:16]


def build_plan(project: Project, tier: str, out_dir: str | Path, audio: dict | None = None,
               meta: dict | None = None, library: list[dict] | None = None,
               blender_version: tuple | None = None) -> dict:
    """Resolve `project` for one render tier.

    audio:   {shot id: {"wav": path, "duration": seconds, "cues": [Rhubarb cues], ...}}
    meta:    {absolute asset path: asset-inspector metadata}
    library: asset-inspector metadata of the clips in assets/animations
    """
    audio, meta, library = audio or {}, meta or {}, library or []
    s = project.project
    render = render_settings(tier, s)
    fps = render["fps"]
    warnings: list[str] = []

    cast: dict[str, dict] = {}
    for name, member in project.cast.items():
        path = config.resolve_asset(member.asset)
        m = meta.get(str(path)) or {}
        info = rig_map.analyze(m)
        face, marks = info["face"], dict(info["rig"]["landmarks"])
        poses = dict(face["viseme_poses"])
        for viseme, key in member.lipsync.viseme_map.items():
            poses[viseme] = {key: 1.0}
        jaw = member.lipsync.jaw_bone or marks.get("jaw")
        marks["jaw"] = jaw
        mode, note = _lipsync_mode(member.lipsync.mode, bool(poses), jaw)
        if note:
            warnings.append(f"{name}: {note}")
        wanted = sorted({cl.action for sh in project.shots for c in sh.characters
                         if c.name == name for cl in c.clips})
        actions = {}
        for a in wanted:
            actions[a] = resolve_action(a, m, library)
            if actions[a] is None:
                actions[a] = resolve_action("idle", m, library) if a != "idle" else None
                warnings.append(f"{name}: no animation clip named '{a}' was found"
                                + (", using 'idle' instead" if actions[a] else ", holding the rest pose"))
        guessed = info["rig"]["type"]
        cast[name] = {
            "asset": str(path), "stamp": _stamp(path), "height_m": member.height_m,
            "rig": {"type": guessed if guessed in ("mixamo", "rigify") else member.rig_type,
                    "landmarks": marks},
            "face": {"readiness": face["readiness"], "viseme_poses": poses,
                     "blink": face["blink"], "expressions": face["expressions"]},
            "lipsync": {"mode": mode, "jaw_bone": jaw, "jaw_max_deg": member.lipsync.jaw_max_deg,
                        "jaw_open": rig_map.JAW_OPEN},
            "actions": actions,
        }

    sets: dict[str, dict] = {}
    for name, spec in project.sets.items():
        path = config.resolve_asset(spec.asset) if spec.asset else None
        splat = bool(path) and path.suffix.lower() in SPLAT_EXTS
        if splat and blender_version and tuple(blender_version[:2]) < (5, 3):
            raise ValueError(f"set '{name}': Gaussian splat files need Blender 5.3 or newer "
                             f"(found {'.'.join(map(str, blender_version))})")
        hdri = config.resolve_asset(spec.hdri) if spec.hdri else None
        sets[name] = {"asset": str(path) if path else None, "stamp": _stamp(path) if path else None,
                      "kind": "splat" if splat else "mesh" if path else "builtin",
                      "sky": spec.sky, "hdri": str(hdri) if hdri else None,
                      "fog_density": spec.fog_density, "lighting": spec.lighting}

    durations = [timing.shot_duration(sh.duration_s, (audio.get(sh.id) or {}).get("duration"))
                 for sh in project.shots]
    ranges = timing.frame_ranges(durations, fps)
    base = {"render": render, "color_look": s.color_look, "cast": cast, "sets": sets}
    shots = []
    for i, (sh, (f0, f1)) in enumerate(zip(project.shots, ranges)):
        dialogue = None
        if sh.dialogue:
            a = audio.get(sh.id) or {}
            start = timing.audio_start_frame(f0, fps)
            dialogue = {
                "speaker": sh.dialogue.speaker, "text": sh.dialogue.text,
                "audio": a.get("wav"), "duration_s": a.get("duration", 0.0),
                "audio_start_frame": start, "audio_offset_s": timing.frame_to_seconds(start, fps),
                "visemes": timing.cues_to_keyframes(a.get("cues") or [], fps, start, f1),
                "lipsync_engine": a.get("engine"), "a2f_action": a.get("a2f_action"),
            }
        cam = sh.camera
        target = cam.target or (sh.dialogue.speaker if sh.dialogue else
                                sh.characters[0].name if sh.characters else None)
        shot = {
            "id": sh.id, "index": i, "set": sh.set, "emotion": sh.emotion,
            "frame_start": f0, "frame_end": f1, "still_frame": timing.still_frame(f0, f1),
            "characters": [{
                "name": c.name, "start": list(c.start), "end": list(c.end or c.start),
                "facing_deg": c.facing_deg, "emotion": c.emotion or sh.emotion,
                "clips": timing.split_clips([cl.model_dump() for cl in c.clips], f0, f1, fps),
            } for c in sh.characters],
            "dialogue": dialogue,
            "camera": {"move": cam.move, "lens_mm": cam.lens_mm or LENS_BY_MOVE[cam.move],
                       "target": target, "focus_bone": cam.focus_bone, "handheld": cam.handheld,
                       "fstop": cam.fstop or FSTOP_BY_MOVE[cam.move]},
        }
        shot["fingerprint"] = _fingerprint(base, shot)
        shots.append(shot)

    frame_end = ranges[-1][1]
    return {
        "schema": 1, "title": s.title, "slug": slugify(s.title), "tier": tier, "fps": fps,
        "render": render, "color_look": s.color_look, "out_dir": str(out_dir),
        "cast": cast, "sets": sets, "shots": shots,
        "frame_start": 1, "frame_end": frame_end, "duration_s": frame_end / fps,
        "blender_version": list(blender_version) if blender_version else None,
        "warnings": warnings,
    }
