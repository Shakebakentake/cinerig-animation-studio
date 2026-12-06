"""Storyboard -> render plan: tiers, timeline, clip and lip-sync resolution, fingerprints."""
import copy
import json
import os
import random
import re
import subprocess
import sys
from pathlib import Path
from typing import get_args

import pytest

from core import config, demo, plan, rig_map, schema
from core.plan import build_plan, match_action, render_settings, resolve_action
from core.schema import Project

from .test_schema import put

ROOT = Path(__file__).resolve().parents[1]
MIXAMO_LAYER = "Armature|mixamo.com|Layer0"  # what every Mixamo download calls its one action
CUES = [{"start": 0.0, "end": 0.3, "value": "X"}, {"start": 0.3, "end": 1.0, "value": "D"},
        {"start": 1.0, "end": 2.0, "value": "B"}, {"start": 2.0, "end": 2.9, "value": "X"}]


@pytest.fixture(autouse=True)
def hermetic(monkeypatch, tmp_path):
    """No Blender lookup, and an assets folder nobody else is writing to."""
    monkeypatch.setattr(config, "ASSETS", tmp_path / "assets")
    monkeypatch.setattr(config, "find_blender", lambda: None)


def doc() -> dict:
    return demo.demo_project().model_dump()


def line(duration=2.9, cues=CUES, **extra) -> dict:
    return {"wav": "C:/film/audio/line.wav", "duration": duration, "cues": cues, "engine": "rhubarb", **extra}


def build(d: dict | None = None, tier: str = "PREVIEW_STILLS", **kw) -> dict:
    kw.setdefault("audio", {"s02_closeup": line()})
    kw.setdefault("meta", demo.demo_meta())
    return build_plan(Project.model_validate(d or doc()), tier, "out", **kw)


def hero_meta(bones=demo.DEMO_BONES, keys=demo.DEMO_SHAPE_KEYS, actions=demo.DEMO_ACTIONS) -> dict:
    meta = demo.demo_meta()
    meta[str(config.resolve_asset(demo.DEMO_CHARACTER))] = {
        "armatures": [{"name": "HeroRig", "bones": list(bones)}], "shape_keys": {"HeroFace": list(keys)},
        "actions": [{"name": n, "frame_start": 1, "frame_end": 1 + f} for n, f in dict(actions).items()]}
    return meta


def lib_clip(file, *actions) -> dict:
    return {"file": str(file), "actions": [{"name": n, "frame_start": 1, "frame_end": end} for n, end in actions]}


def changed(before: dict, after: dict) -> list[bool]:
    return [a["fingerprint"] != b["fingerprint"] for a, b in zip(before["shots"], after["shots"], strict=True)]


def write(path: Path, data: bytes) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(data)
    return path


# ---- render tiers ---------------------------------------------------------------

@pytest.mark.parametrize("aspect", ["16:9", "9:16"])
@pytest.mark.parametrize("engine", ["EEVEE", "CYCLES"])
@pytest.mark.parametrize("fps", [24, 30])
def test_render_tiers(aspect, engine, fps):
    s = schema.ProjectSettings(title="t", aspect_ratio=aspect, render_engine=engine, fps=fps)
    stills, draft, final = (render_settings(tier, s) for tier in ("PREVIEW_STILLS", "DRAFT_VIDEO", "FINAL_CINEMA"))
    hd, full_hd = ((1280, 720), (1920, 1080)) if aspect == "16:9" else ((720, 1280), (1080, 1920))
    # draft: always 720p / 24 fps EEVEE, whatever the project says
    assert (draft["engine"], draft["width"], draft["height"], draft["fps"]) == ("EEVEE", *hd, 24)
    assert (stills["engine"], stills["width"], stills["height"], stills["fps"]) == ("EEVEE", *hd, fps)
    # final: follows the project
    assert (final["engine"], final["width"], final["height"], final["fps"]) == (engine, *full_hd, fps)
    assert final["motion_blur"] and not draft["motion_blur"] and not stills["motion_blur"]
    assert final["samples"] > stills["samples"] > draft["samples"] > 0
    assert final["raytracing"] == (engine == "EEVEE") and not draft["raytracing"]
    for r in (stills, draft, final):
        assert set(r) == {"engine", "width", "height", "fps", "samples", "motion_blur", "dof", "raytracing",
                          "denoise", "volumetrics", "bloom"}
        assert r["width"] % 2 == 0 and r["height"] % 2 == 0  # H.264 needs even sizes


def test_unknown_tier():
    assert plan.TIERS == ("PREVIEW_STILLS", "DRAFT_VIDEO", "FINAL_CINEMA")
    with pytest.raises(ValueError, match="unknown render tier 'ULTRA'"):
        render_settings("ULTRA", schema.ProjectSettings(title="t"))
    with pytest.raises(ValueError, match="unknown render tier"):
        build(tier="draft_video")


# ---- the demo film --------------------------------------------------------------

def test_demo_plan_timeline():
    p = demo.dev_plan("some/out dir")
    assert (p["schema"], p["title"], p["slug"], p["tier"], p["fps"]) == (1, "Demo Short", "demo_short", "PREVIEW_STILLS", 24)
    assert [(s["id"], s["index"], s["frame_start"], s["frame_end"]) for s in p["shots"]] == [
        ("s01_wide", 0, 1, 96), ("s02_closeup", 1, 97, 192), ("s03_orbit", 2, 193, 288)]
    assert (p["frame_start"], p["frame_end"], p["duration_s"]) == (1, 288, 12.0)
    assert all(s["frame_start"] < s["still_frame"] < s["frame_end"] for s in p["shots"])
    assert [(s["set"], s["emotion"]) for s in p["shots"]] == [("studio", "neutral"), ("studio", "happy"), ("studio", "smug")]
    assert (p["out_dir"], p["warnings"], p["blender_version"], p["color_look"]) == ("some/out dir", [], None, "Warm Pixar-Style")
    assert p["render"] == render_settings("PREVIEW_STILLS", demo.demo_project().project)
    assert json.loads(json.dumps(p)) == p, "the plan must be plain JSON"


def test_demo_plan_cast_and_set():
    p = demo.dev_plan("out")
    hero = p["cast"]["hero"]
    assert hero["asset"] == str(config.ASSETS / "characters" / "demo_hero.blend") and Path(hero["asset"]).is_absolute()
    assert (hero["stamp"], hero["height_m"]) == (None, 1.7)  # no file in the test assets folder
    assert hero["rig"] == {"type": "custom", "landmarks": {
        "head": "Head", "neck": "Neck", "chest": "Chest", "hips": "Hips", "jaw": "Jaw", "eye_l": "Eye.L", "eye_r": "Eye.R"}}
    assert hero["face"]["readiness"] == "rhubarb" and hero["face"]["blink"] == ["Blink"]
    assert hero["face"]["viseme_poses"] == {v: {f"viseme_{v}": 1.0} for v in "ABCDEFGH"}
    assert tuple(hero["face"]["expressions"]) == rig_map.EMOTIONS
    assert hero["lipsync"] == {"mode": "shape_keys", "jaw_bone": "Jaw", "jaw_max_deg": 14.0, "jaw_open": rig_map.JAW_OPEN}
    assert hero["actions"] == {a: {"name": a, "file": None} for a in ("fight_slash", "idle", "talk_explain", "walk")}
    assert p["sets"] == {"studio": {
        "asset": str(config.ASSETS / "sets" / "demo_studio.blend"), "stamp": None, "kind": "mesh",
        "sky": "studio_soft", "hdri": None, "fog_density": 0.0, "lighting": "three_point_soft"}}


def test_demo_plan_dialogue():
    p = demo.dev_plan("out")
    wide, closeup, orbit = p["shots"]
    assert wide["dialogue"] is None and orbit["dialogue"] is None
    said = closeup["dialogue"]
    assert (said["speaker"], said["text"]) == ("hero", "Welcome to CineRig Studio. Let's make a movie!")
    assert (said["audio"], said["duration_s"], said["lipsync_engine"], said["a2f_action"]) == (None, 2.9, "synthetic", None)
    assert said["audio_start_frame"] == 107 and said["audio_offset_s"] == pytest.approx(106 / 24)
    assert said["audio_offset_s"] + said["duration_s"] < closeup["frame_end"] / 24  # the line fits
    frames = [k["frame"] for k in said["visemes"]]
    shapes = [k["viseme"] for k in said["visemes"]]
    assert frames == sorted(set(frames)) and frames[0] == 107 and frames[-1] <= 192
    assert len(frames) == 19 and shapes[0] == shapes[-1] == "X"
    assert set(shapes) <= set(p["cast"]["hero"]["face"]["viseme_poses"]) | {"X"}


def test_demo_plan_characters_and_clips():
    wide, closeup, orbit = demo.dev_plan("out")["shots"]
    assert wide["characters"] == [{
        "name": "hero", "start": [-2.2, 0.8], "end": [0.0, 0.0], "facing_deg": None, "emotion": "neutral",
        "clips": [{"action": "walk", "frame_start": 1, "frame_end": 72, "blend_frames": 0},
                  {"action": "idle", "frame_start": 73, "frame_end": 96, "blend_frames": 8}]}]
    hero = closeup["characters"][0]
    assert (hero["start"], hero["end"], hero["facing_deg"], hero["emotion"]) == ([0.0, 0.0], [0.0, 0.0], 0.0, "happy")
    assert hero["clips"] == [{"action": "talk_explain", "frame_start": 97, "frame_end": 192, "blend_frames": 0}]
    assert orbit["characters"][0]["clips"] == [
        {"action": "fight_slash", "frame_start": 193, "frame_end": 228, "blend_frames": 0},
        {"action": "idle", "frame_start": 229, "frame_end": 288, "blend_frames": 10}]


def test_character_emotion_overrides_the_shot_emotion():
    shot = build(put(doc(), "shots.1.characters.0.emotion", "angry"))["shots"][1]
    assert (shot["emotion"], shot["characters"][0]["emotion"]) == ("happy", "angry")


# ---- camera ---------------------------------------------------------------------

def test_every_camera_move_has_defaults():
    moves = set(get_args(schema.CameraMove))
    assert set(plan.LENS_BY_MOVE) == set(plan.FSTOP_BY_MOVE) == moves
    assert set(plan.LENS_BY_MOVE.values()) <= {24, 35, 50, 85}
    assert (plan.LENS_BY_MOVE["wide_establish"], plan.LENS_BY_MOVE["closeup_85mm"]) == (24, 85)
    assert all(0.5 < f <= 32 for f in plan.FSTOP_BY_MOVE.values())


@pytest.mark.parametrize("move", get_args(schema.CameraMove))
def test_camera_defaults_per_move(move):
    cam = build(put(doc(), "shots.0.camera", {"move": move}))["shots"][0]["camera"]
    assert cam == {"move": move, "lens_mm": plan.LENS_BY_MOVE[move], "target": "hero", "focus_bone": "head",
                   "handheld": False, "fstop": plan.FSTOP_BY_MOVE[move]}


def test_camera_overrides_win():
    asked = {"move": "closeup_85mm", "lens_mm": 24, "target": "hero", "focus_bone": "chest", "handheld": True, "fstop": 11.0}
    assert build(put(doc(), "shots.0.camera", asked))["shots"][0]["camera"] == asked


def test_camera_target_defaults():
    d = doc()
    d["cast"]["villain"] = {"asset": "characters/villain.glb"}
    for shot in d["shots"]:
        shot["characters"].insert(0, {"name": "villain", "start": [1.0, 0.0]})
    d["shots"][2]["characters"] = []

    def targets(d):
        return [s["camera"]["target"] for s in build(d)["shots"]]

    assert targets(d) == ["villain", "hero", None]  # first character / the speaker / nobody
    assert targets(put(put(d, "shots.0.camera.target", "hero"), "shots.1.camera.target", "villain")) == ["hero", "villain", None]


# ---- durations and frame ranges -------------------------------------------------

@pytest.mark.parametrize("project_fps, tier, fps, ranges, audio_frame", [
    (24, "PREVIEW_STILLS", 24, [(1, 96), (97, 187), (188, 283)], 107),
    (30, "PREVIEW_STILLS", 30, [(1, 120), (121, 234), (235, 354)], 133),
    (30, "FINAL_CINEMA", 30, [(1, 120), (121, 234), (235, 354)], 133),
    (30, "DRAFT_VIDEO", 24, [(1, 96), (97, 187), (188, 283)], 107),  # drafts are timed at 24 fps
])
def test_dialogue_only_shot_takes_its_length_from_the_audio(project_fps, tier, fps, ranges, audio_frame):
    p = build(put(put(doc(), "project.fps", project_fps), "shots.1.duration_s", None), tier)
    assert p["fps"] == p["render"]["fps"] == fps
    assert [(s["frame_start"], s["frame_end"]) for s in p["shots"]] == ranges  # 0.4 + 2.9 + 0.5 = 3.8 s
    assert p["frame_end"] == ranges[-1][1] and p["duration_s"] == pytest.approx(ranges[-1][1] / fps)
    said = p["shots"][1]["dialogue"]
    assert said["audio_start_frame"] == audio_frame
    assert said["audio_offset_s"] == pytest.approx((audio_frame - 1) / fps)
    clips = p["shots"][1]["characters"][0]["clips"]
    assert (clips[0]["frame_start"], clips[-1]["frame_end"]) == ranges[1]


def test_dialogue_only_shot_without_audio_is_an_error():
    with pytest.raises(ValueError, match="duration_s or dialogue audio"):
        build(put(doc(), "shots.1.duration_s", None), audio={})


def test_a_long_line_stretches_its_shot_and_pushes_the_next():
    p = build(audio={"s02_closeup": line(duration=5.0)})  # 5.9 s > the 4 s asked for
    assert [(s["frame_start"], s["frame_end"]) for s in p["shots"]] == [(1, 96), (97, 238), (239, 334)]
    assert p["duration_s"] == pytest.approx(334 / 24)
    assert p["shots"][2]["characters"][0]["clips"][0]["frame_start"] == 239


def test_visemes_never_leave_the_shot_and_the_mouth_ends_closed():
    cues = [{"start": i * 0.25, "end": i * 0.25 + 0.25, "value": "BCDEF"[i % 5]} for i in range(60)]  # 15 s of cues
    shot = build(audio={"s02_closeup": line(duration=1.0, cues=cues)})["shots"][1]
    visemes = shot["dialogue"]["visemes"]
    assert visemes[0]["frame"] == 107 and visemes[-1] == {"frame": 192, "viseme": "X"}
    assert all(107 <= k["frame"] <= 192 for k in visemes)


def test_dialogue_without_cues_or_wav():
    said = build(audio={"s02_closeup": {"duration": 2.0}})["shots"][1]["dialogue"]
    assert (said["audio"], said["visemes"], said["lipsync_engine"], said["duration_s"]) == (None, [], None, 2.0)
    said = build(audio={})["shots"][1]["dialogue"]  # explicit duration, audio not made yet
    assert (said["audio"], said["visemes"], said["duration_s"], said["audio_start_frame"]) == (None, [], 0.0, 107)


@pytest.mark.parametrize("fps", [24, 30])
def test_long_film_stays_contiguous_and_in_sync(fps):
    rnd = random.Random(fps)
    d, audio = put(doc(), "project.fps", fps), {}
    d["shots"] = []
    for i in range(240):
        shot = {"id": f"s{i:03d}", "set": "studio", "duration_s": rnd.choice((1.05, 1.15, 4 / 3, 2.5, 3.8, 1.0625)),
                "characters": [{"name": "hero", "clips": [{"action": "walk", "duration_s": 1.0}, {"action": "idle"}]}]}
        if i % 3 == 0:
            shot["dialogue"] = {"speaker": "hero", "text": f"Línea {i} – こんにちは 👋"}
            shot["duration_s"] = rnd.choice((None, 2.0))
            audio[shot["id"]] = line(duration=rnd.uniform(0.2, 6.0))
        d["shots"].append(shot)
    p = build(d, "FINAL_CINEMA", audio=audio)
    previous_end = 0
    for shot in p["shots"]:
        assert shot["frame_start"] == previous_end + 1 <= shot["still_frame"] <= shot["frame_end"]
        previous_end = shot["frame_end"]
        clips = shot["characters"][0]["clips"]
        assert clips[0]["frame_start"] == shot["frame_start"] and clips[-1]["frame_end"] == shot["frame_end"]
        assert all(b["frame_start"] == a["frame_end"] + 1 for a, b in zip(clips, clips[1:]))
        if said := shot["dialogue"]:
            assert "こんにちは 👋" in said["text"]
            assert said["audio_offset_s"] * fps == pytest.approx(said["audio_start_frame"] - 1)  # on a frame
            assert shot["frame_start"] < said["audio_start_frame"]
            assert said["audio_offset_s"] + said["duration_s"] < shot["frame_end"] / fps
            assert all(said["audio_start_frame"] <= k["frame"] <= shot["frame_end"] for k in said["visemes"])
    assert p["frame_end"] == previous_end and p["duration_s"] == previous_end / fps
    assert len({s["fingerprint"] for s in p["shots"]}) == 240
    json.dumps(p)


# ---- action clips ---------------------------------------------------------------

@pytest.mark.parametrize("wanted, names, want", [
    ("walk", ["idle", "walk_fast", "walk"], "walk"),                    # exact
    ("walk", ["idle", "Walk"], "Walk"),
    ("talk_explain", ["talk", "Talk Explain"], "Talk Explain"),
    ("Talk-Explain", ["talk_explain"], "talk_explain"),
    ("walk", ["Armature|walk_fast|BaseLayer", "Armature|walk|BaseLayer"], "Armature|walk|BaseLayer"),  # a part
    ("walk", ["sidewalk", "HeroRig/Walk"], "HeroRig/Walk"),
    ("walk", ["walking_in_place", "mm_walk_loop", "x_walk"], "x_walk"),  # shortest name containing it
    ("idle", ["idle_long", "Armature|idle|Layer", "Idle"], "Idle"),      # exact > part > contains,
    ("idle", ["idle_long", "Armature|idle|Layer"], "Armature|idle|Layer"),  # whatever the order
    ("walk", ["idle", "run"], None),
    ("idle", [MIXAMO_LAYER], None),
    ("walk", [], None),
])
def test_match_action(wanted, names, want):
    assert match_action(wanted, names) == want


@pytest.mark.parametrize("wanted, names, want", [
    ("走る", ["walk", "idle"], None),
    ("走る", ["歩く", "走る"], "走る"),
    ("бег", ["idle", "Armature|Бег|Layer0"], "Armature|Бег|Layer0"),
    ("-", ["walk", "idle"], None),
    ("!!!", ["a"], None),
    ("-", ["walk", "-"], "-"),
])
def test_match_action_names_without_ascii_letters(wanted, names, want):
    # they used to normalise to '' - a substring of everything - and grab the shortest clip
    assert match_action(wanted, names) == want


def test_resolve_action_embedded_clip():
    meta = {"actions": [{"name": "Idle"}, {"name": "Armature|walk|BaseLayer"}]}
    library = [lib_clip("C:/lib/walk.fbx", ("walk", 30))]
    assert resolve_action("idle", meta, library) == {"name": "Idle", "file": None}
    assert resolve_action("walk", meta, library) == {"name": "Armature|walk|BaseLayer", "file": None}  # own clip first


def test_resolve_action_library_clip_by_action_name():
    library = [lib_clip("C:/lib/moves.glb", ("Run", 20), ("Hero|Walk|Base", 30))]
    for meta in ({}, {"actions": None}, {"actions": [{"name": "idle"}]}):
        assert resolve_action("walk", meta, library) == {"name": "Hero|Walk|Base", "file": "C:/lib/moves.glb"}


def test_resolve_action_library_clip_by_file_name():
    library = [lib_clip("C:/My Lib/Walk.fbx", (MIXAMO_LAYER, 31)),
               lib_clip("C:/My Lib/Sitting Idle.fbx", ("TPose", 2), (MIXAMO_LAYER, 120), ("Stub", 10))]
    assert resolve_action("walk", {}, library) == {"name": MIXAMO_LAYER, "file": "C:/My Lib/Walk.fbx"}
    assert resolve_action("idle", {}, library) == {"name": MIXAMO_LAYER, "file": "C:/My Lib/Sitting Idle.fbx"}
    # a file named after the action wins with its longest clip
    library = [lib_clip("C:/lib/idle.fbx", ("TPose", 2), ("Take 001", 120), ("Stub", 10))]
    assert resolve_action("idle", {}, library) == {"name": "Take 001", "file": "C:/lib/idle.fbx"}


def test_resolve_action_nothing_found():
    assert resolve_action("walk", {}, []) is None
    assert resolve_action("walk", {}, [{"file": "C:/lib/walk.fbx", "actions": []}, {"file": "C:/lib/walk2.fbx"}]) is None
    assert resolve_action("dance", {"actions": [{"name": "idle"}]}, [lib_clip("C:/lib/walk.fbx", (MIXAMO_LAYER, 30))]) is None


def test_resolve_action_takes_the_best_library_match_not_the_first_file():
    library = [lib_clip("C:/lib/sword_walk.fbx", (MIXAMO_LAYER, 30)), lib_clip("C:/lib/walk.fbx", (MIXAMO_LAYER, 40))]
    assert resolve_action("walk", {}, library)["file"] == "C:/lib/walk.fbx"
    library = [lib_clip("C:/lib/a.fbx", ("walk_start", 10)), lib_clip("C:/lib/b.fbx", ("walk", 30))]
    assert resolve_action("walk", {}, library) == {"name": "walk", "file": "C:/lib/b.fbx"}


def test_resolve_action_unmatchable_name_does_not_grab_an_arbitrary_clip():
    library = [lib_clip("C:/lib/walk.fbx", (MIXAMO_LAYER, 30))]
    assert resolve_action("走る", {"actions": [{"name": "idle"}]}, library) is None
    assert resolve_action("-", {}, library) is None


def test_plan_missing_clip_falls_back_to_idle_with_a_warning():
    p = build(put(doc(), "shots.0.characters.0.clips", [{"action": "moonwalk"}, {"action": "walk"}]))
    actions = p["cast"]["hero"]["actions"]
    assert actions["moonwalk"] == {"name": "idle", "file": None} and actions["walk"] == {"name": "walk", "file": None}
    assert p["warnings"] == ["hero: no animation clip named 'moonwalk' was found, using 'idle' instead"]
    assert [c["action"] for c in p["shots"][0]["characters"][0]["clips"]] == ["moonwalk", "walk"]


def test_plan_no_clips_at_all_holds_the_rest_pose():
    p = build(meta=hero_meta(actions={}))
    assert p["cast"]["hero"]["actions"] == dict.fromkeys(("fight_slash", "idle", "talk_explain", "walk"))
    assert p["warnings"] == [f"hero: no animation clip named '{a}' was found, holding the rest pose"
                             for a in ("fight_slash", "idle", "talk_explain", "walk")]


def test_plan_uses_library_clips_and_only_resolves_what_a_character_plays():
    d = doc()
    d["cast"]["extra"] = {"asset": "characters/extra.glb", "lipsync": {"mode": "none"}}
    library = [lib_clip("C:/lib/Walking.fbx", (MIXAMO_LAYER, 31)), lib_clip("C:/lib/Idle.fbx", (MIXAMO_LAYER, 90))]
    p = build(d, meta=hero_meta(actions={"talk_explain": 72}), library=library)
    assert p["cast"]["extra"]["actions"] == {}
    assert p["cast"]["hero"]["actions"] == {
        "walk": {"name": MIXAMO_LAYER, "file": "C:/lib/Walking.fbx"},
        "idle": {"name": MIXAMO_LAYER, "file": "C:/lib/Idle.fbx"},
        "talk_explain": {"name": "talk_explain", "file": None},
        "fight_slash": {"name": MIXAMO_LAYER, "file": "C:/lib/Idle.fbx"}}
    assert p["warnings"] == ["hero: no animation clip named 'fight_slash' was found, using 'idle' instead"]


# ---- lip-sync -------------------------------------------------------------------

LIPSYNC_TABLE = [
    # asked for,  has mouth shapes, jaw bone -> mode, warns
    ("none", True, "Jaw", "none", False),
    ("auto", True, "Jaw", "shape_keys", False),
    ("auto", True, None, "shape_keys", False),
    ("auto", False, "Jaw", "jaw_bone", False),
    ("auto", False, None, "none", True),
    ("shape_keys", True, "Jaw", "shape_keys", False),
    ("shape_keys", False, "Jaw", "jaw_bone", True),
    ("shape_keys", False, None, "none", True),
    ("jaw_bone", True, "Jaw", "jaw_bone", False),
    ("jaw_bone", False, "Jaw", "jaw_bone", False),
    ("jaw_bone", True, None, "shape_keys", True),
    ("jaw_bone", False, None, "none", True),
]


def test_lipsync_table_covers_every_mode():
    assert {row[0] for row in LIPSYNC_TABLE} == set(get_args(schema.LipSyncMode))


@pytest.mark.parametrize("asked, has_poses, jaw, want, warns", LIPSYNC_TABLE)
def test_lipsync_mode_resolution(asked, has_poses, jaw, want, warns):
    mode, note = plan._lipsync_mode(asked, has_poses, jaw)
    assert mode == want and bool(note) == warns
    # ... and the same through the whole plan builder
    no_face = [k for k in demo.DEMO_SHAPE_KEYS if not k.startswith("viseme_")]
    meta = hero_meta(bones=demo.DEMO_BONES if jaw else [b for b in demo.DEMO_BONES if b != "Jaw"],
                     keys=demo.DEMO_SHAPE_KEYS if has_poses else no_face)
    p = build(put(doc(), "cast.hero.lipsync", {"mode": asked}), meta=meta)
    assert p["cast"]["hero"]["lipsync"]["mode"] == want
    assert p["cast"]["hero"]["lipsync"]["jaw_bone"] == p["cast"]["hero"]["rig"]["landmarks"]["jaw"] == jaw
    assert p["warnings"] == ([f"hero: {note}"] if warns else [])


def test_lipsync_warnings_are_readable():
    notes = {plan._lipsync_mode(*args)[1] for args in [("auto", False, None), ("shape_keys", False, "Jaw"),
                                                        ("jaw_bone", True, None), ("jaw_bone", False, None)]}
    assert notes == {"no facial shape keys or jaw bone found, lip-sync disabled",
                     "no viseme shape keys found, using the jaw bone",
                     "no jaw bone found, using shape keys", "no jaw bone found, lip-sync disabled"}


def test_viseme_map_overrides_single_shapes():
    custom = {"mode": "auto", "viseme_map": {"A": "MouthShut", "X": "Rest"}, "jaw_max_deg": 22.5}
    hero = build(put(doc(), "cast.hero.lipsync", custom))["cast"]["hero"]
    poses = hero["face"]["viseme_poses"]
    assert poses["A"] == {"MouthShut": 1.0} and poses["X"] == {"Rest": 1.0} and poses["B"] == {"viseme_B": 1.0}
    assert hero["lipsync"]["mode"] == "shape_keys" and hero["lipsync"]["jaw_max_deg"] == 22.5


def test_viseme_map_alone_enables_shape_key_lipsync():
    no_face = hero_meta(bones=["Hips", "Head"], keys=["Basis", "MouthOpen"])
    p = build(put(doc(), "cast.hero.lipsync", {"viseme_map": {"D": "MouthOpen"}}), meta=no_face)
    hero = p["cast"]["hero"]
    assert hero["lipsync"]["mode"] == "shape_keys" and hero["face"]["viseme_poses"] == {"D": {"MouthOpen": 1.0}}
    assert p["warnings"] == []


def test_jaw_bone_override():
    no_jaw = hero_meta(bones=["Hips", "Head", "Chin"], keys=["Basis"])
    p = build(put(doc(), "cast.hero.lipsync", {"jaw_bone": "Chin"}), meta=no_jaw)
    hero = p["cast"]["hero"]
    assert hero["lipsync"]["mode"] == "jaw_bone" and hero["lipsync"]["jaw_bone"] == "Chin"
    assert hero["rig"]["landmarks"]["jaw"] == "Chin" and p["warnings"] == []


def test_rig_type_is_detected_or_taken_from_the_project():
    mixamo = hero_meta(bones=["mixamorig:Hips", "mixamorig:Head"])
    assert build(meta=mixamo)["cast"]["hero"]["rig"]["type"] == "mixamo"
    assert build(put(doc(), "cast.hero.rig_type", "rigify"))["cast"]["hero"]["rig"]["type"] == "rigify"
    assert build(put(doc(), "cast.hero.rig_type", "rigify"), meta=mixamo)["cast"]["hero"]["rig"]["type"] == "mixamo"
    assert build(meta={})["cast"]["hero"]["rig"]["type"] == "custom"  # not inspected: the project's word


# ---- sets -----------------------------------------------------------------------

@pytest.mark.parametrize("ext", [".ply", ".spz", ".PLY"])
def test_splat_set_needs_blender_5_3(ext):
    d = doc()
    d["sets"]["scan"] = {"asset": f"sets/room{ext}"}
    for old, shown in (((5, 2, 9), "5.2.9"), ((4, 2, 0), "4.2.0"), ([5, 2, 0], "5.2.0")):
        with pytest.raises(ValueError) as err:
            build(d, blender_version=old)
        assert str(err.value) == f"set 'scan': Gaussian splat files need Blender 5.3 or newer (found {shown})"
    for ok in ((5, 3, 0), (5, 10, 0), (6, 0, 0), None):
        p = build(d, blender_version=ok)
        assert (p["sets"]["scan"]["kind"], p["sets"]["studio"]["kind"]) == ("splat", "mesh")
        assert p["blender_version"] == (list(ok) if ok else None)


def test_other_sets_work_on_older_blender():
    d = doc()
    d["sets"]["stage"] = {"hdri": "hdri/sunset.exr", "sky": "golden_hour"}
    sets = build(d, blender_version=(4, 2, 0))["sets"]
    assert sets["studio"]["kind"] == "mesh"
    assert sets["stage"] == {"asset": None, "stamp": None, "kind": "builtin", "sky": "golden_hour",
                             "hdri": str(config.ASSETS / "hdri" / "sunset.exr"), "fog_density": 0.0,
                             "lighting": "three_point_soft"}


def test_absolute_asset_paths_are_kept(tmp_path):
    scan = write(tmp_path / "my scans" / "room.glb", b"glb")
    sets = build(put(doc(), "sets.studio.asset", str(scan)))["sets"]
    assert sets["studio"]["asset"] == str(scan) and sets["studio"]["stamp"] == [3, scan.stat().st_mtime_ns]


# ---- fingerprints ---------------------------------------------------------------

def test_fingerprints_are_stable_and_distinct():
    first, again = build(), build()
    prints = [s["fingerprint"] for s in first["shots"]]
    assert changed(first, again) == [False, False, False]
    assert len(set(prints)) == 3 and all(re.fullmatch(r"[0-9a-f]{16}", f) for f in prints)


def test_fingerprints_survive_a_restart():
    # renders resume across processes: nothing may depend on hash() or dict/set order
    code = ("import json; from core import config, demo; config.find_blender = lambda: None; "
            "print(json.dumps([s['fingerprint'] for s in demo.dev_plan('out')['shots']]))")
    env = {**os.environ, "PYTHONHASHSEED": "12345", "CINERIG_ASSETS": str(config.ASSETS)}
    out = subprocess.run([sys.executable, "-c", code], cwd=ROOT, env=env, capture_output=True, text=True, check=True)
    assert json.loads(out.stdout) == [s["fingerprint"] for s in demo.dev_plan("out")["shots"]]


@pytest.mark.parametrize("path, value", [
    ("shots.1.emotion", "angry"),
    ("shots.1.camera.move", "over_shoulder"),
    ("shots.1.camera.lens_mm", 50),
    ("shots.1.camera.handheld", True),
    ("shots.1.dialogue.text", "Bienvenue à CineRig – 映画を作ろう!"),
    ("shots.1.characters.0.start", [0.5, 0.0]),
    ("shots.1.characters.0.facing_deg", 15),
    ("shots.1.characters.0.emotion", "shocked"),
    ("shots.1.characters.0.clips", [{"action": "idle"}]),
    ("shots.1.characters.0.clips", [{"action": "angry_point"}]),  # a clip no other shot uses
    ("shots.1.characters.0.clips", [{"action": "moonwalk"}]),     # ... or that does not exist
])
def test_editing_a_shot_only_invalidates_that_shot(path, value):
    assert changed(build(), build(put(doc(), path, value))) == [False, True, False]


def test_new_audio_for_a_line_only_invalidates_its_shot():
    other_take = line(cues=[{"start": 0.0, "end": 2.9, "value": "D"}])
    assert changed(build(), build(audio={"s02_closeup": other_take})) == [False, True, False]


@pytest.mark.parametrize("shot, value, want", [
    (0, 5.0, [True, True, True]),
    (1, 5.0, [False, True, True]),    # later shots move to new frame numbers
    (2, 5.0, [False, False, True]),   # earlier shots are untouched
])
def test_a_duration_change_invalidates_the_shot_and_everything_after(shot, value, want):
    assert changed(build(), build(put(doc(), f"shots.{shot}.duration_s", value))) == want


def test_a_longer_line_invalidates_the_shots_it_pushes():
    assert changed(build(), build(audio={"s02_closeup": line(duration=5.0)})) == [False, True, True]


@pytest.mark.parametrize("path, value", [
    ("project.color_look", "Noir"), ("project.aspect_ratio", "9:16"), ("project.fps", 30),
    ("cast.hero.height_m", 1.9), ("cast.hero.lipsync", {"mode": "jaw_bone"}),
    ("sets.studio.fog_density", 0.3), ("sets.studio.lighting", "noir_hard"), ("sets.studio.sky", "night"),
])
def test_look_cast_and_set_edits_invalidate_every_shot_using_them(path, value):
    assert changed(build(), build(put(doc(), path, value))) == [True, True, True]


def test_each_tier_has_its_own_fingerprints():
    assert changed(build(tier="PREVIEW_STILLS"), build(tier="DRAFT_VIDEO")) == [True, True, True]
    assert changed(build(tier="DRAFT_VIDEO"), build(tier="FINAL_CINEMA")) == [True, True, True]


@pytest.mark.parametrize("path, value", [
    ("project.title", "Renamed"), ("project.subtitles", False), ("project.music", "audio/theme.mp3"),
    ("project.music_volume", 0.8), ("project.room_tone", False), ("project.tts_engine", "edge"),
    ("cast.hero.voice", "af_bella"),
    ("cast.extra", {"asset": "characters/extra.glb"}),  # somebody no shot shows
    ("sets.spare", {"sky": "night"}),                   # a set no shot uses
])
def test_edits_that_change_no_pixels_keep_every_fingerprint(path, value):
    assert changed(build(), build(put(doc(), path, value))) == [False, False, False]


def test_cast_and_set_edits_only_touch_the_shots_that_show_them():
    d = doc()
    d["cast"]["villain"] = {"asset": "characters/villain.glb", "height_m": 1.9}
    d["sets"]["roof"] = {"sky": "night"}
    d["shots"][2]["set"] = "roof"
    d["shots"][2]["characters"].append({"name": "villain", "start": [1.0, 0.0]})
    before = build(d)
    for path, value, want in [("cast.villain.height_m", 2.1, [False, False, True]),
                              ("sets.roof.sky", "neon_city", [False, False, True]),
                              ("sets.studio.sky", "overcast", [True, True, False]),
                              ("cast.hero.height_m", 1.6, [True, True, True])]:
        assert changed(before, build(put(copy.deepcopy(d), path, value))) == want, path


def test_changed_asset_files_invalidate_the_shots_using_them():
    hero = write(config.ASSETS / demo.DEMO_CHARACTER, b"v1")
    roof = write(config.ASSETS / "sets" / "roof.glb", b"v1")
    d = put(doc(), "sets.roof", {"asset": "sets/roof.glb"})
    put(d, "shots.2.set", "roof")
    before = build(d)
    assert before["cast"]["hero"]["stamp"] == [2, hero.stat().st_mtime_ns]
    assert before["sets"]["roof"]["stamp"] == [2, roof.stat().st_mtime_ns] and before["sets"]["studio"]["stamp"] is None
    assert changed(before, build(d)) == [False, False, False]
    write(roof, b"version 2")  # new size
    assert changed(before, build(d)) == [False, False, True]
    later = hero.stat().st_mtime_ns + 5_000_000_000
    os.utime(hero, ns=(later, later))  # same size, re-exported later
    assert changed(before, build(d)) == [True, True, True]
    write(config.ASSETS / demo.DEMO_SET, b"appeared")
    assert changed(before, build(d)) == [True, True, True]


def test_changed_clip_hdri_and_baked_face_files_invalidate_the_shots_using_them(tmp_path):
    # these files are named in the plan without a stamp of their own
    walk = write(tmp_path / "animations" / "Walking.fbx", b"v1")
    sky = write(config.ASSETS / "hdri" / "sky.hdr", b"v1")
    face = write(tmp_path / "a2f" / "s02_closeup_hero.blend", b"v1")
    d = put(put(doc(), "sets.roof", {"hdri": "hdri/sky.hdr"}), "shots.2.set", "roof")
    kw = {"meta": hero_meta(actions={k: v for k, v in demo.DEMO_ACTIONS.items() if k != "walk"}),
          "library": [lib_clip(walk, (MIXAMO_LAYER, 31))],
          "audio": {"s02_closeup": line(a2f_action=str(face))}}
    before = build(d, **kw)
    assert before["cast"]["hero"]["actions"]["walk"] == {"name": MIXAMO_LAYER, "file": str(walk)}
    assert before["shots"][1]["dialogue"]["a2f_action"] == str(face)
    assert changed(before, build(d, **kw)) == [False, False, False]
    write(walk, b"a better walk")
    assert changed(before, build(d, **kw)) == [True, False, False]
    write(face, b"a better bake")
    assert changed(before, build(d, **kw)) == [True, True, False]
    write(sky, b"a better sky")
    assert changed(before, build(d, **kw)) == [True, True, True]
