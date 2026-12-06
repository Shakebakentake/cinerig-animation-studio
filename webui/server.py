"""CineRig Animation Studio WebUI backend: a thin JSON API over the spine (schema, config,
asset inspector, pipeline) plus an in-memory, one-render-at-a-time job queue.

Started by run.py on 127.0.0.1 only. Heavy spine modules (Blender, TTS) are
imported lazily so the UI still opens when a tool is missing, and the pipeline
call is injectable (`create_app(run_pipeline=fake)`) for tests.
"""
from __future__ import annotations

import json
import os
import queue
import re
import shutil
import subprocess
import sys
import threading
import time
import uuid
from pathlib import Path
from typing import Callable, Literal, Optional, get_args
from urllib.parse import quote, urlsplit

from fastapi import FastAPI, HTTPException, Request
from fastapi.exceptions import RequestValidationError
from fastapi.responses import FileResponse, JSONResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, ValidationError

from core import config, schema, timing
from core.plan import TIERS

STATIC = Path(__file__).parent / "static"
MAX_UPLOAD = 2 * 1024 ** 3  # bytes
UPLOAD_EXTS = {"characters": schema.CHARACTER_EXTS, "sets": schema.SET_EXTS,
               "animations": schema.ANIMATION_EXTS, "audio": (".wav", ".mp3", ".flac", ".ogg"),
               "hdri": (".hdr", ".exr")}
INSPECTED = ("characters", "sets", "animations")  # 3D files the asset inspector understands
MEDIA_EXTS = (".png", ".jpg", ".jpeg", ".webp", ".mp4", ".wav", ".srt")
# Dropdown contents come from the schema so the UI can never offer a value the validator rejects.
CHOICES = {"aspect_ratio": get_args(schema.AspectRatio), "render_engine": get_args(schema.RenderEngine),
           "color_look": get_args(schema.ColorLook), "emotion": get_args(schema.Emotion),
           "move": get_args(schema.CameraMove), "rig_type": get_args(schema.RigType),
           "sky": get_args(schema.SkyPreset), "lighting": get_args(schema.LightingPreset),
           "action": schema.BUILTIN_ACTIONS}
LOCAL_HOSTS = ("localhost", "127.0.0.1")
ACTIVE = ("queued", "running")
KEEP_JOBS = 50
_RESERVED = re.compile(r"(con|prn|aux|nul|com\d|lpt\d)(\..*)?", re.I)  # Windows device names
_SLUG = re.compile(r"[a-z0-9_]{1,60}")
_LOCK = threading.Lock()  # guards every Job field and the job table

# Overall progress-bar window (percent) of each pipeline stage; "render" ends at 100 for stills.
_SPAN = {"audio": (0, 4), "inspect": (4, 6), "plan": (6, 6), "scene": (6, 6), "sets": (7, 7),
         "cast": (8, 8), "cameras": (9, 9), "lighting": (10, 10), "render": (10, 90), "master": (90, 100)}
_LABELS = {"project": "Film settings", "duration_s": "duration", "height_m": "height",
           "facing_deg": "facing", "lens_mm": "lens", "fog_density": "fog", "tts_engine": "voice engine"}


# ------------------------------------------------------------------ helpers
def media_url(path) -> Optional[str]:
    """Browser URL of a file under PROJECTS or CACHE; None for anything else.
    The ?v= stamp changes when the file does, so a re-render replaces the old image."""
    if not path:
        return None
    p = Path(path).resolve()
    for root, base in (("projects", config.PROJECTS), ("cache", config.CACHE)):
        try:
            rel = p.relative_to(base.resolve())
        except ValueError:
            continue
        stamp = p.stat().st_mtime_ns if p.is_file() else 0
        return f"/media/{root}/{quote(rel.as_posix())}?v={stamp}"
    return None


def readable_errors(exc: ValidationError) -> list[dict]:
    """Pydantic errors -> [{path, where, message}] a non-programmer can act on.
    `path` matches the UI's field paths ("shots.1.duration_s")."""
    out = []
    for err in exc.errors():
        loc = list(err["loc"])
        words, i = [], 0
        while i < len(loc):
            part = loc[i]
            if part == "shots" and i + 1 < len(loc):
                words.append(f"Shot {loc[i + 1] + 1}")
                i += 1
            elif part in ("cast", "sets") and i + 1 < len(loc):
                words.append(f"{'Cast member' if part == 'cast' else 'Set'} '{loc[i + 1]}'")
                i += 1
            elif isinstance(part, int):
                words.append(f"#{part + 1}")
            else:
                words.append(_LABELS.get(part, str(part).replace("_", " ")))
            i += 1
        message = {"missing": "This is required.", "string_too_short": "This can't be empty.",
                   "extra_forbidden": "This setting is not recognised.",
                   "string_pattern_mismatch": "Use only letters, digits, '_' and '-' (up to 40 characters).",
                   }.get(err["type"]) or err["msg"].removeprefix("Value error, ").replace("Input should be", "Must be")
        out.append({"path": ".".join(map(str, loc)), "where": " › ".join(words), "message": message})
    return out


def project_dir(slug: str) -> Path:
    if not _SLUG.fullmatch(slug) or _RESERVED.fullmatch(slug):
        raise HTTPException(404, "No such project.")
    return config.PROJECTS / slug


def upload_target(category: str, name: str) -> Path:
    """Validated destination of an upload: known folder, bare file name, allowed type."""
    exts = UPLOAD_EXTS.get(category)
    if exts is None:
        raise HTTPException(400, f"Unknown asset category '{category}'. Use one of: {', '.join(UPLOAD_EXTS)}.")
    if (not name or len(name) > 120 or name != name.strip() or name[0] == "." or name[-1] == "."
            or ".." in name or re.search(r'[\\/:*?"<>|\x00-\x1f]', name) or _RESERVED.fullmatch(name)):
        raise HTTPException(400, "That file name can't be used. Rename the file using only letters, "
                                 "digits, spaces, '-' and '_', then try again.")
    if Path(name).suffix.lower() not in exts:
        raise HTTPException(400, f"'{name}' can't go in {category}: that folder accepts {', '.join(exts)} files.")
    return config.ASSETS / category / name


def library_scan(category: str) -> list[dict]:
    from core import asset_inspector
    return asset_inspector.scan_library(category)


def tts_engines() -> list[str]:
    try:
        from audio_pipeline import tts
        return [name for name, ok in tts.available_engines().items() if ok]
    except Exception:  # voices are optional: the status chip explains what is missing
        return []


def reveal(path: Path) -> None:
    """Open a folder in the desktop file manager."""
    if os.name == "nt":
        os.startfile(path)  # noqa: S606 - a validated project folder, no shell involved
    else:
        subprocess.Popen(["open" if sys.platform == "darwin" else "xdg-open", str(path)])


def _card(meta: dict, category: str) -> dict:
    """The slice of inspector metadata the vault cards and storyboard dropdowns use."""
    rel = str(meta["rel"]).replace("\\", "/")
    path = config.resolve_asset(rel)
    missing = {Path(t).name for m in meta.get("materials") or [] for t in m.get("missing_textures") or []}
    return {
        "name": Path(rel).name, "rel": rel, "category": category, "kind": meta.get("kind"),
        "size": path.stat().st_size if path.is_file() else 0,
        "thumbnail": media_url(meta.get("thumbnail")),
        "rig_type": (meta.get("rig") or {}).get("type") or "none",
        "bone_count": max((len(a.get("bones") or []) for a in meta.get("armatures") or []), default=0),
        "actions": [a["name"] for a in meta.get("actions") or []],
        "face": (meta.get("face") or {}).get("readiness") or "none",
        "errors": [str(e) for e in meta.get("errors") or []],
        "missing_textures": sorted(missing),
    }


def scan_assets() -> dict[str, list[dict]]:
    """Every library folder as UI cards. 3D folders go through the asset inspector; if it
    is unavailable or fails, the files are still listed (with the reason) so the vault works."""
    config.ensure_dirs()
    out: dict[str, list[dict]] = {}
    for category, exts in UPLOAD_EXTS.items():
        files = sorted(p for p in (config.ASSETS / category).rglob("*")
                       if p.is_file() and p.suffix.lower() in exts)
        bare = [{"rel": p.relative_to(config.ASSETS).as_posix()} for p in files]
        cards = None
        if category in INSPECTED and files:
            try:
                cards = [_card(m, category) for m in library_scan(category)]
            except Exception as exc:
                lines = str(exc).strip().splitlines()
                why = f"Could not inspect this file: {lines[-1] if lines else type(exc).__name__}"
                bare = [{**m, "errors": [why]} for m in bare]
        if cards is None:
            cards = [_card(m, category) for m in bare]
        out[category] = sorted(cards, key=lambda c: c["name"].lower())
    return out


def renders_on_disk(pdir: Path) -> dict:
    """Output of earlier renders (layout defined by core.pipeline), so reopening a project shows it."""
    root = pdir / "renders"
    videos = {}
    for tier in ("DRAFT_VIDEO", "FINAL_CINEMA"):
        mp4s = sorted((root / tier.lower()).glob("*.mp4"), key=lambda p: p.stat().st_mtime)
        if mp4s:
            videos[tier] = {"url": media_url(mp4s[-1]), "file": str(mp4s[-1])}
    stills = {p.stem: media_url(p) for p in (root / "preview_stills" / "stills").glob("*.png")}
    return {"stills": stills, "videos": videos}


def project_payload(slug: str) -> dict:
    pdir = project_dir(slug)
    path = pdir / "project.json"
    if not path.is_file():
        raise HTTPException(404, "No such project.")
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except ValueError as exc:
        raise HTTPException(422, f"{path} is damaged and can't be read as JSON ({exc}).")
    errors = []
    try:  # a valid storyboard goes out with every default filled in; a broken one as it is, with the reasons
        data = schema.Project.model_validate(data).model_dump(mode="json")
    except ValidationError as exc:
        errors = readable_errors(exc)
    return {"slug": slug, "project": data, "errors": errors, "renders": renders_on_disk(pdir)}


# ------------------------------------------------------------------ jobs
class Job:
    """One queued unit of GPU work. `work(job)` runs on the worker thread and returns the result."""

    def __init__(self, work: Callable[["Job"], Optional[dict]], kind: str, project: str,
                 tier: Optional[str] = None, shots: Optional[list[str]] = None):
        self.id = uuid.uuid4().hex[:8]
        self.work, self.kind, self.project, self.tier, self.shots = work, kind, project, tier, shots
        self.state, self.stage, self.message = "queued", "", ""
        self.done = self.total = 0
        self.shot = self.frame = None
        self.warnings: list[str] = []
        self.stills: dict[str, Optional[str]] = {}
        self.result = self.error = None
        self.started = self.finished = None
        self.cancel = threading.Event()
        self._mark = None  # (time, done) at the stage's first progress report: the ETA baseline

    def on_event(self, e: dict) -> None:
        """Fold one core.pipeline event into the job's progress."""
        kind = e.get("event")
        with _LOCK:
            if kind == "warning":
                self.warnings.append(str(e.get("message", "")))
                return
            if kind == "still":
                self.stills[e["shot"]] = media_url(e["path"])
                return
            if e.get("stage") != "blender":
                stage = e.get("stage") or self.stage
            else:  # Blender names its own steps: scene, sets, cast, cameras, lighting, render
                stage = e.get("name") if kind == "stage" else "render" if kind == "progress" else self.stage
            if stage != self.stage:
                self.stage, self.message, self.done, self.total, self._mark = stage, "", 0, 0, None
            if e.get("message"):
                self.message = e["message"]
            if e.get("warnings"):
                self.warnings += [w for w in e["warnings"] if w not in self.warnings]
            if "done" in e and "total" in e:
                self.done, self.total = int(e["done"]), int(e["total"])
                self.shot, self.frame = e.get("shot"), e.get("frame")
                if self._mark is None:
                    self._mark = (time.time(), self.done)

    def snapshot(self) -> dict:
        now = time.time()
        lo, hi = _SPAN.get(self.stage, (0, 0))
        if self.stage == "render" and self.tier == "PREVIEW_STILLS":
            hi = 100
        percent = lo + (hi - lo) * (min(self.done / self.total, 1.0) if self.total else 0.0)
        eta = None
        if self.state == "running" and self._mark:
            # Measured from the first report so one-off start-up cost (shader warm-up) is not projected forward.
            t0, d0 = self._mark
            eta = timing.eta_seconds(self.done - d0, self.total - d0, now - t0)
        return {
            "id": self.id, "kind": self.kind, "project": self.project, "tier": self.tier,
            "shots": self.shots, "state": self.state, "stage": self.stage, "message": self.message,
            "done": self.done, "total": self.total, "shot": self.shot, "frame": self.frame,
            "percent": 100.0 if self.state == "done" else round(percent, 1),
            "eta_s": None if eta is None else round(eta, 1),
            "elapsed_s": round((self.finished or now) - self.started, 1) if self.started else 0.0,
            "warnings": list(self.warnings), "stills": dict(self.stills),
            "result": self.result, "error": self.error, "cancel_requested": self.cancel.is_set(),
        }


class JobQueue:
    """Strictly one job at a time (single GPU); the rest wait in order."""

    def __init__(self) -> None:
        self.jobs: dict[str, Job] = {}
        self._pending: queue.Queue[Job] = queue.Queue()
        self._thread: Optional[threading.Thread] = None

    def submit(self, job: Job) -> Job:
        with _LOCK:
            self.jobs[job.id] = job
            finished = [j for j in self.jobs.values() if j.state not in ACTIVE]
            for old in finished[:max(0, len(self.jobs) - KEEP_JOBS)]:
                del self.jobs[old.id]
            if self._thread is None:
                self._thread = threading.Thread(target=self._run, name="cinerig-jobs", daemon=True)
                self._thread.start()
        self._pending.put(job)
        return job

    def cancel(self, job: Job) -> None:
        with _LOCK:
            if job.state == "queued":
                job.state, job.finished = "cancelled", time.time()
            elif job.state == "running":
                job.cancel.set()

    def _run(self) -> None:
        while True:
            job = self._pending.get()
            with _LOCK:
                if job.state != "queued":  # cancelled while waiting
                    continue
                job.state, job.started = "running", time.time()
            try:
                result = job.work(job)
                state, error = "done", None
            except Exception as exc:  # a failed render must never take the worker thread down
                result = None
                state = "cancelled" if job.cancel.is_set() else "error"
                error = None if state == "cancelled" else (str(exc).strip() or type(exc).__name__)
            with _LOCK:
                job.result, job.state, job.error, job.finished = result, state, error, time.time()


class RenderRequest(BaseModel):
    project: str
    tier: Literal[TIERS]  # type: ignore[valid-type]
    shots: Optional[list[str]] = None


# ------------------------------------------------------------------ app
def create_app(run_pipeline: Optional[Callable] = None) -> FastAPI:
    """run_pipeline: stand-in for core.pipeline.run_pipeline (same signature), used by tests."""
    app = FastAPI(title="CineRig Animation Studio", docs_url=None, redoc_url=None, openapi_url=None)
    jobs = JobQueue()
    library: dict = {"cards": None}
    scan_lock, save_lock = threading.Lock(), threading.Lock()

    def pipeline(*args, **kwargs):
        if run_pipeline:
            return run_pipeline(*args, **kwargs)
        from core.pipeline import run_pipeline as real
        return real(*args, **kwargs)

    def assets(rescan: bool = False) -> dict:
        with scan_lock:  # one Blender inspection pass at a time
            if rescan or library["cards"] is None:
                library["cards"] = scan_assets()
            return library["cards"]

    def find_job(job_id: str) -> Job:
        job = jobs.jobs.get(job_id)
        if job is None:
            raise HTTPException(404, "No such job.")
        return job

    @app.middleware("http")
    async def guard(request: Request, call_next):
        # This API can delete files, so only pages served by this computer may drive it
        # (blocks DNS-rebinding and cross-site requests from other websites).
        host = request.headers.get("host", "").rsplit(":", 1)[0]
        origin = request.headers.get("origin")
        if host not in LOCAL_HOSTS or (origin and urlsplit(origin).hostname not in LOCAL_HOSTS):
            return JSONResponse({"detail": "CineRig Animation Studio only accepts requests from this computer."}, 403)
        response = await call_next(request)
        response.headers["Cache-Control"] = "no-cache"  # re-renders and UI updates must show up
        return response

    @app.exception_handler(HTTPException)
    async def http_error(_request: Request, exc: HTTPException):
        body = exc.detail if isinstance(exc.detail, dict) else {"detail": exc.detail}
        return JSONResponse(body, exc.status_code)

    @app.exception_handler(RequestValidationError)
    async def bad_request(_request: Request, exc: RequestValidationError):
        problems = [f"{'.'.join(map(str, e['loc'][1:]))}: {e['msg']}" for e in exc.errors()]
        return JSONResponse({"detail": "The request was not understood (" + "; ".join(problems) + ")."}, 422)

    # ---- status
    @app.get("/api/status")
    def status():
        from core import demo
        found = config.find_blender()
        return {
            "blender": {"path": found[0], "version": ".".join(map(str, found[1]))} if found else None,
            "ffmpeg": config.find_tool("ffmpeg"), "rhubarb": config.find_tool("rhubarb"),
            "tts": tts_engines(), "demo_assets_ready": demo.demo_assets_ready(),
        }

    @app.get("/api/options")
    def options():
        """What the forms may offer. Instant, unlike /api/status which probes Blender and the voices."""
        return {"choices": CHOICES, "uploads": UPLOAD_EXTS}

    # ---- assets
    @app.get("/api/assets")
    def get_assets():
        return assets()

    @app.post("/api/assets/rescan")
    def rescan_assets():
        return assets(rescan=True)

    @app.put("/api/assets/upload")
    async def upload_asset(request: Request, category: str, name: str, overwrite: bool = False):
        taken = HTTPException(409, f"'{name}' is already in {category}. Replace it, or rename your file first.")
        too_big = HTTPException(413, f"'{name}' is larger than the {MAX_UPLOAD / 1024 ** 3:.3g} GB upload limit.")
        try:
            final = upload_target(category, name)
            if final.exists() and not overwrite:
                raise taken
            if int(request.headers.get("content-length") or 0) > MAX_UPLOAD:
                raise too_big
        except HTTPException:
            # Swallow the rest of the upload before answering: hanging up mid-upload makes
            # the browser report a network error instead of showing the reason.
            async for _ in request.stream():
                pass
            raise
        final.parent.mkdir(parents=True, exist_ok=True)
        tmp = final.parent / f".{uuid.uuid4().hex}.part"  # same folder, so the final rename is atomic
        size = 0
        try:
            # limit: blocking disk writes on the event loop; fine for one local user,
            # move to a thread if uploads ever need to overlap with other requests.
            with open(tmp, "wb") as f:
                async for chunk in request.stream():
                    size += len(chunk)
                    if size <= MAX_UPLOAD:  # past the cap nothing more touches the disk
                        f.write(chunk)
            if size > MAX_UPLOAD:
                raise too_big
            if size == 0:
                raise HTTPException(400, f"'{name}' is empty.")
            if final.exists() and not overwrite:
                raise taken
            os.replace(tmp, final)
        finally:
            tmp.unlink(missing_ok=True)
        library["cards"] = None
        return {"rel": f"{category}/{name}", "size": size}

    @app.delete("/api/assets")
    def delete_asset(rel: str):
        root = config.ASSETS.resolve()
        target = (root / rel).resolve()
        folder = target.relative_to(root).parts[0] if target.is_relative_to(root) else None
        if folder not in UPLOAD_EXTS or target.suffix.lower() not in UPLOAD_EXTS[folder] or not target.is_file():
            raise HTTPException(404, "No such asset.")
        try:
            target.unlink()
        except OSError:
            raise HTTPException(409, f"'{target.name}' is in use by another program. Close it and try again.")
        library["cards"] = None
        return {"deleted": target.relative_to(root).as_posix()}

    # ---- projects
    @app.get("/api/projects")
    def list_projects():
        config.ensure_dirs()
        out = []
        for path in sorted(config.PROJECTS.glob("*/project.json")):
            try:
                data = json.loads(path.read_text(encoding="utf-8"))
                title, shots = data["project"]["title"], len(data.get("shots") or [])
            except (ValueError, KeyError, TypeError):
                title, shots = path.parent.name, 0
            out.append({"slug": path.parent.name, "title": title, "shots": shots,
                        "modified": path.stat().st_mtime})
        return sorted(out, key=lambda p: -p["modified"])

    @app.get("/api/projects/{slug}")
    def get_project(slug: str):
        return project_payload(slug)

    @app.put("/api/projects/{slug}")
    def put_project(slug: str, body: dict):
        if not _SLUG.fullmatch(slug) or _RESERVED.fullmatch(slug):
            raise HTTPException(422, {"detail": "Project names may only use letters, digits and spaces.",
                                      "errors": []})
        try:
            project = schema.Project.model_validate(body)
        except ValidationError as exc:
            errors = readable_errors(exc)
            raise HTTPException(422, {"detail": "Not saved yet: fix the highlighted fields first.",
                                      "errors": errors})
        path = config.PROJECTS / slug / "project.json"
        with save_lock:
            # Written beside the real file, then swapped in: a crash mid-save cannot leave half a storyboard.
            tmp = schema.save_project(project, path.with_suffix(".json.tmp"))
            for attempt in range(5):
                try:
                    os.replace(tmp, path)
                    break
                except PermissionError:  # Windows: a render job has the file open right now
                    if attempt == 4:
                        raise HTTPException(503, "The project file is busy. Try saving again in a moment.")
                    time.sleep(0.1)
        return project_payload(slug)

    @app.delete("/api/projects/{slug}")
    def delete_project(slug: str):
        pdir = project_dir(slug)
        if not (pdir / "project.json").is_file():
            raise HTTPException(404, "No such project.")
        if any(j.project == slug and j.state in ACTIVE for j in list(jobs.jobs.values())):
            raise HTTPException(409, "This project is rendering. Cancel its jobs first.")
        shutil.rmtree(pdir)
        return {"deleted": slug}

    @app.post("/api/projects/{slug}/open-folder")
    def open_folder(slug: str):
        pdir = project_dir(slug)
        if not pdir.is_dir():
            raise HTTPException(404, "No such project.")
        target = pdir / "renders" if (pdir / "renders").is_dir() else pdir
        reveal(target)
        return {"opened": str(target)}

    @app.post("/api/demo")
    def build_demo():
        from core import demo
        try:  # keep a demo storyboard the user has edited; (re)install when missing or broken
            schema.load_project(config.PROJECTS / demo.DEMO_SLUG / "project.json")
        except (OSError, ValueError):
            demo.install_demo_project()
        job = None
        if not demo.demo_assets_ready():
            def work(_job: Job) -> None:
                demo.ensure_demo_assets()
                library["cards"] = None

            job = jobs.submit(Job(work, "demo", demo.DEMO_SLUG))
        return {**project_payload(demo.DEMO_SLUG), "job": job.id if job else None}

    # ---- render jobs
    @app.post("/api/render")
    def render(req: RenderRequest):
        payload = project_payload(req.project)
        if payload["errors"]:
            raise HTTPException(422, {"detail": "Fix the storyboard before rendering.",
                                      "errors": payload["errors"]})
        known = {shot["id"] for shot in payload["project"]["shots"]}
        unknown = [s for s in req.shots or [] if s not in known]
        if unknown:  # the pipeline would quietly render every shot instead
            raise HTTPException(422, {"detail": f"This project has no shot named {', '.join(unknown)}. "
                                                "Save the storyboard and try again.", "errors": []})
        pdir = project_dir(req.project)

        def work(job: Job) -> dict:
            r = pipeline(pdir, req.tier, shots=req.shots, on_event=job.on_event, cancel=job.cancel)
            with _LOCK:
                job.warnings = list(r.get("warnings") or job.warnings)
            return {"tier": req.tier, "out_dir": r.get("out_dir"), "duration_s": r.get("duration_s"),
                    "video": media_url(r.get("video")),
                    "stills": [{"shot": Path(p).stem, "url": media_url(p)} for p in r.get("stills") or []]}

        return {"job": jobs.submit(Job(work, "render", req.project, req.tier, req.shots)).id}

    @app.get("/api/jobs")
    def list_jobs():
        with _LOCK:
            return [j.snapshot() for j in reversed(jobs.jobs.values())]

    @app.get("/api/jobs/{job_id}")
    def get_job(job_id: str):
        job = find_job(job_id)
        with _LOCK:
            return job.snapshot()

    @app.post("/api/jobs/{job_id}/cancel")
    def cancel_job(job_id: str):
        job = find_job(job_id)
        jobs.cancel(job)
        with _LOCK:
            return job.snapshot()

    # ---- media + the single-page app
    @app.get("/media/{root}/{rel:path}")
    def media(root: str, rel: str):
        base = {"projects": config.PROJECTS, "cache": config.CACHE}.get(root)
        if base is None:
            raise HTTPException(404, "Not found.")
        base = base.resolve()
        target = (base / rel).resolve()  # resolve() collapses '..' and absolute-path tricks...
        if (not target.is_relative_to(base) or target.suffix.lower() not in MEDIA_EXTS  # ...caught here
                or not target.is_file()):
            raise HTTPException(404, "Not found.")
        return FileResponse(target)

    @app.get("/")
    def index():
        return FileResponse(STATIC / "index.html")

    app.mount("/static", StaticFiles(directory=STATIC), name="static")
    return app


app = create_app()
