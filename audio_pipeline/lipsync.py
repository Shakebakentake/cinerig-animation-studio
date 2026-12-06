"""Dialogue WAV -> mouth cues [{"start": s, "end": s, "value": "A".."H" | "X"}]
(seconds from the start of the audio, Rhubarb's mouth-shape letters).

Primary engine: the Rhubarb Lip Sync command-line tool (drop it in
tools/rhubarb/ or set CINERIG_RHUBARB). When it is missing or fails, the
built-in amplitude engine takes over: it cannot recognise phonemes, but it
follows loudness and a rough "what kind of sound is this" hint, which reads as
speech on a stylised character.
"""
from __future__ import annotations

import json
import logging
import math
import subprocess
import tempfile
import wave
from collections import Counter
from pathlib import Path

import numpy as np

from core import config
from core.rig_map import VISEMES

log = logging.getLogger(__name__)

RHUBARB_TIMEOUT_S = 600
MIN_CUE_S = 0.07
_HOP_S, _WIN_S = 0.01, 0.025
_SILENCE = 0.05  # level (relative to the clip's loud frames) below which the mouth rests
_SHORT_PAUSE_S = 0.15  # a pause shorter than this keeps the lips together (A) instead of resting (X)


def rhubarb_command(exe: str | Path, wav: str | Path, out_json: str | Path,
                    dialog_file: str | Path | None = None) -> list[str]:
    # limit: Rhubarb's default recogniser is English-only; add "-r phonetic"
    # here once the storyboard carries a language field.
    cmd = [str(exe), "-f", "json", "--extendedShapes", "GHX", "--quiet", "-o", str(out_json)]
    if dialog_file:
        cmd += ["--dialogFile", str(dialog_file)]
    return cmd + [str(wav)]


def parse_rhubarb(data: str | dict) -> list[dict]:
    """Rhubarb's JSON export -> validated cues sorted by start time. ValueError when malformed."""
    if isinstance(data, str):
        data = json.loads(data)
    cues = []
    try:
        for c in data["mouthCues"]:
            cue = {"start": float(c["start"]), "end": float(c["end"]), "value": c["value"]}
            if cue["value"] not in set(VISEMES) or not 0 <= cue["start"] < cue["end"]:
                raise ValueError(f"invalid mouth cue {c}")
            cues.append(cue)
    except (KeyError, TypeError) as e:
        raise ValueError(f"not a Rhubarb JSON export ({e!r})") from e
    return sorted(cues, key=lambda c: c["start"])


def _run_rhubarb(exe: str, wav: Path, text: str | None) -> list[dict]:
    with tempfile.TemporaryDirectory(prefix="cinerig_lip_") as tmp:
        out, dialog = Path(tmp) / "cues.json", None
        if text and text.strip():  # the script helps recognition; it travels as a file, never as an argument
            dialog = Path(tmp) / "dialog.txt"
            dialog.write_text(text, encoding="utf-8")
        r = subprocess.run(rhubarb_command(exe, wav, out, dialog), capture_output=True, text=True,
                           errors="replace", timeout=RHUBARB_TIMEOUT_S, stdin=subprocess.DEVNULL)
        if r.returncode != 0 or not out.is_file():
            raise RuntimeError(f"rhubarb exited with code {r.returncode}: {r.stderr.strip()[-300:]}")
        return parse_rhubarb(out.read_text(encoding="utf-8"))


def generate_cues(wav: str | Path, text: str | None = None, engine: str = "auto") -> dict:
    """-> {"engine": "rhubarb" | "amplitude", "cues": [...]}. engine="auto" prefers
    Rhubarb and falls back silently; engine="rhubarb" raises instead of falling back."""
    if engine not in ("auto", "rhubarb", "amplitude"):
        raise ValueError(f"unknown lip-sync engine '{engine}' (choose auto, rhubarb or amplitude)")
    wav = Path(wav).resolve()
    if engine != "amplitude":
        exe = config.find_tool("rhubarb")
        try:
            if not exe:
                raise RuntimeError("Rhubarb Lip Sync was not found. Unzip it into tools/rhubarb/ "
                                   "or set the CINERIG_RHUBARB environment variable to its executable.")
            return {"engine": "rhubarb", "cues": _run_rhubarb(exe, wav, text)}
        except (RuntimeError, ValueError, OSError, subprocess.SubprocessError) as e:
            if engine == "rhubarb":
                raise
            if exe:
                log.warning("Rhubarb failed (%s); using amplitude lip-sync instead", e)
    return {"engine": "amplitude", "cues": amplitude_cues(wav)}


def _read_mono(wav: str | Path) -> tuple[np.ndarray, int, float]:
    """-> (samples in -1..1 at roughly 16 kHz, that sample rate, true duration in seconds)."""
    with wave.open(str(wav), "rb") as w:
        if w.getsampwidth() != 2:
            raise ValueError(f"{Path(wav).name}: expected a 16-bit PCM WAV (convert it with tts.import_recording)")
        rate, channels, n = w.getframerate(), w.getnchannels(), w.getnframes()
        x = np.frombuffer(w.readframes(n), dtype="<i2").astype(np.float32) / 32768
    x = x[: len(x) // channels * channels].reshape(-1, channels).mean(axis=1)
    k = max(1, rate // 16000)  # speech cues live below 8 kHz: average k samples into one
    return x[: len(x) // k * k].reshape(-1, k).mean(axis=1), rate // k, n / rate


def _classify(level: float, mid: float, high: float) -> str:
    """One 10 ms frame -> mouth shape. level: loudness 0..1 relative to the clip;
    mid / high: share of the frame's (treble-boosted) energy in 1-3.5 kHz / above
    3.5 kHz. Thresholds were tuned on per-frame feature dumps of edge-tts and
    Windows SAPI voices (male and female) and the tone engine; they are a
    heuristic, not validated against phoneme-labelled speech."""
    if level < _SILENCE:
        return "X"
    if high > 0.6:  # hiss: loud = S/SH/T (teeth together), faint = F/V/TH (teeth on lip)
        return "B" if level >= 0.12 else "G"
    if mid < 0.05:  # a hum with nothing above 1 kHz: M, N, W - lips together
        return "A"
    if mid < 0.15:  # dark vowel: OO, OH - puckered
        return "F"
    if mid < 0.30 and level >= 0.35:  # half-dark: AW, ER, UH - slightly rounded
        return "E"
    return "B" if level < 0.35 else "C" if level < 0.8 else "D"  # bright vowel: louder = wider


def amplitude_cues(wav: str | Path) -> list[dict]:
    """Mouth cues from the sound alone: contiguous, covering [0, duration], no cue
    shorter than MIN_CUE_S (unless the clip itself is), same input -> same output."""
    # limit: the whole clip is framed in memory (~1 MB per second of audio);
    # process in blocks if recordings much longer than a shot ever show up.
    x, rate, duration = _read_mono(wav)
    if duration <= 0:
        return []
    hop, win = round(rate * _HOP_S), round(rate * _WIN_S)
    n = max(1, math.ceil(len(x) / hop))
    lead = (win - hop) // 2  # centre each analysis window on its 10 ms slot
    padded = np.concatenate([np.zeros(lead, np.float32), x, np.zeros(n * hop + win - len(x), np.float32)])
    frames = np.lib.stride_tricks.sliding_window_view(padded, win)[::hop][:n]
    rms = np.sqrt((frames ** 2).mean(axis=1))
    if rms.max() < 1e-4:  # digital silence
        return [{"start": 0.0, "end": round(duration, 3), "value": "X"}]
    level = np.minimum(rms / np.percentile(rms[rms > 0.1 * rms.max()], 90), 1.0)
    freq = np.fft.rfftfreq(win, 1 / rate)
    power = np.abs(np.fft.rfft(frames * np.hanning(win).astype(np.float32), axis=1)) ** 2
    # Voices carry most of their energy in the pitch, and how much varies from voice to
    # voice. Weighting by a first-difference filter (+6 dB/octave) evens that out.
    power *= 2 - 2 * np.cos(2 * np.pi * freq / rate)
    total = power[:, freq >= 80].sum(axis=1) + 1e-12
    mid = power[:, (freq >= 1000) & (freq < 3500)].sum(axis=1) / total
    high = power[:, freq >= 3500].sum(axis=1) / total

    hop_s = hop / rate
    shapes = [_classify(*f) for f in zip(level.tolist(), mid.tolist(), high.tolist())]
    # Walk the clip in chunks of at least the minimum cue length: each chunk takes its
    # most common shape and runs on for as long as that shape continues. Raw 10 ms
    # labels flicker through in-between shapes; this keeps the plateaus.
    min_frames = math.ceil(MIN_CUE_S / hop_s - 1e-6)
    runs, i = [], 0
    while i < n:
        j = min(i + min_frames, n)
        shape = Counter(shapes[i:j]).most_common(1)[0][0]  # ties: the earliest shape wins
        while j < n and shapes[j] == shape:
            j += 1
        if runs and (runs[-1][0] == shape or j - i < min_frames):  # same shape again / too-short tail
            runs[-1][1] += j - i
        else:
            runs.append([shape, j - i])
        i = j
    for i in range(1, len(runs) - 1):
        if runs[i][0] == "X" and runs[i][1] * hop_s < _SHORT_PAUSE_S:
            runs[i][0] = "A"

    cues, frame = [], 0
    for shape, count in runs:
        if cues and cues[-1]["value"] == shape:
            cues[-1]["end"] = round((frame + count) * hop_s, 3)
        else:
            cues.append({"start": round(frame * hop_s, 3), "end": round((frame + count) * hop_s, 3), "value": shape})
        frame += count
    if len(cues) > 1 and duration - cues[-1]["start"] < MIN_CUE_S:  # the clip ends inside the last 10 ms slot
        cues.pop()
    cues[-1]["end"] = round(duration, 3)
    return cues
