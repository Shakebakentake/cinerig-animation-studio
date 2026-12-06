"""End-to-end self-verification on the built-in 12-second, 3-shot demo film.

    python scripts/verify_e2e.py            # stills + draft video + resume check
    python scripts/verify_e2e.py --stills   # stills only (about a minute)
    python scripts/verify_e2e.py --final    # also render FINAL_CINEMA (slow)

Builds the demo assets if needed, renders PREVIEW_STILLS (every shot PNG must
exist and not be black), renders DRAFT_VIDEO and checks the MP4 with ffprobe
(video stream, audio stream, duration, resolution), then re-runs the draft to
prove the renderer resumes instead of re-rendering. Exit code 0 = all passed.
"""
from __future__ import annotations

import argparse
import json
import subprocess
import sys
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from core import config, demo  # noqa: E402
from core.pipeline import image_stats, run_pipeline  # noqa: E402

checks: list[tuple[bool, str]] = []


def check(ok: bool, what: str) -> bool:
    checks.append((bool(ok), what))
    print(("  PASS  " if ok else "  FAIL  ") + what, flush=True)
    return bool(ok)


class Progress:
    """Compact console progress + a record of what the renderer did."""

    def __init__(self) -> None:
        self.rendered = self.skipped = 0
        self.last = 0.0

    def __call__(self, e: dict) -> None:
        if e.get("event") == "progress":
            self.skipped += bool(e.get("skipped"))
            self.rendered += not e.get("skipped")
            if time.time() - self.last > 5 or e["done"] == e["total"]:
                self.last = time.time()
                print(f"    frame {e['done']}/{e['total']} ({e['shot']})", flush=True)
        elif e.get("event") in ("stage", "still", "warning"):
            print(f"    {e['event']}: {e.get('name') or e.get('shot') or e.get('message')}", flush=True)
        elif e.get("stage") in ("audio", "inspect", "plan", "master") and e.get("message"):
            if e["stage"] != "master" or "done" not in e:
                print(f"    {e['stage']}: {e['message']}", flush=True)


def verify_stills(pdir: Path) -> None:
    print("\n[1/3] PREVIEW_STILLS", flush=True)
    t = time.time()
    result = run_pipeline(pdir, "PREVIEW_STILLS", on_event=Progress())
    check(len(result["stills"]) == 3, f"3 shot stills reported ({time.time() - t:.0f}s)")
    for still in result["stills"]:
        p = Path(still)
        if not check(p.is_file() and p.stat().st_size > 5000, f"{p.name} exists"):
            continue
        mean, peak = image_stats(p)
        check(mean > 10 and peak > 60, f"{p.name} is not black (mean {mean:.0f}, peak {peak})")
        check(mean < 240, f"{p.name} is not blown out (mean {mean:.0f})")


def verify_video(pdir: Path, tier: str, width: int, height: int) -> None:
    print(f"\n{tier}", flush=True)
    t, progress = time.time(), Progress()
    result = run_pipeline(pdir, tier, on_event=progress)
    video, probe = Path(result["video"]), result["probe"]
    plan = json.loads(Path(result["plan"]).read_text(encoding="utf-8"))
    print(f"    {video}  ({time.time() - t:.0f}s, {progress.rendered} rendered, {progress.skipped} resumed)")
    check(video.is_file() and video.stat().st_size > 50_000, "MP4 exists")
    v, a = probe["video"], probe["audio"]
    check(v and v["codec"] == "h264", f"video stream is H.264 (got {v and v['codec']})")
    check(v and (v["width"], v["height"]) == (width, height), f"resolution {width}x{height} (got {v['width']}x{v['height']})")
    check(v and abs(v["fps"] - plan["fps"]) < 0.01, f"{plan['fps']} fps (got {v['fps']})")
    check(a is not None, f"audio stream present ({a and a['codec']}, {a and a['sample_rate']} Hz)")
    check(abs(probe["duration"] - plan["duration_s"]) < 0.15,
          f"duration {probe['duration']:.2f}s matches the plan ({plan['duration_s']:.2f}s)")
    check(plan["duration_s"] >= 11.9 and len(plan["shots"]) == 3, "12-second, 3-shot film")
    check(v and abs(v["frames"] - plan["frame_end"]) <= 1, f"{plan['frame_end']} frames (got {v['frames']})")
    for i, shot in enumerate(plan["shots"]):  # one decoded frame per shot must have a picture
        at = (shot["still_frame"] - 1) / plan["fps"]
        png = video.with_name(f"_check_{i}.png")
        subprocess.run([config.require_tool("ffmpeg"), "-v", "error", "-y", "-ss", f"{at:.3f}", "-i", str(video),
                        "-frames:v", "1", str(png)], check=True)
        mean, peak = image_stats(png)
        png.unlink()
        check(mean > 10 and peak > 60, f"decoded frame of {shot['id']} is not black (mean {mean:.0f})")
    if tier == "DRAFT_VIDEO":
        print("\n[3/3] resume check (same draft again)", flush=True)
        t, again = time.time(), Progress()
        run_pipeline(pdir, tier, on_event=again)
        check(again.rendered == 0 and again.skipped == plan["frame_end"],
              f"second run re-used all {plan['frame_end']} frames ({again.rendered} re-rendered, {time.time() - t:.0f}s)")


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--stills", action="store_true", help="only render the preview stills")
    ap.add_argument("--final", action="store_true", help="also render FINAL_CINEMA (slow)")
    args = ap.parse_args()

    exe, version = config.require_blender()
    print(f"Blender {'.'.join(map(str, version))}: {exe}")
    print(f"FFmpeg: {config.require_tool('ffmpeg')}")
    config.require_tool("ffprobe")
    print("\n[0/3] demo assets", flush=True)
    t = time.time()
    demo.ensure_demo_assets()
    check(demo.demo_assets_ready(), f"demo character + studio exist ({time.time() - t:.0f}s)")
    pdir = demo.install_demo_project()

    verify_stills(pdir)
    if not args.stills:
        print("\n[2/3]", end=" ")
        verify_video(pdir, "DRAFT_VIDEO", 1280, 720)
    if args.final:
        verify_video(pdir, "FINAL_CINEMA", 1920, 1080)

    failed = [what for ok, what in checks if not ok]
    (config.CACHE / "verify_report.json").write_text(
        json.dumps([{"ok": ok, "check": what} for ok, what in checks], indent=1), encoding="utf-8")
    print(f"\n{len(checks) - len(failed)}/{len(checks)} checks passed" + ("" if not failed else " - FAILED:"))
    for what in failed:
        print("   " + what)
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main())
