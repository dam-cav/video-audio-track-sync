import importlib.util
import shutil
import subprocess
from pathlib import Path

import numpy as np
import pysubs2
import pytest
from PIL import Image

from common.utils import (
    get_audio_channels,
    get_audio_ext,
    get_audio_hz,
    get_audio_start,
    get_duration,
    get_tbn,
    output_audio_format,
)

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
    target_frames = {5: {"pts_s": 2.0417}}

    timecodes = audio.frame_index_to_timecodes(
        [{"main": 3, "twin": 5}], source_frames, target_frames, source_audio_hz=48000
    )

    # 2.0417 s at 48 kHz, not snapped to a source frame
    assert timecodes == [[48000, 98002]]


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
    [
        (0, 0),
        (500, 1000),
        (1000, 2000),
        (1500, 2500),
        (2000, 3000),
        (-100, -200),
        (2500, 3500),
    ],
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


@pytest.mark.parametrize("duration", [150, 40])
def test_fixed_speed_frame_images_match_their_frame_info(tmp_path, duration):
    if not shutil.which("ffmpeg") or not shutil.which("ffprobe"):
        pytest.skip("ffmpeg/ffprobe not installed")
    # 5 fps, switching between red and green every 10 s
    video = tmp_path / "scenes.mkv"
    subprocess.run(
        [
            "ffmpeg", "-loglevel", "error", "-f", "lavfi", "-i",
            (
                f"color=s=64x48:r=5:d={duration},format=rgb24,"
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
        ffprobe="ffprobe",
    )

    # scene changes every 10 s in the first and in the last minute
    assert len(frame_info) >= 6
    assert all(0 < info["pts_time"] < duration for info in frame_info)
    assert len(list(frames_dir.glob("img*.jpg"))) == len(frame_info)
    for number, info in enumerate(frame_info, start=1):
        red, green, _ = Image.open(frames_dir / f"img{number:03d}.jpg").getpixel(
            (32, 24)
        )
        is_red_scene = int(info["pts_time"] // 10) % 2 == 1
        assert (red > green) == is_red_scene, (number, info["pts_time"])


def test_audio_extract_command_writes_float_wav():
    assert audio.audio_extract_command("ffmpeg", "in.mkv") == [
        "ffmpeg", "-i", "in.mkv", "-map", "0:a:0", "-vn", "-af", "aresample=async=1",
        "-c:a", "pcm_f32le", "-rf64", "auto", "in.mkv.wav",
    ]  # fmt: skip


@pytest.mark.parametrize("command", ["extract", "sync"])
def test_audio_commands_fill_holes_in_the_timestamps(tmp_path, command):
    if not shutil.which("ffmpeg") or not shutil.which("ffprobe"):
        pytest.skip("ffmpeg/ffprobe not installed")
    # 3 s of tone with the packets from 1 s to 1.5 s lost: the timestamps jump
    video = tmp_path / "hole.mkv"
    subprocess.run(
        [
            "ffmpeg", "-loglevel", "error",
            "-f", "lavfi", "-i", "sine=sample_rate=8000:duration=3",
            "-af", "aselect='not(between(t,1,1.5))'", "-c:a", "pcm_s16le", str(video),
        ],
        check=True,
    )  # fmt: skip

    if command == "extract":
        args = audio.audio_extract_command("ffmpeg", str(video))
        subprocess.run(["ffmpeg", "-loglevel", "error", *args[1:]], check=True)
        assert get_duration(f"{video}.wav") == pytest.approx(3, abs=0.01)
    else:
        args = audio.sync_audio_command("ffmpeg", str(video))
        samples = np.frombuffer(
            subprocess.run(args, capture_output=True, check=True).stdout, np.float32
        )
        assert len(samples) == pytest.approx(3 * audio.SYNC_RATE, abs=80)
        # the hole is silence and the tone after it stays at its time
        hole = samples[int(1.1 * audio.SYNC_RATE) : int(1.4 * audio.SYNC_RATE)]
        assert np.abs(hole).max() < 1e-3


@pytest.mark.parametrize(
    "audio_args",
    [
        ["-ar", "48000", "-c:a", "flac"],
        ["-ar", "48000", "-c:a", "flac", "-filter:a:0", "pan=5.1(side)|c0=c0"],
        ["-ar", "44100", "-c:a", "libvorbis"],
    ],
)
def test_audio_extract_command_takes_the_first_track(tmp_path, audio_args):
    if not shutil.which("ffmpeg") or not shutil.which("ffprobe"):
        pytest.skip("ffmpeg/ffprobe not installed")
    # a 2 s first track and a 1 s stereo second one: ffmpeg alone picks the second
    video = tmp_path / "two tracks.mkv"
    subprocess.run(
        [
            "ffmpeg", "-loglevel", "error",
            "-f", "lavfi", "-i", "testsrc=size=64x48:rate=25:duration=2",
            "-f", "lavfi", "-i", "sine=duration=2",
            "-f", "lavfi", "-i", "sine=duration=1",
            "-map", "0", "-map", "1", "-map", "2", "-ac:a:1", "2",
            "-c:v", "mpeg4", *audio_args, str(video),
        ],
        check=True,
    )  # fmt: skip

    command = audio.audio_extract_command("ffmpeg", str(video))
    subprocess.run(["ffmpeg", "-loglevel", "error", *command[1:]], check=True)

    output = f"{video}.wav"
    assert get_audio_ext(output) == "pcm_f32le"
    assert get_duration(output) == pytest.approx(2, abs=0.01)


def test_add_start_timecode_cuts_the_source_start():
    timecodes, pad = audio.add_start_timecode([[150, 100], [300, 260]])

    assert pad == 0
    assert timecodes == [[50, 1], [150, 100], [300, 260]]


def test_add_start_timecode_pads_the_source_when_the_target_starts_earlier():
    timecodes, pad = audio.add_start_timecode([[100, 150], [300, 360]])

    assert pad == 50
    assert timecodes == [[0, 1], [150, 150], [350, 360]]


def test_audio_extract_command_padding_adds_silence(tmp_path):
    if not shutil.which("ffmpeg") or not shutil.which("ffprobe"):
        pytest.skip("ffmpeg/ffprobe not installed")
    video = tmp_path / "clip.mkv"
    subprocess.run(
        [
            "ffmpeg", "-loglevel", "error",
            "-f", "lavfi", "-i", "sine=sample_rate=44100:duration=1",
            "-ac", "2", "-c:a", "pcm_s16le", str(video),
        ],
        check=True,
    )  # fmt: skip

    command = audio.audio_extract_command("ffmpeg", str(video), 22050)
    subprocess.run(["ffmpeg", "-loglevel", "error", *command[1:]], check=True)

    assert "adelay=delays=22050S:all=1" in command[command.index("-af") + 1]
    # 22050 samples at 44.1 kHz are 0.5 s
    assert get_duration(f"{video}.wav") == pytest.approx(1.5, abs=0.001)


def test_process_subtitles_drops_lines_before_the_target_start(tmp_path):
    source = tmp_path / "source.srt"
    output = tmp_path / "output.srt"
    original = pysubs2.SSAFile()
    original.append(pysubs2.SSAEvent(start=0, end=400, text="Cut off"))
    original.append(pysubs2.SSAEvent(start=800, end=1500, text="Clamped"))
    original.append(pysubs2.SSAEvent(start=3000, end=3500, text="After"))
    original.save(str(source))

    # the target starts 1 s into the source
    subs.process_subtitles(str(source), str(output), [[1000, 0], [2000, 1000]])

    assert [
        (line.start, line.end, line.text) for line in pysubs2.load(str(output))
    ] == [
        (0, 500, "Clamped"),
        (2000, 2500, "After"),
    ]


# the whole file may start later than 0 too (MPEG-PS captures): ffmpeg moves every
# stream back by the start of the first one, so only the difference counts
@pytest.mark.parametrize("file_start", [0, 0.3])
def test_audio_samples_count_from_the_start_of_the_audio_track(tmp_path, file_start):
    if not shutil.which("ffmpeg") or not shutil.which("ffprobe"):
        pytest.skip("ffmpeg/ffprobe not installed")
    # red for 1 s then green, with the audio starting 0.5 s after the video
    video = tmp_path / "late audio.mkv"
    subprocess.run(
        [
            "ffmpeg", "-loglevel", "error",
            "-f", "lavfi", "-i",
            "color=s=64x48:r=25:d=2,format=rgb24,geq=r='lt(T,1)*255':g='gte(T,1)*255':b=0",
            "-itsoffset", "0.5", "-f", "lavfi", "-i", "sine=sample_rate=48000:duration=2",
            "-map", "0", "-map", "1", "-c:v", "mpeg4", "-q:v", "2", "-c:a", "flac",
            "-output_ts_offset", str(file_start), str(video),
        ],
        check=True,
    )  # fmt: skip
    frames_dir = tmp_path / "frames"
    frames_dir.mkdir()
    audio_start = get_audio_start(video)

    [scene] = audio.capture_frame_info(
        video_path=str(video),
        output_folder=str(frames_dir),
        mogrify=None,
        frame_diff=30,
        video_tbn=get_tbn(video),
        video_fps=25,
        video_pos_per_frame=get_tbn(video) / 25,
        audio_hz=48000,
        audio_start=audio_start,
        ffmpeg_script="ffmpeg",
    )

    assert audio_start == 0.5
    assert scene["pts_time"] == 1.0
    # 1 s into the video is 0.5 s into the audio track
    assert scene["audio_sample"] == 24000


def near_mono_stereo(path):
    """20 s of stereo where the right channel is the left one plus faint noise."""
    subprocess.run(
        [
            "ffmpeg", "-loglevel", "error",
            "-f", "lavfi", "-i", "sine=f=220:d=20,volume=0.3",
            "-f", "lavfi", "-i", "anoisesrc=d=20:c=pink:a=0.05:r=48000:s=1",
            "-f", "lavfi", "-i", "anoisesrc=d=20:c=white:a=0.003:r=48000:s=2",
            "-filter_complex",
            (
                "[0:a][1:a]amix=inputs=2,asplit[l][m];"
                "[m][2:a]amix=inputs=2:normalize=0[r];"
                "[l][r]join=inputs=2:channel_layout=stereo"
            ),
            "-ar", "48000", str(path),
        ],
        check=True,
    )  # fmt: skip


def channel_correlation(path):
    import numpy as np

    raw = subprocess.check_output(
        ["ffmpeg", "-loglevel", "error", "-i", str(path), "-f", "f32le", "-"]
    )
    samples = np.frombuffer(raw, np.float32).reshape(-1, 2)
    return np.corrcoef(samples[:, 0], samples[:, 1])[0, 1]


def test_rubberband_command_keeps_stereo_channels_together(tmp_path):
    if not shutil.which("ffmpeg") or not shutil.which("rubberband"):
        pytest.skip("ffmpeg/rubberband not installed")
    source = tmp_path / "source.wav"
    output = tmp_path / "output.wav"
    timemap = tmp_path / "timemap.txt"
    near_mono_stereo(source)
    audio.write_timemap(
        timemap, [[0, 0], [240000, 200000], [480000, 520000], [959999, 959999]]
    )

    command = audio.rubberband_command(
        "rubberband", str(timemap), 1, str(source), str(output)
    )
    subprocess.run(command, check=True, capture_output=True)

    # stretching each channel on its own drops this to about 0.86
    assert channel_correlation(source) > 0.99
    assert channel_correlation(output) > 0.97


def test_stretch_filter_keeps_stereo_channels_together(tmp_path):
    if not shutil.which("ffmpeg"):
        pytest.skip("ffmpeg not installed")
    source = tmp_path / "source.wav"
    output = tmp_path / "output.wav"
    near_mono_stereo(source)

    subprocess.run(
        [
            "ffmpeg", "-loglevel", "error", "-i", str(source),
            "-af", fixed.stretch_filter(1.1), str(output),
        ],
        check=True,
    )  # fmt: skip

    # stretching each channel on its own drops this to about 0.98
    assert channel_correlation(output) > 0.995


def test_split_missing_scenes_keeps_the_previous_speed_and_marks_the_rest():
    parts, missing, repeated = audio.split_missing_scenes(
        [[0, 0], [100, 125], [200, 1000], [300, 1125], [400, 3000]]
    )

    # 100 -> 200 needs 8.75x: the source keeps 1.25x until 250, and plays again at
    # 1.25x to end on 1000: 875-1000; 250-875 is missing. Same for 300 -> 400.
    assert parts == [
        [[0, 0], [100, 125], [200, 250]],
        [[100, 875], [200, 1000], [300, 1125], [400, 1250]],
        [[300, 2875], [400, 3000]],
    ]
    assert missing == [(250, 875), (1250, 2875)]
    assert repeated == [(125, 1000), (1125, 3000)]


def test_split_missing_scenes_with_a_short_source_part():
    parts, missing, _ = audio.split_missing_scenes([[0, 0], [100, 100], [101, 900]])

    assert parts == [[[0, 0], [100, 100], [101, 101]], [[100, 899], [101, 900]]]
    assert missing == [(101, 899)]


def test_split_missing_scenes_plays_once_when_the_gap_is_short():
    # 100 of source, 160 of target: the second play would start 60 after the first
    parts, missing, repeated = audio.split_missing_scenes(
        [[0, 0], [100, 100], [200, 260]]
    )

    assert parts == [[[0, 0], [100, 100], [200, 200]], [[200, 260]]]
    assert missing == [(200, 260)]
    assert repeated == []


def test_split_missing_scenes_splits_a_short_gap_at_the_source_cut():
    # too short to repeat; the source cuts at 150: 100-150 follows the first pair,
    # 150-200 ends on the next one
    parts, missing, repeated = audio.split_missing_scenes(
        [[0, 0], [100, 100], [200, 260]], {200: 150}
    )

    assert parts == [[[0, 0], [100, 100], [150, 150]], [[150, 210], [200, 260]]]
    assert missing == [(150, 210)]
    assert repeated == []


def test_split_missing_scenes_ignores_a_cut_outside_the_segment():
    parts, missing, _ = audio.split_missing_scenes(
        [[0, 0], [100, 100], [200, 260]], {200: 50}
    )

    assert parts == [[[0, 0], [100, 100], [200, 200]], [[200, 260]]]
    assert missing == [(200, 260)]


def block_hash(block):
    import imagehash

    return imagehash.hex_to_hash(f"{0xFF << (8 * block):016x}")


def cut_case(sampled_blocks, target_end=14):
    """Pairs at 0 -> 0 s and 10 -> 10 s, then 20 -> 20 s and 26 -> 20 + target_end s
    around a gap; target scene changes after 20 s: shots 0, 1, 2 just after the
    pair, 3-6 up to the next one. The source frames in between, one a second,
    show the given shots."""
    hashes = [block_hash(7), block_hash(7), block_hash(0), block_hash(6)]
    source = [
        {"scene_frame_index": i, "pts_s": t, "audio_sample": t * 1000, "hash": h}
        for i, (t, h) in enumerate(zip([0, 10, 20, 26], hashes))
    ]
    times = [0, 2, 6, 8, 10, 12, 14]
    target = [
        {"scene_frame_index": 0, "pts_s": 0, "hash": block_hash(7)},
        {"scene_frame_index": 1, "pts_s": 10, "hash": block_hash(7)},
    ] + [
        {
            "scene_frame_index": 2 + i,
            "pts_s": 20 + t * target_end / 14,
            "hash": block_hash(i),
        }
        for i, t in enumerate(times)
    ]
    twins = [
        {"main": 0, "twin": 0},
        {"main": 1, "twin": 1},
        {"main": 2, "twin": 2},
        {"main": 3, "twin": 8},
    ]
    frames = [
        (20 + i, 20000 + 1000 * i, block_hash(b)) for i, b in enumerate(sampled_blocks)
    ]
    return audio.source_cuts(twins, source, target, lambda start, end: frames)


def test_source_cuts_finds_where_the_source_cuts():
    assert cut_case([0, 0, 1, 1, 5, 5, 6]) == {26000: 24000}


def test_source_cuts_without_frames_of_the_scene_after_the_gap():
    assert cut_case([0, 0, 1, 1, 1, 1, 1]) == {}


def test_source_cuts_takes_the_last_run_after_the_gap():
    # a frame like the scene after the gap, then the scene before it again
    assert cut_case([0, 5, 1, 1, 7, 5, 6]) == {26000: 25000}


def test_source_cuts_is_not_moved_by_a_stray_frame():
    # cut at 22; the frame at 25 looks like the scene before the gap
    assert cut_case([0, 0, 4, 4, 5, 1, 6]) == {26000: 22000}


def test_source_cuts_without_a_cut_most_frames_agree_with():
    # one frame like the scene after the gap among frames of the scene before it
    assert cut_case([0, 0, 4, 1, 1, 1, 2]) == {}


def test_source_cuts_leaves_long_gaps_to_the_repeat():
    assert cut_case([0, 0, 1, 1, 5, 5, 6], target_end=42) == {}


def test_sample_frames_hashes_frames_at_their_audio_samples(tmp_path):
    if not shutil.which("ffmpeg"):
        pytest.skip("ffmpeg not installed")
    video = tmp_path / "video.mp4"
    subprocess.run(
        [
            "ffmpeg", "-loglevel", "error", "-f", "lavfi", "-i",
            "testsrc=d=4:r=25:s=160x120", str(video),
        ],
        check=True,
    )  # fmt: skip

    frames = audio.sample_frames(
        "ffmpeg", str(video), 1, 3, str(tmp_path / "cut"), None, "dhash8", 0.5, 48000
    )

    # 2 s at 5 frames a second, from 1 s of video = 0.5 s into the audio
    assert [seconds for seconds, _, _ in frames] == pytest.approx(
        [1 + 0.2 * i for i in range(10)]
    )
    assert [sample for _, sample, _ in frames] == [24000 + 9600 * i for i in range(10)]
    assert not (tmp_path / "cut").exists()


def test_split_missing_scenes_finds_a_gap_just_above_the_typical_speed():
    # 1.3x between pairs that are otherwise at 1x: 30 of target are missing
    _, missing, _ = audio.split_missing_scenes(
        [[0, 0], [100, 100], [200, 200], [300, 330], [400, 430]]
    )

    assert missing == [(300, 330)]


def test_split_missing_scenes_follows_a_source_faster_overall():
    # every segment at 1.04x, one at 1.15x: a speed change, not a missing scene
    _, missing, _ = audio.split_missing_scenes(
        [[0, 0], [100, 104], [200, 208], [300, 323], [400, 427]]
    )

    assert missing == []


def test_split_missing_scenes_ignores_gaps_shorter_than_the_minimum():
    _, missing, _ = audio.split_missing_scenes(
        [[0, 0], [100, 100], [200, 200], [300, 330], [400, 430]], min_gap=40
    )

    assert missing == []


def test_split_missing_scenes_without_missing_scenes_gives_one_part():
    parts, missing, _ = audio.split_missing_scenes([[0, 1], [100, 110], [200, 220]])

    assert parts == [[[0, 1], [100, 110], [200, 220]]]
    assert missing == []


def test_plan_parts_sets_where_each_part_goes():
    parts = [
        [[0, 0], [100, 125], [200, 250]],
        [[200, 1000], [300, 1125], [400, 1250]],
        [[400, 3000]],
    ]

    # the end of each part is set by the ratio, the last one ends at 3125
    assert audio.plan_parts(parts, 500, 3125) == [
        (0, 200, 0, 1.25, [[0, 0], [100, 125]]),
        (200, 400, 1000, 1.25, [[0, 0], [100, 125]]),
        (400, 500, 3000, 1.25, [[0, 0]]),
    ]


def test_parts_stretch_the_source_exactly_around_a_missing_scene(tmp_path):
    import numpy as np

    if not shutil.which("ffmpeg") or not shutil.which("rubberband"):
        pytest.skip("ffmpeg/rubberband not installed")
    rate = 48000
    source = tmp_path / "source.wav"
    # a sweep: its frequency tells which second of the source is playing
    subprocess.run(
        [
            "ffmpeg", "-loglevel", "error", "-f", "lavfi",
            "-i", f"aevalsrc='0.5*sin(2*PI*(200*t+90*t*t))':s={rate}:d=10",
            "-c:a", "pcm_f32le", str(source),
        ],
        check=True,
    )  # fmt: skip
    # 1.1x until 5 s of the source, then 2.5 s of the target are missing from it,
    # then 1x: the source part before the gap must end at 5.5 s, not be stretched
    # over the gap, and play again to end at 7.5 s
    timecodes = [
        [0, 0], [120000, 132000], [200000, 220000], [240000, 360000], [360000, 480000],
    ]  # fmt: skip
    parts, missing, _ = audio.split_missing_scenes(timecodes)
    assert missing == [(264000, 316000)]
    plans = audio.plan_parts(
        parts, 10 * rate, audio.stretched_length(timecodes, 10 * rate)
    )

    paths, starts = [], []
    for number, (start, end, target_start, ratio, timemap) in enumerate(plans):
        sliced, timemap_path = tmp_path / f"{number}.wav", tmp_path / f"{number}.txt"
        stretched = tmp_path / f"{number}.stretched.wav"
        audio.write_timemap(timemap_path, timemap)
        for command in (
            audio.slice_command("ffmpeg", str(source), start, end, str(sliced)),
            audio.rubberband_command(
                "rubberband", str(timemap_path), ratio, str(sliced), str(stretched)
            ),
        ):
            subprocess.run(command, check=True, capture_output=True)
        paths.append(str(stretched))
        starts.append(target_start)
    output = tmp_path / "output.wav"
    subprocess.run(
        audio.join_command("ffmpeg", paths, starts, str(output)),
        check=True,
        capture_output=True,
    )

    raw = subprocess.check_output(
        [
            "ffmpeg",
            "-loglevel",
            "error",
            "-i",
            str(output),
            "-ac",
            "1",
            "-f",
            "f32le",
            "-",
        ]
    )
    samples = np.frombuffer(raw, np.float32)

    def source_second(output_second):
        # 2048 samples centred on output_second
        window = samples[int(output_second * rate) - 1024 :][:2048] * np.hanning(2048)
        spectrum = np.abs(np.fft.rfft(window, 1 << 16))
        return (np.argmax(spectrum) * rate / (1 << 16) - 200) / 180

    played = [source_second(t) for t in (2, 4, 5.3, 7, 8, 11)]
    expected = [2 / 1.1, 4 / 1.1, 5.3 / 1.1, 5 - 0.5 / 1.1, 5.5, 8.5]
    assert played == pytest.approx(expected, abs=0.03)
    assert len(samples) == pytest.approx(12.5 * rate, abs=0.01 * rate)


def test_join_command_puts_each_file_at_its_start(tmp_path):
    import numpy as np

    if not shutil.which("ffmpeg"):
        pytest.skip("ffmpeg not installed")
    beep = tmp_path / "beep.wav"
    subprocess.run(
        [
            "ffmpeg", "-loglevel", "error", "-f", "lavfi",
            "-i", "sine=f=1000:d=0.2:r=48000", "-c:a", "pcm_f32le", str(beep),
        ],
        check=True,
    )  # fmt: skip
    output = tmp_path / "output.wav"

    subprocess.run(
        audio.join_command("ffmpeg", [str(beep)] * 2, [24000, 96000], str(output)),
        check=True,
        capture_output=True,
    )

    raw = subprocess.check_output(
        ["ffmpeg", "-loglevel", "error", "-i", str(output), "-f", "f32le", "-"]
    )
    loud = np.abs(np.frombuffer(raw, np.float32)) > 0.1
    rises = np.flatnonzero(loud[1:] & ~loud[:-1]) / 48000
    starts = [t for i, t in enumerate(rises) if i == 0 or t - rises[i - 1] > 0.1]
    assert starts == pytest.approx([0.5, 2.0], abs=0.002)


def fill_missing_scenes(tmp_path, fill, gain_db=0):
    """Run finish_command on 6 s of mono 440 Hz at 44.1 kHz, with 2-4 s
    missing, against a stereo 48 kHz target at 1000 Hz. Returns the output samples
    and the probed output file."""
    import numpy as np

    if not shutil.which("ffmpeg"):
        pytest.skip("ffmpeg not installed")
    stretched = tmp_path / "stretched.wav"
    target = tmp_path / "target.mkv"
    output = tmp_path / "output.wav"
    subprocess.run(
        [
            "ffmpeg", "-loglevel", "error",
            "-f", "lavfi", "-i", "sine=f=440:d=6:r=44100", str(stretched),
        ],
        check=True,
    )  # fmt: skip
    subprocess.run(
        [
            "ffmpeg", "-loglevel", "error",
            "-f", "lavfi", "-i", "testsrc=size=64x48:rate=25:duration=6",
            "-f", "lavfi", "-i", "sine=f=1000:d=6:r=48000",
            "-ac", "2", "-c:v", "mpeg4", "-c:a", "flac", str(target),
        ],
        check=True,
    )  # fmt: skip

    command = audio.finish_command(
        "ffmpeg", str(stretched), str(target), str(output), 44100, 6 * 44100,
        missing=[(88200, 176400)], fill=fill, gain_db=gain_db,
    )  # fmt: skip
    subprocess.run(command, check=True, capture_output=True)

    raw = subprocess.check_output(
        ["ffmpeg", "-loglevel", "error", "-i", str(output), "-f", "f32le", "-"]
    )
    return np.frombuffer(raw, np.float32), output


def window(samples, start_s, end_s, hz=44100):
    return samples[int(start_s * hz) : int(end_s * hz)]


def dominant_hz(samples, hz=44100):
    import numpy as np

    spectrum = np.abs(np.fft.rfft(samples))
    return np.fft.rfftfreq(len(samples), 1 / hz)[np.argmax(spectrum)]


def rms(samples):
    import numpy as np

    return float(np.sqrt(np.mean(samples**2)))


def test_finish_command_silences_the_missing_scenes(tmp_path):
    samples, output = fill_missing_scenes(tmp_path, "silence")

    assert get_duration(output) == pytest.approx(6, abs=0.05)
    assert rms(window(samples, 2.1, 3.9)) < 1e-4
    assert rms(window(samples, 0.5, 1.9)) == pytest.approx(0.125 / 2**0.5, rel=0.05)
    assert rms(window(samples, 4.1, 5.5)) == pytest.approx(0.125 / 2**0.5, rel=0.05)


def test_finish_command_fills_the_missing_scenes_with_the_target(tmp_path):
    samples, output = fill_missing_scenes(tmp_path, "target")

    # the target is converted to the rate and channels of the stretched audio
    assert get_audio_hz(output) == 44100
    assert len(samples) == pytest.approx(6 * 44100, abs=2048)
    assert dominant_hz(window(samples, 0.5, 1.9)) == pytest.approx(440, abs=2)
    assert dominant_hz(window(samples, 2.1, 3.9)) == pytest.approx(1000, abs=2)
    assert dominant_hz(window(samples, 4.1, 5.5)) == pytest.approx(440, abs=2)
    assert rms(window(samples, 2.1, 3.9)) == pytest.approx(0.125 / 2**0.5, rel=0.05)


def test_finish_command_applies_the_gain_to_the_target(tmp_path):
    samples, _ = fill_missing_scenes(tmp_path, "target", gain_db=-6.02)

    assert rms(window(samples, 2.1, 3.9)) == pytest.approx(0.125 / 8**0.5, rel=0.05)
    assert rms(window(samples, 0.5, 1.9)) == pytest.approx(0.125 / 2**0.5, rel=0.05)


def test_parse_loudness_reads_the_summary():
    output = """[Parsed_ebur128_0 @ 0x1] t: 0.4 TARGET:-23 LUFS M: -40.1 S:-120.7 I: -40.1 LUFS
[Parsed_ebur128_0 @ 0x1] Summary:

  Integrated loudness:
    I:         -37.9 LUFS
    Threshold: -47.9 LUFS
"""

    assert audio.parse_loudness(output) == -37.9


def test_loudness_command_ignores_the_missing_scenes(tmp_path):
    if not shutil.which("ffmpeg"):
        pytest.skip("ffmpeg not installed")
    quiet = tmp_path / "quiet.wav"
    mixed = tmp_path / "mixed.wav"
    subprocess.run(
        [
            "ffmpeg", "-loglevel", "error",
            "-f", "lavfi", "-i", "sine=f=440:d=4:r=48000,volume=0.1", str(quiet),
        ],
        check=True,
    )  # fmt: skip
    # 4 s quiet, then 4 s 20 dB louder
    subprocess.run(
        [
            "ffmpeg", "-loglevel", "error", "-i", str(quiet),
            "-f", "lavfi", "-i", "sine=f=440:d=4:r=48000",
            "-filter_complex", "[0:a][1:a]concat=n=2:v=0:a=1", str(mixed),
        ],
        check=True,
    )  # fmt: skip

    def loudness(path, missing):
        command = audio.loudness_command("ffmpeg", str(path), missing, 48000)
        result = subprocess.run(command, check=True, capture_output=True, text=True)
        return audio.parse_loudness(result.stderr)

    assert loudness(mixed, [(192000, 384000)]) == pytest.approx(
        loudness(quiet, []), abs=0.5
    )


@pytest.mark.parametrize("offset", [0.25, -0.25])
def test_finish_command_moves_the_audio_by_the_offset(tmp_path, offset):
    import numpy as np

    if not shutil.which("ffmpeg"):
        pytest.skip("ffmpeg not installed")
    stretched = tmp_path / "stretched.wav"
    output = tmp_path / "output.wav"
    # a beep at 2 s in 4 s
    subprocess.run(
        [
            "ffmpeg", "-loglevel", "error", "-f", "lavfi",
            "-i", "sine=f=1000:d=4:r=48000,volume='between(t,2,2.1)':eval=frame",
            str(stretched),
        ],
        check=True,
    )  # fmt: skip

    command = audio.finish_command(
        "ffmpeg", str(stretched), "", str(output), 48000, 4 * 48000, offset=offset
    )
    subprocess.run(command, check=True, capture_output=True)

    raw = subprocess.check_output(
        ["ffmpeg", "-loglevel", "error", "-i", str(output), "-f", "f32le", "-"]
    )
    samples = np.frombuffer(raw, np.float32)
    assert len(samples) == 4 * 48000
    beep = np.flatnonzero(np.abs(samples) > 0.05)[0] / 48000
    # positive: the source was late, so the beep comes earlier
    assert beep == pytest.approx(2 - offset, abs=0.01)


def dubbed_pair(offset, seconds=120, rate=8000):
    """Two tracks that share effects, each with its own voices on top; the first
    one has the effects offset seconds late."""
    import numpy as np

    rng = np.random.default_rng(1)
    effects = rng.normal(0, 0.1, seconds * rate)
    late = np.roll(effects, round(offset * rate))
    voices = rng.normal(0, 0.3, (2, seconds * rate))
    return late + voices[0], effects + voices[1]


@pytest.mark.parametrize("offset", [0.5, -0.3, 0])
def test_measure_offset_finds_how_late_the_source_is(offset):
    source, target = dubbed_pair(offset)

    assert audio.measure_offset(source, target, 8000) == pytest.approx(
        offset, abs=0.001
    )


def test_measure_offset_without_shared_sounds_finds_nothing():
    import numpy as np

    rng = np.random.default_rng(2)
    source, target = rng.normal(0, 0.1, (2, 120 * 8000))

    assert audio.measure_offset(source, target, 8000) is None


def test_measure_offset_ignores_chance_matches():
    import numpy as np

    source, target = dubbed_pair(0.5)
    rng = np.random.default_rng(3)
    # every fourth 8 s stretch matches the target strongly at some other lag,
    # as a sound repeated elsewhere or two that happen to look alike
    for start in range(0, 112 * 8000, 32 * 8000):
        lag = int(rng.uniform(-1.2, 1.2) * 8000)
        stretch = slice(start, start + 8 * 8000)
        source[stretch] = np.roll(target, lag)[stretch]

    assert audio.measure_offset(source, target, 8000) == pytest.approx(0.5, abs=0.001)


def test_measure_offset_skips_the_missing_scenes():
    source, target = dubbed_pair(0.5)
    # the second half is a missing scene with other content in the source
    source[60 * 8000 :] = target[60 * 8000 :]

    assert audio.measure_offset(source, target, 8000, [(60, 120)]) == pytest.approx(
        0.5, abs=0.001
    )


def test_stretched_length_keeps_the_speed_of_the_last_pairs():
    assert audio.stretched_length([[0, 0], [100, 200], [300, 400]], 1000) == 1100
    assert audio.stretched_length([[0, 0], [100, 150]], 200) == 300


def test_stretched_length_measures_the_speed_since_the_last_missing_scene():
    # the last two pairs alone, a frame off, would say 1.1x
    pairs = [[0, 0], [1000, 1000], [2000, 2000], [2060, 2066]]
    assert audio.stretched_length(pairs, 10000) == round(2066 + 7940 * 2066 / 2060)
    # a missing scene before the last pair: the typical speed
    pairs = [[0, 0], [1000, 1000], [2000, 2000], [3000, 3500]]
    assert audio.stretched_length(pairs, 4000) == 4500


@pytest.mark.parametrize("length_s", [3, 5])
def test_finish_command_pads_or_cuts_to_the_length(tmp_path, length_s):
    import numpy as np

    if not shutil.which("ffmpeg"):
        pytest.skip("ffmpeg not installed")
    stretched = tmp_path / "stretched.wav"
    output = tmp_path / "output.wav"
    subprocess.run(
        [
            "ffmpeg", "-loglevel", "error",
            "-f", "lavfi", "-i", "sine=f=440:d=4:r=48000", str(stretched),
        ],
        check=True,
    )  # fmt: skip

    command = audio.finish_command(
        "ffmpeg", str(stretched), "", str(output), 48000, length_s * 48000
    )
    subprocess.run(command, check=True, capture_output=True)

    raw = subprocess.check_output(
        ["ffmpeg", "-loglevel", "error", "-i", str(output), "-f", "f32le", "-"]
    )
    samples = np.frombuffer(raw, np.float32)
    assert len(samples) == length_s * 48000
    if length_s > 4:
        assert rms(samples[4 * 48000 :]) == 0


def test_rubberband_keeps_the_last_speed_without_an_end_pair(tmp_path):
    import numpy as np

    if not shutil.which("ffmpeg") or not shutil.which("rubberband"):
        pytest.skip("ffmpeg/rubberband not installed")
    source = tmp_path / "source.wav"
    output = tmp_path / "output.wav"
    timemap = tmp_path / "timemap.txt"
    # a beep every second for 20 s
    subprocess.run(
        [
            "ffmpeg", "-loglevel", "error", "-f", "lavfi",
            "-i", "sine=f=1000:d=20:r=48000,volume='lt(mod(t,1),0.05)':eval=frame",
            str(source),
        ],
        check=True,
    )  # fmt: skip
    pairs = [[0, 0], [480000, 528000]]  # 1.1x
    audio.write_timemap(timemap, pairs)
    # the container duration may claim a little more than the audio holds
    length = audio.stretched_length(pairs, 960000 + 1400)

    command = audio.rubberband_command(
        "rubberband", str(timemap), length / (960000 + 1400), str(source), str(output)
    )
    subprocess.run(command, check=True, capture_output=True)

    raw = subprocess.check_output(
        [
            "ffmpeg",
            "-loglevel",
            "error",
            "-i",
            str(output),
            "-ac",
            "1",
            "-f",
            "f32le",
            "-",
        ]
    )
    envelope = np.convolve(
        np.abs(np.frombuffer(raw, np.float32)), np.ones(240) / 240, "same"
    )
    rises = np.flatnonzero((envelope[1:] > 0.03) & (envelope[:-1] <= 0.03)) / 48000
    # a stretched beep can cross the threshold more than once
    onsets = [t for i, t in enumerate(rises) if i == 0 or t - rises[i - 1] > 0.5]
    # every beep, the last ones too, at 1.1x
    assert onsets == pytest.approx([1.1 * k for k in range(len(onsets))], abs=0.06)
    assert len(onsets) == 20


def test_finish_command_encodes_with_the_chosen_format(tmp_path):
    if not shutil.which("ffmpeg") or not shutil.which("ffprobe"):
        pytest.skip("ffmpeg/ffprobe not installed")
    stretched = tmp_path / "stretched.wav"
    output = tmp_path / "output.opus"
    subprocess.run(
        [
            "ffmpeg", "-loglevel", "error", "-f", "lavfi",
            "-i", "sine=f=440:d=2:r=44100", "-c:a", "pcm_f32le", str(stretched),
        ],
        check=True,
    )  # fmt: skip
    _, codec_args, end_filter = output_audio_format("aac", 64000, 1, 44100)

    command = audio.finish_command(
        "ffmpeg", str(stretched), "", str(output), 44100, 2 * 44100,
        codec_args=codec_args, end_filter=end_filter,
    )  # fmt: skip
    subprocess.run(command, check=True, capture_output=True)

    assert get_audio_ext(output) == "opus"
    assert get_audio_hz(output) == 48000
    assert get_audio_channels(output) == 1
    assert get_duration(output) == pytest.approx(2, abs=0.03)


def test_delay_filter_delays_every_channel(tmp_path):
    import numpy as np

    if not shutil.which("ffmpeg"):
        pytest.skip("ffmpeg not installed")
    raw = subprocess.check_output(
        [
            "ffmpeg", "-loglevel", "error", "-f", "lavfi", "-i", "sine=d=1:r=48000",
            "-af", "pan=5.1(side)|c0=c0|c1=c0|c2=c0|c3=c0|c4=c0|c5=c0,"
            + fixed.delay_filter(500),
            "-f", "f32le", "-",
        ]
    )  # fmt: skip
    samples = np.frombuffer(raw, np.float32).reshape(-1, 6)

    starts = [np.argmax(np.abs(samples[:, c]) > 0.01) / 48000 for c in range(6)]
    assert starts == pytest.approx([0.5] * 6, abs=0.01)


@pytest.mark.parametrize("start_delta", [500, -500])
def test_sync_command_moves_the_audio_by_the_start_delta(tmp_path, start_delta):
    import numpy as np

    if not shutil.which("ffmpeg"):
        pytest.skip("ffmpeg not installed")
    source = tmp_path / "source.wav"
    subprocess.run(
        [
            "ffmpeg", "-loglevel", "error", "-f", "lavfi",
            "-i", "aevalsrc='if(between(t,1,1.1),sin(2*PI*1000*t),0)':s=48000:d=3",
            str(source),
        ],
        check=True,
    )  # fmt: skip
    output = tmp_path / "output.wav"

    command = fixed.sync_command(
        "ffmpeg", str(source), 1, start_delta, "", [], str(output)
    )
    subprocess.run(["ffmpeg", "-loglevel", "error", *command[1:]], check=True)

    raw = subprocess.check_output(
        ["ffmpeg", "-loglevel", "error", "-i", str(output), "-f", "f32le", "-"]
    )
    samples = np.frombuffer(raw, np.float32)
    beep = np.argmax(np.abs(samples) > 0.1) / 48000
    assert beep == pytest.approx(1 + start_delta / 1000, abs=0.02)


def test_sync_command_fills_holes_in_the_timestamps(tmp_path):
    if not shutil.which("ffmpeg"):
        pytest.skip("ffmpeg not installed")
    # a beep at 2 s, with the packets from 1 s to 1.5 s lost: the timestamps jump
    source = tmp_path / "source.mkv"
    subprocess.run(
        [
            "ffmpeg", "-loglevel", "error", "-f", "lavfi",
            "-i", "aevalsrc='if(between(t,2,2.1),sin(2*PI*1000*t),0)':s=48000:d=3",
            "-af", "aselect='not(between(t,1,1.5))'", "-c:a", "pcm_s16le", str(source),
        ],
        check=True,
    )  # fmt: skip
    output = tmp_path / "output.wav"

    command = fixed.sync_command("ffmpeg", str(source), 1, 0, "", [], str(output))
    subprocess.run(["ffmpeg", "-loglevel", "error", *command[1:]], check=True)

    raw = subprocess.check_output(
        ["ffmpeg", "-loglevel", "error", "-i", str(output), "-f", "f32le", "-"]
    )
    samples = np.frombuffer(raw, np.float32)
    assert np.argmax(np.abs(samples) > 0.1) / 48000 == pytest.approx(2, abs=0.02)


def answers(monkeypatch, *replies):
    replies = iter(replies)
    monkeypatch.setattr("builtins.input", lambda prompt: next(replies))


@pytest.mark.parametrize(("reply", "reference"), [("t", "target"), ("S", "source")])
def test_ask_audio_reference_returns_the_chosen_side(monkeypatch, reply, reference):
    answers(monkeypatch, reply)

    assert audio.ask_audio_reference(0.5) == reference


def test_ask_audio_reference_asks_again_until_answered(monkeypatch):
    answers(monkeypatch, "", "y", "t")

    assert audio.ask_audio_reference(0.5) == "target"


@pytest.mark.parametrize(
    ("offset", "said"),
    [
        (0.5, "500 ms later than the target audio"),
        (-0.25, "250 ms earlier than the target audio"),
    ],
)
def test_ask_audio_reference_tells_the_offset(monkeypatch, capsys, offset, said):
    answers(monkeypatch, "s")

    audio.ask_audio_reference(offset)

    assert said in capsys.readouterr().out


def test_subtitles_end_at_the_speed_since_the_last_missing_scene():
    # start at speed 1, then 1x pairs with the last one a frame (40 ms) late
    timecodes = [[-500, 1], [500, 1000], [60500, 61000], [66500, 67040]]
    last_source, last_target = 66500, 67040
    speed = (last_target - 1000) / (last_source - 500)
    assert subs.end_timecode(timecodes, 600000) == [
        599999,
        (600000 - last_source) * speed + last_target - 1,
    ]
