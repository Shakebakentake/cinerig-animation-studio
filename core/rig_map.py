"""Turn raw asset facts (bone names, shape-key names) into what the animator
needs: rig landmarks, viseme mouth poses, blink keys and emotion poses.

Pure stdlib so it can be unit-tested without Blender. Supported face setups,
best first: Rhubarb-named keys (viseme_A..H), Oculus/VRM visemes, ARKit 52
blendshapes, VRM vowel presets, and a plain jaw bone as the last resort.
"""
from __future__ import annotations

import re

VISEMES = "ABCDEFGHX"
EMOTIONS = ("neutral", "happy", "angry", "shocked", "smug")

# How far the jaw opens for each Rhubarb mouth shape (0 = closed, 1 = fully open).
JAW_OPEN = {"A": 0.0, "B": 0.15, "C": 0.45, "D": 1.0, "E": 0.5, "F": 0.25, "G": 0.1, "H": 0.35, "X": 0.0}

_OCULUS = {"A": "viseme_PP", "B": "viseme_SS", "C": "viseme_E", "D": "viseme_aa", "E": "viseme_O",
           "F": "viseme_U", "G": "viseme_FF", "H": "viseme_nn", "X": "viseme_sil"}
_VRM_VOWELS = {"B": "ih", "C": "ee", "D": "aa", "E": "oh", "F": "ou"}
_ARKIT_VISEMES = {
    "A": {"mouthPressLeft": 0.5, "mouthPressRight": 0.5},
    "B": {"jawOpen": 0.12, "mouthStretchLeft": 0.35, "mouthStretchRight": 0.35},
    "C": {"jawOpen": 0.38, "mouthStretchLeft": 0.15, "mouthStretchRight": 0.15},
    "D": {"jawOpen": 0.7},
    "E": {"jawOpen": 0.35, "mouthFunnel": 0.55},
    "F": {"jawOpen": 0.12, "mouthPucker": 0.85},
    "G": {"jawOpen": 0.08, "mouthRollLower": 0.7, "mouthUpperUpLeft": 0.3, "mouthUpperUpRight": 0.3},
    "H": {"jawOpen": 0.3, "tongueOut": 0.15},
}
_ARKIT_EMOTIONS = {
    "happy": {"mouthSmileLeft": 0.7, "mouthSmileRight": 0.7, "cheekSquintLeft": 0.4,
              "cheekSquintRight": 0.4, "browInnerUp": 0.15},
    "angry": {"browDownLeft": 0.8, "browDownRight": 0.8, "mouthFrownLeft": 0.5, "mouthFrownRight": 0.5,
              "noseSneerLeft": 0.4, "noseSneerRight": 0.4, "eyeSquintLeft": 0.3, "eyeSquintRight": 0.3},
    "shocked": {"browInnerUp": 0.8, "browOuterUpLeft": 0.7, "browOuterUpRight": 0.7,
                "eyeWideLeft": 0.8, "eyeWideRight": 0.8, "jawOpen": 0.2},
    "smug": {"mouthSmileLeft": 0.65, "mouthSmileRight": 0.1, "browDownLeft": 0.25,
             "browOuterUpRight": 0.45, "eyeSquintLeft": 0.3},
}
# Generic "semantic" keys found on hand-made / stylised characters (normalised names).
_SEMANTIC = {
    "smile": ("smile", "mouthsmile", "happy", "joy"),
    "frown": ("frown", "mouthfrown", "sad", "sorrow"),
    "brow_up": ("browup", "browsup", "browraise", "surprised", "surprise"),
    "brow_down": ("browdown", "browsdown", "angry", "anger"),
    "eye_wide": ("eyewide", "eyeswide", "wide"),
}
_SEMANTIC_EMOTIONS = {
    "happy": {"smile": 0.85, "brow_up": 0.15},
    "angry": {"brow_down": 0.9, "frown": 0.6},
    "shocked": {"brow_up": 1.0, "eye_wide": 1.0},
    "smug": {"smile": 0.5, "brow_down": 0.3},
}
_LANDMARKS = {  # normalised bone names, best first
    "head": ("head",),
    "neck": ("neck", "neck1", "neck01"),
    "chest": ("chest", "upperchest", "spine2", "spine02", "spine1", "spine01", "spine"),
    "hips": ("hips", "pelvis", "hip", "torso", "root"),
    "jaw": ("jaw", "jawmaster", "lowerjaw"),
    "eye_l": ("eyel", "lefteye", "eyeleft", "leye"),
    "eye_r": ("eyer", "righteye", "eyeright", "reye"),
}


def norm(name: str) -> str:
    """'mixamorig:Left_Eye' -> 'lefteye' (namespace dropped, lower-case, alphanumerics only).
    Non-ASCII letters are kept, so names in other scripts do not all collapse to ''.
    'mixamorigHips' (the ':' lost in a three.js-style GLB export) -> 'hips' as well."""
    return re.sub(r"[\W_]", "", name.rsplit(":", 1)[-1].lower()).removeprefix("mixamorig")


def guess_rig_type(bones: list[str]) -> str:
    if not bones:
        return "none"
    if any(b.lower().startswith("mixamorig") for b in bones):
        return "mixamo"
    if any(b.startswith(("DEF-", "ORG-", "MCH-")) for b in bones):
        return "rigify"
    return "custom"


def landmarks(bones: list[str]) -> dict[str, str | None]:
    by_norm: dict[str, str] = {}
    for b in bones:  # rigify: prefer the control bone ('head') over 'DEF-head'
        if not b.startswith(("DEF-", "ORG-", "MCH-")):
            by_norm.setdefault(norm(b), b)
    for b in bones:
        by_norm.setdefault(norm(b), b)
    out: dict[str, str | None] = {}
    for key, wanted in _LANDMARKS.items():
        hit = next((by_norm[w] for w in wanted if w in by_norm), None)
        if hit is None and key in ("head", "jaw"):  # e.g. 'DEF-head', 'Bip01_Head', but not 'HeadTop_End'
            hit = next((b for n, b in by_norm.items() if n.endswith(key) and "end" not in n), None)
        out[key] = hit
    return out


def _pose(recipe: dict[str, float], by_norm: dict[str, str]) -> dict[str, float]:
    """Keep only the keys this character actually has, under their real names."""
    return {by_norm[norm(k)]: w for k, w in recipe.items() if norm(k) in by_norm}


def face_profile(shape_keys: list[str], jaw_bone: str | None = None) -> dict:
    """What this face can do. `viseme_poses[v]` is {shape key name: weight}."""
    by_norm = {norm(k): k for k in shape_keys}
    lower = {k.lower(): k for k in shape_keys}
    visemes: dict[str, dict[str, float]] = {}
    readiness = "none"

    if "viseme_aa" in lower or "viseme_pp" in lower:
        readiness = "oculus"
        visemes = {v: {lower[k.lower()]: 1.0} for v, k in _OCULUS.items() if k.lower() in lower}
    if not visemes:
        for key in shape_keys:  # viseme_A, Rhubarb.B, mouth_C, or a bare "D"
            m = re.fullmatch(r"(?:(?:viseme|rhubarb|mouth|vis|lip|phoneme)[ _.\-]?)?([A-HX])", key, re.I)
            if m and (len(key) > 1 or key.isupper()):
                visemes[m[1].upper()] = {key: 1.0}
        if len([v for v in visemes if v != "X"]) >= 4:
            readiness = "rhubarb"
        else:
            visemes = {}
    if not visemes and "jawopen" in by_norm:
        readiness = "arkit"
        visemes = {v: p for v, r in _ARKIT_VISEMES.items() if (p := _pose(r, by_norm))}
    if not visemes and "aa" in lower and "oh" in lower:
        readiness = "vrm"
        visemes = {v: {lower[k]: 1.0} for v, k in _VRM_VOWELS.items() if k in lower}
    if not visemes and jaw_bone:
        readiness = "jaw_bone"

    blink = [k for k in shape_keys if re.search(r"blink|eyes?_?clos", k, re.I)]
    # one-sided keys: ...Left / _R / .l, and the camelCase suffix of 'blinkL' / 'EyesClosedR'
    both = [k for k in blink if not re.search(r"(?i:left|right|[_.\-][lr]$)|(?<=[a-z])[LR]$", k)]
    blink = both[:1] or blink[:2]

    semantic = {role: next((by_norm[c] for c in cands if c in by_norm), None)
                for role, cands in _SEMANTIC.items()}
    expressions: dict[str, dict[str, float]] = {"neutral": {}}
    for emotion in EMOTIONS[1:]:
        pose = _pose(_ARKIT_EMOTIONS[emotion], by_norm) if "jawopen" in by_norm else {}
        if not pose:
            pose = {semantic[r]: w for r, w in _SEMANTIC_EMOTIONS[emotion].items() if semantic[r]}
        expressions[emotion] = pose

    arkit = sum(1 for k in ("jawOpen", "mouthFunnel", "mouthPucker", "eyeBlinkLeft", "browInnerUp",
                            "mouthSmileLeft", "browDownLeft", "eyeWideLeft") if norm(k) in by_norm)
    return {"readiness": readiness, "viseme_poses": visemes, "blink": blink,
            "expressions": expressions, "arkit_core_keys": arkit, "shape_key_count": len(shape_keys)}


def analyze(meta: dict) -> dict:
    """Derive {'rig': ..., 'face': ...} from raw asset-inspector metadata."""
    armatures = meta.get("armatures") or []
    bones = max((a.get("bones", []) for a in armatures), key=len, default=[])
    keys: list[str] = []
    for names in (meta.get("shape_keys") or {}).values():
        keys += [k for k in names if k not in keys and k.lower() != "basis"]
    marks = landmarks(bones)
    return {"rig": {"type": guess_rig_type(bones), "landmarks": marks, "bone_count": len(bones)},
            "face": face_profile(keys, marks.get("jaw"))}
