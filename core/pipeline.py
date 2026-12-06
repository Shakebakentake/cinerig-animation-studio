"""Host-side orchestrator: storyboard -> audio -> lip-sync -> render plan ->
headless Blender -> FFmpeg master. One call per render job; every stage is
cached or resumable, so re-running after an edit only redoes what changed.
"""
from __future__ import annotations

import hashlib
import json
import subprocess
import threading
from pathlib import Path
from typing import Callable

from . import config, timing
from .plan import build_plan
from .schema import Project, load_project

EVENT_PREFIX = "@@CINERIG "  # worker -> host progress lines on stdout
VIDEO_QUALITY = {"DRAFT_VIDEO": {"crf": 23, "preset": "veryfast"},
                 "FINAL_CINEMA": {"crf": 17, "preset": "slow"}}


class PipelineCancelled(Exception):
    pass


def _emit(on_event: Callable | None, stage: str, message: str = "", **extra) -> None:
    if on_event:
        on_event({"stage": stage, "message": message, **extra})


def run_blender(cmd: list[str], on_event: Callable | None = None,
                cancel: threading.Event | None = None, log_path: Path | None = None) -> list[dict]:
    """Run a headless worker, forwarding its @@CINERIG events. Raises with the
    tail of the log when Blender fails."""
    events: list[dict] = []
    tail: list[str] = []
    log = open(log_path, "w", encoding="utf-8") if log_path else None
    proc = subprocess.Popen(cmd, stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
                            text=True, encoding="utf-8", errors="replace")
    try:
        for line in proc.stdout:
            if log:
                log.write(line)
            if line.startswith(EVENT_PREFIX):
                try:
                    event = json.loads(line[len(EVENT_PREFIX):])
                except ValueError:
                    continue
                events.append(event)
                if on_event:
                    on_event({"stage": "blender", **event})
            else:
                tail = (tail + [line.rstrip()])[-40:]
            # limit: cancel is checked per output line (Blender prints every frame);
            # add a watchdog thread if a silent multi-minute frame must be interruptible.
            if cancel is not None and cancel.is_set():
                proc.terminate()
                raise PipelineCancelled()
        code = proc.wait()
    finally:
        if proc.poll() is None:
            proc.kill()
        if log:
            log.close()
    if code != 0:
        errors = [e.get("message", "") for e in events if e.get("event") == "error"]
        raise RuntimeError("Blender failed" + (": " + errors[-1] if errors else "") + "\n" + "\n".join(tail[-25:]))
    return events


def prepare_audio(project: Project, pdir: Path, on_event: Callable | None = None) -> dict:
    """Voice every dialogue line (TTS or a recorded .wav) and compute mouth cues.
    Results are cached next to the project; unchanged lines cost nothing."""
    from audio_pipeline import a2f_adapter, lipsync, tts

    out: dict[str, dict] = {}
    lines = [sh for sh in project.shots if sh.dialogue]
    adir = pdir / "audio"
    adir.mkdir(parents=True, exist_ok=True)
    for i, sh in enumerate(lines):
        d = sh.dialogue
        member = project.cast[d.speaker]
        _emit(on_event, "audio", f"Voicing {sh.id}", done=i, total=len(lines))
        if d.audio_file:
            src = config.resolve_asset(d.audio_file)
            if not src.is_file():
                raise FileNotFoundError(f"shot '{sh.id}': recorded audio not found: {src}")
            st = src.stat()
            key = hashlib.sha1(f"{src}|{st.st_size}|{st.st_mtime_ns}".encode()).hexdigest()[:12]
            wav = adir / f"{sh.id}_rec_{key}.wav"
            if not wav.is_file():
                tts.import_recording(src, wav)
            engine = "recording"
        else:
            key = hashlib.sha1(f"{project.project.tts_engine}|{member.voice}|{d.text}".encode()).hexdigest()[:12]
            wav = adir / f"{sh.id}_{key}.wav"
            meta_file = wav.with_suffix(".tts.json")
            if not wav.is_file() or not meta_file.is_file():
                result = tts.synthesize(d.text, wav, voice=member.voice, engine=project.project.tts_engine)
                meta_file.write_text(json.dumps({"engine": result["engine"]}), encoding="utf-8")
            engine = json.loads(meta_file.read_text(encoding="utf-8"))["engine"]
        cue_file = wav.with_suffix(".cues.json")
        if not cue_file.is_file():
            cue_file.write_text(json.dumps(lipsync.generate_cues(wav, d.text)), encoding="utf-8")
        cues = json.loads(cue_file.read_text(encoding="utf-8"))
        a2f = a2f_adapter.find_baked_action(pdir, sh.id, d.speaker)
        out[sh.id] = {"wav": str(wav), "duration": tts.wav_duration(wav), "cues": cues["cues"],
                      "engine": cues["engine"], "tts_engine": engine,
                      "a2f_action": str(a2f) if a2f else None}
    _emit(on_event, "audio", "Dialogue ready", done=len(lines), total=len(lines))
    return out


def inspect_assets(project: Project, on_event: Callable | None = None) -> tuple[dict, list[dict]]:
    from . import asset_inspector

    paths = [config.resolve_asset(m.asset) for m in project.cast.values()]
    paths += [config.resolve_asset(s.asset) for s in project.sets.values() if s.asset]
    meta = {}
    for i, path in enumerate(dict.fromkeys(paths)):
        if not path.is_file():
            raise FileNotFoundError(f"Asset not found: {path}")
        _emit(on_event, "inspect", f"Inspecting {path.name}", done=i, total=len(paths))
        meta[str(path)] = asset_inspector.inspect(path)
    return meta, asset_inspector.scan_library("animations")


def master_spec(plan: dict, project: Project, out_dir: Path) -> dict:
    """What audio_pipeline.master needs to stitch + mix the final MP4."""
    from audio_pipeline import master

    s = project.project
    lines = [sh["dialogue"] for sh in plan["shots"] if sh["dialogue"] and sh["dialogue"]["audio"]]
    srt = None
    if s.subtitles and lines:
        srt = master.write_srt([{"start_s": d["audio_offset_s"],
                                 "end_s": d["audio_offset_s"] + d["duration_s"] + 0.3,
                                 "text": d["text"]} for d in lines], out_dir / "subtitles.srt")
    music = config.resolve_asset(s.music) if s.music else None
    return {
        "shots": [{"dir": str(out_dir / "frames" / sh["id"]), "pattern": "frame_%06d.png",
                   "start_number": sh["frame_start"],
                   "frames": sh["frame_end"] - sh["frame_start"] + 1} for sh in plan["shots"]],
        "fps": plan["fps"], "width": plan["render"]["width"], "height": plan["render"]["height"],
        "dialogue": [{"wav": d["audio"], "offset_s": d["audio_offset_s"]} for d in lines],
        "music": str(music) if music and music.is_file() else None,
        "music_volume": s.music_volume, "duck": True, "room_tone": s.room_tone,
        "subtitles": str(srt) if srt else None, "duration_s": plan["duration_s"],
        "out": str(out_dir / f"{plan['slug']}_{plan['tier'].lower()}.mp4"),
        **VIDEO_QUALITY[plan["tier"]],
    }


def image_stats(path: str | Path) -> tuple[float, int]:
    """(mean, max) brightness 0-255 of an image, via ffmpeg. Used to catch black renders."""
    cmd = [config.require_tool("ffmpeg"), "-v", "error", "-i", str(path),
           "-vf", "scale=64:36,format=gray", "-f", "rawvideo", "-"]
    data = subprocess.run(cmd, capture_output=True, check=True).stdout
    return (sum(data) / len(data), max(data)) if data else (0.0, 0)


def run_pipeline(pdir: str | Path, tier: str, shots: list[str] | None = None,
                 on_event: Callable | None = None, cancel: threading.Event | None = None) -> dict:
    """Render one tier of the project in `pdir` (the folder holding project.json).

    shots: optional shot ids, honoured for PREVIEW_STILLS only. Video tiers always
    cover the whole film - shots whose frames are already on disk and unchanged
    are skipped by the resumable renderer, so that is cheap.
    """
    from audio_pipeline import master

    pdir = Path(pdir)
    project = load_project(pdir / "project.json")
    blender, version = config.require_blender()
    out_dir = pdir / "renders" / tier.lower()
    out_dir.mkdir(parents=True, exist_ok=True)

    audio = prepare_audio(project, pdir, on_event)
    meta, library = inspect_assets(project, on_event)
    plan = build_plan(project, tier, out_dir, audio=audio, meta=meta, library=library,
                      blender_version=version)
    plan_path = out_dir / "plan.json"
    plan_path.write_text(json.dumps(plan, indent=1), encoding="utf-8")
    _emit(on_event, "plan", f"{len(plan['shots'])} shots, {plan['frame_end']} frames, "
          f"{plan['duration_s']:.1f}s", warnings=plan["warnings"])

    stills = tier == "PREVIEW_STILLS"
    ids = [sh["id"] for sh in plan["shots"]]
    chosen = [i for i in ids if i in shots] if (stills and shots) else ids
    cmd = config.blender_cmd(config.WORKER / "director.py", "--plan", plan_path,
                             "--mode", "stills" if stills else "frames", "--shots", ",".join(chosen))
    events = run_blender(cmd, on_event, cancel, out_dir / "blender.log")
    warnings = plan["warnings"] + [e["message"] for e in events if e.get("event") == "warning"]
    result = {"tier": tier, "out_dir": str(out_dir), "plan": str(plan_path), "warnings": warnings,
              "stills": [str(out_dir / "stills" / f"{i}.png") for i in chosen] if stills else [],
              "video": None, "probe": None, "duration_s": plan["duration_s"]}

    if not stills:
        _emit(on_event, "master", "Mixing sound and encoding MP4")
        spec = master_spec(plan, project, out_dir)
        total = plan["frame_end"]
        video = master.master(spec, on_progress=lambda f: _emit(
            on_event, "master", "Encoding", done=min(f, total), total=total))
        result["video"] = str(video)
        result["probe"] = master.probe(video)
    _emit(on_event, "done", "Finished", result=result)
    return result


__all__ = ["run_pipeline", "prepare_audio", "inspect_assets", "master_spec", "run_blender",
           "image_stats", "PipelineCancelled", "EVENT_PREFIX", "timing"]
