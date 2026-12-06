"""FFmpeg masterer: per-shot PNG sequences + dialogue / music / room tone -> one H.264 MP4.

Paths: every file is its own argv entry (absolute, no shell), so spaces are
harmless there. The one path that must live INSIDE a filter string is the
subtitle file, where a Windows drive colon collides with the filter option
separator. So the command names the .srt by bare file name only, and master()
runs FFmpeg with cwd = the folder holding it. Anyone else running the output of
build_ffmpeg_cmd() with subtitles must use that same working directory.
"""
from __future__ import annotations

import json
import os
import re
import subprocess
import tempfile
from fractions import Fraction
from pathlib import Path
from typing import Callable

from core import config

AUDIO_FMT = "aresample=48000,aformat=sample_fmts=fltp:channel_layouts=stereo"
WINDOWS_CMD_LIMIT = 32000  # CreateProcess takes at most 32767 characters


def _filter_arg(value: str) -> str:
    """Escape one option value for -filter_complex: option level, then graph level."""
    value = re.sub(r"([\\':])", r"\\\1", value)
    return re.sub(r"([\\'\[\],;])", r"\\\1", value)


def _subtitle_filter(srt_name: str, w: int, h: int) -> str:
    # PlayRes = frame size, so every number below is a real pixel count.
    size = round(min(w, h) * 0.05)  # 5% of the short side: 54 px on 1080p, landscape or 9:16
    side = round((w - min(w * 0.88, size * 24)) / 2)  # wrap at ~45 characters, inside the safe area
    style = {
        "PlayResX": w, "PlayResY": h, "FontName": "Arial", "FontSize": size,
        "PrimaryColour": "&H00FFFFFF", "OutlineColour": "&H00000000",
        "BorderStyle": 1, "Outline": round(size / 14, 1), "Shadow": 0, "Alignment": 2,
        "MarginL": side, "MarginR": side,
        "MarginV": round(h * (0.12 if h > w else 0.06)),  # 9:16: stay above the phone UI
    }
    return (f"subtitles=filename={_filter_arg(srt_name)}:force_style='"
            + ",".join(f"{k}={v}" for k, v in style.items()) + "'")


def build_ffmpeg_cmd(spec: dict, ffmpeg: str = "ffmpeg") -> list[str]:
    """FFmpeg command for a master spec (see core.pipeline.master_spec). Pure.
    With subtitles it must run with cwd = the .srt's folder (module docstring)."""
    fps, seconds = spec["fps"], spec["duration_s"]
    dur = f"{seconds:.6f}"
    w, h = spec["width"] // 2 * 2, spec["height"] // 2 * 2  # yuv420p needs even dimensions
    shots, lines = spec["shots"], spec["dialogue"]
    cmd = [ffmpeg, "-hide_banner", "-nostdin", "-y", "-loglevel", "error", "-nostats", "-progress", "pipe:1"]
    graph = []

    for i, sh in enumerate(shots):
        # '%' in a folder name would otherwise be read as part of the frame-number pattern
        folder = os.path.abspath(sh["dir"]).replace("%", "%%")
        cmd += ["-framerate", str(fps), "-start_number", str(sh["start_number"]),
                "-i", os.path.join(folder, sh["pattern"])]
        graph.append(f"[{i}:v]trim=end_frame={sh['frames']},setpts=PTS-STARTPTS[v{i}]")
    # Colour is settled in the graph: swscale would otherwise convert RGB with the
    # BT.601 matrix, and FFmpeg 7+ takes the stream's tags from the frames (the
    # -color_* output flags below only still matter on older builds).
    video = (f"concat=n={len(shots)}:v=1:a=0,scale={w}:{h}:out_color_matrix=bt709:out_range=tv,"
             "setsar=1,format=yuv420p,setparams=color_primaries=bt709:color_trc=bt709")
    if spec.get("subtitles"):
        video += "," + _subtitle_filter(Path(spec["subtitles"]).name, w, h)
    graph.append("".join(f"[v{i}]" for i in range(len(shots))) + video + "[v]")

    # Silence goes first and every mix uses duration=first: the audio always exists
    # and is exactly as long as the film, with or without dialogue.
    graph.append(f"anullsrc=r=48000:cl=stereo:d={dur}[sil]")
    for j, line in enumerate(lines):
        cmd += ["-i", os.path.abspath(line["wav"])]
        graph.append(f"[{len(shots) + j}:a]{AUDIO_FMT},adelay={round(line['offset_s'] * 1000)}:all=1[d{j}]")
    graph.append("[sil]" + "".join(f"[d{j}]" for j in range(len(lines)))
                 + f"amix=inputs={len(lines) + 1}:duration=first:normalize=0[dlg]")
    mix = ["[dlg]"]
    if spec.get("music"):
        cmd += ["-stream_loop", "-1", "-i", os.path.abspath(spec["music"])]
        fade = min(1.5, seconds)
        graph.append(f"[{len(shots) + len(lines)}:a]{AUDIO_FMT},volume={spec['music_volume']},"
                     f"afade=t=out:st={seconds - fade:.3f}:d={fade:.3f}[bed]")
        if spec.get("duck") and lines:
            # The dialogue bus keys the compressor; it spans the film, so the bed does too.
            graph += ["[dlg]asplit[say][key]",
                      "[bed][key]sidechaincompress=threshold=0.02:ratio=6:attack=40:release=700[ducked]"]
            mix = ["[say]", "[ducked]"]
        else:
            mix.append("[bed]")
    if spec.get("room_tone"):
        graph.append(f"anoisesrc=r=48000:color=brown:amplitude=0.012:seed=1:d={dur},"
                     f"highpass=f=100,lowpass=f=1500,{AUDIO_FMT}[tone]")
        mix.append("[tone]")
    graph.append("".join(mix) + f"amix=inputs={len(mix)}:duration=first:normalize=0,"
                 "alimiter=limit=0.891:level=false:latency=true[a]")

    return cmd + [
        "-filter_complex", ";".join(graph), "-map", "[v]", "-map", "[a]",
        "-c:v", "libx264", "-preset", spec["preset"], "-crf", str(spec["crf"]), "-pix_fmt", "yuv420p",
        "-r", str(fps), "-fps_mode", "cfr",
        "-colorspace", "bt709", "-color_primaries", "bt709", "-color_trc", "bt709", "-color_range", "tv",
        "-c:a", "aac", "-b:a", "192k", "-ar", "48000", "-ac", "2",
        "-t", dur, "-movflags", "+faststart", "-f", "mp4", os.path.abspath(spec["out"]),
    ]


def _stamp(seconds: float) -> str:
    ms = max(0, round(seconds * 1000))
    return f"{ms // 3600000:02d}:{ms // 60000 % 60:02d}:{ms // 1000 % 60:02d},{ms % 1000:03d}"


def write_srt(lines: list[dict], path: str | Path) -> Path:
    cues = sorted((l for l in lines if l["text"].strip()), key=lambda l: l["start_s"])
    blocks = []
    for i, cue in enumerate(cues):
        # A cue that outlasts the next one's start would stack two subtitles on screen.
        end = min([cue["end_s"]] + [n["start_s"] for n in cues[i + 1:i + 2]])
        # A blank line inside the text would end the cue early.
        text = "\n".join(t.strip() for t in cue["text"].splitlines() if t.strip())
        blocks.append(f"{i + 1}\n{_stamp(cue['start_s'])} --> {_stamp(end)}\n{text}\n")
    path = Path(path)
    path.write_text("\n".join(blocks), encoding="utf-8", newline="\n")
    return path


def master(spec: dict, on_progress: Callable[[int], None] | None = None) -> Path:
    """Stitch, mix and encode. Returns the finished MP4 (replaced atomically)."""
    frames = [Path(sh["dir"]) / (sh["pattern"] % n) for sh in spec["shots"]
              for n in range(sh["start_number"], sh["start_number"] + sh["frames"])]
    missing = [p for p in frames if not p.is_file()]
    if missing:
        raise FileNotFoundError(
            f"{len(missing)} of {len(frames)} rendered frames are missing; the first one is {missing[0]}. "
            "Render the film again (finished frames are kept) and the video is assembled once all exist.")

    out = Path(spec["out"])
    out.parent.mkdir(parents=True, exist_ok=True)
    tmp = out.with_name(out.name + ".part")
    cmd = build_ffmpeg_cmd({**spec, "out": str(tmp)}, config.require_tool("ffmpeg"))
    # limit: one -i per shot on the command line; with long project paths that
    # hits the Windows limit around 100 shots. Upgrade: concat-demuxer list file
    # plus -/filter_complex <file>.
    if os.name == "nt" and len(subprocess.list2cmdline(cmd)) > WINDOWS_CMD_LIMIT:
        raise RuntimeError(f"This film has too many shots ({len(spec['shots'])}) for one FFmpeg command "
                           "on Windows. Move the project to a shorter folder path or use fewer shots.")
    cwd = Path(spec["subtitles"]).parent if spec.get("subtitles") else None  # see module docstring
    try:
        # stderr goes to a file, not a pipe: nothing to drain, so no deadlock
        with tempfile.TemporaryFile() as err, subprocess.Popen(
                cmd, cwd=cwd, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=err, text=True) as proc:
            try:
                for line in proc.stdout:
                    if on_progress and line.startswith("frame="):
                        on_progress(int(line[6:]))
            except BaseException:  # on_progress raised (e.g. a cancel): don't orphan ffmpeg
                proc.kill()
                raise
            if proc.wait():
                err.seek(0)
                tail = err.read().decode("utf-8", "replace").strip().splitlines()[-15:]
                raise RuntimeError("FFmpeg could not build the video:\n" + "\n".join(tail))
        try:
            os.replace(tmp, out)
        except PermissionError:
            raise RuntimeError(f"Could not replace {out}: it is open in another program "
                               "(a video player?). Close it and render again.") from None
    finally:
        tmp.unlink(missing_ok=True)
    return out


def probe(path: str | Path) -> dict:
    cmd = [config.require_tool("ffprobe"), "-v", "error", "-count_packets", "-show_format",
           "-show_streams", "-of", "json", str(path)]
    run = subprocess.run(cmd, capture_output=True, text=True, encoding="utf-8", errors="replace")
    if run.returncode:
        raise RuntimeError(f"Could not read {path}: {run.stderr.strip()}")
    info = json.loads(run.stdout)
    streams = {s["codec_type"]: s for s in reversed(info["streams"])}  # first of each type wins
    v, a = streams["video"], streams.get("audio")
    return {
        "duration": float(info["format"]["duration"]),
        "video": {"codec": v["codec_name"], "width": v["width"], "height": v["height"],
                  "fps": float(Fraction(v["avg_frame_rate"])), "frames": int(v["nb_read_packets"])},
        "audio": a and {"codec": a["codec_name"], "sample_rate": int(a["sample_rate"]),
                        "channels": a["channels"]},
    }
