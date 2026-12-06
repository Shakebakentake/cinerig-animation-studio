"""Shot timing math: seconds -> frame ranges, dialogue cushions, clip windows.

Frames are 1-based and inclusive, shots are contiguous: shot N+1 starts on the
frame after shot N ends. Pure functions, stdlib only (imported by tests and the
plan builder, never by Blender).
"""
from __future__ import annotations

PRE_PAUSE_S = 0.4  # breathing room before a line starts
POST_PAUSE_S = 0.5  # ...and after it ends
MIN_SHOT_S = 1.0


def shot_duration(explicit: float | None, audio_s: float | None = None,
                  pre: float = PRE_PAUSE_S, post: float = POST_PAUSE_S) -> float:
    """Length of a shot in seconds. Dialogue is never cut off: a shot grows to
    fit its line plus the pauses, even when an explicit duration is shorter."""
    if explicit is None and not audio_s:
        raise ValueError("a shot needs duration_s or dialogue audio")
    need = pre + audio_s + post if audio_s else 0.0
    return round(max(explicit or 0.0, need, MIN_SHOT_S), 4)


def frame_count(duration_s: float, fps: int) -> int:
    return max(1, round(duration_s * fps))


def frame_ranges(durations: list[float], fps: int, first: int = 1) -> list[tuple[int, int]]:
    out, f = [], first
    for d in durations:
        n = frame_count(d, fps)
        out.append((f, f + n - 1))
        f += n
    return out


def audio_start_frame(shot_start: int, fps: int, pre: float = PRE_PAUSE_S) -> int:
    return shot_start + round(pre * fps)


def frame_to_seconds(frame: int, fps: int, first: int = 1) -> float:
    """Timeline position of the *start* of a frame (frame 1 -> 0.0 s)."""
    return (frame - first) / fps


def still_frame(start: int, end: int, at: float = 0.5) -> int:
    return start + round((end - start) * at)


def cues_to_keyframes(cues: list[dict], fps: int, start_frame: int, end_frame: int) -> list[dict]:
    """Rhubarb mouth cues [{start, end, value}] (seconds from the start of the
    audio) -> [{frame, viseme}], one entry per mouth-shape change, clamped to the
    shot and always closing on the rest shape 'X'."""
    keys: list[dict] = []
    for c in sorted(cues, key=lambda c: c["start"]):
        f = start_frame + round(c["start"] * fps)
        if f > end_frame:
            break
        if keys and keys[-1]["frame"] == f:
            keys[-1]["viseme"] = c["value"]  # two cues on one frame: the later wins
        else:
            keys.append({"frame": f, "viseme": c["value"]})
    if keys and keys[-1]["viseme"] != "X":
        last = keys[-1]  # give the last shape at least one frame, then close
        f_end = min(end_frame, max(last["frame"] + 1, start_frame + round(max(c["end"] for c in cues) * fps)))
        if f_end > last["frame"]:
            keys.append({"frame": f_end, "viseme": "X"})
        else:  # no frame left in the shot: an open mouth would be held through the next shots
            last["viseme"] = "X"
    return [k for i, k in enumerate(keys) if i == 0 or k["viseme"] != keys[i - 1]["viseme"]]


def split_clips(clips: list[dict], start_frame: int, end_frame: int, fps: int) -> list[dict]:
    """Lay an NLA clip sequence [{action, blend_frames, duration_s?}] over a shot.

    Clips with a duration get it; the rest share what is left equally; the last
    clip always runs to the end of the shot. Clips that no longer fit are dropped.
    Returns contiguous windows [{action, frame_start, frame_end, blend_frames}].
    """
    total = end_frame - start_frame + 1
    fixed = [frame_count(c["duration_s"], fps) if c.get("duration_s") else None for c in clips]
    free = [i for i, n in enumerate(fixed) if n is None]
    left = total - sum(n for n in fixed if n)
    # nothing left for the free clips: drop them rather than flash each for one frame
    share = max(1, left // len(free)) if free and left > 0 else 0
    out, f = [], start_frame
    for i, c in enumerate(clips):
        if f > end_frame:
            break
        n = fixed[i] or share
        if not n:
            continue
        last = min(end_frame, f + n - 1)
        out.append({"action": c["action"], "frame_start": f, "frame_end": last,
                    "blend_frames": int(c.get("blend_frames", 8))})
        f = last + 1
    if not out:  # no clips (or an empty frame range)
        return []
    out[-1]["frame_end"] = end_frame
    for i, w in enumerate(out):  # a crossfade can use at most half of either neighbour
        length = w["frame_end"] - w["frame_start"] + 1
        prev = out[i - 1]["frame_end"] - out[i - 1]["frame_start"] + 1 if i else 0
        w["blend_frames"] = 0 if i == 0 else max(0, min(w["blend_frames"], length // 2, prev // 2))
    return out


def eta_seconds(done: int, total: int, elapsed_s: float) -> float | None:
    if done <= 0 or total <= done:
        return 0.0 if total and done >= total else None
    return elapsed_s / done * (total - done)
