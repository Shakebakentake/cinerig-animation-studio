"""Render a project from the command line, without the web UI.

    python scripts/render.py examples/demo_short                   # shot stills
    python scripts/render.py examples/demo_short --tier DRAFT_VIDEO
    python scripts/render.py examples/vertical_drama --tier FINAL_CINEMA
    python scripts/render.py examples/demo_short --shots s02_closeup

The argument is a folder holding project.json; output goes to <folder>/renders/.
"""
from __future__ import annotations

import argparse
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from core import demo, pipeline  # noqa: E402
from core.plan import TIERS  # noqa: E402


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("project", type=Path, help="folder holding project.json")
    ap.add_argument("--tier", choices=TIERS, default="PREVIEW_STILLS")
    ap.add_argument("--shots", nargs="*", help="shot ids (stills only)")
    args = ap.parse_args()
    if not (args.project / "project.json").is_file():
        ap.error(f"{args.project} has no project.json")
    demo.ensure_demo_assets()  # the examples use the demo robot and studio

    def show(ev: dict) -> None:
        if ev.get("event") == "progress":
            print(f"\r  frame {ev['done']}/{ev['total']} ({ev['shot']})", end="", flush=True)
        elif ev.get("message"):
            print(f"\n{ev['stage']}: {ev['message']}", end="", flush=True)

    result = pipeline.run_pipeline(args.project, args.tier, args.shots, on_event=show)
    print()
    for line in result.get("warnings") or []:
        print("warning:", line)
    print(result.get("video") or "\n".join(map(str, result.get("stills") or [])))
    return 0


if __name__ == "__main__":
    sys.exit(main())
