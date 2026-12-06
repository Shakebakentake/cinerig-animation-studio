"""Frame math: shot lengths, contiguous frame ranges, mouth-cue keys, clip windows."""
import copy
import random

import pytest

from core.timing import (MIN_SHOT_S, POST_PAUSE_S, PRE_PAUSE_S, audio_start_frame, cues_to_keyframes,
                         eta_seconds, frame_count, frame_ranges, frame_to_seconds, shot_duration,
                         split_clips, still_frame)

FPS = (24, 30)
# Durations that land on or next to a half frame at 24 or 30 fps.
AWKWARD = (1.0, 1.05, 1.15, 1.0625, 1.1875, 4 / 3, 2.5, 3.8, 1.0208, 1.0167, 7.9999)


# ---- shot_duration --------------------------------------------------------------

@pytest.mark.parametrize("explicit, audio, want", [
    (4.0, None, 4.0),          # explicit
    (4.0, 0.0, 4.0),
    (None, 2.9, 3.8),          # derived from the line: pause + audio + pause
    (2.0, 2.9, 3.8),           # the line is longer than the explicit duration: the shot grows
    (3.8, 2.9, 3.8),
    (10.0, 2.9, 10.0),         # a longer explicit duration is kept
    (0.2, None, MIN_SHOT_S),   # minimum
    (None, 0.05, MIN_SHOT_S),
    (600, 700.0, 700.9),
])
def test_shot_duration(explicit, audio, want):
    assert shot_duration(explicit, audio) == pytest.approx(want, abs=1e-9)


def test_shot_duration_pauses():
    assert PRE_PAUSE_S + POST_PAUSE_S == pytest.approx(0.9)
    assert shot_duration(None, 2.0, pre=0, post=0) == 2.0
    assert shot_duration(None, 2.0, pre=1, post=1.5) == 4.5
    assert shot_duration(None, 1 / 3) == 1.2333  # rounded to 0.1 ms: stable in JSON and fingerprints


@pytest.mark.parametrize("audio", [None, 0, 0.0])
def test_shot_duration_needs_one_of_them(audio):
    with pytest.raises(ValueError, match="duration_s or dialogue audio"):
        shot_duration(None, audio)


# ---- frame ranges ---------------------------------------------------------------

@pytest.mark.parametrize("duration, fps, frames", [
    (1.0, 24, 24), (1.0, 30, 30), (4.0, 24, 96), (4.0, 30, 120), (4 / 3, 30, 40), (1 / 3, 24, 8),
    (3.8, 24, 91), (3.8, 30, 114), (0.001, 24, 1), (0.0, 30, 1), (600, 30, 18000),
])
def test_frame_count(duration, fps, frames):
    assert frame_count(duration, fps) == frames


@pytest.mark.parametrize("fps", FPS)
def test_frame_ranges_are_contiguous_and_rounded_per_shot(fps):
    rnd = random.Random(fps)
    for _ in range(300):
        durations = [rnd.choice((*AWKWARD, rnd.uniform(1, 9))) for _ in range(rnd.randint(1, 40))]
        first = rnd.choice((1, 1, 0, 101))
        ranges = frame_ranges(durations, fps, first)
        assert len(ranges) == len(durations) and ranges[0][0] == first
        for i, ((start, end), d) in enumerate(zip(ranges, durations)):
            assert isinstance(start, int) and isinstance(end, int) and end >= start
            assert abs((end - start + 1) - d * fps) <= 0.5 + 1e-9  # never more than half a frame off
            if i:
                assert start == ranges[i - 1][1] + 1  # no gap, no overlap
        assert ranges[-1][1] - first + 1 == sum(frame_count(d, fps) for d in durations)


def test_frame_ranges_basics():
    assert frame_ranges([], 24) == []
    assert frame_ranges([4.0, 4.0, 4.0], 24) == [(1, 96), (97, 192), (193, 288)]
    assert frame_ranges([4.0, 3.8, 1.0], 30) == [(1, 120), (121, 234), (235, 264)]
    assert frame_ranges([1.0, 1.0], 24, first=101) == [(101, 124), (125, 148)]


@pytest.mark.parametrize("fps, per_shot", [(24, 26), (30, 33)])
def test_no_drift_over_thousands_of_shots(fps, per_shot):
    # Frames are counted in integers, so 1.1 s shots never accumulate float error.
    ranges = frame_ranges([1.1] * 5000, fps)
    assert ranges[-1] == (4999 * per_shot + 1, 5000 * per_shot)
    assert frame_to_seconds(ranges[-1][1] + 1, fps) == 5000 * per_shot / fps


# ---- audio placement ------------------------------------------------------------

@pytest.mark.parametrize("fps, offset", [(24, 10), (30, 12)])
def test_audio_start_frame(fps, offset):
    assert audio_start_frame(1, fps) == 1 + offset
    assert audio_start_frame(97, fps) == 97 + offset
    assert audio_start_frame(50, fps, pre=0) == 50
    assert audio_start_frame(1, fps, pre=1.0) == 1 + fps


def test_frame_to_seconds():
    assert frame_to_seconds(1, 24) == 0.0
    assert frame_to_seconds(25, 24) == 1.0
    assert frame_to_seconds(31, 30) == 1.0
    assert frame_to_seconds(107, 24) == pytest.approx(106 / 24)
    assert frame_to_seconds(101, 24, first=101) == 0.0


@pytest.mark.parametrize("fps", FPS)
def test_a_line_starts_on_a_frame_and_always_fits_its_shot(fps):
    rnd = random.Random(fps + 1)
    first = 1
    for _ in range(3000):
        audio = rnd.choice((0.05, 0.1, 1 / 3, 2.9, rnd.uniform(0.05, 30)))
        (f0, f1), = frame_ranges([shot_duration(rnd.choice((None, 1.0, 2.0)), audio)], fps, first)
        start = audio_start_frame(f0, fps)
        into_shot = frame_to_seconds(start, fps, first=f0)
        assert f0 <= start <= f1
        assert abs(into_shot - PRE_PAUSE_S) <= 0.5 / fps + 1e-9
        assert into_shot * fps == pytest.approx(round(into_shot * fps))  # sound and picture agree
        # timeline position of the sound == position of that frame in the film
        assert frame_to_seconds(start, fps) == pytest.approx((f0 - 1) / fps + into_shot)
        shot_len = (f1 - f0 + 1) / fps
        assert into_shot + audio <= shot_len - POST_PAUSE_S + 1 / fps + 1e-3  # never cut off
        first = f1 + 1


# ---- still_frame ----------------------------------------------------------------

def test_still_frame_stays_inside_the_shot():
    assert still_frame(1, 96) in (48, 49)
    assert still_frame(97, 192, at=0) == 97 and still_frame(97, 192, at=1) == 192
    assert still_frame(7, 7) == 7
    rnd = random.Random(3)
    for _ in range(2000):
        start = rnd.randint(1, 10_000)
        end = start + rnd.randint(0, 900)
        for at in (0, 0.25, 0.5, 0.75, 1, rnd.random()):
            assert start <= still_frame(start, end, at) <= end


# ---- cues_to_keyframes ----------------------------------------------------------

def cue(start, end, value):
    return {"start": start, "end": end, "value": value}


def keys(*pairs):
    return [{"frame": f, "viseme": v} for f, v in pairs]


def test_cues_become_one_key_per_mouth_change():
    cues = [cue(0, 0.1, "X"), cue(0.1, 0.5, "B"), cue(0.5, 1.0, "D"), cue(1.0, 1.2, "X")]
    assert cues_to_keyframes(cues, 24, 11, 96) == keys((11, "X"), (13, "B"), (23, "D"), (35, "X"))
    assert cues_to_keyframes(cues, 30, 13, 120) == keys((13, "X"), (16, "B"), (28, "D"), (43, "X"))


def test_cues_are_sorted_by_time_and_not_modified():
    cues = [cue(0.5, 1.0, "D"), cue(1.0, 1.2, "X"), cue(0, 0.5, "B")]
    before = copy.deepcopy(cues)
    assert cues_to_keyframes(cues, 24, 1, 96) == keys((1, "B"), (13, "D"), (25, "X"))
    assert cues == before


def test_two_cues_on_one_frame_the_later_wins():
    cues = [cue(0, 0.5, "B"), cue(0.5, 0.51, "C"), cue(0.51, 1.0, "D"), cue(1.0, 1.1, "X")]
    assert cues_to_keyframes(cues, 24, 1, 96) == keys((1, "B"), (13, "D"), (25, "X"))


def test_closing_rest_shape_is_added_once():
    open_end = [cue(0, 0.5, "B"), cue(0.5, 1.0, "D")]
    assert cues_to_keyframes(open_end, 24, 1, 96) == keys((1, "B"), (13, "D"), (25, "X"))
    assert cues_to_keyframes(open_end + [cue(1.0, 1.5, "X")], 24, 1, 96) == keys((1, "B"), (13, "D"), (25, "X"))


def test_no_consecutive_duplicate_shapes():
    cues = [cue(0, 0.2, "B"), cue(0.2, 0.4, "B"), cue(0.4, 0.6, "C"), cue(0.6, 0.8, "C"), cue(0.8, 1.0, "X"),
            cue(1.0, 1.5, "X")]
    assert cues_to_keyframes(cues, 30, 1, 300) == keys((1, "B"), (13, "C"), (25, "X"))
    # a same-frame collision that turns a key into a copy of its predecessor
    cues = [cue(0, 0.5, "A"), cue(0.5, 0.51, "B"), cue(0.51, 1.0, "A"), cue(1.0, 1.1, "X")]
    assert cues_to_keyframes(cues, 24, 1, 96) == keys((1, "A"), (25, "X"))


def test_cues_are_clamped_to_the_shot():
    cues = [cue(0, 1, "B"), cue(1, 5, "D"), cue(5, 6, "E"), cue(6, 7, "X")]
    assert cues_to_keyframes(cues, 24, 11, 58) == keys((11, "B"), (35, "D"), (58, "X"))


def test_no_cues_no_keys():
    assert cues_to_keyframes([], 24, 1, 96) == []
    assert cues_to_keyframes([cue(9, 10, "D")], 24, 1, 96) == []  # everything after the shot


def test_mouth_closes_when_the_last_shape_lands_on_the_last_frame():
    # 'D' would start on frame 25 = the end of the shot; nothing may be left open
    # there, or the mouth stays open through the following shots.
    cues = [cue(0, 0.5, "B"), cue(1.0, 1.2, "D")]
    assert cues_to_keyframes(cues, 24, 1, 25) == keys((1, "B"), (25, "X"))


def test_mouth_closes_after_a_last_cue_shorter_than_a_frame():
    cues = [cue(0, 2.61, "B"), cue(2.61, 2.62, "D")]  # start and end round to the same frame
    assert cues_to_keyframes(cues, 24, 1, 200) == keys((1, "B"), (64, "D"), (65, "X"))
    assert cues_to_keyframes([cue(0, 0.01, "D")], 24, 5, 5) == keys((5, "X"))


@pytest.mark.parametrize("fps", FPS)
def test_cue_keys_properties(fps):
    rnd = random.Random(fps + 2)
    for _ in range(4000):
        start = rnd.randint(1, 500)
        end = start + rnd.randint(0, 150)
        cues, t = [], rnd.choice((0.0, 0.0, 0.3))
        for _ in range(rnd.randint(1, 14)):
            length = rnd.choice((0.01, 0.02, 0.04, 0.08, 0.2, 0.5, 2.0))
            cues.append(cue(round(t, 2), round(t + length, 2), rnd.choice("ABCDEFGHX")))
            t += length
        rnd.shuffle(cues)
        out = cues_to_keyframes(cues, fps, start, end)
        frames = [k["frame"] for k in out]
        shapes = [k["viseme"] for k in out]
        assert frames == sorted(set(frames)), "one key per frame, in order"
        assert all(start <= f <= end for f in frames)
        assert all(a != b for a, b in zip(shapes, shapes[1:]))
        assert set(shapes) <= {c["value"] for c in cues} | {"X"}
        first = start + round(min(c["start"] for c in cues) * fps)
        if first > end:
            assert out == []
        else:
            assert frames[0] == first and shapes[-1] == "X", (cues, start, end, out)


# ---- split_clips ----------------------------------------------------------------

def clip(action, duration_s=None, blend_frames=8):
    return {"action": action, "blend_frames": blend_frames, "duration_s": duration_s}


def windows(*rows):
    return [{"action": a, "frame_start": s, "frame_end": e, "blend_frames": b} for a, s, e, b in rows]


def test_single_clip_fills_the_shot():
    assert split_clips([clip("idle", blend_frames=20)], 97, 192, 24) == windows(("idle", 97, 192, 0))
    assert split_clips([clip("idle", 1.0)], 97, 192, 24) == windows(("idle", 97, 192, 0))  # stretched
    assert split_clips([clip("idle", 99.0)], 97, 192, 24) == windows(("idle", 97, 192, 0))  # cut


def test_fixed_then_free_like_the_demo():
    assert split_clips([clip("walk", 3.0), clip("idle")], 1, 96, 24) == \
        windows(("walk", 1, 72, 0), ("idle", 73, 96, 8))
    assert split_clips([clip("fight_slash", 1.5), clip("idle", blend_frames=10)], 193, 288, 24) == \
        windows(("fight_slash", 193, 228, 0), ("idle", 229, 288, 10))


def test_free_clips_share_what_the_fixed_ones_leave():
    assert split_clips([clip("walk", 1.0), clip("idle"), clip("talk")], 1, 96, 24) == \
        windows(("walk", 1, 24, 0), ("idle", 25, 60, 8), ("talk", 61, 96, 8))
    assert split_clips([clip("idle"), clip("walk", 1.0)], 1, 120, 30) == \
        windows(("idle", 1, 90, 0), ("walk", 91, 120, 8))
    # the remainder of an uneven split goes to the last clip
    assert split_clips([clip("a"), clip("b"), clip("c")], 1, 100, 24) == \
        windows(("a", 1, 33, 0), ("b", 34, 66, 8), ("c", 67, 100, 8))


def test_last_fixed_clip_runs_to_the_end_of_the_shot():
    assert split_clips([clip("a", 1.0), clip("b", 1.0)], 1, 96, 24) == windows(("a", 1, 24, 0), ("b", 25, 96, 8))


def test_clips_that_do_not_fit_are_cut_or_dropped():
    assert split_clips([clip("a", 3.0), clip("b", 3.0), clip("c")], 1, 96, 24) == \
        windows(("a", 1, 72, 0), ("b", 73, 96, 8))
    assert split_clips([clip("a", 4.0), clip("b")], 1, 96, 24) == windows(("a", 1, 96, 0))
    assert split_clips([clip("a", 4.0), clip("b", 1.0)], 1, 96, 24) == windows(("a", 1, 96, 0))


def test_free_clip_with_no_time_left_is_dropped_not_squeezed_into_one_frame():
    # walk -> 1 frame of idle -> slash would pop twice with no room to crossfade
    assert split_clips([clip("walk", 3.0), clip("idle"), clip("slash", 3.0)], 1, 96, 24) == \
        windows(("walk", 1, 72, 0), ("slash", 73, 96, 8))
    assert split_clips([clip("idle"), clip("walk", 3.0)], 1, 48, 24) == windows(("walk", 1, 48, 0))


def test_crossfade_uses_at_most_half_of_either_neighbour():
    out = split_clips([clip("a", 2.0, 30), clip("b", 0.5, 30), clip("c", None, 60)], 1, 96, 24)
    assert out == windows(("a", 1, 48, 0), ("b", 49, 60, 6), ("c", 61, 96, 6))
    assert split_clips([clip("a", 1.0), clip("b", None, 0)], 1, 96, 24)[1]["blend_frames"] == 0
    assert split_clips([clip("a"), clip("b")], 1, 2, 24) == windows(("a", 1, 1, 0), ("b", 2, 2, 0))


def test_blend_frames_default():
    assert split_clips([{"action": "a", "duration_s": 1.0}, {"action": "b"}], 1, 96, 24)[1]["blend_frames"] == 8


def test_no_clips_no_windows():
    assert split_clips([], 1, 96, 24) == []
    assert split_clips([clip("idle")], 10, 9, 24) == []  # empty frame range


@pytest.mark.parametrize("fps", FPS)
def test_clip_windows_cover_the_shot_exactly(fps):
    rnd = random.Random(fps + 3)
    for _ in range(4000):
        start = rnd.randint(1, 2000)
        end = start + rnd.randint(0, 400)
        clips = [clip(f"c{i}", rnd.choice((None, None, 0.04, 0.5, 1.0, 1.05, 2.5, 20.0, rnd.uniform(0.1, 6))),
                      rnd.choice((0, 4, 8, 30, 60))) for i in range(rnd.randint(1, 7))]
        before = copy.deepcopy(clips)
        out = split_clips(clips, start, end, fps)
        assert clips == before
        total = end - start + 1
        assert out and out[0]["frame_start"] == start and out[-1]["frame_end"] == end
        index = [int(w["action"][1:]) for w in out]
        assert index == sorted(set(index)), "clips keep their order, none is repeated"
        length = [w["frame_end"] - w["frame_start"] + 1 for w in out]
        assert sum(length) == total and min(length) >= 1
        free_lengths = set()
        for n, (w, i) in enumerate(zip(out, index)):
            asked = clips[i]
            if n:
                assert w["frame_start"] == out[n - 1]["frame_end"] + 1
                assert 0 <= w["blend_frames"] <= min(asked["blend_frames"], length[n] // 2, length[n - 1] // 2)
            else:
                assert w["blend_frames"] == 0
            if n < len(out) - 1:  # only the last window is stretched or cut
                if asked["duration_s"]:
                    assert length[n] == frame_count(asked["duration_s"], fps)
                else:
                    free_lengths.add(length[n])
        assert len(free_lengths) <= 1, "free clips get equal shares"
        fixed = sum(frame_count(c["duration_s"], fps) for c in clips if c["duration_s"])
        if fixed >= total:
            assert all(clips[i]["duration_s"] for i in index), "no room: free clips are dropped"


# ---- eta ------------------------------------------------------------------------

@pytest.mark.parametrize("done, total, elapsed, want", [
    (0, 10, 5.0, None),      # nothing measured yet
    (0, 0, 0.0, None),
    (5, 10, 10.0, 10.0),
    (1, 100, 2.0, 198.0),
    (9, 10, 90.0, 10.0),
    (10, 10, 60.0, 0.0),     # finished
    (11, 10, 60.0, 0.0),
    (3, 4, 0.0, 0.0),
])
def test_eta_seconds(done, total, elapsed, want):
    assert eta_seconds(done, total, elapsed) == want
