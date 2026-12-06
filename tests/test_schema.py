"""Storyboard schema: what a project.json may contain, and what is turned away."""
import json
import random
import re
from typing import get_args

import pytest
from pydantic import ValidationError

from core import schema
from core.demo import demo_project
from core.schema import Project, load_project, save_project, slugify


@pytest.fixture
def doc() -> dict:
    return demo_project().model_dump()


def put(doc: dict, path: str, value) -> dict:
    """put(doc, "shots.0.camera.move", x): set a nested value by dotted path."""
    *parents, last = path.split(".")
    node = doc
    for key in parents:
        node = node[int(key)] if isinstance(node, list) else node[key]
    node[int(last) if isinstance(node, list) else last] = value
    return doc


def rejects(doc: dict, match: str | None = None) -> None:
    with pytest.raises(ValidationError, match=match):
        Project.model_validate(doc)


# ---- happy path -----------------------------------------------------------------

def test_demo_project_validates(doc):
    p = demo_project()
    assert [s.id for s in p.shots] == ["s01_wide", "s02_closeup", "s03_orbit"]
    assert p.shots[1].dialogue.speaker == "hero" and p.project.fps == 24
    assert Project.model_validate(doc) == p  # dump -> validate is lossless


def test_minimal_project_gets_defaults():
    p = Project.model_validate({"project": {"title": "T"}, "sets": {"s": {}},
                                "shots": [{"id": "a", "set": "s", "duration_s": 2}]})
    s, shot = p.project, p.shots[0]
    assert (s.aspect_ratio, s.fps, s.render_engine, s.color_look) == ("16:9", 24, "EEVEE", "AgX High Contrast")
    assert (s.tts_engine, s.music, s.music_volume, s.room_tone, s.subtitles) == ("auto", None, 0.25, True, False)
    assert p.cast == {} and shot.characters == [] and shot.dialogue is None and shot.emotion == "neutral"
    assert shot.camera.model_dump() == {"move": "wide_establish", "lens_mm": None, "target": None,
                                        "focus_bone": "head", "handheld": False, "fstop": None}
    assert p.sets["s"].model_dump() == {"asset": None, "sky": "studio_soft", "hdri": None,
                                        "fog_density": 0.0, "lighting": "three_point_soft"}


def test_cast_member_and_character_defaults(doc):
    doc["cast"]["extra"] = {"asset": "characters/extra.glb"}
    doc["shots"][0]["characters"].append({"name": "extra"})
    p = Project.model_validate(doc)
    m, c = p.cast["extra"], p.shots[0].characters[1]
    assert (m.height_m, m.rig_type, m.voice) == (1.7, "custom", None)
    assert m.lipsync.model_dump() == {"mode": "auto", "viseme_map": {}, "jaw_bone": None, "jaw_max_deg": 14.0}
    assert (c.start, c.end, c.facing_deg, c.emotion) == ((0.0, 0.0), None, None, None)
    assert [cl.model_dump() for cl in c.clips] == [{"action": "idle", "blend_frames": 8, "duration_s": None}]


# ---- enums ----------------------------------------------------------------------

ENUMS = {
    "project.aspect_ratio": schema.AspectRatio,
    "project.render_engine": schema.RenderEngine,
    "project.color_look": schema.ColorLook,
    "cast.hero.rig_type": schema.RigType,
    "cast.hero.lipsync.mode": schema.LipSyncMode,
    "sets.studio.sky": schema.SkyPreset,
    "sets.studio.lighting": schema.LightingPreset,
    "shots.0.emotion": schema.Emotion,
    "shots.0.characters.0.emotion": schema.Emotion,
    "shots.0.camera.move": schema.CameraMove,
}


@pytest.mark.parametrize("path", ENUMS)
def test_enum_takes_every_listed_value_and_nothing_else(doc, path):
    values = get_args(ENUMS[path])
    assert len(values) >= 2
    for value in values:
        Project.model_validate(put(doc, path, value))
    wrong_case = {v.swapcase() for v in values} - set(values)  # "16:9" has no case to swap
    for bogus in ["nope", "", values[0] + " ", 7, *wrong_case]:
        rejects(put(doc, path, bogus))


@pytest.mark.parametrize("path, good, bad", [
    ("project.fps", [24, 30], [25, 60, 0, 23.976, "24", None]),
    ("shots.0.camera.lens_mm", [24, 35, 50, 85, None], [28, 0, 86, "50"]),
])
def test_numeric_choices(doc, path, good, bad):
    for value in good:
        Project.model_validate(put(doc, path, value))
    for value in bad:
        rejects(put(doc, path, value))


# ---- limits ---------------------------------------------------------------------

@pytest.mark.parametrize("path, good, bad", [
    ("project.title", ["x", "x" * 120, "Ünïcödé 映画"], ["", "x" * 121, None]),
    ("project.music_volume", [0, 0.25, 1], [-0.01, 1.01]),
    ("cast.hero.height_m", [0.06, 1.7, 20], [0.05, 0, -1, 20.01]),
    ("cast.hero.lipsync.jaw_max_deg", [0.1, 60], [0, -5, 60.1]),
    ("sets.studio.fog_density", [0, 1], [-0.1, 1.1]),
    ("shots.0.duration_s", [0.01, 600], [0, -1, 600.1]),
    ("shots.0.characters.0.clips.0.blend_frames", [0, 60], [-1, 61, 2.5]),
    ("shots.0.characters.0.clips.0.duration_s", [0.1, 500, None], [0, -2]),
    ("shots.0.characters.0.clips.0.action", ["x", "Armature|walk|BaseLayer"], ["", None]),
    ("shots.0.characters.0.clips", [[{"action": "idle"}]], [[], None]),
    ("shots.0.characters.0.start", [[0, 0], [-3.5, 2]], [[1], [1, 2, 3], "ab", None]),
    ("shots.0.characters.0.end", [[1, 1], None], [[1], [1, 2, 3]]),
    ("shots.0.camera.fstop", [0.51, 32, None], [0.5, 0, 32.1]),
    ("shots.1.dialogue.text", ["x", "x" * 2000, "¿Qué? 你好 👋\n\"quoted\""], ["", "x" * 2001]),
    ("shots.0.id", ["a", "A-b_9", "x" * 40], ["", "x" * 41, "a b", "a/b", "a.b", "é", "s01\n"]),
    ("shots", [], [[]]),
    ("sets", [], [{}]),
])
def test_limits(doc, path, good, bad):
    for value in good:
        Project.model_validate(put(doc, path, value))
    for value in bad:
        rejects(put(doc, path, value))


@pytest.mark.parametrize("path", [
    "shots.0.characters.0.start", "shots.0.characters.0.end", "shots.0.characters.0.facing_deg",
    "shots.0.characters.0.clips.0.duration_s", "shots.0.duration_s", "shots.0.camera.fstop",
    "cast.hero.height_m", "project.music_volume",
])
@pytest.mark.parametrize("value", [float("inf"), float("-inf"), float("nan")])
def test_non_finite_numbers_are_rejected(doc, path, value):
    # json.loads happily parses Infinity / NaN; they would crash the frame math
    # (round(inf)) or come back as null after a save.
    rejects(put(doc, path, [value, 0.0] if path.endswith(("start", "end")) else value))


@pytest.mark.parametrize("path", [
    None, "project", "cast.hero", "cast.hero.lipsync", "sets.studio", "shots.0",
    "shots.0.characters.0", "shots.0.characters.0.clips.0", "shots.1.dialogue", "shots.0.camera",
])
def test_unknown_keys_are_rejected_at_every_level(doc, path):
    put(doc, f"{path}.durration_s" if path else "durration_s", 1)
    rejects(doc, match="durration_s")


@pytest.mark.parametrize("missing", ["project", "sets", "shots", "project.title", "cast.hero.asset",
                                     "shots.0.id", "shots.0.set", "shots.1.dialogue.speaker",
                                     "shots.1.dialogue.text", "shots.0.characters.0.name",
                                     "shots.0.characters.0.clips.0.action"])
def test_required_keys(doc, missing):
    *parents, last = missing.split(".")
    node = doc
    for key in parents:
        node = node[int(key)] if isinstance(node, list) else node[key]
    del node[last]
    rejects(doc, match="required")


# ---- references -----------------------------------------------------------------

def test_unknown_set(doc):
    rejects(put(doc, "shots.2.set", "moon"), match="shot 's03_orbit': unknown set 'moon'")


def test_unknown_character(doc):
    rejects(put(doc, "shots.0.characters.0.name", "ghost"), match="unknown character 'ghost'")


def test_speaker_must_be_in_the_shot(doc):
    doc["cast"]["villain"] = {"asset": "characters/villain.fbx"}
    rejects(put(doc, "shots.1.dialogue.speaker", "villain"), match="speaker 'villain' is not in the shot")
    rejects(put(doc, "shots.1.dialogue.speaker", "nobody"), match="speaker 'nobody'")
    rejects(put(doc, "shots.1.characters", []), match="speaker")


def test_camera_target_must_be_in_the_shot(doc):
    doc["cast"]["villain"] = {"asset": "characters/villain.fbx"}
    Project.model_validate(put(doc, "shots.0.camera.target", "hero"))
    rejects(put(doc, "shots.0.camera.target", "villain"), match="camera target 'villain' is not in the shot")


def test_duplicate_shot_ids(doc):
    rejects(put(doc, "shots.2.id", "s01_wide"), match="duplicate shot id 's01_wide'")


def test_character_listed_twice_in_a_shot(doc):
    doc["shots"][0]["characters"].append({"name": "hero"})
    rejects(doc, match="shot 's01_wide': a character is listed twice")


def test_shot_needs_a_duration_or_a_line(doc):
    rejects(put(doc, "shots.0.duration_s", None), match="needs duration_s or a dialogue")
    assert Project.model_validate(put(put(doc, "shots.0.duration_s", 4), "shots.1.duration_s", None))


def test_empty_shot_without_characters_is_fine(doc):
    assert Project.model_validate(put(doc, "shots.0.characters", [])).shots[0].characters == []


@pytest.mark.parametrize("name", ["my hero", "héro", "a" * 41, "", "a/b", "a.b"])
@pytest.mark.parametrize("table", ["cast", "sets"])
def test_cast_and_set_names_are_plain_identifiers(doc, table, name):
    doc[table][name] = doc[table][{"cast": "hero", "sets": "studio"}[table]]
    rejects(doc, match="may only use")


# ---- assets ---------------------------------------------------------------------

@pytest.mark.parametrize("asset", ["a.glb", "a.gltf", "a.fbx", "a.blend", "characters/Hero.GLB",
                                   r"C:\My Assets\hero v2.final.FBX", "/abs/path/hero.blend"])
def test_character_asset_formats(doc, asset):
    assert Project.model_validate(put(doc, "cast.hero.asset", asset)).cast["hero"].asset == asset


@pytest.mark.parametrize("asset", ["a.ply", "a.spz", "a.obj", "a.usd", "a.glb.txt", "hero", "", ".glb/hero", None])
def test_character_asset_rejects_everything_else(doc, asset):
    rejects(put(doc, "cast.hero.asset", asset))


@pytest.mark.parametrize("asset", ["a.glb", "a.gltf", "a.fbx", "a.blend", "a.ply", "a.spz", "sets/Scan.SPZ", None])
def test_set_asset_formats_include_gaussian_splats(doc, asset):
    assert Project.model_validate(put(doc, "sets.studio.asset", asset)).sets["studio"].asset == asset


@pytest.mark.parametrize("asset", ["a.obj", "a.hdr", "a.splat", "studio", ""])
def test_set_asset_rejects_everything_else(doc, asset):
    rejects(put(doc, "sets.studio.asset", asset), match="set asset must be one of")


def test_extension_tables_are_consistent():
    assert set(schema.SPLAT_EXTS) <= set(schema.SET_EXTS)
    assert not set(schema.SPLAT_EXTS) & set(schema.CHARACTER_EXTS)
    assert set(schema.CHARACTER_EXTS) <= set(schema.SET_EXTS)
    assert "idle" in schema.BUILTIN_ACTIONS


# ---- lip-sync overrides ---------------------------------------------------------

def test_viseme_map_accepts_every_rhubarb_letter(doc):
    full = {v: f"key_{v}" for v in schema.VISEMES}
    assert len(full) == 9
    p = Project.model_validate(put(doc, "cast.hero.lipsync", {"viseme_map": full}))
    assert p.cast["hero"].lipsync.viseme_map == full


@pytest.mark.parametrize("key", ["", "AB", "a", "x", "I", "1", "viseme_A", " A"])
def test_viseme_map_rejects_other_keys(doc, key):
    rejects(put(doc, "cast.hero.lipsync", {"viseme_map": {key: "mouthOpen"}}), match="viseme_map keys")


# ---- slugify --------------------------------------------------------------------

@pytest.mark.parametrize("title, slug", [
    ("Demo Short", "demo_short"),
    ("  My  Film: Part 2!  ", "my_film_part_2"),
    ("__already__slugged__", "already_slugged"),
    ("", "project"), ("!!!", "project"), ("日本語", "project"),
    ("x" * 200, "x" * 60),
])
def test_slugify(title, slug):
    assert slugify(title) == slug


def test_slugify_is_always_a_safe_folder_name():
    rnd = random.Random(7)
    alphabet = "abcXYZ019 _-./\\:*?\"<>|é映画\n\t"
    for _ in range(2000):
        title = "".join(rnd.choice(alphabet) for _ in range(rnd.randint(0, 130)))
        slug = slugify(title)
        assert re.fullmatch(r"[a-z0-9]+(_[a-z0-9]+)*", slug) and len(slug) <= 60, (title, slug)
        assert slugify(slug) == slug


def test_slugify_does_not_end_on_a_separator_after_truncation():
    assert slugify("a" * 59 + " tail") == "a" * 59


# ---- load / save ----------------------------------------------------------------

def test_save_load_round_trip(tmp_path, doc):
    put(doc, "shots.1.dialogue.text", "¿Listo? 你好, мир — \"action\"!\n👋")
    put(doc, "cast.hero.lipsync", {"mode": "jaw_bone", "viseme_map": {"X": "rest"}, "jaw_bone": "Jaw", "jaw_max_deg": 20})
    project = Project.model_validate(doc)
    path = save_project(project, tmp_path / "new folder" / "deeper" / "project.json")
    assert path.is_file()
    assert load_project(path) == project
    assert load_project(str(path)) == project
    text = path.read_text(encoding="utf-8")  # plain UTF-8 JSON, hand-editable
    assert "你好, мир" in text and "\n  " in text
    assert json.loads(text)["shots"][1]["dialogue"]["text"] == "¿Listo? 你好, мир — \"action\"!\n👋"
    assert save_project(load_project(path), path).read_text(encoding="utf-8") == text  # saving is idempotent


def test_load_accepts_a_utf8_bom(tmp_path, doc):
    # Windows PowerShell 5.1 (`Set-Content -Encoding UTF8`) and old Notepad write a BOM.
    path = tmp_path / "project.json"
    path.write_text(json.dumps(doc), encoding="utf-8-sig")
    assert load_project(path) == demo_project()


def test_load_rejects_broken_files(tmp_path, doc):
    path = tmp_path / "project.json"
    path.write_text(json.dumps(put(doc, "shots.0.set", "moon")), encoding="utf-8")
    with pytest.raises(ValidationError, match="unknown set"):
        load_project(path)
    path.write_text("{not json", encoding="utf-8")
    with pytest.raises(ValueError):
        load_project(path)
    with pytest.raises(FileNotFoundError):
        load_project(tmp_path / "missing.json")
