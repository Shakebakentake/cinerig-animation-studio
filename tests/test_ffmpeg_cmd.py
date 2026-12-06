"""audio_pipeline.master: FFmpeg command construction, SRT writing, and one real
end-to-end run (slow) inside a folder whose name has spaces and a percent sign."""
import os
import subprocess

import pytest

from audio_pipeline import master
from core import config


def make_spec(tmp, **over):
    spec = {
        "shots": [{"dir": str(tmp / "frames" / "s1"), "pattern": "frame_%06d.png",
                   "start_number": 1, "frames": 12}],
        "fps": 24, "width": 1280, "height": 720, "dialogue": [], "music": None, "music_volume": 0.25,
        "duck": True, "room_tone": False, "subtitles": None, "duration_s": 0.5,
        "out": str(tmp / "film.mp4"), "crf": 23, "preset": "veryfast",
    }
    return {**spec, **over}


def opt(cmd, flag):
    return cmd[cmd.index(flag) + 1]


def inputs(cmd):
    return [cmd[i + 1] for i, a in enumerate(cmd) if a == "-i"]


def graph(cmd):
    return opt(cmd, "-filter_complex")


def lines_of(tmp):
    return [{"wav": str(tmp / "a.wav"), "offset_s": 0.4}, {"wav": str(tmp / "b.wav"), "offset_s": 2.125}]


def test_dialogue_only(tmp_path):
    cmd = master.build_ffmpeg_cmd(make_spec(tmp_path, dialogue=lines_of(tmp_path)))
    g = graph(cmd)
    assert inputs(cmd) == [str(tmp_path / "frames" / "s1" / "frame_%06d.png"),
                           str(tmp_path / "a.wav"), str(tmp_path / "b.wav")]
    assert "[1:a]" in g and "adelay=400:all=1[d0]" in g
    assert "[2:a]" in g and "adelay=2125:all=1[d1]" in g
    assert "[sil][d0][d1]amix=inputs=3:duration=first:normalize=0[dlg]" in g
    assert "sidechaincompress" not in g and "anoisesrc" not in g
    assert "-stream_loop" not in cmd
    assert "alimiter" in g


def test_music_is_looped_and_ducked_by_the_dialogue_bus(tmp_path):
    music = str(tmp_path / "bed.mp3")
    cmd = master.build_ffmpeg_cmd(make_spec(tmp_path, dialogue=lines_of(tmp_path), music=music))
    g = graph(cmd)
    assert inputs(cmd)[-1] == music
    assert cmd[cmd.index(music) - 3:cmd.index(music)] == ["-stream_loop", "-1", "-i"]
    assert "[3:a]" in g and "volume=0.25" in g
    assert "[dlg]asplit[say][key]" in g and "[bed][key]sidechaincompress=" in g
    assert "[say][ducked]amix=inputs=2:duration=first" in g


def test_no_ducking_when_disabled_or_nobody_speaks(tmp_path):
    music = str(tmp_path / "bed.mp3")
    off = graph(master.build_ffmpeg_cmd(make_spec(tmp_path, dialogue=lines_of(tmp_path), music=music, duck=False)))
    silent = graph(master.build_ffmpeg_cmd(make_spec(tmp_path, music=music)))
    for g in (off, silent):
        assert "sidechaincompress" not in g
        assert "[dlg][bed]amix=inputs=2:duration=first" in g


def test_audio_stream_exists_without_any_source(tmp_path):
    cmd = master.build_ffmpeg_cmd(make_spec(tmp_path))
    g = graph(cmd)
    assert len(inputs(cmd)) == 1  # frames only
    assert "anullsrc=r=48000:cl=stereo:d=0.500000[sil]" in g
    assert "[sil]amix=inputs=1:duration=first:normalize=0[dlg]" in g
    assert "anoisesrc" not in g
    assert [cmd[i + 1] for i, a in enumerate(cmd) if a == "-map"] == ["[v]", "[a]"]

    tone = graph(master.build_ffmpeg_cmd(make_spec(tmp_path, room_tone=True)))
    assert "anoisesrc=" in tone and ":seed=1:" in tone and "[dlg][tone]amix=inputs=2" in tone


def test_subtitles_are_referenced_by_bare_name(tmp_path):
    assert "subtitles=" not in graph(master.build_ffmpeg_cmd(make_spec(tmp_path)))

    folder = tmp_path / "my film: take 2"  # never touched on disk; build_ffmpeg_cmd is pure
    g = graph(master.build_ffmpeg_cmd(make_spec(tmp_path, subtitles=str(folder / "subtitles.srt"))))
    assert "subtitles=filename=subtitles.srt:force_style='" in g
    assert "my film" not in g and str(tmp_path) not in g
    assert "FontSize=36," in g and "Outline=" in g  # 5% of 720


def test_subtitle_file_name_is_escaped_for_the_filter_graph():
    assert master._filter_arg("it's [v2], ok;.srt") == r"it\\\'s \[v2\]\, ok\;.srt"


def test_multiple_shots_keep_order_and_start_numbers(tmp_path):
    shots = [{"dir": str(tmp_path / "frames" / sid), "pattern": "frame_%06d.png",
              "start_number": start, "frames": n} for sid, start, n in (("a", 1, 12), ("b", 13, 27), ("c", 40, 5))]
    cmd = master.build_ffmpeg_cmd(make_spec(tmp_path, shots=shots, dialogue=lines_of(tmp_path)[:1]))
    g = graph(cmd)
    for i, sh in enumerate(shots):
        pattern = str(tmp_path / "frames" / "abc"[i] / "frame_%06d.png")
        at = cmd.index(pattern)
        assert cmd[at - 5:at] == ["-framerate", "24", "-start_number", str(sh["start_number"]), "-i"]
        assert f"[{i}:v]trim=end_frame={sh['frames']},setpts=PTS-STARTPTS[v{i}]" in g
    assert [os.path.basename(os.path.dirname(p)) for p in inputs(cmd)[:3]] == ["a", "b", "c"]
    assert "[v0][v1][v2]concat=n=3:v=1:a=0," in g
    assert "[3:a]" in g  # the wav comes after the three image inputs


def test_percent_in_folder_name_is_not_a_frame_pattern(tmp_path):
    shots = [{"dir": str(tmp_path / "100% final"), "pattern": "frame_%06d.png", "start_number": 1, "frames": 12}]
    assert inputs(master.build_ffmpeg_cmd(make_spec(tmp_path, shots=shots)))[0].endswith(
        os.path.join("100%% final", "frame_%06d.png"))


@pytest.mark.parametrize("w, h, size, side, bottom", [(1920, 1080, 54, 312, 65), (1080, 1920, 54, 65, 230)])
def test_subtitle_size_and_margins_follow_the_frame(tmp_path, w, h, size, side, bottom):
    g = graph(master.build_ffmpeg_cmd(make_spec(tmp_path, width=w, height=h, subtitles=str(tmp_path / "s.srt"))))
    assert f"scale={w}:{h}:" in g
    for part in (f"PlayResX={w},PlayResY={h},", f"FontSize={size},", f"MarginL={side},MarginR={side},",
                 f"MarginV={bottom}'"):
        assert part in g


def test_output_settings(tmp_path):
    cmd = master.build_ffmpeg_cmd(make_spec(tmp_path, width=1281, height=721, crf=17, preset="slow"), ffmpeg="ff")
    assert cmd[0] == "ff" and cmd[-1] == str(tmp_path / "film.mp4")
    assert "scale=1280:720:out_color_matrix=bt709:out_range=tv" in graph(cmd)  # even dimensions
    expected = {"-c:v": "libx264", "-preset": "slow", "-crf": "17", "-pix_fmt": "yuv420p", "-r": "24",
                "-fps_mode": "cfr", "-colorspace": "bt709", "-color_primaries": "bt709", "-color_trc": "bt709",
                "-c:a": "aac", "-ar": "48000", "-ac": "2", "-t": "0.500000", "-movflags": "+faststart",
                "-progress": "pipe:1"}
    assert {flag: opt(cmd, flag) for flag in expected} == expected


def test_write_srt(tmp_path):
    path = master.write_srt([
        {"start_s": 3661.5, "end_s": 3663.0, "text": "Later."},
        {"start_s": 0.4, "end_s": 2.0, "text": " First line\n\nsecond line "},
        {"start_s": 1.75, "end_s": 3.0, "text": "Overlaps the first."},
        {"start_s": 5.0, "end_s": 6.0, "text": "  "},
    ], tmp_path / "sub titles.srt")
    assert path == tmp_path / "sub titles.srt"
    assert path.read_bytes().decode("utf-8") == (
        "1\n00:00:00,400 --> 00:00:01,750\nFirst line\nsecond line\n\n"  # end clamped to the next cue
        "2\n00:00:01,750 --> 00:00:03,000\nOverlaps the first.\n\n"
        "3\n01:01:01,500 --> 01:01:03,000\nLater.\n")


def test_missing_frames_are_reported_before_ffmpeg_runs(tmp_path):
    spec = make_spec(tmp_path)
    frames = tmp_path / "frames" / "s1"
    frames.mkdir(parents=True)
    for n in (1, 2, 3, 5, 6, 7, 8, 9, 10, 12):
        (frames / f"frame_{n:06d}.png").touch()
    with pytest.raises(FileNotFoundError) as err:
        master.master(spec)
    assert "2 of 12" in str(err.value) and "frame_000004.png" in str(err.value)
    assert not (tmp_path / "film.mp4").exists()


def brightest(video, at_s):
    """Peak luma (0-255) of the frame at a time."""
    cmd = [config.find_tool("ffmpeg"), "-v", "error", "-ss", str(at_s), "-i", str(video), "-frames:v", "1",
           "-vf", "format=gray", "-f", "rawvideo", "-"]
    return max(subprocess.run(cmd, capture_output=True, check=True).stdout)


@pytest.mark.slow
def test_master_end_to_end_in_a_folder_with_spaces(tmp_path):
    ffmpeg = config.find_tool("ffmpeg")
    if not ffmpeg or not config.find_tool("ffprobe"):
        pytest.skip("ffmpeg / ffprobe not installed")
    work = tmp_path / "my film 100% (take 2)"

    def synth(source, *args):
        subprocess.run([ffmpeg, "-v", "error", "-y", "-f", "lavfi", "-i", source, *map(str, args)], check=True)

    shots = []
    for sid, colour, start in (("s1", "black", 1), ("s2", "navy", 13)):
        folder = work / "frames" / sid
        folder.mkdir(parents=True)
        synth(f"color=c={colour}:s=640x360:r=24", "-frames:v", 12, "-start_number", start,
              os.path.join(str(folder).replace("%", "%%"), "frame_%06d.png"))
        shots.append({"dir": str(folder), "pattern": "frame_%06d.png", "start_number": start, "frames": 12})
    synth("sine=f=300:d=0.3", "-ar", 24000, work / "line one.wav")
    synth("sine=f=400:d=0.3", work / "line two.wav")
    synth("sine=f=3000:d=0.4", work / "music bed.wav")  # shorter than the film: has to loop
    srt = master.write_srt([{"start_s": 0.1, "end_s": 0.45, "text": "Hello there."}], work / "sub titles.srt")

    spec = make_spec(
        work, shots=shots, width=640, height=360, duration_s=1.0, subtitles=str(srt), room_tone=True,
        music=str(work / "music bed.wav"),
        dialogue=[{"wav": str(work / "line one.wav"), "offset_s": 0.1},
                  {"wav": str(work / "line two.wav"), "offset_s": 0.6}])
    seen = []
    out = master.master(spec, on_progress=seen.append)

    assert out == work / "film.mp4" and out.is_file()
    assert not list(work.glob("*.part"))
    assert seen and seen[-1] == 24
    info = master.probe(out)
    assert abs(info["duration"] - 1.0) <= 1 / 24
    assert info["video"] == {"codec": "h264", "width": 640, "height": 360, "fps": 24.0, "frames": 24}
    assert info["audio"] == {"codec": "aac", "sample_rate": 48000, "channels": 2}
    # white subtitle text on the black shot while the cue is up, and only then
    assert brightest(out, 0.25) > 200
    assert brightest(out, 0.0) < 60

    # a failed re-master reports FFmpeg's reason and leaves the finished film alone
    film = out.read_bytes()
    with pytest.raises(RuntimeError, match="gone.wav"):
        master.master({**spec, "dialogue": [{"wav": str(work / "gone.wav"), "offset_s": 0.0}]})
    assert out.read_bytes() == film and not list(work.glob("*.part"))
