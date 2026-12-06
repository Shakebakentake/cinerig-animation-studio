"""Declarative film schema: the shape of a project.json storyboard.

Strict on purpose: unknown keys and dangling references (a shot naming a
character that is not in the cast, etc.) are rejected at load time, long
before Blender is launched.
"""
from __future__ import annotations

import json
import re
from pathlib import Path
from typing import Literal, Optional

from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator

AspectRatio = Literal["16:9", "9:16"]
RenderEngine = Literal["EEVEE", "CYCLES"]
ColorLook = Literal["AgX High Contrast", "Dark Fantasy", "Noir", "Warm Pixar-Style", "Cyberpunk Neon"]
Emotion = Literal["neutral", "happy", "angry", "shocked", "smug"]
CameraMove = Literal[
    "wide_establish", "over_shoulder", "closeup_85mm", "slow_dolly_in", "orbit_hero", "handheld_tension"
]
RigType = Literal["mixamo", "rigify", "custom"]
SkyPreset = Literal["studio_soft", "day_clear", "golden_hour", "overcast", "night", "neon_city"]
LightingPreset = Literal["three_point_soft", "dramatic_rim", "noir_hard", "warm_key", "neon_split"]
LipSyncMode = Literal["auto", "shape_keys", "jaw_bone", "none"]

# Action names every character is expected to understand. Any other name is
# allowed too (it is matched against the asset's own clips / assets/animations).
BUILTIN_ACTIONS = ("idle", "walk", "talk_explain", "angry_point", "fight_slash")
VISEMES = "ABCDEFGHX"  # Rhubarb mouth shapes
CHARACTER_EXTS = (".glb", ".gltf", ".fbx", ".blend")
SET_EXTS = (".glb", ".gltf", ".fbx", ".blend", ".ply", ".spz")
SPLAT_EXTS = (".ply", ".spz")  # Gaussian splats, Blender 5.3+
ANIMATION_EXTS = (".fbx", ".glb", ".gltf", ".blend")


class Strict(BaseModel):
    # inf/nan parse from JSON (Infinity, NaN) but crash the frame math and save as null
    model_config = ConfigDict(extra="forbid", allow_inf_nan=False)


def _check_ext(value: str, allowed: tuple[str, ...], what: str) -> str:
    if Path(value).suffix.lower() not in allowed:
        raise ValueError(f"{what} must be one of {', '.join(allowed)} (got '{value}')")
    return value


class ProjectSettings(Strict):
    title: str = Field(min_length=1, max_length=120)
    aspect_ratio: AspectRatio = "16:9"
    fps: Literal[24, 30] = 24
    render_engine: RenderEngine = "EEVEE"
    color_look: ColorLook = "AgX High Contrast"
    tts_engine: str = "auto"  # auto | kokoro | edge | sapi | tone | any registered adapter
    music: Optional[str] = None  # background music bed (path, relative to assets/)
    music_volume: float = Field(0.25, ge=0.0, le=1.0)
    room_tone: bool = True
    subtitles: bool = False


class LipSync(Strict):
    mode: LipSyncMode = "auto"
    # Optional override: Rhubarb viseme letter -> shape key name on this character.
    viseme_map: dict[str, str] = Field(default_factory=dict)
    jaw_bone: Optional[str] = None
    jaw_max_deg: float = Field(14.0, gt=0, le=60)

    @field_validator("viseme_map")
    @classmethod
    def _visemes(cls, v: dict[str, str]) -> dict[str, str]:
        bad = [k for k in v if k not in VISEMES or len(k) != 1]
        if bad:
            raise ValueError(f"viseme_map keys must be single letters from {VISEMES} (got {bad})")
        return v


class CastMember(Strict):
    asset: str  # relative to assets/ or absolute
    height_m: float = Field(1.7, gt=0.05, le=20)  # auto-scale target height
    rig_type: RigType = "custom"
    voice: Optional[str] = None  # voice profile ID handed to the TTS adapter
    lipsync: LipSync = Field(default_factory=LipSync)

    @field_validator("asset")
    @classmethod
    def _asset(cls, v: str) -> str:
        return _check_ext(v, CHARACTER_EXTS, "character asset")


class SetSpec(Strict):
    asset: Optional[str] = None  # None = built-in studio floor + backdrop
    sky: SkyPreset = "studio_soft"
    hdri: Optional[str] = None  # .hdr / .exr, overrides the sky preset
    fog_density: float = Field(0.0, ge=0.0, le=1.0)  # volumetric haze
    lighting: LightingPreset = "three_point_soft"

    @field_validator("asset")
    @classmethod
    def _asset(cls, v: Optional[str]) -> Optional[str]:
        return None if v is None else _check_ext(v, SET_EXTS, "set asset")


class Clip(Strict):
    action: str = Field(min_length=1)
    blend_frames: int = Field(8, ge=0, le=60)  # crossfade into this clip
    duration_s: Optional[float] = Field(None, gt=0)  # None = share the remaining shot time


class ShotCharacter(Strict):
    name: str
    start: tuple[float, float] = (0.0, 0.0)  # floor waypoint (x, y) in meters
    end: Optional[tuple[float, float]] = None  # None = stays at start
    facing_deg: Optional[float] = None  # 0 = facing the audience (-Y); None = auto
    clips: list[Clip] = Field(default_factory=lambda: [Clip(action="idle")], min_length=1)
    emotion: Optional[Emotion] = None  # overrides the shot's emotion tag


class Dialogue(Strict):
    speaker: str
    text: str = Field(min_length=1, max_length=2000)
    audio_file: Optional[str] = None  # custom recorded .wav instead of TTS


class Camera(Strict):
    move: CameraMove = "wide_establish"
    lens_mm: Optional[Literal[24, 35, 50, 85]] = None  # None = the move's natural lens
    target: Optional[str] = None  # character to frame; None = speaker / first character
    focus_bone: str = "head"
    handheld: bool = False
    fstop: Optional[float] = Field(None, gt=0.5, le=32)


class Shot(Strict):
    id: str = Field(pattern=r"^[A-Za-z0-9_\-]{1,40}$")
    set: str
    duration_s: Optional[float] = Field(None, gt=0, le=600)  # None = derived from dialogue audio
    emotion: Emotion = "neutral"
    characters: list[ShotCharacter] = Field(default_factory=list)
    dialogue: Optional[Dialogue] = None
    camera: Camera = Field(default_factory=Camera)


class Project(Strict):
    project: ProjectSettings
    cast: dict[str, CastMember] = Field(default_factory=dict)
    sets: dict[str, SetSpec] = Field(min_length=1)
    shots: list[Shot] = Field(min_length=1)

    @model_validator(mode="after")
    def _references(self) -> "Project":
        for name in list(self.cast) + list(self.sets):
            if not re.fullmatch(r"[A-Za-z0-9_\-]{1,40}", name):
                raise ValueError(f"name '{name}' may only use letters, digits, '_' and '-'")
        seen: set[str] = set()
        for shot in self.shots:
            where = f"shot '{shot.id}'"
            if shot.id in seen:
                raise ValueError(f"duplicate shot id '{shot.id}'")
            seen.add(shot.id)
            if shot.set not in self.sets:
                raise ValueError(f"{where}: unknown set '{shot.set}'")
            names = [c.name for c in shot.characters]
            if len(names) != len(set(names)):
                raise ValueError(f"{where}: a character is listed twice")
            for n in names:
                if n not in self.cast:
                    raise ValueError(f"{where}: unknown character '{n}'")
            if shot.dialogue and shot.dialogue.speaker not in names:
                raise ValueError(f"{where}: speaker '{shot.dialogue.speaker}' is not in the shot")
            if shot.camera.target and shot.camera.target not in names:
                raise ValueError(f"{where}: camera target '{shot.camera.target}' is not in the shot")
            if shot.duration_s is None and shot.dialogue is None:
                raise ValueError(f"{where}: needs duration_s or a dialogue line to derive it from")
        return self


def slugify(title: str) -> str:
    return re.sub(r"[^a-z0-9]+", "_", title.lower()).strip("_")[:60].rstrip("_") or "project"


def load_project(path: str | Path) -> Project:
    # utf-8-sig: Windows editors / PowerShell 5.1 may prepend a BOM to a hand-edited file
    return Project.model_validate(json.loads(Path(path).read_text(encoding="utf-8-sig")))


def save_project(project: Project, path: str | Path) -> Path:
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(project.model_dump_json(indent=2), encoding="utf-8")
    return path
