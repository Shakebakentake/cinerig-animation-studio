"""Rig landmarks and face capabilities derived from bone / shape-key names."""
import random
from typing import get_args

import pytest

from core import rig_map, schema
from core.demo import DEMO_ACTIONS, DEMO_BONES, DEMO_SHAPE_KEYS
from core.rig_map import EMOTIONS, JAW_OPEN, VISEMES, analyze, face_profile, guess_rig_type, landmarks, norm

MIXAMO = ["mixamorig:" + b for b in (
    "Hips Spine Spine1 Spine2 Neck Head HeadTop_End LeftEye RightEye LeftShoulder LeftArm LeftForeArm "
    "LeftHand LeftHandIndex1 RightShoulder RightArm RightForeArm RightHand LeftUpLeg LeftLeg LeftFoot "
    "LeftToeBase LeftToe_End RightUpLeg RightLeg RightFoot RightToeBase RightToe_End").split()]
RIGIFY = ("root torso hips chest neck head tweak_spine tweak_spine.001 spine_fk spine_fk.001 jaw_master "
          "eye.L eye.R eyes upper_arm_fk.L hand_ik.L thigh_ik.R DEF-spine DEF-spine.001 DEF-spine.004 "
          "DEF-spine.006 ORG-spine.006 MCH-eye.L MCH-eye.R ORG-eye.L ORG-eye.R DEF-jaw DEF-upper_arm.L "
          "MCH-head DEF-forehead.L").split()
ARKIT = ("browDownLeft browDownRight browInnerUp browOuterUpLeft browOuterUpRight cheekPuff "
         "cheekSquintLeft cheekSquintRight eyeBlinkLeft eyeBlinkRight eyeLookDownLeft eyeLookDownRight "
         "eyeLookInLeft eyeLookInRight eyeLookOutLeft eyeLookOutRight eyeLookUpLeft eyeLookUpRight "
         "eyeSquintLeft eyeSquintRight eyeWideLeft eyeWideRight jawForward jawLeft jawOpen jawRight "
         "mouthClose mouthDimpleLeft mouthDimpleRight mouthFrownLeft mouthFrownRight mouthFunnel mouthLeft "
         "mouthLowerDownLeft mouthLowerDownRight mouthPressLeft mouthPressRight mouthPucker mouthRight "
         "mouthRollLower mouthRollUpper mouthShrugLower mouthShrugUpper mouthSmileLeft mouthSmileRight "
         "mouthStretchLeft mouthStretchRight mouthUpperUpLeft mouthUpperUpRight noseSneerLeft "
         "noseSneerRight tongueOut").split()
OCULUS = ("viseme_sil viseme_PP viseme_FF viseme_TH viseme_DD viseme_kk viseme_CH viseme_SS viseme_nn "
          "viseme_RR viseme_aa viseme_E viseme_I viseme_O viseme_U").split()
VRM = ("aa ih ou ee oh blink blinkLeft blinkRight happy angry sad relaxed surprised lookUp lookDown "
       "lookLeft lookRight neutral").split()
READY_PLAYER_ME = OCULUS + ARKIT + ["eyesClosed", "eyesLookUp", "eyesLookDown"]
DEMO_KEYS = [k for k in DEMO_SHAPE_KEYS if k != "Basis"]
FACES = {"demo": DEMO_KEYS, "arkit": ARKIT, "oculus": OCULUS, "vrm": VRM, "rpm": READY_PLAYER_ME, "none": []}


def test_fixtures_are_the_real_lists():
    assert len(ARKIT) == len(set(ARKIT)) == 52 and len(OCULUS) == 15


# ---- contract with the rest of the spine ----------------------------------------

def test_tables_agree_with_the_schema():
    assert VISEMES == schema.VISEMES == "ABCDEFGHX"
    assert EMOTIONS == get_args(schema.Emotion) and EMOTIONS[0] == "neutral"
    assert set(JAW_OPEN) == set(VISEMES)
    assert all(0.0 <= w <= 1.0 for w in JAW_OPEN.values())
    assert JAW_OPEN["X"] == JAW_OPEN["A"] == 0.0 and max(JAW_OPEN, key=JAW_OPEN.get) == "D"
    assert set(DEMO_ACTIONS) == set(schema.BUILTIN_ACTIONS)


def test_internal_recipes_only_use_real_blendshape_names():
    for table in (rig_map._ARKIT_VISEMES, rig_map._ARKIT_EMOTIONS):
        for recipe in table.values():
            assert set(recipe) <= set(ARKIT) and all(0 < w <= 1 for w in recipe.values())
    assert set(rig_map._OCULUS) == set(VISEMES) and set(rig_map._OCULUS.values()) <= set(OCULUS)
    assert set(rig_map._VRM_VOWELS.values()) <= set(VRM)
    assert set(rig_map._ARKIT_EMOTIONS) == set(rig_map._SEMANTIC_EMOTIONS) == set(EMOTIONS[1:])
    for recipe in rig_map._SEMANTIC_EMOTIONS.values():
        assert set(recipe) <= set(rig_map._SEMANTIC)


# ---- norm / rig type ------------------------------------------------------------

@pytest.mark.parametrize("name, want", [
    ("mixamorig:Left_Eye", "lefteye"), ("mixamorig:HeadTop_End", "headtopend"), ("Eye.L", "eyel"),
    ("DEF-spine.006", "defspine006"), ("Bip01 Head", "bip01head"), ("jaw_master", "jawmaster"),
    ("Armature|walk|BaseLayer", "armaturewalkbaselayer"), ("ns:rig:Head", "head"), ("HEAD", "head"),
    ("", ""), ("._-", ""),
])
def test_norm(name, want):
    assert norm(name) == want


def test_norm_keeps_non_ascii_letters_apart():
    # stripping them made every non-Latin name equal to "" (and so to each other)
    assert norm("Tête_01") == "tête01"
    assert norm("走る") == "走る" != norm("歩く")
    assert norm("Привет.L") == "приветl"


@pytest.mark.parametrize("bones, want", [
    ([], "none"),
    (MIXAMO, "mixamo"),
    (["Hips", "MixamoRig:Head"], "mixamo"),
    (["mixamorig1:Hips"], "mixamo"),
    (RIGIFY, "rigify"),
    (["DEF-spine"], "rigify"), (["root", "ORG-spine"], "rigify"), (["MCH-eye.L"], "rigify"),
    (DEMO_BONES, "custom"),
    (["Bip01", "Bip01 Head"], "custom"),
    (["definitely", "organ", "McHammer"], "custom"),
])
def test_guess_rig_type(bones, want):
    assert guess_rig_type(bones) == want


# ---- landmarks ------------------------------------------------------------------

def test_landmarks_mixamo():
    want = {"head": "mixamorig:Head", "neck": "mixamorig:Neck", "chest": "mixamorig:Spine2",
            "hips": "mixamorig:Hips", "jaw": None, "eye_l": "mixamorig:LeftEye", "eye_r": "mixamorig:RightEye"}
    assert landmarks(MIXAMO) == want
    rnd = random.Random(1)
    for _ in range(50):  # bone order must not matter (HeadTop_End before Head, ...)
        assert landmarks(rnd.sample(MIXAMO, len(MIXAMO))) == want


@pytest.mark.parametrize("sep", ["", "_"])
def test_landmarks_mixamo_without_the_colon(sep):
    # GLBs that went through three.js-style exporters lose the ':' ("mixamorigHips")
    bones = [b.replace(":", sep) for b in MIXAMO]
    assert guess_rig_type(bones) == "mixamo"
    assert landmarks(bones) == {k: v and v.replace(":", sep) for k, v in landmarks(MIXAMO).items()}
    assert norm(f"mixamorig{sep}LeftEye") == "lefteye"


def test_head_top_end_is_not_the_head():
    marks = landmarks(["mixamorig:Hips", "mixamorig:HeadTop_End", "mixamorig:LeftToe_End"])
    assert marks["head"] is None and marks["hips"] == "mixamorig:Hips"
    assert landmarks(["mixamorig:HeadTop_End", "mixamorig:Head"])["head"] == "mixamorig:Head"


def test_landmarks_rigify_prefers_control_bones():
    assert landmarks(RIGIFY) == {"head": "head", "neck": "neck", "chest": "chest", "hips": "hips",
                                 "jaw": "jaw_master", "eye_l": "eye.L", "eye_r": "eye.R"}
    assert landmarks(list(reversed(RIGIFY)))["head"] == "head"


def test_landmarks_fall_back_to_suffix_for_head_and_jaw():
    assert landmarks(["DEF-hips", "DEF-head", "DEF-jaw"]) == {
        "head": "DEF-head", "neck": None, "chest": None, "hips": None, "jaw": "DEF-jaw",
        "eye_l": None, "eye_r": None}
    assert landmarks(["Bip01", "Bip01 Spine", "Bip01_Head", "Bip01 HeadNub"])["head"] == "Bip01_Head"
    assert landmarks(["J_Bip_C_Hips", "J_Bip_C_Head"])["head"] == "J_Bip_C_Head"
    assert landmarks(["DEF-head", "ORG-head", "ctl_head"])["head"] == "ctl_head"  # a control bone if there is one


def test_landmarks_other_common_rigs():
    unreal = landmarks("root pelvis spine_01 spine_02 spine_03 neck_01 head".split())
    assert (unreal["hips"], unreal["chest"], unreal["neck"], unreal["head"]) == ("pelvis", "spine_02", "neck_01", "head")
    daz = landmarks("hip pelvis abdomenLower chestUpper neckLower head lowerJaw lEye rEye".split())
    assert (daz["jaw"], daz["eye_l"], daz["eye_r"], daz["head"]) == ("lowerJaw", "lEye", "rEye", "head")
    rpm = landmarks("Hips Spine Spine1 Spine2 Neck Head HeadTop_End LeftEye RightEye".split())
    assert (rpm["chest"], rpm["eye_l"], rpm["eye_r"]) == ("Spine2", "LeftEye", "RightEye")


def test_landmarks_demo_rig():
    assert landmarks(DEMO_BONES) == {"head": "Head", "neck": "Neck", "chest": "Chest", "hips": "Hips",
                                     "jaw": "Jaw", "eye_l": "Eye.L", "eye_r": "Eye.R"}


def test_landmarks_always_has_every_key():
    keys = {"head", "neck", "chest", "hips", "jaw", "eye_l", "eye_r"}
    assert landmarks([]) == dict.fromkeys(keys)
    assert set(landmarks(["頭", "Bone", "Bone.001"])) == keys
    assert not any(landmarks(["頭", "Bone", "Bone.001"]).values())


# ---- face_profile: visemes ------------------------------------------------------

def test_face_demo_keys_are_rhubarb_ready():
    face = face_profile(DEMO_KEYS, "Jaw")
    assert face["readiness"] == "rhubarb"
    assert face["viseme_poses"] == {v: {f"viseme_{v}": 1.0} for v in "ABCDEFGH"}
    assert face["blink"] == ["Blink"]
    assert face["expressions"] == {
        "neutral": {}, "happy": {"smile": 0.85, "browUp": 0.15}, "angry": {"browDown": 0.9, "frown": 0.6},
        "shocked": {"browUp": 1.0, "eyeWide": 1.0}, "smug": {"smile": 0.5, "browDown": 0.3}}
    assert face["shape_key_count"] == len(DEMO_KEYS) and face["arkit_core_keys"] == 0


@pytest.mark.parametrize("keys, letters", [
    (list("ABCDEFGHX"), "ABCDEFGHX"),
    ([f"Rhubarb.{v}" for v in "ABCDEFX"], "ABCDEFX"),
    ([f"mouth_{v}" for v in "abcdefgh"], "ABCDEFGH"),
    ([f"vis{v}" for v in "ABCD"] + ["smile"], "ABCD"),
    ([f"Phoneme-{v}" for v in "ABCDX"], "ABCDX"),
])
def test_face_rhubarb_naming_variants(keys, letters):
    face = face_profile(keys)
    assert face["readiness"] == "rhubarb"
    assert face["viseme_poses"] == {v: {k: 1.0} for v, k in zip(letters, keys)}


@pytest.mark.parametrize("keys", [
    ["viseme_A", "viseme_B", "viseme_C"],        # fewer than four mouth shapes: not a viseme set
    ["viseme_A", "viseme_B", "viseme_C", "viseme_X"],
    list("abcdefgh"),                            # bare lower-case letters are too ambiguous
    ["A", "I", "U", "E", "O"],                   # VRM 0.x vowels are not Rhubarb letters
    ["viseme_I", "viseme_J", "viseme_K", "viseme_L", "mouthOpen", "Head"],
])
def test_face_not_enough_visemes(keys):
    face = face_profile(keys)
    assert face["readiness"] == "none" and face["viseme_poses"] == {}
    assert face_profile(keys, "Jaw")["readiness"] == "jaw_bone"


def test_face_arkit_52():
    face = face_profile(ARKIT)
    assert face["readiness"] == "arkit" and face["arkit_core_keys"] == 8 and face["shape_key_count"] == 52
    poses = face["viseme_poses"]
    assert set(poses) == set("ABCDEFGH")  # X is the rest face: nothing to pose
    assert all(pose and set(pose) <= set(ARKIT) for pose in poses.values())
    assert "jawOpen" not in poses["A"], "A is the closed mouth (P, B, M)"
    assert max(poses, key=lambda v: poses[v].get("jawOpen", 0)) == "D", "D is the widest mouth"
    assert poses["F"]["mouthPucker"] > 0.5 and poses["E"]["mouthFunnel"] > 0.5
    assert face["blink"] == ["eyeBlinkLeft", "eyeBlinkRight"]
    for emotion in EMOTIONS[1:]:
        assert face["expressions"][emotion] == rig_map._ARKIT_EMOTIONS[emotion]


def test_face_arkit_names_are_matched_loosely():
    keys = ["JawOpen", "mouth_funnel", "Mouth.Pucker", "ns:mouthSmileLeft", "mouthSmile_Right", "browInnerUp"]
    face = face_profile(keys)
    assert face["readiness"] == "arkit"
    assert face["viseme_poses"]["D"] == {"JawOpen": 0.7}
    assert face["viseme_poses"]["E"] == {"JawOpen": 0.35, "mouth_funnel": 0.55}
    assert face["expressions"]["happy"] == {"ns:mouthSmileLeft": 0.7, "mouthSmile_Right": 0.7, "browInnerUp": 0.15}
    assert "A" not in face["viseme_poses"]  # no mouthPress keys on this face


@pytest.mark.parametrize("keys", [OCULUS, [k.lower() for k in OCULUS], list(reversed(OCULUS))])
def test_face_oculus_visemes(keys):
    face = face_profile(keys)
    assert face["readiness"] == "oculus"
    poses = face["viseme_poses"]
    assert set(poses) == set(VISEMES)
    used = [k for pose in poses.values() for k in pose]
    assert len(used) == len(set(used)) == 9 and set(used) <= set(keys)
    assert all(w == 1.0 for pose in poses.values() for w in pose.values())
    by_letter = {v: next(iter(p)).lower() for v, p in poses.items()}
    assert by_letter == {"A": "viseme_pp", "B": "viseme_ss", "C": "viseme_e", "D": "viseme_aa", "E": "viseme_o",
                         "F": "viseme_u", "G": "viseme_ff", "H": "viseme_nn", "X": "viseme_sil"}


def test_face_ready_player_me_uses_oculus_mouth_and_arkit_expressions():
    face = face_profile(READY_PLAYER_ME, "Jaw")
    assert face["readiness"] == "oculus"
    assert face["viseme_poses"]["D"] == {"viseme_aa": 1.0} and face["viseme_poses"]["X"] == {"viseme_sil": 1.0}
    assert face["expressions"]["happy"] == rig_map._ARKIT_EMOTIONS["happy"]
    assert face["blink"] == ["eyesClosed"]  # one key for both eyes beats the left/right pair
    assert face["arkit_core_keys"] == 8


def test_face_partial_oculus_set():
    face = face_profile(["viseme_aa", "viseme_O", "viseme_sil"])
    assert face["readiness"] == "oculus"
    assert face["viseme_poses"] == {"D": {"viseme_aa": 1.0}, "E": {"viseme_O": 1.0}, "X": {"viseme_sil": 1.0}}


def test_face_vrm_presets():
    face = face_profile(VRM)
    assert face["readiness"] == "vrm"
    assert face["viseme_poses"] == {"B": {"ih": 1.0}, "C": {"ee": 1.0}, "D": {"aa": 1.0},
                                    "E": {"oh": 1.0}, "F": {"ou": 1.0}}
    assert face["blink"] == ["blink"]
    assert face["expressions"]["happy"] == {"happy": 0.85, "surprised": 0.15}
    assert face["expressions"]["angry"] == {"angry": 0.9, "sad": 0.6}
    assert face["expressions"]["shocked"] == {"surprised": 1.0}
    assert face_profile(["aa", "ih", "ou"])["readiness"] == "none"  # needs at least aa + oh


def test_face_jaw_bone_only():
    face = face_profile([], "Jaw")
    assert face == {"readiness": "jaw_bone", "viseme_poses": {}, "blink": [], "arkit_core_keys": 0,
                    "expressions": {e: {} for e in EMOTIONS}, "shape_key_count": 0}
    face = face_profile(["Smile", "Blink_L", "Blink_R"], "Jaw")  # expressions without mouth shapes
    assert face["readiness"] == "jaw_bone" and face["expressions"]["happy"] == {"Smile": 0.85}


def test_face_nothing_at_all():
    assert face_profile([]) == {"readiness": "none", "viseme_poses": {}, "blink": [], "arkit_core_keys": 0,
                                "expressions": {e: {} for e in EMOTIONS}, "shape_key_count": 0}
    assert face_profile(["Key 1", "Key 2", "まばたき"])["readiness"] == "none"


def test_shape_keys_beat_the_jaw_bone():
    assert face_profile(DEMO_KEYS, "Jaw")["readiness"] == "rhubarb"
    assert face_profile(ARKIT, "Jaw")["readiness"] == "arkit"
    assert face_profile(VRM, "Jaw")["readiness"] == "vrm"


# ---- face_profile: blink --------------------------------------------------------

@pytest.mark.parametrize("keys, want", [
    (["Blink"], ["Blink"]),
    (["smile", "Eyes_Closed", "frown"], ["Eyes_Closed"]),
    (["blink", "blinkLeft", "blinkRight"], ["blink"]),
    (["blinkLeft", "blinkRight", "blink"], ["blink"]),
    (["eyeBlinkLeft", "eyeBlinkRight"], ["eyeBlinkLeft", "eyeBlinkRight"]),
    (["eyeBlinkRight", "jawOpen", "eyeBlinkLeft"], ["eyeBlinkRight", "eyeBlinkLeft"]),
    (["Blink_L", "Blink_R"], ["Blink_L", "Blink_R"]),
    (["Blink.L", "Blink.R"], ["Blink.L", "Blink.R"]),
    (["Eye_Blink_L", "Eye_Blink_R", "Eye_Blink"], ["Eye_Blink"]),
    (["EyeClose-l", "EyeClose-r"], ["EyeClose-l", "EyeClose-r"]),
    (["blinkL", "blinkR"], ["blinkL", "blinkR"]),                      # camelCase side suffix
    (["eCTRLEyesClosedL", "eCTRLEyesClosedR"], ["eCTRLEyesClosedL", "eCTRLEyesClosedR"]),
    (["eCTRLEyesClosedL", "eCTRLEyesClosedR", "eCTRLEyesClosed"], ["eCTRLEyesClosed"]),
    (["BLINK"], ["BLINK"]),
    (["smile", "eyeSquintLeft", "eyeWideLeft"], []),
    ([], []),
])
def test_blink_keys(keys, want):
    # one key that shuts both eyes, else the left/right pair - never a single side (a wink)
    assert face_profile(keys)["blink"] == want


# ---- face_profile: invariants ---------------------------------------------------

def check_face(keys: list[str], face: dict) -> None:
    have = set(keys)
    assert set(face) == {"readiness", "viseme_poses", "blink", "expressions", "arkit_core_keys", "shape_key_count"}
    assert face["readiness"] in ("rhubarb", "oculus", "arkit", "vrm", "jaw_bone", "none")
    assert tuple(face["expressions"]) == EMOTIONS and face["expressions"]["neutral"] == {}
    for pose in [*face["expressions"].values(), *face["viseme_poses"].values()]:
        assert set(pose) <= have, "a pose may only use shape keys the character has"
        assert all(0 < w <= 1 for w in pose.values())
    assert set(face["viseme_poses"]) <= set(VISEMES)
    assert bool(face["viseme_poses"]) == (face["readiness"] in ("rhubarb", "oculus", "arkit", "vrm"))
    assert set(face["blink"]) <= have and len(face["blink"]) <= 2
    assert face["shape_key_count"] == len(keys)


@pytest.mark.parametrize("name", FACES)
def test_every_pose_only_references_existing_keys(name):
    check_face(FACES[name], face_profile(FACES[name]))
    if name not in ("oculus", "none"):  # those have no expression keys at all
        assert all(face_profile(FACES[name])["expressions"][e] for e in EMOTIONS[1:]), "every emotion has a pose"


def test_face_profile_on_arbitrary_key_soup():
    pool = sorted({*DEMO_KEYS, *ARKIT, *OCULUS, *VRM, "A", "E", "X", "mouth_d", "Blink_L", "Blink_R",
                   "Smile", "Angry", "Wide", "Key 1", "まばたき", "ns:jawOpen", ""})
    rnd = random.Random(5)
    for _ in range(1500):
        keys = rnd.sample(pool, rnd.randint(0, 25))
        check_face(keys, face_profile(keys, rnd.choice((None, "Jaw"))))


# ---- analyze --------------------------------------------------------------------

def test_analyze_demo_asset():
    info = analyze({"armatures": [{"name": "HeroRig", "bones": DEMO_BONES}],
                    "shape_keys": {"HeroFace": DEMO_SHAPE_KEYS}, "actions": [], "bbox": {"height": 1.7}})
    assert info["rig"] == {"type": "custom", "landmarks": landmarks(DEMO_BONES), "bone_count": len(DEMO_BONES)}
    assert info["face"] == face_profile(DEMO_KEYS, "Jaw")  # 'Basis' is not a usable key
    assert info["face"]["readiness"] == "rhubarb"


def test_analyze_ready_player_me_style_avatar():
    meta = {
        "armatures": [{"name": "Prop", "bones": ["Root", "Handle"]}, {"name": "Armature", "bones": MIXAMO}],
        "shape_keys": {"Wolf3D_Head": ["Basis", *READY_PLAYER_ME], "Wolf3D_Teeth": ["Basis", *READY_PLAYER_ME],
                       "EyeLeft": ["basis", "eyesLookUp", "pupilDilate"]},
    }
    info = analyze(meta)
    assert info["rig"]["type"] == "mixamo" and info["rig"]["bone_count"] == len(MIXAMO)  # the biggest armature
    assert info["rig"]["landmarks"]["head"] == "mixamorig:Head"
    assert info["face"]["readiness"] == "oculus"
    assert info["face"]["shape_key_count"] == len(READY_PLAYER_ME) + 1  # merged across meshes, no duplicates
    assert info["face"]["blink"] == ["eyesClosed"]


def test_analyze_jaw_bone_is_the_last_resort():
    info = analyze({"armatures": [{"bones": DEMO_BONES}], "shape_keys": {}})
    assert info["face"]["readiness"] == "jaw_bone"
    info = analyze({"armatures": [{"bones": MIXAMO}], "shape_keys": {"Body": ["Basis"]}})
    assert info["face"]["readiness"] == "none" and info["face"]["shape_key_count"] == 0


@pytest.mark.parametrize("meta", [{}, {"armatures": [], "shape_keys": {}, "actions": []},
                                  {"armatures": None, "shape_keys": None}, {"armatures": [{"name": "Empty"}]}])
def test_analyze_static_asset(meta):
    info = analyze(meta)
    assert info["rig"] == {"type": "none", "landmarks": landmarks([]), "bone_count": 0}
    assert info["face"]["readiness"] == "none"
