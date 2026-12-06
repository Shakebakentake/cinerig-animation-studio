"""audio_pipeline.tts: registry, auto fallback, output format, input hardening.

Unmarked tests are hermetic or need only ffmpeg (skipped when it is missing);
the real Windows-speech and edge-tts runs are marked slow / network.
"""
import math
import os
import shutil
import struct
import wave
from pathlib import Path

import pytest

from audio_pipeline import tts
from core import config

LINE = "Welcome to CineRig Studio. Let's make a movie!"
needs_ffmpeg = pytest.mark.skipif(not config.find_tool("ffmpeg"), reason="ffmpeg not installed")


def write_tone(path: Path, seconds: float, rate: int = 22050, channels: int = 1,
               lead: float = 0.0, tail: float = 0.0, amplitude: float = 0.5) -> Path:
    """A 220 Hz tone with optional silence before and after."""
    frames = b""
    for i in range(int(rate * (lead + seconds + tail))):
        t = i / rate
        v = amplitude * math.sin(2 * math.pi * 220 * t) if lead <= t < lead + seconds else 0.0
        frames += struct.pack("<h", int(v * 32767)) * channels
    with wave.open(str(path), "wb") as w:
        w.setnchannels(channels)
        w.setsampwidth(2)
        w.setframerate(rate)
        w.writeframes(frames)
    return path


def wav_format(path: Path) -> tuple[int, int, int]:
    with wave.open(str(path), "rb") as w:
        return w.getnchannels(), w.getsampwidth(), w.getframerate()


@pytest.fixture
def fake_engines(monkeypatch):
    """An empty registry and no ffmpeg: engines 'speak' by writing a 1 s tone."""
    calls: list[tuple[str, str, str | None]] = []
    monkeypatch.setattr(tts, "_ENGINES", {})
    monkeypatch.setattr(tts, "AUTO_ORDER", ("kokoro", "edge", "sapi", "tone"))
    monkeypatch.setattr(tts.config, "require_tool", lambda name: name)
    monkeypatch.setattr(tts, "_normalise", lambda src, out: shutil.copyfile(src, out))

    def add(name: str, works: bool = True, available: bool = True) -> None:
        def synth(text, voice, tmp_dir):
            calls.append((name, text, voice))
            if not works:
                raise RuntimeError(f"{name} is down")
            return write_tone(tmp_dir / "raw.wav", 1.0)
        tts.register(name, synth, lambda: available)

    add.calls = calls
    return add


def test_wav_duration(tmp_path):
    assert tts.wav_duration(write_tone(tmp_path / "a.wav", 1.5, rate=8000)) == pytest.approx(1.5)
    assert tts.wav_duration(write_tone(tmp_path / "b.wav", 0.25, rate=48000, channels=2)) == pytest.approx(0.25)


def test_builtin_engines_are_registered():
    engines = tts.available_engines()
    assert {"kokoro", "edge", "tone", tts.SYSTEM_ENGINE} <= set(engines)
    assert engines["tone"] is True
    assert all(isinstance(v, bool) for v in engines.values())
    assert tts.AUTO_ORDER == ("kokoro", "edge", tts.SYSTEM_ENGINE, "tone")


def test_auto_takes_the_first_engine_in_order(fake_engines, tmp_path):
    for name in ("tone", "sapi", "edge", "kokoro"):  # registration order must not matter
        fake_engines(name)
    result = tts.synthesize("hi", tmp_path / "o.wav", voice="v1")
    assert result["engine"] == "kokoro"
    assert result["wav"] == (tmp_path / "o.wav").resolve() and result["wav"].is_file()
    assert result["duration"] == pytest.approx(1.0)
    assert fake_engines.calls == [("kokoro", "hi", "v1")]


def test_auto_skips_unavailable_and_moves_on_from_failures(fake_engines, tmp_path):
    fake_engines("kokoro", available=False)
    fake_engines("edge", works=False)
    fake_engines("sapi", works=False)
    fake_engines("tone")
    assert tts.synthesize("hi", tmp_path / "o.wav")["engine"] == "tone"
    assert [c[0] for c in fake_engines.calls] == ["edge", "sapi", "tone"]


def test_auto_reports_every_failure_when_nothing_works(fake_engines, tmp_path):
    fake_engines("edge", works=False)
    fake_engines("tone", works=False)
    with pytest.raises(RuntimeError, match="edge: edge is down; tone: tone is down"):
        tts.synthesize("hi", tmp_path / "o.wav")
    assert not (tmp_path / "o.wav").exists()


def test_named_engine_does_not_fall_back(fake_engines, tmp_path):
    fake_engines("edge", works=False)
    fake_engines("tone")
    with pytest.raises(RuntimeError, match="edge is down"):
        tts.synthesize("hi", tmp_path / "o.wav", engine="edge")
    assert [c[0] for c in fake_engines.calls] == ["edge"]


def test_named_engine_unavailable_or_unknown(fake_engines, tmp_path):
    fake_engines("kokoro", available=False)
    with pytest.raises(RuntimeError, match="not available.*tools/kokoro"):
        tts.synthesize("hi", tmp_path / "o.wav", engine="kokoro")
    with pytest.raises(ValueError, match="unknown TTS engine 'nope'"):
        tts.synthesize("hi", tmp_path / "o.wav", engine="nope")
    assert fake_engines.calls == []


def test_register_custom_engine(fake_engines, tmp_path):
    fake_engines("tone")
    fake_engines("qwen3")
    assert tts.available_engines() == {"tone": True, "qwen3": True}
    assert tts.synthesize("  hello  ", tmp_path / "o.wav", voice="Vivian", engine="qwen3")["engine"] == "qwen3"
    assert fake_engines.calls == [("qwen3", "hello", "Vivian")]
    assert tts.synthesize("hello", tmp_path / "p.wav")["engine"] == "tone"  # custom engines are opt-in


def test_broken_availability_probe_counts_as_unavailable(fake_engines):
    tts.register("flaky", lambda *a: None, lambda: 1 / 0)
    assert tts.available_engines() == {"flaky": False}


def test_empty_text_is_rejected(fake_engines, tmp_path):
    fake_engines("tone")
    with pytest.raises(ValueError, match="empty"):
        tts.synthesize("   ", tmp_path / "o.wav")


@needs_ffmpeg
def test_tone_engine_format_duration_and_determinism(tmp_path):
    a = tts.synthesize(LINE, tmp_path / "a.wav", engine="tone")
    assert a["engine"] == "tone"
    assert wav_format(a["wav"]) == (1, 2, 48000)
    assert a["duration"] == pytest.approx(tts.wav_duration(a["wav"]))
    assert 2.0 < a["duration"] < 6.0  # 12 syllables plus two sentence pauses
    b = tts.synthesize(LINE, tmp_path / "b.wav", engine="tone")
    assert a["wav"].read_bytes() == b["wav"].read_bytes()
    short = tts.synthesize("Hi.", tmp_path / "c.wav", engine="tone")
    assert short["duration"] < 0.5 < a["duration"]
    assert not list(tmp_path.glob("*.part"))


@needs_ffmpeg
def test_tone_voice_changes_pitch_not_timing(tmp_path):
    hero = tts.synthesize(LINE, tmp_path / "hero.wav", voice="hero", engine="tone")
    villain = tts.synthesize(LINE, tmp_path / "villain.wav", voice="villain", engine="tone")
    assert hero["duration"] == pytest.approx(villain["duration"], abs=0.02)
    assert hero["wav"].read_bytes() != villain["wav"].read_bytes()


@needs_ffmpeg
def test_tone_survives_text_with_nothing_to_say(tmp_path):
    assert tts.synthesize("...", tmp_path / "dots.wav", engine="tone")["duration"] > 0.1


@needs_ffmpeg
def test_import_recording_normalises_and_trims(tmp_path):
    src = write_tone(tmp_path / "take 1.wav", 1.0, rate=22050, channels=2, lead=0.6, tail=0.9)
    out = tts.import_recording(src, tmp_path / "out" / "line.wav")
    assert out == (tmp_path / "out" / "line.wav").resolve()
    assert wav_format(out) == (1, 2, 48000)
    assert tts.wav_duration(out) == pytest.approx(1.0, abs=0.06)  # 2.5 s in, the 1 s of sound out


@needs_ffmpeg
def test_import_recording_rejects_missing_silent_and_non_audio(tmp_path):
    with pytest.raises(FileNotFoundError):
        tts.import_recording(tmp_path / "nope.wav", tmp_path / "o.wav")
    silent = write_tone(tmp_path / "silent.wav", 1.0, amplitude=0.0)
    with pytest.raises(RuntimeError, match="no audible sound"):
        tts.import_recording(silent, tmp_path / "o.wav")
    junk = tmp_path / "junk.wav"
    junk.write_text("this is not audio")
    with pytest.raises(RuntimeError, match="could not read"):
        tts.import_recording(junk, tmp_path / "o.wav")
    assert not (tmp_path / "o.wav").exists() and not list(tmp_path.glob("*.part"))


@needs_ffmpeg
def test_kokoro_adapter_with_a_stand_in_model(tmp_path, monkeypatch):
    """The real model files are not shipped; this checks the adapter's own logic."""
    np = pytest.importorskip("numpy")
    asked = []

    class Model:
        def get_voices(self):
            return ["af_heart", "bm_george"]

        def create(self, text, voice, lang):
            asked.append((voice, lang))
            t = np.arange(24000) / 24000
            return (0.5 * np.sin(2 * np.pi * 200 * t)).astype(np.float32), 24000

    monkeypatch.setattr(tts, "_kokoro_files", lambda: (Path("model.onnx"), Path("voices.bin")))
    monkeypatch.setattr(tts, "_kokoro_model", lambda model, voices: Model())
    result = tts.synthesize("hello", tmp_path / "k.wav", voice="en-US-AriaNeural", engine="kokoro")
    tts.synthesize("hello", tmp_path / "k2.wav", voice="bm_george", engine="kokoro")
    assert asked == [("af_heart", "en-us"), ("bm_george", "en-gb")]  # unknown voice -> the default
    assert result["engine"] == "kokoro" and wav_format(result["wav"]) == (1, 2, 48000)
    assert result["duration"] == pytest.approx(1.0, abs=0.06)


def test_kokoro_needs_both_model_files(tmp_path, monkeypatch):
    monkeypatch.setattr(tts.config, "TOOLS", tmp_path)
    monkeypatch.delenv("CINERIG_KOKORO_MODEL", raising=False)
    monkeypatch.delenv("CINERIG_KOKORO_VOICES", raising=False)
    assert tts._kokoro_files() is None
    (tmp_path / "kokoro").mkdir()
    (tmp_path / "kokoro" / "kokoro-v1.0.onnx").write_bytes(b"x")
    assert tts._kokoro_files() is None
    voices = tmp_path / "elsewhere.bin"
    voices.write_bytes(b"x")
    monkeypatch.setenv("CINERIG_KOKORO_VOICES", str(voices))
    assert tts._kokoro_files() == (tmp_path / "kokoro" / "kokoro-v1.0.onnx", voices)


@pytest.mark.slow
@pytest.mark.skipif(os.name != "nt", reason="Windows speech")
@needs_ffmpeg
def test_sapi_speaks_and_never_executes_the_text(tmp_path):
    marker = tmp_path / "pwned.txt"
    hostile = f"Hi\"; $(Set-Content -Path '{marker}' -Value x); `whoami` & echo x > \"{marker}\" #"
    result = tts.synthesize(hostile, tmp_path / "s.wav", voice="No Such Voice", engine="sapi")
    assert result["engine"] == "sapi" and wav_format(result["wav"]) == (1, 2, 48000)
    assert result["duration"] > 1.0
    assert not marker.exists()


@pytest.mark.slow
@pytest.mark.network
@needs_ffmpeg
def test_edge_speaks_and_falls_back_to_its_default_voice(tmp_path):
    result = tts.synthesize("Hello there.", tmp_path / "e.wav", voice="Microsoft Zira Desktop", engine="edge")
    assert result["engine"] == "edge" and wav_format(result["wav"]) == (1, 2, 48000)
    assert 0.4 < result["duration"] < 3.0
