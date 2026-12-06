"""Asset inspector: cache keys, derived fields and the library scan with a fake
worker (no Blender), plus one end-to-end run through real headless Blender."""
import json
import os
import subprocess
from pathlib import Path

import pytest

from core import asset_inspector, config
from core.demo import DEMO_ACTIONS, DEMO_BONES, DEMO_SHAPE_KEYS

RAW_KEYS = {"file", "ext", "blender_version", "bbox", "armatures", "actions", "shape_keys",
            "materials", "meshes", "polygons", "kind", "errors"}
DERIVED_KEYS = {"rig", "face", "thumbnail", "name", "category", "rel", "size"}


@pytest.fixture
def sandbox(tmp_path, monkeypatch):
    monkeypatch.setattr(config, "ASSETS", tmp_path / "assets")
    monkeypatch.setattr(config, "CACHE", tmp_path / "cache")
    return tmp_path


@pytest.fixture
def worker_calls(sandbox, monkeypatch):
    """Replace the Blender run with a fake that reports the demo hero's contents."""
    calls = []

    def fake(path, json_path, png_path):
        calls.append(path)
        meta = {**asset_inspector._failed(path, ""), "errors": [], "kind": "character",
                "armatures": [{"name": "HeroRig", "bones": DEMO_BONES}],
                "shape_keys": {"HeroFace": DEMO_SHAPE_KEYS},
                "actions": [{"name": n, "frame_start": 1.0, "frame_end": 1.0 + f}
                            for n, f in DEMO_ACTIONS.items()]}
        json_path.parent.mkdir(parents=True, exist_ok=True)
        json_path.write_text(json.dumps(meta), encoding="utf-8")
        png_path.write_bytes(b"png")
        return meta

    monkeypatch.setattr(asset_inspector, "_run_worker", fake)
    return calls


def make_file(rel: str, data: bytes = b"x") -> Path:
    path = config.ASSETS / rel
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(data)
    return path


def test_cache_key_changes_when_the_file_changes(sandbox):
    path = make_file("characters/hero.glb")
    first = asset_inspector.cache_paths(path)
    assert first == asset_inspector.cache_paths(path)
    assert first[0].parent == config.CACHE / "assets" and first[0].stem == first[1].stem
    assert len(first[0].stem) == 16
    path.write_bytes(b"xy")  # size
    second = asset_inspector.cache_paths(path)
    st = path.stat()
    os.utime(path, ns=(st.st_atime_ns, st.st_mtime_ns + 5_000_000_000))  # modification time only
    third = asset_inspector.cache_paths(path)
    assert len({first, second, third}) == 3


def test_inspect_adds_derived_fields_and_caches(worker_calls):
    path = make_file("characters/hero.glb", b"12345")
    meta = asset_inspector.inspect(path)
    assert set(meta) == RAW_KEYS | DERIVED_KEYS
    assert meta["face"]["readiness"] == "rhubarb" and meta["face"]["blink"] == ["Blink"]
    assert meta["rig"]["landmarks"]["head"] == "Head" and meta["rig"]["bone_count"] == len(DEMO_BONES)
    assert (meta["name"], meta["category"], meta["rel"], meta["size"]) == \
           ("hero", "characters", "characters/hero.glb", 5)
    assert Path(meta["thumbnail"]) == asset_inspector.cache_paths(path)[1]

    # cached on disk without the derived fields; a relative reference hits the same entry
    assert set(json.loads(asset_inspector.cache_paths(path)[0].read_text(encoding="utf-8"))) == RAW_KEYS
    assert asset_inspector.inspect("characters/hero.glb") == meta
    assert len(worker_calls) == 1
    asset_inspector.inspect(path, force=True)
    assert len(worker_calls) == 2
    path.write_bytes(b"changed")  # an edited file supersedes its cache entry
    assert asset_inspector.inspect(path)["thumbnail"] != meta["thumbnail"]
    assert len(worker_calls) == 3


def test_file_outside_the_library(worker_calls, sandbox):
    path = sandbox / "elsewhere" / "prop.fbx"
    path.parent.mkdir()
    path.write_bytes(b"x")
    meta = asset_inspector.inspect(path)
    assert (meta["name"], meta["category"], meta["rel"]) == ("prop", None, None)
    make_file("loose.glb")
    assert asset_inspector.inspect("loose.glb")["category"] is None


def test_scan_library_filters_extensions(worker_calls):
    for rel in ("characters/zed.glb", "characters/Amy.FBX", "characters/notes.txt",
                "characters/cloud.ply", "characters/hero.blend1", "characters/pack/bob.gltf",
                "sets/room.blend", "sets/scan.ply", "sets/readme.md", "audio/line.wav"):
        make_file(rel)  # no animations/ folder at all
    assert [m["rel"] for m in asset_inspector.scan_library()] == [
        "characters/Amy.FBX", "characters/pack/bob.gltf", "sets/room.blend", "sets/scan.ply",
        "characters/zed.glb"]
    assert [m["name"] for m in asset_inspector.scan_library("sets")] == ["room", "scan"]
    assert asset_inspector.scan_library("animations") == []
    with pytest.raises(ValueError, match="hdri"):
        asset_inspector.scan_library("hdri")


def test_broken_asset_reports_errors_instead_of_raising(sandbox, monkeypatch):
    path = make_file("characters/bad.glb")
    runs = []

    def crash(cmd, **kwargs):
        runs.append(cmd)
        return subprocess.CompletedProcess(cmd, 11, stdout="reading file\n", stderr="EXCEPTION_ACCESS_VIOLATION\n")

    def stall(cmd, **kwargs):
        raise subprocess.TimeoutExpired(cmd, kwargs["timeout"])

    monkeypatch.setattr(config, "blender_cmd", lambda script, *args: ["blender", str(script), *map(str, args)])
    monkeypatch.setattr(subprocess, "run", crash)
    meta = asset_inspector.inspect(path)
    assert set(meta) == RAW_KEYS | DERIVED_KEYS
    assert "exit code 11" in meta["errors"][0] and "ACCESS_VIOLATION" in meta["errors"][0]
    assert meta["thumbnail"] is None and meta["face"]["readiness"] == "none" and meta["actions"] == []
    assert asset_inspector.inspect(path)["errors"] == meta["errors"] and len(runs) == 1  # cached

    monkeypatch.setattr(subprocess, "run", stall)
    assert "300 seconds" in asset_inspector.inspect(path, force=True)["errors"][0]

    def no_blender(script, *args):
        raise RuntimeError("Blender 4.2 or newer was not found.")

    monkeypatch.setattr(config, "blender_cmd", no_blender)
    other = make_file("sets/scan.spz")
    meta = asset_inspector.inspect(other)
    assert meta["errors"] == ["Blender 4.2 or newer was not found."] and meta["kind"] == "splat"
    assert not asset_inspector.cache_paths(other)[0].exists()  # an install problem is not cached

    meta = asset_inspector.inspect("characters/missing.glb")
    assert set(meta) == RAW_KEYS | DERIVED_KEYS
    assert meta["errors"][0].startswith("File not found") and meta["size"] == 0


MAKE_RIG = '''
import math, sys
root, out = sys.argv[sys.argv.index("--") + 1:]
sys.path.insert(0, root)
import bpy
from blender_worker import compat

scene = compat.reset_scene()
arm = bpy.data.objects.new("Rig", bpy.data.armatures.new("Rig"))
scene.collection.objects.link(arm)
bpy.context.view_layer.objects.active = arm
bpy.ops.object.mode_set(mode="EDIT")
hips = arm.data.edit_bones.new("Hips")
hips.head, hips.tail = (0, 0, 0.8), (0, 0, 1.1)
head = arm.data.edit_bones.new("Head")
head.head, head.tail, head.parent = (0, 0, 1.1), (0, 0, 1.6), hips
bpy.ops.object.mode_set(mode="OBJECT")

bpy.ops.mesh.primitive_cylinder_add(radius=0.25, depth=1.6, location=(0, 0, 0.8))
body = bpy.context.object
body.name = "Body"
body.vertex_groups.new(name="Head").add(range(len(body.data.vertices)), 1.0, "REPLACE")
body.modifiers.new("Armature", "ARMATURE").object = arm
body.parent = arm
body.shape_key_add(name="Basis")
for name in ("smile", "Blink"):
    key = body.shape_key_add(name=name, from_mix=False)
    key.value = 0.0
    key.data[0].co.x += 0.05
mat, bsdf, _ = compat.new_material("Skin")
bsdf.inputs["Base Color"].default_value = (0.8, 0.3, 0.1, 1)
body.data.materials.append(mat)

bone = arm.pose.bones["Head"]
bone.rotation_mode = "XYZ"
for frame, degrees in ((1, 0), (12, 30), (24, 0)):
    bone.rotation_euler.x = math.radians(degrees)
    bone.keyframe_insert("rotation_euler", frame=frame)
arm.animation_data.action.name = "nod"
compat.export_glb(out)
'''


@pytest.mark.blender
def test_inspect_real_rigged_glb(sandbox, monkeypatch):
    from PIL import Image, ImageStat

    found = config.find_blender()
    if not found:
        pytest.skip("Blender is not installed")
    script = sandbox / "make_rig.py"
    script.write_text(MAKE_RIG, encoding="utf-8")
    glb = sandbox / "assets" / "characters" / "tiny rig.glb"  # a space, like real user folders
    glb.parent.mkdir(parents=True)
    made = subprocess.run(config.blender_cmd(script, config.ROOT, glb), capture_output=True, text=True,
                          encoding="utf-8", errors="replace", timeout=300)
    assert glb.is_file(), made.stdout[-3000:] + made.stderr[-3000:]

    meta = asset_inspector.inspect(glb)
    assert meta["errors"] == []
    assert (meta["kind"], meta["ext"], meta["meshes"]) == ("character", ".glb", 1)
    assert meta["file"] == str(glb.resolve()) and meta["rel"] == "characters/tiny rig.glb"
    assert meta["blender_version"] == ".".join(map(str, found[1]))
    assert [(a["name"], set(a["bones"])) for a in meta["armatures"]] == [("Rig", {"Hips", "Head"})]
    assert meta["shape_keys"] == {"Body": ["Basis", "smile", "Blink"]}
    assert [(a["name"], a["frame_end"] - a["frame_start"]) for a in meta["actions"]] == [("nod", 23.0)]
    assert meta["polygons"] > 0 and meta["materials"][0]["missing_textures"] == []
    assert meta["bbox"]["height"] == pytest.approx(1.6, abs=0.01)
    assert meta["bbox"]["min"][2] == pytest.approx(0.0, abs=0.01)
    assert meta["rig"]["landmarks"]["head"] == "Head" and meta["face"]["blink"] == ["Blink"]

    image = Image.open(meta["thumbnail"]).convert("RGB")
    assert image.size == (512, 512)
    assert ImageStat.Stat(image.convert("L")).stddev[0] > 10  # not a flat picture
    r, g, b = image.getpixel((256, 256))  # the orange body is lit and in the middle of the frame
    assert r > 90 and r > b + 40
    corner = image.getpixel((5, 5))  # ...against the neutral grey backdrop
    assert max(corner) - min(corner) < 25

    monkeypatch.setattr(asset_inspector, "_run_worker", None)  # the second read must come from the cache
    assert asset_inspector.inspect(glb) == meta
