import importlib.util
import shutil
import subprocess
from pathlib import Path

import pysubs2
import pytest
from PIL import Image

ROOT = Path(__file__).resolve().parent.parent


def load(script):
    spec = importlib.util.spec_from_file_location(script.stem, script)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


audio = load(
    ROOT
    / "video-audio-track-sync-scenes-dynamic-speed"
    / "video_audio_track_sync_scenes_dynamic_speed.py"
)
fixed = load(
    ROOT
    / "video-audio-track-sync-scenes-fixed-speed"
    / "video_audio_track_sync_scenes_fixed_speed.py"
)
subs = load(
    ROOT
    / "video-subs-track-sync-scenes-dynamic-speed"
    / "video_subs_track_sync_scenes_dynamic_speed.py"
)


def test_audio_timecodes_map_source_samples_to_target_samples():
    source_frames = {3: {"audio_sample": 48000.7}}
    target_frames = {5: {"index": 50}}

    timecodes = audio.frame_index_to_timecodes(
        [{"main": 3, "twin": 5}],
        source_frames,
        target_frames,
        source_fps=25,
        target_fps=25,
        source_audio_samples_per_frame=48000 / 25,
    )

    # target frame 50 at 25 fps is 2 s, that is sample 96000 at 48 kHz
    assert timecodes == [[48000, 96000]]


def test_subs_timecodes_pair_source_and_target_milliseconds():
    source_frames = {0: {"pts_ms": 1000.0}}
    target_frames = {1: {"pts_ms": 1500.0}}

    timecodes = subs.frame_index_to_timecodes(
        [{"main": 0, "twin": 1}], source_frames, target_frames, 25, 25
    )

    assert timecodes == [[1000.0, 1500.0]]


PAIRS = [[0, 0], [1000, 2000], [2000, 3000]]


@pytest.mark.parametrize(
    ("ms", "expected"),
    [(0, 0), (500, 1000), (1000, 2000), (1500, 2500), (-1, None), (2500, None)],
)
def test_find_bounds_and_interpolate(ms, expected):
    assert subs.find_bounds_and_interpolate(PAIRS, ms) == expected


def test_process_subtitles_retimes_lines(tmp_path):
    source = tmp_path / "source.srt"
    output = tmp_path / "output.srt"
    original = pysubs2.SSAFile()
    original.append(pysubs2.SSAEvent(start=500, end=1500, text="Hello"))
    original.save(str(source))

    subs.process_subtitles(str(source), str(output), PAIRS)

    [line] = pysubs2.load(str(output))
    assert (line.start, line.end, line.text) == (1000, 2500, "Hello")


@pytest.mark.parametrize(
    ("imagemagick", "expected"),
    [
        ("magick", ["magick", "mogrify"]),
        ("/opt/im7/magick", ["/opt/im7/magick", "mogrify"]),
        (r"C:\ImageMagick\magick.exe", [r"C:\ImageMagick\magick.exe", "mogrify"]),
        ("mogrify", ["mogrify"]),
        ("/usr/bin/mogrify", ["/usr/bin/mogrify"]),
    ],
)
def test_mogrify_command_for_given_binary(imagemagick, expected):
    assert audio.mogrify_command(imagemagick) == expected


@pytest.mark.parametrize(
    ("found", "expected"),
    [({"magick", "mogrify"}, ["magick", "mogrify"]), ({"mogrify"}, ["mogrify"])],
)
def test_mogrify_command_prefers_magick_when_installed(found, expected, monkeypatch):
    monkeypatch.setattr(
        audio.shutil,
        "which",
        lambda name: f"/usr/bin/{name}" if name in found else None,
    )
    assert audio.mogrify_command(None) == expected


def test_trim_borders_crops_black_borders(tmp_path):
    mogrify = audio.mogrify_command(None)
    if not shutil.which(mogrify[0]):
        pytest.skip("ImageMagick not installed")
    image_path = tmp_path / "img00001.jpg"
    image = Image.new("RGB", (100, 80), "black")
    image.paste(Image.new("RGB", (60, 40), "white"), (20, 20))
    image.save(image_path, quality=100)

    audio.trim_borders(mogrify, str(image_path))

    width, height = Image.open(image_path).size
    assert abs(width - 60) <= 2
    assert abs(height - 40) <= 2


def test_write_timemap(tmp_path):
    path = tmp_path / "timecodes.txt"

    audio.write_timemap(path, [[0, 1], [48000, 96000]])

    assert path.read_text() == "0 1\n48000 96000\n"


def test_fixed_speed_frame_images_match_their_frame_info(tmp_path):
    if not shutil.which("ffmpeg") or not shutil.which("ffprobe"):
        pytest.skip("ffmpeg/ffprobe not installed")
    # 150 s at 5 fps, switching between red and green every 10 s
    video = tmp_path / "scenes.mkv"
    subprocess.run(
        [
            "ffmpeg", "-loglevel", "error", "-f", "lavfi", "-i",
            (
                "color=s=64x48:r=5:d=150,format=rgb24,"
                "geq=r='mod(floor(T/10),2)*255':g='mod(floor(T/10)+1,2)*255':b=0"
            ),
            "-c:v", "mpeg4", "-q:v", "2", str(video),
        ],
        check=True,
    )  # fmt: skip
    frames_dir = tmp_path / "frames"
    frames_dir.mkdir()

    frame_info = fixed.capture_frame_info(
        video_path=str(video),
        output_folder=str(frames_dir),
        frame_diff=30,
        video_tbn=1000,
        video_fps=5,
        video_pos_per_frame=200,
        edges_frame_search_minutes=1,
        ffmpeg_script="ffmpeg",
    )

    # scene changes every 10 s in the first and in the last minute
    assert len(frame_info) >= 10
    assert len(list(frames_dir.glob("img*.jpg"))) == len(frame_info)
    for number, info in enumerate(frame_info, start=1):
        red, green, _ = Image.open(frames_dir / f"img{number:03d}.jpg").getpixel(
            (32, 24)
        )
        is_red_scene = int(info["pts_time"] // 10) % 2 == 1
        assert (red > green) == is_red_scene, (number, info["pts_time"])
