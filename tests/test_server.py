"""WebUI API tests: a real uvicorn server on a free localhost port, temp asset /
project / cache folders, and a fake pipeline in place of Blender."""
from __future__ import annotations

import json
import socket
import threading
import time
import urllib.error
import urllib.request
from pathlib import Path
from urllib.parse import quote

import pytest
import uvicorn

from core import config, demo
from webui import server


class FakePipeline:
    """Stands in for core.pipeline.run_pipeline. Emits real-shaped events, then
    blocks on `gate` so a test can look at the job while it is 'rendering'."""

    def __init__(self) -> None:
        self.gate = threading.Event()
        self.calls: list[tuple] = []
        self.running = self.peak = 0
        self.fail: str | None = None

    def __call__(self, pdir, tier, shots=None, on_event=None, cancel=None):
        self.calls.append((Path(pdir).name, tier, shots))
        self.running += 1
        self.peak = max(self.peak, self.running)
        try:
            out = Path(pdir) / "renders" / tier.lower()
            (out / "stills").mkdir(parents=True, exist_ok=True)
            on_event({"stage": "audio", "message": "Voicing s02", "done": 1, "total": 1})
            on_event({"stage": "plan", "message": "3 shots", "warnings": ["hero: no clip named 'wave'"]})
            on_event({"stage": "blender", "event": "stage", "name": "render"})
            on_event({"stage": "blender", "event": "progress", "done": 1, "total": 10, "shot": "s01", "frame": 1})
            time.sleep(0.05)
            on_event({"stage": "blender", "event": "progress", "done": 5, "total": 10, "shot": "s02", "frame": 133})
            on_event({"stage": "blender", "event": "warning", "message": "missing texture"})
            still = out / "stills" / "s01.png"
            still.write_bytes(b"\x89PNG fake")
            on_event({"stage": "blender", "event": "still", "shot": "s01", "path": str(still)})
            while not self.gate.wait(0.01):
                if cancel.is_set():
                    raise RuntimeError("cancelled by the user")
            if self.fail:
                raise RuntimeError(self.fail)
            video = None
            if tier != "PREVIEW_STILLS":
                video = out / "demo.mp4"
                video.write_bytes(b"fake mp4")
            return {"tier": tier, "out_dir": str(out), "warnings": ["final warning"], "duration_s": 12.0,
                    "stills": [str(still)] if video is None else [], "video": video and str(video), "probe": None}
        finally:
            self.running -= 1


class Client:
    def __init__(self, port: int) -> None:
        self.base = f"http://127.0.0.1:{port}"

    def raw(self, method: str, path: str, data: bytes | None = None, headers: dict | None = None):
        req = urllib.request.Request(self.base + path, data=data, method=method, headers=headers or {})
        try:
            with urllib.request.urlopen(req, timeout=10) as r:
                return r.status, r.read(), r.headers
        except urllib.error.HTTPError as e:
            return e.code, e.read(), e.headers

    def call(self, method: str, path: str, body=None):
        data = None if body is None else json.dumps(body).encode()
        status, raw, _ = self.raw(method, path, data, {"Content-Type": "application/json"} if data else None)
        return status, json.loads(raw) if raw else None

    def wait_job(self, job_id: str, until, timeout: float = 5.0) -> dict:
        deadline = time.time() + timeout
        while True:
            job = self.call("GET", f"/api/jobs/{job_id}")[1]
            if until(job):
                return job
            assert time.time() < deadline, f"job never reached the expected state: {job}"
            time.sleep(0.02)


@pytest.fixture
def api(tmp_path, monkeypatch):
    for name in ("ASSETS", "PROJECTS", "CACHE"):
        monkeypatch.setattr(config, name, tmp_path / name.lower())
    config.ensure_dirs()
    fake = FakePipeline()
    sock = socket.socket()
    sock.bind(("127.0.0.1", 0))
    srv = uvicorn.Server(uvicorn.Config(server.create_app(run_pipeline=fake), log_level="error"))
    thread = threading.Thread(target=srv.run, kwargs={"sockets": [sock]}, daemon=True)
    thread.start()
    while not srv.started:
        time.sleep(0.01)
    client = Client(sock.getsockname()[1])
    client.fake, client.tmp = fake, tmp_path
    yield client
    fake.gate.set()
    srv.should_exit = True
    thread.join(5)
    sock.close()


def demo_json() -> dict:
    return demo.demo_project().model_dump(mode="json")


def save_demo(api) -> None:
    assert api.call("PUT", "/api/projects/demo", demo_json())[0] == 200


# ------------------------------------------------------------------ status + shell
def test_status_reports_tools(api, monkeypatch):
    monkeypatch.setattr(config, "find_blender", lambda: ("C:/b/blender.exe", (5, 3, 0)))
    monkeypatch.setattr(config, "find_tool", lambda name: "C:/ff/ffmpeg.exe" if name == "ffmpeg" else None)
    monkeypatch.setattr(server, "tts_engines", lambda: ["kokoro", "tone"])
    status, body = api.call("GET", "/api/status")
    assert status == 200
    assert body["blender"] == {"path": "C:/b/blender.exe", "version": "5.3.0"}
    assert body["ffmpeg"] and body["rhubarb"] is None
    assert body["tts"] == ["kokoro", "tone"] and body["demo_assets_ready"] is False

    monkeypatch.setattr(config, "find_blender", lambda: None)
    assert api.call("GET", "/api/status")[1]["blender"] is None

    options = api.call("GET", "/api/options")[1]
    assert "orbit_hero" in options["choices"]["move"] and options["uploads"]["hdri"] == [".hdr", ".exr"]


def test_spa_is_served_and_foreign_sites_are_refused(api):
    status, html, headers = api.raw("GET", "/")
    assert status == 200 and b"CineRig" in html and headers["Cache-Control"] == "no-cache"
    assert api.raw("GET", "/static/app.js")[0] == 200
    assert api.raw("GET", "/api/status", headers={"Host": "evil.example"})[0] == 403
    assert api.raw("POST", "/api/assets/rescan", headers={"Origin": "http://evil.example"})[0] == 403


# ------------------------------------------------------------------ projects
def test_project_round_trip(api):
    status, saved = api.call("PUT", "/api/projects/my_film", demo_json())
    assert status == 200 and saved["slug"] == "my_film" and saved["errors"] == []
    assert (api.tmp / "projects" / "my_film" / "project.json").is_file()
    assert not list((api.tmp / "projects" / "my_film").glob("*.tmp"))

    status, loaded = api.call("GET", "/api/projects/my_film")
    assert status == 200 and loaded["project"] == demo_json()
    listing = api.call("GET", "/api/projects")[1]
    assert [(p["slug"], p["title"], p["shots"]) for p in listing] == [("my_film", "Demo Short", 3)]

    assert api.call("DELETE", "/api/projects/my_film")[0] == 200
    assert api.call("GET", "/api/projects/my_film")[0] == 404
    assert api.call("GET", "/api/projects")[1] == []


def test_project_validation_errors_are_readable(api):
    bad = demo_json()
    bad["shots"][1]["duration_s"] = -1
    bad["project"]["title"] = ""
    bad["shots"][2]["set"] = "moon"
    status, body = api.call("PUT", "/api/projects/my_film", bad)
    assert status == 422 and "Not saved" in body["detail"]
    by_path = {e["path"]: e for e in body["errors"]}
    assert by_path["shots.1.duration_s"]["where"] == "Shot 2 \u203a duration"
    assert "greater than 0" in by_path["shots.1.duration_s"]["message"]
    assert by_path["project.title"] == {"path": "project.title", "where": "Film settings \u203a title",
                                        "message": "This can't be empty."}
    assert not (api.tmp / "projects" / "my_film").exists()  # nothing half-saved

    bad = demo_json()
    bad["shots"][2]["set"] = "moon"  # cross-reference check (model-level, no field path)
    status, body = api.call("PUT", "/api/projects/my_film", bad)
    assert status == 422 and body["errors"] == [
        {"path": "", "where": "", "message": "shot 's03_orbit': unknown set 'moon'"}]


@pytest.mark.parametrize("slug", ["Bad-Slug", "con", "a" * 61, "..%2Fescape"])
def test_project_slug_is_validated(api, slug):
    try:
        assert api.call("PUT", f"/api/projects/{slug}", demo_json())[0] in (404, 422)
    except ConnectionError:  # an unroutable path is refused before the body is read; Windows may reset
        pass
    assert api.call("GET", f"/api/projects/{slug}")[0] == 404
    assert list((api.tmp / "projects").iterdir()) == []


def test_open_folder_only_opens_project_folders(api, monkeypatch):
    opened = []
    monkeypatch.setattr(server, "reveal", opened.append)
    save_demo(api)
    assert api.call("POST", "/api/projects/demo/open-folder")[0] == 200
    assert opened == [api.tmp / "projects" / "demo"]
    assert api.call("POST", "/api/projects/nope/open-folder")[0] == 404 and len(opened) == 1


# ------------------------------------------------------------------ assets
def upload(api, category, name, data=b"glTF-bytes", extra=""):
    return api.raw("PUT", f"/api/assets/upload?category={quote(category)}&name={quote(name, safe='')}{extra}", data)


def test_upload_happy_path_conflict_and_replace(api):
    status, raw, _ = upload(api, "characters", "My Hero.glb")
    assert status == 200 and json.loads(raw) == {"rel": "characters/My Hero.glb", "size": 10}
    folder = api.tmp / "assets" / "characters"
    assert (folder / "My Hero.glb").read_bytes() == b"glTF-bytes"

    assert upload(api, "characters", "My Hero.glb", b"other")[0] == 409  # never overwritten silently
    assert (folder / "My Hero.glb").read_bytes() == b"glTF-bytes"
    assert upload(api, "characters", "My Hero.glb", b"other", "&overwrite=true")[0] == 200
    assert (folder / "My Hero.glb").read_bytes() == b"other"
    assert [p.name for p in folder.iterdir()] == ["My Hero.glb"]  # no temp files left behind

    assert upload(api, "audio", "theme.MP3")[0] == 200 and upload(api, "hdri", "sky.exr")[0] == 200


@pytest.mark.parametrize("category,name", [
    ("characters", "../evil.glb"), ("characters", "..\\evil.glb"), ("characters", "sub/evil.glb"),
    ("characters", "C:evil.glb"), ("characters", "con.glb"), ("characters", ".hidden.glb"),
    ("characters", "evil.glb."), ("characters", " evil.glb"), ("characters", "a" * 130 + ".glb"),
    ("characters", "virus.exe"), ("characters", "noext"), ("audio", "walk.fbx"), ("hdri", "sky.png"),
    ("animations", "splat.ply"), ("scripts", "hero.glb"), ("../characters", "hero.glb"),
])
def test_upload_rejections(api, category, name):
    status, raw, _ = upload(api, category, name)
    assert status == 400 and json.loads(raw)["detail"]
    assert [p for p in api.tmp.rglob("*") if p.is_file()] == []


def test_upload_rejects_empty_and_oversized_files(api, monkeypatch):
    assert upload(api, "sets", "empty.glb", b"")[0] == 400
    monkeypatch.setattr(server, "MAX_UPLOAD", 10)
    assert upload(api, "sets", "ok.glb", b"x" * 10)[0] == 200
    status, raw, _ = upload(api, "sets", "big.glb", b"x" * 11)
    assert status == 413 and "upload limit" in json.loads(raw)["detail"]
    assert [p.name for p in (api.tmp / "assets" / "sets").iterdir()] == ["ok.glb"]


def test_oversized_upload_is_capped_while_streaming(api, monkeypatch):
    """No Content-Length to trust: the cap must hold on the bytes actually received."""
    monkeypatch.setattr(server, "MAX_UPLOAD", 1000)
    folder = api.tmp / "assets" / "sets"
    with socket.create_connection(("127.0.0.1", int(api.base.rsplit(":", 1)[1])), timeout=10) as s:
        s.sendall(b"PUT /api/assets/upload?category=sets&name=big.glb HTTP/1.1\r\n"
                  b"Host: 127.0.0.1\r\nTransfer-Encoding: chunked\r\n\r\n")
        for _ in range(4):
            s.sendall(b"190\r\n" + b"x" * 400 + b"\r\n")
        deadline = time.time() + 5
        while not list(folder.glob("*.part")) and time.time() < deadline:
            time.sleep(0.02)
        time.sleep(0.2)  # let the server take in everything sent so far
        assert sum(p.stat().st_size for p in folder.glob("*.part")) <= 1000  # 1600 bytes were sent
        s.sendall(b"0\r\n\r\n")
        reply = s.recv(4096)
    assert reply.startswith(b"HTTP/1.1 413")
    assert list(folder.iterdir()) == []


def test_assets_listing_and_delete(api, monkeypatch):
    for category, name in [("characters", "hero.glb"), ("animations", "walk.fbx"), ("audio", "theme.wav")]:
        assert upload(api, category, name)[0] == 200
    thumb = api.tmp / "cache" / "thumbs" / "hero.png"
    thumb.parent.mkdir(parents=True)
    thumb.write_bytes(b"png")
    scans = []

    def fake_scan(category):
        scans.append(category)
        if category == "animations":
            raise RuntimeError("Blender 4.2 or newer was not found.")
        return [{"name": "hero", "rel": "characters/hero.glb", "category": "characters", "kind": "character",
                 "thumbnail": str(thumb), "bbox": {"height": 1.8},
                 "armatures": [{"name": "Rig", "bones": ["Hips", "Head", "Jaw"]}],
                 "actions": [{"name": "idle", "frame_start": 1, "frame_end": 48}],
                 "shape_keys": {"Face": ["Basis", "viseme_A"]},
                 "materials": [{"name": "Skin", "textures": 2, "missing_textures": ["C:/tex/skin.png"]}],
                 "rig": {"type": "mixamo", "landmarks": {}}, "face": {"readiness": "rhubarb"},
                 "errors": ["Odd scale"]}]

    monkeypatch.setattr(server, "library_scan", fake_scan)
    status, lib = api.call("GET", "/api/assets")
    assert status == 200 and set(lib) == {"characters", "sets", "animations", "audio", "hdri"}
    hero = lib["characters"][0]
    assert (hero["name"], hero["rig_type"], hero["bone_count"], hero["actions"], hero["face"]) == \
           ("hero.glb", "mixamo", 3, ["idle"], "rhubarb")
    assert hero["errors"] == ["Odd scale"] and hero["missing_textures"] == ["skin.png"] and hero["size"] == 10
    assert api.raw("GET", hero["thumbnail"])[1] == b"png"
    # the inspector failing must not hide the file
    assert lib["animations"][0]["name"] == "walk.fbx" and "Blender" in lib["animations"][0]["errors"][0]
    assert lib["audio"][0]["rel"] == "audio/theme.wav" and lib["sets"] == []

    api.call("GET", "/api/assets")
    assert scans == ["characters", "animations"]  # cached until something changes...
    api.call("POST", "/api/assets/rescan")
    assert scans == ["characters", "animations"] * 2  # ...or a rescan is asked for

    secret = api.tmp / "secret.glb"
    secret.write_bytes(b"keep me")
    (api.tmp / "assets" / "characters" / "notes.txt").write_text("keep")
    for rel in ["../secret.glb", "characters/../../secret.glb", str(secret), "characters/notes.txt",
                "characters", "characters/missing.glb"]:
        assert api.call("DELETE", f"/api/assets?rel={quote(rel, safe='')}")[0] == 404
    assert secret.is_file() and (api.tmp / "assets" / "characters" / "notes.txt").is_file()
    assert api.call("DELETE", "/api/assets?rel=characters/hero.glb")[0] == 200
    assert not (api.tmp / "assets" / "characters" / "hero.glb").exists()
    assert api.call("GET", "/api/assets")[1]["characters"] == []


# ------------------------------------------------------------------ media
def test_media_serves_only_media_inside_projects_and_cache(api):
    still = api.tmp / "projects" / "demo" / "renders" / "preview_stills" / "stills" / "s01.png"
    still.parent.mkdir(parents=True)
    still.write_bytes(b"png-bytes")
    (api.tmp / "projects" / "demo" / "project.json").write_text("{}")
    secret = api.tmp / "secret.png"
    secret.write_bytes(b"top secret")

    status, body, headers = api.raw("GET", "/media/projects/demo/renders/preview_stills/stills/s01.png")
    assert (status, body, headers["Cache-Control"]) == (200, b"png-bytes", "no-cache")

    absolute = quote(secret.as_posix(), safe="")
    for path in ["/media/projects/../secret.png", "/media/projects/..%2Fsecret.png",
                 "/media/projects/%2e%2e/secret.png", "/media/projects/..%5Csecret.png",
                 "/media/projects/demo/..%2F..%2Fsecret.png", f"/media/projects/{absolute}",
                 f"/media/cache/{absolute}", "/media/cache/..%2Fsecret.png",
                 "/media/assets/secret.png", "/media/tmp/secret.png",
                 "/media/projects/demo/project.json",  # inside, but not media
                 "/media/projects/demo/missing.png", "/media/projects/demo"]:
        status, body, _ = api.raw("GET", path)
        assert status == 404 and b"top secret" not in body, path


# ------------------------------------------------------------------ render jobs
def test_render_job_lifecycle(api):
    save_demo(api)
    status, body = api.call("POST", "/api/render", {"project": "demo", "tier": "DRAFT_VIDEO"})
    assert status == 200
    job = api.wait_job(body["job"], lambda j: j["state"] == "running" and j["done"] == 5 and j["stills"])
    assert (job["stage"], job["total"], job["shot"], job["frame"]) == ("render", 10, "s02", 133)
    assert job["percent"] == 50.0  # render spans 10..90 of the bar
    assert job["eta_s"] > 0 and job["elapsed_s"] > 0
    assert job["warnings"] == ["hero: no clip named 'wave'", "missing texture"]
    assert api.raw("GET", job["stills"]["s01"])[1] == b"\x89PNG fake"  # stills show up while rendering
    assert api.call("GET", "/api/jobs")[1][0]["id"] == job["id"]

    api.fake.gate.set()
    job = api.wait_job(job["id"], lambda j: j["state"] == "done")
    assert job["percent"] == 100.0 and job["eta_s"] is None and job["error"] is None
    assert job["warnings"] == ["final warning"]
    result = job["result"]
    assert result["tier"] == "DRAFT_VIDEO" and result["duration_s"] == 12.0
    assert result["video"].startswith("/media/projects/demo/renders/draft_video/demo.mp4?v=")
    assert api.raw("GET", result["video"])[1] == b"fake mp4"
    # ...and a later visit finds the same output on disk
    renders = api.call("GET", "/api/projects/demo")[1]["renders"]
    assert renders["videos"]["DRAFT_VIDEO"]["url"] == result["video"]
    assert api.fake.calls == [("demo", "DRAFT_VIDEO", None)]


def test_stills_job_passes_shots_and_returns_still_urls(api):
    save_demo(api)
    api.fake.gate.set()
    body = api.call("POST", "/api/render", {"project": "demo", "tier": "PREVIEW_STILLS", "shots": ["s01_wide"]})[1]
    job = api.wait_job(body["job"], lambda j: j["state"] == "done")
    assert api.fake.calls == [("demo", "PREVIEW_STILLS", ["s01_wide"])]
    assert [s["shot"] for s in job["result"]["stills"]] == ["s01"]
    assert api.raw("GET", job["result"]["stills"][0]["url"])[0] == 200
    assert "s01" in api.call("GET", "/api/projects/demo")[1]["renders"]["stills"]


def test_render_job_error(api):
    save_demo(api)
    api.fake.fail = "Blender failed: out of GPU memory\ntraceback line"
    api.fake.gate.set()
    body = api.call("POST", "/api/render", {"project": "demo", "tier": "FINAL_CINEMA"})[1]
    job = api.wait_job(body["job"], lambda j: j["state"] not in ("queued", "running"))
    assert job["state"] == "error" and job["error"].startswith("Blender failed: out of GPU memory")
    assert job["result"] is None and job["eta_s"] is None
    # the worker survives a failed job
    api.fake.fail = None
    body = api.call("POST", "/api/render", {"project": "demo", "tier": "PREVIEW_STILLS"})[1]
    assert api.wait_job(body["job"], lambda j: j["state"] != "queued" and j["state"] != "running")["state"] == "done"


def test_one_job_at_a_time_and_cancel(api):
    save_demo(api)
    ids = [api.call("POST", "/api/render", {"project": "demo", "tier": "PREVIEW_STILLS"})[1]["job"]
           for _ in range(3)]
    api.wait_job(ids[0], lambda j: j["state"] == "running" and j["done"] == 5)
    assert [api.call("GET", f"/api/jobs/{i}")[1]["state"] for i in ids] == ["running", "queued", "queued"]
    assert [j["id"] for j in api.call("GET", "/api/jobs")[1]] == ids[::-1]  # newest first
    assert api.call("DELETE", "/api/projects/demo")[0] == 409  # not while it is rendering

    # cancel a queued job: it never starts
    assert api.call("POST", f"/api/jobs/{ids[1]}/cancel")[1]["state"] == "cancelled"
    # cancel the running job: the pipeline is told to stop
    assert api.call("POST", f"/api/jobs/{ids[0]}/cancel")[1]["cancel_requested"] is True
    assert api.wait_job(ids[0], lambda j: j["state"] != "running")["state"] == "cancelled"

    api.wait_job(ids[2], lambda j: j["state"] == "running")
    api.fake.gate.set()
    assert api.wait_job(ids[2], lambda j: j["state"] != "running")["state"] == "done"
    assert len(api.fake.calls) == 2 and api.fake.peak == 1
    assert api.call("POST", "/api/jobs/nope/cancel")[0] == 404


def test_render_request_is_validated(api):
    assert api.call("POST", "/api/render", {"project": "ghost", "tier": "DRAFT_VIDEO"})[0] == 404
    save_demo(api)
    status, body = api.call("POST", "/api/render", {"project": "demo", "tier": "ULTRA"})
    assert status == 422 and "tier" in body["detail"]
    status, body = api.call("POST", "/api/render", {"project": "demo", "tier": "PREVIEW_STILLS", "shots": ["s99"]})
    assert status == 422 and "s99" in body["detail"]
    broken = demo_json()
    broken["shots"][0]["set"] = "moon"
    (api.tmp / "projects" / "demo" / "project.json").write_text(json.dumps(broken), encoding="utf-8")
    status, body = api.call("POST", "/api/render", {"project": "demo", "tier": "DRAFT_VIDEO"})
    assert status == 422 and "moon" in body["errors"][0]["message"]
    assert api.call("GET", "/api/jobs")[1] == [] and api.fake.calls == []


def test_demo_builds_assets_as_a_job_then_installs_the_project(api, monkeypatch):
    built = []

    def fake_build(force=False):
        built.append(1)
        for rel in (demo.DEMO_CHARACTER, demo.DEMO_SET):
            (config.ASSETS / rel).write_bytes(b"blend")

    monkeypatch.setattr(demo, "ensure_demo_assets", fake_build)
    status, body = api.call("POST", "/api/demo")
    assert status == 200 and body["slug"] == demo.DEMO_SLUG and body["project"] == demo_json()
    job = api.wait_job(body["job"], lambda j: j["state"] == "done")
    assert job["kind"] == "demo" and built == [1]

    edited = demo_json()
    edited["project"]["title"] = "My edit"
    assert api.call("PUT", f"/api/projects/{demo.DEMO_SLUG}", edited)[0] == 200
    status, body = api.call("POST", "/api/demo")  # assets exist now: no job, and edits are kept
    assert body["job"] is None and body["project"]["project"]["title"] == "My edit" and built == [1]


def test_job_history_is_capped(api, monkeypatch):
    monkeypatch.setattr(server, "KEEP_JOBS", 3)
    save_demo(api)
    api.fake.gate.set()
    for _ in range(6):
        body = api.call("POST", "/api/render", {"project": "demo", "tier": "PREVIEW_STILLS"})[1]
        api.wait_job(body["job"], lambda j: j["state"] == "done")
    assert len(api.call("GET", "/api/jobs")[1]) <= 4
