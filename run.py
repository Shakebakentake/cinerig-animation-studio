"""CineRig Animation Studio launcher:  python run.py [--port N] [--no-browser]

Checks the Python packages and external tools (with advice a non-programmer can
follow), picks a free port, starts the local server and opens the browser.
"""
from __future__ import annotations

import argparse
import importlib.util
import socket
import sys
import threading
import webbrowser
from pathlib import Path

ROOT = Path(__file__).resolve().parent
NEEDED = ("fastapi", "uvicorn", "pydantic")


def free_port(first: int, tries: int = 50) -> int:
    for port in range(first, first + tries):
        with socket.socket() as s:
            try:
                s.bind(("127.0.0.1", port))
                return port
            except OSError:
                continue
    raise SystemExit(f"No free port between {first} and {first + tries - 1}. "
                     "Close another program or choose one with --port.")


def main() -> int:
    ap = argparse.ArgumentParser(description="Start CineRig Animation Studio in your browser.")
    ap.add_argument("--port", type=int, default=8000, help="preferred port; the next free one is used if it is busy")
    ap.add_argument("--no-browser", action="store_true", help="do not open the browser automatically")
    args = ap.parse_args()

    if sys.version_info < (3, 10):
        print(f"CineRig Animation Studio needs Python 3.10 or newer (this is {sys.version.split()[0]}). "
              "Install a newer Python from python.org.")
        return 1
    missing = [m for m in NEEDED if importlib.util.find_spec(m) is None]
    if missing:
        print(f"CineRig Animation Studio needs these Python packages: {', '.join(missing)}.\n"
              f'Install them with:\n    "{sys.executable}" -m pip install -r "{ROOT / "requirements.txt"}"\n'
              "or double-click start_cinerig.bat, which does it for you.")
        return 1

    sys.path.insert(0, str(ROOT))
    import uvicorn

    from core import config
    from webui.server import app

    config.ensure_dirs()
    blender = config.find_blender()
    print("CineRig Animation Studio")
    print("  Blender : " + (f"{'.'.join(map(str, blender[1]))}  ({blender[0]})" if blender else
                            "NOT FOUND. Install Blender 4.2 or newer from blender.org. "
                            "The Studio still opens, but it cannot render."))
    print("  FFmpeg  : " + (config.find_tool("ffmpeg") or
                            "NOT FOUND. Install FFmpeg and add it to PATH; voices and MP4s need it."))
    print("  Rhubarb : " + (config.find_tool("rhubarb") or
                            "not installed (optional). Lip-sync follows the loudness of the voice instead."))
    port = free_port(args.port)
    if port != args.port:
        print(f"  Port {args.port} is busy, using {port} instead.")
    url = f"http://localhost:{port}"
    print(f"\n  Studio running at {url}\n  Keep this window open. Press Ctrl+C to quit.\n", flush=True)
    if not args.no_browser:
        threading.Timer(1.2, webbrowser.open, [url]).start()
    uvicorn.run(app, host="127.0.0.1", port=port, log_level="warning")  # localhost only, never the network
    return 0


if __name__ == "__main__":
    sys.exit(main())
