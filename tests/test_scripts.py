import importlib.util
from pathlib import Path

import pysubs2
import pytest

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
