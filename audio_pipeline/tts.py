"""Pluggable text-to-speech. Every engine ends up as the same file: PCM 16-bit
mono 48 kHz WAV with leading/trailing silence trimmed, so shot timing and
lip-sync never care which voice produced it.

Built-in engines (engine="auto" tries them in this order and moves on when one
is missing or fails):

    kokoro  local neural voice (kokoro_onnx). Needs the two model files: put
            kokoro-v1.0.onnx and voices-v1.0.bin in tools/kokoro/, or point
            CINERIG_KOKORO_MODEL / CINERIG_KOKORO_VOICES at them.
    edge    Microsoft Edge online voices (edge-tts). Free, but ONLINE: the
            dialogue text is sent to Microsoft. Pick another engine to stay offline.
    sapi    the voices built into Windows (System.Speech), fully offline.
            On macOS the same slot is "say", on Linux "espeak" (espeak-ng).
    tone    always available: wordless syllable-shaped tone bursts sized to the
            text, so timing and lip-sync still work with no TTS at all.

`voice` is the engine's own voice name (edge: "en-GB-RyanNeural", sapi:
"Microsoft Zira Desktop", kokoro: "af_heart"). None or a name the engine does
not know falls back to that engine's default voice.

Adding an engine (Qwen3-TTS, ElevenLabs, a voice clone, ...) is one call:

    from audio_pipeline import tts

    def qwen3(text: str, voice: str | None, tmp_dir: Path) -> Path:
        out = tmp_dir / "line.wav"
        wavs, rate = my_qwen3_model.generate_custom_voice(text=text, speaker=voice or "Vivian")
        soundfile.write(out, wavs[0], rate)
        return out          # any audio file ffmpeg can read; it is normalised for you

    tts.register("qwen3", qwen3, available_fn=lambda: my_qwen3_model is not None)

and then "tts_engine": "qwen3" in the project settings. synth_fn must write its
file inside tmp_dir (deleted afterwards) and raise on failure; available_fn is
an optional cheap () -> bool check (no network, no model loading).
"""
from __future__ import annotations

import asyncio
import base64
import functools
import importlib.util
import logging
import math
import os
import re
import shutil
import subprocess
import sys
import tempfile
import wave
import zlib
from array import array
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from typing import Callable

from core import config

log = logging.getLogger(__name__)

SAMPLE_RATE = 48000
SYSTEM_ENGINE = "sapi" if os.name == "nt" else "say" if sys.platform == "darwin" else "espeak"
AUTO_ORDER = ("kokoro", "edge", SYSTEM_ENGINE, "tone")
EDGE_DEFAULT_VOICE = "en-US-AriaNeural"
KOKORO_DEFAULT_VOICE = "af_heart"
# Trim silence at the head; applied again on the reversed audio for the tail.
# 20 ms is kept so a word never starts on a click.
# limit: fixed -45 dB threshold, so a recording made in a noisy room keeps its
# lead-in; derive the threshold from the clip's noise floor if that becomes a problem.
_TRIM = "silenceremove=start_periods=1:start_threshold=-45dB:start_silence=0.02"
_HINTS = {
    "kokoro": "Put kokoro-v1.0.onnx and voices-v1.0.bin in tools/kokoro/ "
              "(or set CINERIG_KOKORO_MODEL and CINERIG_KOKORO_VOICES).",
    "edge": "The edge-tts Python package is not installed.",
    "sapi": "It needs Windows with Windows PowerShell.",
    "say": "It needs macOS.",
    "espeak": "Install espeak-ng.",
}

SynthFn = Callable[[str, "str | None", Path], Path]
_ENGINES: dict[str, tuple[SynthFn, Callable[[], bool]]] = {}


def register(name: str, synth_fn: SynthFn, available_fn: Callable[[], bool] | None = None) -> None:
    """Add (or replace) a TTS engine. See the module docstring for the contract."""
    _ENGINES[name] = (synth_fn, available_fn or (lambda: True))


def _is_available(name: str) -> bool:
    try:
        return bool(_ENGINES[name][1]())
    except Exception:  # a broken availability probe means "not available", never a crash
        return False


def available_engines() -> dict[str, bool]:
    return {name: _is_available(name) for name in _ENGINES}


def wav_duration(path: str | Path) -> float:
    with wave.open(str(path), "rb") as w:
        return w.getnframes() / w.getframerate()


def _normalise(src: Path, out_wav: Path) -> None:
    """Any audio file -> trimmed 48 kHz mono 16-bit WAV. Written to a temp name
    first: the pipeline treats an existing .wav as a finished cache entry."""
    out_wav.parent.mkdir(parents=True, exist_ok=True)
    part = out_wav.with_name(out_wav.name + ".part")
    # protocol_whitelist: a crafted playlist posing as a recording must not make ffmpeg fetch URLs
    cmd = [config.require_tool("ffmpeg"), "-y", "-v", "error", "-nostdin",
           "-protocol_whitelist", "file", "-i", str(src), "-vn",
           "-af", f"{_TRIM},areverse,{_TRIM},areverse",
           "-ac", "1", "-ar", str(SAMPLE_RATE), "-c:a", "pcm_s16le", "-f", "wav", str(part)]
    try:
        r = subprocess.run(cmd, capture_output=True, text=True, errors="replace", timeout=300)
        if r.returncode != 0:
            raise RuntimeError(f"ffmpeg could not read the audio in {src.name}: {r.stderr.strip()[-300:]}")
        if wav_duration(part) < 0.05:
            raise RuntimeError(f"{src.name} contains no audible sound")
        os.replace(part, out_wav)
    finally:
        part.unlink(missing_ok=True)


def import_recording(src: str | Path, out_wav: str | Path) -> Path:
    """A user's recorded line (any format ffmpeg reads) -> the same WAV format TTS produces."""
    src, out_wav = Path(src).resolve(), Path(out_wav).resolve()
    if not src.is_file():
        raise FileNotFoundError(f"recorded audio not found: {src}")
    _normalise(src, out_wav)
    return out_wav


def synthesize(text: str, out_wav: str | Path, voice: str | None = None, engine: str = "auto") -> dict:
    """Speak `text` into out_wav -> {"wav": Path, "engine": name actually used, "duration": seconds}."""
    text = text.strip()
    if not text:
        raise ValueError("dialogue text is empty")
    out_wav = Path(out_wav).resolve()
    config.require_tool("ffmpeg")
    if engine == "auto":
        names = [n for n in AUTO_ORDER if _is_available(n)]
    elif engine not in _ENGINES:
        raise ValueError(f"unknown TTS engine '{engine}' (choose auto or one of: {', '.join(_ENGINES)})")
    elif not _is_available(engine):
        raise RuntimeError(f"TTS engine '{engine}' is not available on this computer. {_HINTS.get(engine, '')}".strip())
    else:
        names = [engine]
    errors = []
    for name in names:
        try:
            with tempfile.TemporaryDirectory(prefix="cinerig_tts_") as tmp:
                _normalise(Path(_ENGINES[name][0](text, voice, Path(tmp))), out_wav)
            return {"wav": out_wav, "engine": name, "duration": wav_duration(out_wav)}
        except Exception as e:  # any engine failure: auto moves on, a named engine reports it below
            errors.append(f"{name}: {e}")
            log.warning("TTS engine %s failed: %s", name, e)
    raise RuntimeError("Text-to-speech failed (" + "; ".join(errors) + ")")


def _write_wav(path: Path, rate: int, pcm16: bytes) -> Path:
    with wave.open(str(path), "wb") as w:
        w.setnchannels(1)
        w.setsampwidth(2)
        w.setframerate(rate)
        w.writeframes(pcm16)
    return path


def _text_file(text: str, tmp: Path) -> Path:
    """Dialogue is untrusted input: it reaches external programs as a file, never as command text."""
    path = tmp / "line.txt"
    path.write_text(text, encoding="utf-8")
    return path


# --- kokoro -----------------------------------------------------------------

def _kokoro_files() -> tuple[Path, Path] | None:
    folder = config.TOOLS / "kokoro"
    found = []
    for env, pattern in (("CINERIG_KOKORO_MODEL", "*.onnx"), ("CINERIG_KOKORO_VOICES", "voices*.bin")):
        path = os.environ.get(env) or next(iter(sorted(folder.glob(pattern))), None)
        if not path or not Path(path).is_file():
            return None
        found.append(Path(path))
    return found[0], found[1]


@functools.lru_cache(maxsize=1)
def _kokoro_model(model: str, voices: str):
    from kokoro_onnx import Kokoro
    return Kokoro(model, voices)  # a large model: loaded once per process, not once per line


def _kokoro(text: str, voice: str | None, tmp: Path) -> Path:
    import numpy as np
    model = _kokoro_model(*map(str, _kokoro_files()))
    known = model.get_voices()
    if voice not in known:
        voice = KOKORO_DEFAULT_VOICE if KOKORO_DEFAULT_VOICE in known else known[0]
    # limit: English only (voice ids starting with 'b' are British). Map the other
    # kokoro voice prefixes (j, z, e, f, h, i, p) to their espeak language when needed.
    samples, rate = model.create(text, voice=voice, lang="en-gb" if voice.startswith("b") else "en-us")
    return _write_wav(tmp / "kokoro.wav", rate, (np.clip(samples, -1, 1) * 32767).astype("<i2").tobytes())


# --- edge (online) ----------------------------------------------------------

def _edge(text: str, voice: str | None, tmp: Path) -> Path:
    import edge_tts
    from edge_tts.exceptions import NoAudioReceived
    out = tmp / "edge.mp3"
    timeout = 20 + 0.05 * len(text)  # a full 2000-character line gets two minutes

    def speak(v: str) -> None:
        async def run():
            await asyncio.wait_for(edge_tts.Communicate(text, v).save(str(out)), timeout)
        # own thread: asyncio.run() refuses to start inside a running loop (e.g. a FastAPI handler)
        with ThreadPoolExecutor(1) as pool:
            pool.submit(lambda: asyncio.run(run())).result()

    try:
        speak(voice or EDGE_DEFAULT_VOICE)
    except (ValueError, NoAudioReceived):  # how edge-tts reports a voice name it does not know
        if voice in (None, EDGE_DEFAULT_VOICE):
            raise
        speak(EDGE_DEFAULT_VOICE)
    return out


# --- system voices (offline) ------------------------------------------------

# Constant script; text, voice and output path arrive through the environment / a file.
_SAPI_SCRIPT = """
$ErrorActionPreference = 'Stop'
$ProgressPreference = 'SilentlyContinue'
try {
    Add-Type -AssemblyName System.Speech
    $s = New-Object System.Speech.Synthesis.SpeechSynthesizer
    if ($env:CINERIG_TTS_VOICE) { try { $s.SelectVoice($env:CINERIG_TTS_VOICE) } catch { } }
    $s.SetOutputToWaveFile($env:CINERIG_TTS_OUT)
    $s.Speak([IO.File]::ReadAllText($env:CINERIG_TTS_TEXT, [Text.Encoding]::UTF8))
    $s.Dispose()
} catch { [Console]::Error.WriteLine($_.Exception.Message); exit 1 }
"""


def _run(cmd: list[str], env: dict | None = None) -> subprocess.CompletedProcess:
    return subprocess.run(cmd, capture_output=True, text=True, errors="replace", timeout=180,
                          stdin=subprocess.DEVNULL, env=env)


def _sapi(text: str, voice: str | None, tmp: Path) -> Path:
    out = tmp / "sapi.wav"
    env = {**os.environ, "CINERIG_TTS_TEXT": str(_text_file(text, tmp)),
           "CINERIG_TTS_OUT": str(out), "CINERIG_TTS_VOICE": voice or ""}
    # "powershell" = Windows PowerShell 5.1; PowerShell 7 (pwsh) ships without System.Speech
    r = _run(["powershell", "-NoProfile", "-NonInteractive", "-EncodedCommand",
              base64.b64encode(_SAPI_SCRIPT.encode("utf-16-le")).decode("ascii")], env)
    if r.returncode != 0 or not out.is_file():
        raise RuntimeError(f"Windows speech failed: {r.stderr.strip()[-300:] or 'no audio written'}")
    return out


def _system_cli(exe: str, out_flag: str, ext: str) -> SynthFn:
    """macOS `say` / Linux `espeak-ng`: same flags apart from the output switch."""
    def synth(text: str, voice: str | None, tmp: Path) -> Path:
        out, txt = tmp / f"speech{ext}", _text_file(text, tmp)
        for v in ([voice] if voice else []) + [None]:  # unknown voice name -> retry with the default
            r = _run([exe, *(["-v", v] if v else []), out_flag, str(out), "-f", str(txt)])
            if r.returncode == 0 and out.is_file():
                return out
        raise RuntimeError(f"{exe} failed: {r.stderr.strip()[-300:]}")
    return synth


# --- tone (always available) ------------------------------------------------

_TONE_RATE = 16000  # pure-Python synthesis; ffmpeg upsamples to 48 kHz afterwards
# vowel -> (first resonance Hz, second resonance Hz, level of a third one at 2.5 kHz).
# The third keeps the dark vowels (o, u) from reading as a closed-mouth hum in lipsync.amplitude_cues.
_FORMANTS = {"a": (730, 1090, 0.0), "e": (530, 1840, 0.0), "i": (270, 2290, 0.0),
             "o": (570, 840, 0.055), "u": (300, 870, 0.028), "y": (270, 2290, 0.0)}


def _tone(text: str, voice: str | None, tmp: Path) -> Path:
    """One vowel-coloured burst per syllable, short gaps between words, longer
    pauses at punctuation. Deterministic: pitch comes from crc32 of the voice id
    and of each word, so a re-run gives the same file and each speaker a pitch."""
    pitch = 110 + zlib.crc32((voice or "").encode()) % 90
    pcm = array("h")

    def pause(seconds: float) -> None:
        pcm.extend([0] * int(_TONE_RATE * seconds))

    def burst(word: str, i: int, vowel: str) -> None:
        f1, f2, third = _FORMANTS[vowel]
        f0 = pitch * (0.9 + (zlib.crc32(f"{word}{i}".encode()) % 21) / 100)  # +-10 % melody
        n = int(_TONE_RATE * 0.16)
        w0, w1, w2, w3 = (2 * math.pi * f / _TONE_RATE for f in (f0, f1, f2, 2500))
        pcm.extend(int(20000 * math.sin(math.pi * k / n)
                       * (0.5 * math.sin(w0 * k) + 0.3 * math.sin(w1 * k) + 0.2 * math.sin(w2 * k)
                          + third * math.sin(w3 * k)))
                   for k in range(n))
        pause(0.02)

    tokens = re.findall(r"[^\W_]+|[.,;:!?]", text.lower())
    for token in tokens:
        if token in ".!?":
            pause(0.3)
        elif token in ",;:":
            pause(0.15)
        else:
            # one syllable per vowel group; scripts without Latin vowels get one per two characters
            groups = re.findall(r"[aeiouy]+", token) or ["e"] * max(1, len(token) // 2)
            for i, group in enumerate(groups):
                burst(token, i, group[0])
            pause(0.07)
    if not any(pcm):  # "..." and friends: still give the shot a beat of sound
        burst("", 0, "e")
    return _write_wav(tmp / "tone.wav", _TONE_RATE, pcm.tobytes())


register("kokoro", _kokoro, lambda: _kokoro_files() is not None
         and importlib.util.find_spec("kokoro_onnx") is not None)
register("edge", _edge, lambda: importlib.util.find_spec("edge_tts") is not None)
if SYSTEM_ENGINE == "sapi":
    register("sapi", _sapi, lambda: shutil.which("powershell") is not None)
elif SYSTEM_ENGINE == "say":
    register("say", _system_cli("say", "-o", ".aiff"), lambda: shutil.which("say") is not None)
else:
    register("espeak", _system_cli("espeak-ng", "-w", ".wav"), lambda: shutil.which("espeak-ng") is not None)
register("tone", _tone)
