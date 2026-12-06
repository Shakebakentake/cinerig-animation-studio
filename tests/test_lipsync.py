"""audio_pipeline.lipsync (+ a2f_adapter): Rhubarb plumbing and the amplitude
fallback, on synthetic audio. No real Rhubarb binary is needed (or used)."""
import json
import subprocess
import wave
from pathlib import Path

import numpy as np
import pytest

from audio_pipeline import a2f_adapter, lipsync, tts
from core import config, timing

RATE = 48000
# What `rhubarb -f json --extendedShapes GHX` writes (cues deliberately out of order).
RHUBARB_JSON = json.dumps({
    "metadata": {"soundFile": "C:\\projects\\demo\\audio\\s01_3f2a9c.wav", "duration": 1.62},
    "mouthCues": [
        {"start": 0.00, "end": 0.05, "value": "X"},
        {"start": 0.27, "end": 0.31, "value": "C"},
        {"start": 0.05, "end": 0.27, "value": "D"},
        {"start": 0.31, "end": 0.43, "value": "B"},
        {"start": 0.43, "end": 0.47, "value": "X"},
        {"start": 0.47, "end": 0.61, "value": "F"},
        {"start": 0.61, "end": 0.68, "value": "G"},
        {"start": 0.68, "end": 0.96, "value": "E"},
        {"start": 0.96, "end": 1.10, "value": "H"},
        {"start": 1.10, "end": 1.24, "value": "A"},
        {"start": 1.24, "end": 1.62, "value": "X"},
    ],
})


def silence(seconds: float) -> np.ndarray:
    return np.zeros(int(RATE * seconds))


def vowel(seconds: float, amplitude: float = 0.5) -> np.ndarray:
    """A steady 'ah': voice pitch plus resonances near 700, 1200 and 2500 Hz."""
    t = np.arange(int(RATE * seconds)) / RATE
    mix = sum(a * np.sin(2 * np.pi * f * t) for f, a in ((140, 0.5), (700, 0.5), (1260, 0.4), (2520, 0.1)))
    return amplitude * mix / 1.5


def hum(seconds: float, amplitude: float = 0.4) -> np.ndarray:
    return amplitude * np.sin(2 * np.pi * 150 * np.arange(int(RATE * seconds)) / RATE)


def hiss(seconds: float, amplitude: float = 0.2) -> np.ndarray:
    """Deterministic 's': a dense cluster of tones between 5 and 7 kHz."""
    t = np.arange(int(RATE * seconds)) / RATE
    return amplitude * sum(np.sin(2 * np.pi * f * t + f) for f in range(5000, 7000, 137)) / 6


def write_wav(path: Path, *parts: np.ndarray, channels: int = 1) -> Path:
    pcm = (np.clip(np.concatenate(parts), -1, 1) * 32767).astype("<i2")
    with wave.open(str(path), "wb") as w:
        w.setnchannels(channels)
        w.setsampwidth(2)
        w.setframerate(RATE)
        w.writeframes(np.repeat(pcm, channels).tobytes())
    return path


def share(cues: list[dict], shapes: str) -> float:
    """Fraction of the clip spent in any of `shapes`."""
    total = cues[-1]["end"] - cues[0]["start"]
    return sum(c["end"] - c["start"] for c in cues if c["value"] in shapes) / total


def assert_well_formed(cues: list[dict], duration: float) -> None:
    assert cues[0]["start"] == 0.0
    assert cues[-1]["end"] == pytest.approx(duration, abs=0.001)
    for a, b in zip(cues, cues[1:]):
        assert a["end"] == b["start"], "cues must be contiguous"
        assert a["value"] != b["value"], "neighbouring cues must differ"
    for c in cues:
        assert c["value"] in lipsync.VISEMES and len(c["value"]) == 1
        assert c["end"] - c["start"] >= lipsync.MIN_CUE_S - 1e-9 or len(cues) == 1


# --- Rhubarb plumbing -------------------------------------------------------

def test_parse_rhubarb_sorts_and_keeps_fields():
    cues = lipsync.parse_rhubarb(RHUBARB_JSON)
    assert len(cues) == 11
    assert [c["start"] for c in cues] == sorted(c["start"] for c in cues)
    assert cues[1] == {"start": 0.05, "end": 0.27, "value": "D"}
    assert "".join(c["value"] for c in cues) == "XDCBXFGEHAX"
    assert lipsync.parse_rhubarb(json.loads(RHUBARB_JSON)) == cues  # a dict works too


@pytest.mark.parametrize("bad", [
    "not json at all",
    "{}",
    '{"mouthCues": [{"start": 0, "end": 0.1}]}',
    '{"mouthCues": [{"start": 0, "end": 0.1, "value": "Q"}]}',
    '{"mouthCues": [{"start": 0, "end": 0.1, "value": "AB"}]}',
    '{"mouthCues": [{"start": 0.2, "end": 0.1, "value": "A"}]}',
    '{"mouthCues": [{"start": "soon", "end": 0.1, "value": "A"}]}',
    '{"mouthCues": 7}',
])
def test_parse_rhubarb_rejects_malformed_output(bad):
    with pytest.raises(ValueError):
        lipsync.parse_rhubarb(bad)


def test_rhubarb_command():
    cmd = lipsync.rhubarb_command(Path("tools/rhubarb/rhubarb.exe"), Path("my film/line 1.wav"), Path("out/cues.json"))
    assert cmd == [str(Path("tools/rhubarb/rhubarb.exe")), "-f", "json", "--extendedShapes", "GHX", "--quiet",
                   "-o", str(Path("out/cues.json")), str(Path("my film/line 1.wav"))]
    with_dialog = lipsync.rhubarb_command("rhubarb", "a.wav", "o.json", dialog_file="d.txt")
    assert with_dialog[-3:] == ["--dialogFile", "d.txt", "a.wav"]  # the sound file stays last
    assert all(isinstance(part, str) for part in with_dialog)


@pytest.fixture
def fake_rhubarb(monkeypatch):
    """Pretend a rhubarb binary exists; record how it is invoked."""
    seen = {"returncode": 0, "calls": 0}

    def run(cmd, **kwargs):
        seen.update(cmd=cmd, kwargs=kwargs, calls=seen["calls"] + 1)
        if "--dialogFile" in cmd:
            seen["dialog"] = Path(cmd[cmd.index("--dialogFile") + 1]).read_text(encoding="utf-8")
        if seen["returncode"] == 0:
            Path(cmd[cmd.index("-o") + 1]).write_text(RHUBARB_JSON, encoding="utf-8")
        return subprocess.CompletedProcess(cmd, seen["returncode"], "", "could not decode audio")

    monkeypatch.setattr(lipsync.config, "find_tool", lambda name: "C:/tools/rhubarb/rhubarb.exe")
    monkeypatch.setattr(lipsync.subprocess, "run", run)
    return seen


def test_generate_cues_uses_rhubarb_when_present(fake_rhubarb, tmp_path):
    wav = write_wav(tmp_path / "line.wav", vowel(0.5))
    text = 'She said "hi" & left; $(whoami)'
    result = lipsync.generate_cues(wav, text)
    assert result["engine"] == "rhubarb"
    assert result["cues"] == lipsync.parse_rhubarb(RHUBARB_JSON)
    cmd = fake_rhubarb["cmd"]
    assert cmd[0] == "C:/tools/rhubarb/rhubarb.exe" and cmd[-1] == str(wav.resolve())
    assert fake_rhubarb["dialog"] == text and text not in cmd  # the script goes in a file, not on the command line
    assert fake_rhubarb["kwargs"]["timeout"] == lipsync.RHUBARB_TIMEOUT_S
    assert not fake_rhubarb["kwargs"].get("shell")
    lipsync.generate_cues(wav)  # no text -> no dialog file
    assert "--dialogFile" not in fake_rhubarb["cmd"]


def test_generate_cues_falls_back_when_rhubarb_fails(fake_rhubarb, tmp_path):
    fake_rhubarb["returncode"] = 1
    wav = write_wav(tmp_path / "line.wav", vowel(0.5))
    result = lipsync.generate_cues(wav, "hello")
    assert fake_rhubarb["calls"] == 1 and result["engine"] == "amplitude"
    assert result["cues"] == lipsync.amplitude_cues(wav)
    with pytest.raises(RuntimeError, match="could not decode audio"):
        lipsync.generate_cues(wav, "hello", engine="rhubarb")


def test_generate_cues_without_rhubarb(monkeypatch, tmp_path):
    monkeypatch.setattr(lipsync.config, "find_tool", lambda name: None)
    wav = write_wav(tmp_path / "line.wav", vowel(0.5))
    assert lipsync.generate_cues(wav, "hello")["engine"] == "amplitude"
    assert lipsync.generate_cues(wav, engine="amplitude")["engine"] == "amplitude"
    with pytest.raises(RuntimeError, match="tools/rhubarb"):
        lipsync.generate_cues(wav, engine="rhubarb")
    with pytest.raises(ValueError, match="unknown lip-sync engine"):
        lipsync.generate_cues(wav, engine="magic")


# --- amplitude engine -------------------------------------------------------

def test_silence_is_one_rest_cue(tmp_path):
    cues = lipsync.amplitude_cues(write_wav(tmp_path / "s.wav", silence(1.234)))
    assert cues == [{"start": 0.0, "end": 1.234, "value": "X"}]


def test_empty_wav_has_no_cues(tmp_path):
    assert lipsync.amplitude_cues(write_wav(tmp_path / "e.wav", silence(0))) == []


def test_loud_vowel_opens_the_mouth(tmp_path):
    cues = lipsync.amplitude_cues(write_wav(tmp_path / "v.wav", vowel(1.0)))
    assert_well_formed(cues, 1.0)
    assert share(cues, "CD") > 0.9
    assert "D" in {c["value"] for c in cues}


def test_level_drives_openness(tmp_path):
    """Same vowel at three loudness steps, quietest first: B < C < D."""
    wav = write_wav(tmp_path / "steps.wav", vowel(0.5, 0.1), vowel(0.5, 0.3), vowel(0.5, 0.6))
    cues = lipsync.amplitude_cues(wav)
    assert_well_formed(cues, 1.5)

    def shape_at(t: float) -> str:
        return next(c["value"] for c in cues if c["start"] <= t < c["end"])

    assert [shape_at(t) for t in (0.25, 0.75, 1.25)] == ["B", "C", "D"]


def test_spectral_hint_brings_in_other_shapes(tmp_path):
    hum_cues = lipsync.amplitude_cues(write_wav(tmp_path / "m.wav", hum(0.6)))
    assert share(hum_cues, "A") > 0.9  # 'mmm': lips together although it is loud
    hiss_cues = lipsync.amplitude_cues(write_wav(tmp_path / "s.wav", hiss(0.6)))
    assert share(hiss_cues, "BG") > 0.9 and share(hiss_cues, "CD") == 0  # 'sss': teeth, not an open mouth


def test_speech_like_clip_is_well_formed_and_varied(tmp_path):
    parts = [silence(0.3), hum(0.12), vowel(0.25), hiss(0.12), vowel(0.2, 0.3), silence(0.1),
             vowel(0.3), silence(0.6), hum(0.1), vowel(0.03), silence(0.25)]
    duration = sum(len(p) for p in parts) / RATE
    wav = write_wav(tmp_path / "talk.wav", *parts)
    cues = lipsync.amplitude_cues(wav)
    assert_well_formed(cues, duration)
    assert cues[0]["value"] == "X" and cues[0]["end"] == pytest.approx(0.3, abs=0.03)  # onset on time
    assert cues[-1]["value"] == "X"
    assert len({c["value"] for c in cues}) >= 4  # not just open/closed flapping
    pause = [c for c in cues if c["start"] > 1.0 and c["value"] == "X"]
    assert pause and pause[0]["end"] - pause[0]["start"] > 0.5  # the long pause is a rest...
    short_gap = next(c for c in cues if c["start"] <= 1.04 < c["end"])
    assert short_gap["value"] != "X"  # ...the 0.1 s gap between words is not


def test_amplitude_cues_are_deterministic_and_rate_independent(tmp_path):
    parts = [silence(0.2), vowel(0.4), hiss(0.15), hum(0.2), silence(0.2)]
    wav = write_wav(tmp_path / "a.wav", *parts)
    first = lipsync.amplitude_cues(wav)
    assert first == lipsync.amplitude_cues(wav)
    stereo = lipsync.amplitude_cues(write_wav(tmp_path / "st.wav", *parts, channels=2))
    assert stereo == first


def test_non_16_bit_wav_is_refused_with_advice(tmp_path):
    path = tmp_path / "8bit.wav"
    with wave.open(str(path), "wb") as w:
        w.setnchannels(1)
        w.setsampwidth(1)
        w.setframerate(8000)
        w.writeframes(bytes(800))
    with pytest.raises(ValueError, match="16-bit"):
        lipsync.amplitude_cues(path)


def test_cues_feed_core_timing(tmp_path):
    wav = write_wav(tmp_path / "t.wav", vowel(0.4), silence(0.5), hum(0.2), vowel(0.4))
    cues = lipsync.generate_cues(wav, engine="amplitude")["cues"]
    fps, start, end = 24, 110, 110 + 48
    keys = timing.cues_to_keyframes(cues, fps, start, end)
    frames = [k["frame"] for k in keys]
    assert frames == sorted(set(frames)) and frames[0] == start and frames[-1] <= end
    assert all(k["viseme"] in lipsync.VISEMES for k in keys)
    assert keys[-1]["viseme"] == "X"
    assert any(k["viseme"] == "X" and start + 9 <= k["frame"] <= start + 12 for k in keys)  # the pause at 0.4 s
    assert keys[0]["viseme"] in "CD"
    clipped = timing.cues_to_keyframes(cues, fps, start, start + 6)  # shot ends mid-line
    assert clipped and all(start <= k["frame"] <= start + 6 for k in clipped)


@pytest.mark.skipif(not config.find_tool("ffmpeg"), reason="ffmpeg not installed")
def test_tone_voice_gets_believable_lipsync(tmp_path):
    """The no-TTS fallback voice must still drive a varied mouth."""
    voiced = tts.synthesize("Welcome to CineRig Studio. Let's make a movie!", tmp_path / "tone.wav", engine="tone")
    cues = lipsync.amplitude_cues(voiced["wav"])
    assert_well_formed(cues, voiced["duration"])
    assert len({c["value"] for c in cues}) >= 5
    assert any(c["value"] == "X" and c["end"] - c["start"] > 0.2 for c in cues)  # the pause after "Studio."
    assert 0.3 < share(cues, "CDEF") < 0.9


# --- Audio2Face hook --------------------------------------------------------

def test_find_baked_action(tmp_path):
    assert a2f_adapter.find_baked_action(tmp_path, "s03", "hero") is None
    baked = tmp_path / "a2f" / "s03_hero.blend"
    baked.parent.mkdir()
    baked.write_bytes(b"BLENDER")
    assert a2f_adapter.find_baked_action(tmp_path, "s03", "hero") == baked
    assert a2f_adapter.find_baked_action(str(tmp_path), "s03", "villain") is None
