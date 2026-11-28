import os
import shutil
import subprocess

import pytest

from common.utils import (
    command_line,
    delete_frame_cache_files,
    ffprobe_path,
    format_time,
    get_audio_bitrate,
    get_audio_channels,
    get_audio_ext,
    get_audio_hz,
    get_duration,
    get_fps,
    get_tbn,
    output_audio_format,
    run_cli,
)


@pytest.fixture(scope="module")
def video(tmp_path_factory):
    if not shutil.which("ffmpeg") or not shutil.which("ffprobe"):
        pytest.skip("ffmpeg/ffprobe not installed")
    path = tmp_path_factory.mktemp("media") / "clip.mkv"
    subprocess.run(
        [
            "ffmpeg", "-loglevel", "error",
            "-f", "lavfi", "-i", "testsrc=size=64x48:rate=25:duration=2",
            "-f", "lavfi", "-i", "sine=sample_rate=48000:duration=2",
            "-c:v", "mpeg4", "-c:a", "flac", str(path),
        ],
        check=True,
    )  # fmt: skip
    return path


def test_probes_video_and_audio_streams(video):
    assert get_fps(video) == 25.0
    assert get_tbn(video) == 1000
    assert get_duration(video) == pytest.approx(2.0, abs=0.1)
    assert get_audio_hz(video) == 48000
    assert get_audio_ext(video) == "flac"


def test_delete_frame_cache_files_removes_frames_and_time_files(tmp_path):
    for name in [
        "img00001.jpg",
        "img002.jpg",
        "time.txt",
        "start_time.txt",
        "end_time.txt",
        "keep.jpg",
        "notes.txt",
    ]:
        (tmp_path / name).touch()

    delete_frame_cache_files(tmp_path)

    assert sorted(p.name for p in tmp_path.iterdir()) == ["keep.jpg", "notes.txt"]


@pytest.mark.parametrize(
    ("seconds", "expected"),
    [(0, "00:00:00"), (59.9, "00:00:59"), (61, "00:01:01"), (3725.5, "01:02:05")],
)
def test_format_time(seconds, expected):
    assert format_time(seconds) == expected


def test_get_fps_keeps_ntsc_rates_exact(tmp_path):
    if not shutil.which("ffmpeg") or not shutil.which("ffprobe"):
        pytest.skip("ffmpeg/ffprobe not installed")
    path = tmp_path / "ntsc.mkv"
    subprocess.run(
        [
            "ffmpeg", "-loglevel", "error",
            "-f", "lavfi", "-i", "testsrc=size=64x48:rate=24000/1001:duration=1",
            "-c:v", "mpeg4", str(path),
        ],
        check=True,
    )  # fmt: skip

    assert get_fps(path) == 24000 / 1001


def test_command_line_quotes_arguments_for_the_shell():
    command = command_line(["ffmpeg", "-i", "it's a $file.mkv", "out.wav"])

    if os.name == "nt":
        assert command == 'ffmpeg -i "it\'s a $file.mkv" out.wav'
    else:
        assert command == "ffmpeg -i 'it'\"'\"'s a $file.mkv' out.wav"


@pytest.mark.parametrize(
    ("ffmpeg", "expected"),
    [
        ("ffmpeg", "ffprobe"),
        ("/opt/ffmpeg/bin/ffmpeg", "/opt/ffmpeg/bin/ffprobe"),
        ("/opt/bin/ffmpeg.exe", "/opt/bin/ffprobe.exe"),
        ("/opt/bin/ffmpeg-7", "/opt/bin/ffprobe-7"),
        ("/opt/bin/avconv", "ffprobe"),
    ],
)
def test_ffprobe_path(ffmpeg, expected):
    assert ffprobe_path(ffmpeg) == expected


def test_get_tbn_with_a_time_base_that_is_not_one_over_n(tmp_path):
    if not shutil.which("ffmpeg") or not shutil.which("ffprobe"):
        pytest.skip("ffmpeg/ffprobe not installed")
    path = tmp_path / "ntsc.avi"
    subprocess.run(
        [
            "ffmpeg", "-loglevel", "error",
            "-f", "lavfi", "-i", "testsrc=size=64x48:rate=24000/1001:duration=1",
            "-c:v", "mpeg4", str(path),
        ],
        check=True,
    )  # fmt: skip

    # AVI uses a time base of 1001/24000 s
    assert get_tbn(path) == 24000 / 1001


def test_run_cli_reports_failed_commands():
    def main():
        subprocess.run(["ffprobe", "-v", "error", "missing file.mkv"], check=True)

    with pytest.raises(SystemExit) as exit:
        run_cli(main)

    assert str(exit.value.code).startswith("Command failed with exit code 1: ffprobe")


def test_run_cli_reports_missing_programs():
    def main():
        subprocess.run(["/nonexistent/ffmpeg"], check=True)

    with pytest.raises(SystemExit) as exit:
        run_cli(main)

    assert exit.value.code == "Not found: /nonexistent/ffmpeg"


@pytest.mark.parametrize(
    ("container", "codec_args"),
    [
        ("webm", ["-c:a", "libopus", "-b:a", "96k", "-vbr", "off"]),
        ("mp4", ["-c:a", "aac", "-b:a", "96k"]),
    ],
)
def test_get_audio_bitrate_with_and_without_a_stored_rate(
    tmp_path, container, codec_args
):
    if not shutil.which("ffmpeg") or not shutil.which("ffprobe"):
        pytest.skip("ffmpeg/ffprobe not installed")
    path = tmp_path / f"clip.{container}"
    subprocess.run(
        [
            "ffmpeg", "-loglevel", "error",
            "-f", "lavfi", "-i", "anoisesrc=d=10:r=48000:a=0.3:s=1",
            "-ac", "2", *codec_args, str(path),
        ],
        check=True,
    )  # fmt: skip

    assert get_audio_channels(path) == 2
    assert get_audio_bitrate(path) == pytest.approx(96000, rel=0.15)


@pytest.mark.parametrize(
    ("source", "expected"),
    [
        # lossy: Opus at 1.25 times the rate, rounded up to 8 kb/s
        (("opus", 100000, 2, 48000), ("opus", ["-c:a", "libopus", "-b:a", "128k"])),
        # 44.1 kHz is not an Opus rate
        (
            ("aac", 96000, 2, 44100),
            ("opus", ["-c:a", "libopus", "-b:a", "120k", "-ar", "48000"]),
        ),
        # mono keeps one channel and its own range
        (("mp3", 320000, 1, 48000), ("opus", ["-c:a", "libopus", "-b:a", "256k"])),
        (("aac", 8000, 1, 48000), ("opus", ["-c:a", "libopus", "-b:a", "16k"])),
        # unknown rate: transparent Opus
        (("vorbis", None, 2, 48000), ("opus", ["-c:a", "libopus", "-b:a", "256k"])),
        # lossless stays lossless
        (("pcm_s16le", 1536000, 2, 44100), ("flac", ["-c:a", "flac"])),
        (("flac", 900000, 2, 48000), ("flac", ["-c:a", "flac"])),
    ],
)
def test_output_audio_format_follows_the_source(source, expected):
    assert output_audio_format(*source)[:2] == expected


def test_output_audio_format_can_be_forced():
    assert output_audio_format("opus", 100000, 2, 48000, forced_codec="flac")[:2] == (
        "flac",
        ["-c:a", "flac"],
    )
    assert output_audio_format("flac", None, 2, 48000, forced_kbps=192)[:2] == (
        "opus",
        ["-c:a", "libopus", "-b:a", "192k"],
    )
    assert output_audio_format("aac", 96000, 2, 48000, forced_kbps=900)[1][-1] == "512k"
