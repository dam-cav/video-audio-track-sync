# source - right language wrong timing
# target - wrong language right timing

import argparse
import itertools
import os
import re
import shutil
import statistics
import subprocess
import sys
import webbrowser
from pathlib import PureWindowsPath

import numpy as np
from PIL import Image

# Lets "python script.py" find the common package; PyInstaller bundles it anyway.
sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), ".."))
from common.twins import (
    IMAGE_HASHES,
    add_manual_twins,
    describe_frame_infos,
    drop_stray_pairs,
    find_twin_frames,
    image_hash,
)
from common.utils import (
    command_line,
    delete_frame_cache_files,
    ffprobe_path,
    format_time,
    get_audio_bitrate,
    get_audio_channels,
    get_audio_ext,
    get_audio_hz,
    get_audio_start,
    get_duration,
    get_fps,
    get_tbn,
    open_folder,
    output_audio_format,
    run_cli,
)


def mogrify_command(imagemagick):
    """Command that runs mogrify with ImageMagick 7 (magick) or 6 (standalone mogrify)."""
    if imagemagick is None:
        imagemagick = "magick" if shutil.which("magick") else "mogrify"
    # PureWindowsPath splits on both / and \, whatever the OS.
    name = PureWindowsPath(imagemagick).stem.lower()
    return [imagemagick, "mogrify"] if name == "magick" else [imagemagick]


def trim_borders(mogrify, image_path):
    """Crop the black borders of an image in place."""
    subprocess.run(
        [
            *mogrify,
            "-fuzz", "4%",
            "-define", "trim:percent-background=0%",
            "-trim", "+repage",
            "-format", "jpg",
            image_path,
        ],
        check=True,
        stdin=subprocess.DEVNULL,
    )  # fmt: skip


# Function to run FFmpeg command and capture frame information
def capture_frame_info(
    video_path,
    output_folder,
    mogrify,
    frame_diff,
    video_tbn,
    video_fps,
    video_pos_per_frame,
    audio_hz,
    audio_start,
    ffmpeg_script,
    hash_name="average8",
):
    print("Getting video new scene frame information via ffmpeg...")
    subprocess.run(
        [
            ffmpeg_script, "-loglevel", "error", "-i", video_path,
            "-filter_complex",
            f"select='gt(scene,{frame_diff / 100})',metadata=print:file={output_folder}/time.txt",
            "-fps_mode", "vfr", f"{output_folder}/img%05d.jpg",
        ],
        check=True,
        stdin=subprocess.DEVNULL,
    )  # fmt: skip

    # Parse time.txt to capture frame information
    frame_info = []
    with open(f"{output_folder}/time.txt", "r") as time_file:
        lines = time_file.readlines()
        for index, line in enumerate(lines):
            match = re.match(r"frame:(\d+)\s+pts:(\d+)\s+pts_time:(\d+.?\d*)", line)
            if match:
                pts = int(match.group(2))
                full_video_index = round(pts / video_pos_per_frame)
                scene_frame_index = int(match.group(1))
                frame_index_in_its_second = round(full_video_index % video_fps)
                # Extracted audio loses its start time: its sample 0 is at audio_start
                audio_sample = (pts / video_tbn - audio_start) * audio_hz

                if mogrify:
                    trim_borders(
                        mogrify, f"{output_folder}/img{scene_frame_index + 1:05d}.jpg"
                    )

                hash = None
                try:
                    # NOTE: file names start from 1, not 0 like the index
                    img = Image.open(
                        f"{output_folder}/img{scene_frame_index + 1:05d}.jpg"
                    )
                    hash = image_hash(img, hash_name)
                except FileNotFoundError:
                    pass

                frame_info.append(
                    {
                        "scene_frame_index": scene_frame_index,
                        "index": full_video_index,
                        "second_index": frame_index_in_its_second,
                        "pts": pts,
                        "pts_s": pts / video_tbn,
                        "pts_ms": pts / video_tbn * 1000,
                        "pts_time": float(match.group(3)),
                        "audio_sample": audio_sample,
                        "hash": hash,
                    }
                )

    return frame_info


def frame_index_to_timecodes(
    pairs, source_frame_infos, target_frame_infos, source_audio_hz
):
    """Map each pair of frames to [source sample, target sample] at the source audio rate."""
    timecodes = []
    for pair in pairs:
        current_source_frame = source_frame_infos[pair["main"]]
        matching_target_frame = target_frame_infos[pair["twin"]]

        original_audio_sample_index = int(current_source_frame["audio_sample"])
        new_audio_sample_index = round(matching_target_frame["pts_s"] * source_audio_hz)

        timecodes.append([original_audio_sample_index, new_audio_sample_index])

    return timecodes


# ffmpeg decodes the packets one after the other whatever their timestamps; this
# inserts silence where the timestamps jump forward by more than 0.1 s
FILL_TIMESTAMP_HOLES = "aresample=async=1"


def audio_extract_command(ffmpeg, source_path, pad_samples=0):
    """Command that extracts the first audio track to source_path + ".wav", with
    pad_samples of silence in front.

    32-bit float WAV keeps the decoded audio as it is until the one lossy
    encoding at the end, and its length is exact; RF64 lifts the 4 GB limit.
    Holes in the timestamps of the track (recordings with lost packets) are
    filled with silence, or the audio after them would come early.
    """
    filters = FILL_TIMESTAMP_HOLES
    if pad_samples:
        filters += f",adelay=delays={pad_samples}S:all=1"
    return [
        ffmpeg, "-i", source_path, "-map", "0:a:0", "-vn", "-af", filters,
        "-c:a", "pcm_f32le", "-rf64", "auto", f"{source_path}.wav",
    ]  # fmt: skip


def add_start_timecode(timecodes):
    """Prepend the pair for the start of the target, keeping the speed of 1.

    When the target starts before the source has any audio, the source must be
    padded with silence: returns the timecodes shifted by that padding and the
    number of samples to pad.
    """
    offset = timecodes[0][0] - timecodes[0][1]
    pad = max(0, -offset)
    shifted = [[source + pad, target] for source, target in timecodes]
    return [[offset + pad, 1], *shifted], pad


def stretched_length(timecodes, source_length, min_gap=0):
    """Samples of the stretched audio when the speed of the last pairs goes on
    until the end of the source, source_length samples long.

    The speed is measured from the last pair back to the first one with no missing
    scene in between (see is_missing_scene): over a few seconds only, the frame
    timing of two pairs alone would put it off by several per mille, minutes of
    tail would drift by more than a second."""
    typical = typical_speed(timecodes)
    first = len(timecodes) - 1
    while first > 0 and not is_missing_scene(
        timecodes[first - 1], timecodes[first], typical, min_gap
    ):
        first -= 1
    (source, target), (last_source, last_target) = timecodes[first], timecodes[-1]
    speed = (
        (last_target - target) / (last_source - source)
        if first < len(timecodes) - 1
        else typical
    )
    return round(last_target + (source_length - last_source) * speed)


# a segment this much faster than the typical speed of the pairs is a target
# scene the source lacks, not a speed change: real speed changes between two
# versions are a few percent at most
GAP_SPEED_FACTOR = 1.15
# and at least this much (s) longer in the target: shorter ones are the pairs'
# timing error on short segments
MIN_GAP_S = 0.5


def typical_speed(pairs):
    """Median speed (target / source time) of the segments between (source,
    target) pairs."""
    speeds = [(t2 - t1) / (s2 - s1) for (s1, t1), (s2, t2) in itertools.pairwise(pairs)]
    return statistics.median(speeds) if speeds else 1


# frames per second looked at where the source may cut, around a missing scene
CUT_SEARCH_FPS = 5


def sample_frames(
    ffmpeg, path, start, end, folder, mogrify, hash_name, audio_start, audio_hz
):
    """Hashes of the frames from start to end seconds, CUT_SEARCH_FPS a second, as
    (seconds, audio sample, hash); mogrify, if given, trims their black borders."""
    os.makedirs(folder, exist_ok=True)
    subprocess.run(
        [
            ffmpeg, "-loglevel", "error", "-ss", str(start), "-t", str(end - start),
            "-i", path, "-vf", f"fps={CUT_SEARCH_FPS}", f"{folder}/cut%05d.jpg",
        ],
        check=True,
        stdin=subprocess.DEVNULL,
    )  # fmt: skip
    frames = []
    for index, name in enumerate(sorted(os.listdir(folder))):
        image_path = os.path.join(folder, name)
        if mogrify:
            trim_borders(mogrify, image_path)
        seconds = start + index / CUT_SEARCH_FPS
        frames.append(
            (
                seconds,
                round((seconds - audio_start) * audio_hz),
                image_hash(Image.open(image_path), hash_name),
            )
        )
        os.remove(image_path)
    os.rmdir(folder)
    return frames


def source_cuts(twins, source_frame_infos, target_frame_infos, sample_source):
    """Where the source cuts from the scene of each pair to the scene of the next,
    around the target scenes the source lacks.

    Between two such pairs the source holds the end of the scene before the cut
    and the start of the one after it, up to the next pair. sample_source(start,
    end) gives (seconds, audio sample, hash) of source frames between two times in
    seconds. At the typical speed, a frame before the cut belongs in the target
    shot that runs that long after the first pair, a frame after it in the shot
    that runs that long before the next pair: the frame goes with the side whose
    shot looks clearly closer (by a tenth of the hash bits). The cut is the frame
    of the side after the gap that the fewest frames disagree with (a frame of
    the side before it later, or of the side after it earlier), when they are fewer
    than the frames of the side after it. Returns {audio sample of
    the next pair: audio sample of the cut}.
    """
    typical = typical_speed(
        [
            (
                source_frame_infos[t["main"]]["pts_s"],
                target_frame_infos[t["twin"]]["pts_s"],
            )
            for t in twins
        ]
    )
    cuts = {}
    for first, second in itertools.pairwise(twins):
        source_start = source_frame_infos[first["main"]]["pts_s"]
        source_end = source_frame_infos[second["main"]]["pts_s"]
        start = target_frame_infos[first["twin"]]["pts_s"]
        end = target_frame_infos[second["twin"]]["pts_s"]
        span = source_end - source_start
        # only around missing scenes too short to repeat the segment around
        # (see split_missing_scenes: 3x the typical speed, a little more for margin)
        if not typical * GAP_SPEED_FACTOR < (end - start) / span < 3.5 * typical:
            continue
        targets = [
            f
            for f in target_frame_infos[first["twin"] : second["twin"] + 1]
            if f["hash"] is not None
        ]

        def shot_at(seconds, targets=targets):
            # the target scene change last before a time, a frame of slack
            shown = [f for f in targets if f["pts_s"] <= seconds + 0.05]
            return shown[-1] if shown else None

        frames = sample_source(source_start, source_end)
        if not frames:
            continue
        margin = frames[0][2].hash.size / 10
        sides = []
        for seconds, sample, frame_hash in frames:
            shot_before = shot_at(start + (seconds - source_start) * typical)
            shot_after = shot_at(end - (source_end - seconds) * typical)
            if shot_before is None or shot_after is None or shot_before is shot_after:
                continue
            to_before = frame_hash - shot_before["hash"]
            to_after = frame_hash - shot_after["hash"]
            if to_after < to_before - margin:
                sides.append((sample, "after"))
            elif to_before < to_after - margin:
                sides.append((sample, "before"))

        # the cut that the fewest frames disagree with: a few frames that look like
        # the wrong side must not move it; with no cut every frame after disagrees
        def disagreeing(cut, sides=sides):
            return sum((side == "after") == (sample < cut) for sample, side in sides)

        afters = [sample for sample, side in sides if side == "after"]
        cut = min(afters, key=disagreeing, default=None)
        if cut is not None and disagreeing(cut) < len(afters):
            cuts[int(source_frame_infos[second["main"]]["audio_sample"])] = cut
    return cuts


def is_missing_scene(pair, next_pair, typical, min_gap):
    """Whether the target has a scene the source lacks between two (source, target)
    pairs: the segment is GAP_SPEED_FACTOR faster than the typical speed and at
    least min_gap samples longer in the target."""
    (source, target), (next_source, next_target) = pair, next_pair
    speed = (next_target - target) / (next_source - source)
    extra = (next_target - target) - (next_source - source) * typical
    return speed > typical * GAP_SPEED_FACTOR and extra >= min_gap


def split_missing_scenes(timecodes, cuts=None, min_gap=0):
    """Find the target scenes that have no source counterpart.

    A segment GAP_SPEED_FACTOR faster than the typical speed, and at least min_gap
    samples longer in the target, means the target has a scene the source lacks. Where the source cuts inside the segment is unknown: it holds
    the end of the scene before the gap and the start of the one after it. So the
    whole source segment plays twice at the speed of the previous segment: once
    from the first pair, once ending on the next pair, and the target in between
    is missing. When the target between the two plays would be shorter than the
    segment, the second play would follow the first almost at once: the segment
    is split at the source cut instead (see source_cuts), the part before it
    following the first pair and the rest ending on the next one; without a known
    cut it plays once, from the first pair. rubberband cannot jump over a
    gap (it maps whole chunks of a few hundred samples and drops a pair in the same
    chunk as the next one), so the timecodes are cut there into parts stretched
    one by one. Returns the parts, lists of [source, target] pairs, the missing
    spans and the spans around them that hold a repeated source segment, as
    (start, end) target samples. Every part but the last ends with the pair of the
    end of its source audio.
    """
    cuts = cuts or {}
    parts = [[list(timecodes[0])]]
    missing, repeated = [], []
    typical = typical_speed(timecodes)
    previous_speed = typical
    for (source, target), (next_source, next_target) in itertools.pairwise(timecodes):
        speed = (next_target - target) / (next_source - source)
        if is_missing_scene(
            (source, target), (next_source, next_target), typical, min_gap
        ):
            source_part_end = round((next_source - source) * previous_speed + target)
            parts[-1].append([next_source, source_part_end])
            repeat_start = next_target - (source_part_end - target)
            if repeat_start - source_part_end >= source_part_end - target:
                missing.append((source_part_end, repeat_start))
                repeated.append((target, next_target))
                parts.append([[source, repeat_start], [next_source, next_target]])
            elif source < cuts.get(next_source, source) < next_source:
                # too short to repeat: the source cut splits the segment
                cut = cuts[next_source]
                cut_end = round((cut - source) * previous_speed + target)
                resume = next_target - round((next_source - cut) * previous_speed)
                parts[-1][-1] = [cut, cut_end]
                if resume > cut_end:
                    missing.append((cut_end, resume))
                parts.append([[cut, resume], [next_source, next_target]])
            else:
                missing.append((source_part_end, next_target))
                parts.append([[next_source, next_target]])
        else:
            previous_speed = speed
            parts[-1].append([next_source, next_target])
    return parts, missing, repeated


def plan_parts(parts, source_length, stretched_samples):
    """How to stretch each part: (source start, source end, target start, ratio,
    timemap relative to the part).

    The ratio sets where a part ends; the last one goes on to the end of the
    source, source_length samples, and ends at stretched_samples.
    """
    plans = []
    for index, part in enumerate(parts):
        source_start, target_start = part[0]
        if index == len(parts) - 1:
            source_end, target_end, pairs = source_length, stretched_samples, part
        else:
            (source_end, target_end), pairs = part[-1], part[:-1]
        ratio = (target_end - target_start) / (source_end - source_start)
        timemap = [[s - source_start, t - target_start] for s, t in pairs]
        plans.append((source_start, source_end, target_start, ratio, timemap))
    return plans


def slice_command(ffmpeg, path, start, end, output_path):
    """Command that writes samples start to end of a WAV file to another one."""
    return [
        ffmpeg, "-y", "-i", path, "-af", f"atrim=start_sample={start}:end_sample={end}",
        "-c:a", "pcm_f32le", "-rf64", "auto", output_path,
    ]  # fmt: skip


def join_command(ffmpeg, paths, starts, output_path):
    """Command that puts each WAV file at its start sample of one WAV file,
    silence in between."""
    inputs = [arg for path in paths for arg in ("-i", path)]
    graph = "".join(
        f"[{index}:a]adelay=delays={start}S:all=1[d{index}];"
        for index, start in enumerate(starts)
    )
    graph += "".join(f"[d{index}]" for index in range(len(paths)))
    graph += f"amix=inputs={len(paths)}:normalize=0:duration=longest"
    return [
        ffmpeg, "-y", *inputs, "-filter_complex", graph,
        "-c:a", "pcm_f32le", "-rf64", "auto", output_path,
    ]  # fmt: skip


def inside_missing_scenes(missing, hz):
    """ffmpeg expression of t: 1 inside the missing (start, end) sample spans,
    0 outside, with 50 ms fades across their edges."""
    fade = 0.05
    inside = "0"
    for start, end in missing:
        span = f"clip(min(t-{start / hz:.6f},{end / hz:.6f}-t)/{fade}+0.5,0,1)"
        inside = f"max({inside},{span})"
    return inside


def loudness_command(ffmpeg, path, missing, hz):
    """Command that measures the integrated loudness of the first audio track of
    path outside the missing scenes; read it with parse_loudness."""
    mask = f"volume='1-{inside_missing_scenes(missing, hz)}':eval=frame"
    return [
        ffmpeg, "-hide_banner", "-nostats", "-i", path, "-map", "0:a:0",
        "-af", f"asetnsamples=n=256,{mask},ebur128", "-f", "null", "-",
    ]  # fmt: skip


def parse_loudness(output):
    """Integrated loudness in LUFS from the summary of the ebur128 filter."""
    return float(re.findall(r"I:\s+(-?[\d.]+) LUFS", output)[-1])


SYNC_RATE = 8000


def sync_audio_command(ffmpeg, path):
    """Command that writes the first audio track of path to stdout as mono 32-bit
    floats at SYNC_RATE, without the low frequencies.

    The two dubs share music and effects, which survive the high-pass better than
    the voices, which differ."""
    return [
        ffmpeg, "-v", "error", "-i", path, "-map", "0:a:0", "-ac", "1",
        "-ar", str(SYNC_RATE), "-af", f"{FILL_TIMESTAMP_HOLES},highpass=f=200",
        "-f", "f32le", "-",
    ]  # fmt: skip


def measure_offset(source, target, rate, missing=(), window=6, step=2, max_lag=1.5):
    """How many seconds the source audio is late compared to the target audio.

    Both arrays are on the timeline of the target. Windows of the source, every
    step seconds, are searched in the target within max_lag; windows touching the
    missing (start, end) spans, in seconds, are skipped. The windows of sounds the
    two share agree on one lag, while chance matches between unrelated sounds
    scatter: the answer is the lag that most windows agree on within
    OFFSET_AGREEMENT_S, if they are at least 6 and at least half of the windows
    that matched. Otherwise None.
    """
    win, lag = int(window * rate), int(max_lag * rate)
    offsets = []
    for start in range(
        lag, min(len(source), len(target)) - win - lag, int(step * rate)
    ):
        if any(
            start - lag < end * rate and start + win + lag > begin * rate
            for begin, end in missing
        ):
            continue
        segment = source[start : start + win]
        if np.sqrt(np.mean(segment**2)) < 1e-3:
            continue
        region = target[start - lag : start + win + lag]
        size = len(region) + win
        correlation = np.fft.irfft(
            np.fft.rfft(region, size) * np.conj(np.fft.rfft(segment, size)), size
        )[: 2 * lag + 1]
        cumulative = np.concatenate(([0], np.cumsum(region**2)))
        energy = cumulative[win : win + 2 * lag + 1] - cumulative[: 2 * lag + 1]
        normalized = correlation / (np.sqrt(np.sum(segment**2) * energy) + 1e-12)
        best = int(np.argmax(normalized))
        # weaker peaks are chance matches between unrelated sounds
        if normalized[best] >= 0.08:
            offsets.append((lag - best) / rate)
    if not offsets:
        return None
    offsets = np.array(offsets)
    near = np.abs(offsets[:, None] - offsets[None, :]) <= OFFSET_AGREEMENT_S
    # a strong match does not count more: the same sound repeated elsewhere
    # matches strongly at the wrong lag
    agreeing = near[np.argmax(near.sum(axis=1))]
    if agreeing.sum() < 6 or agreeing.sum() < len(offsets) / 2:
        return None
    return float(np.median(offsets[agreeing]))


# how close (s) the lags of two windows must be to agree on an offset
OFFSET_AGREEMENT_S = 0.08

# offsets below this (s) are measuring noise and cannot be heard
OFFSET_WARNING_S = 0.08


def ask_audio_reference(offset):
    """Ask whether the source or the target audio is in sync with its picture,
    given how many seconds the source audio is late compared to the target's."""
    side = "later" if offset > 0 else "earlier"
    move = "earlier" if offset > 0 else "later"
    ms = abs(offset) * 1000
    print(
        f"WARNING: the source audio is {ms:.0f} ms {side} than the target audio.\n"
        "One of the two is off its own picture: check the target video with its\n"
        "own audio (lips, door slams, music on cuts).\n"
        f"  [t] the target is right: move the source audio {ms:.0f} ms {move}\n"
        "  [s] the source is right: leave it where the pictures put it"
    )
    while True:
        answer = input("Which one is right? [t/s]: ").strip().lower()
        if answer in ("t", "s"):
            return "target" if answer == "t" else "source"


def finish_command(
    ffmpeg, stretched_path, target_path, output_path, hz, length,
    offset=0, missing=(), fill="silence", gain_db=0,
    codec_args=("-rf64", "auto"), end_filter="",
):  # fmt: skip
    """Command that writes the final audio, length samples at hz, encoded with
    codec_args after end_filter (see output_audio_format).

    The stretched audio is moved earlier by offset seconds (later if negative)
    and padded with silence or cut to length.
    Then its missing scenes, (start, end) spans in samples, are silenced or, with
    fill="target", replaced with the audio of the target, gain_db louder; short
    fades at their edges avoid clicks. amix converts the target to the rate and
    channels of the stretched audio, its first input.
    """
    shift = round(offset * hz)
    if shift > 0:
        moved = f"atrim=start_sample={shift},asetpts=PTS-STARTPTS,"
    elif shift < 0:
        moved = f"adelay=delays={-shift}S:all=1,"
    else:
        moved = ""
    graph = f"[0:a]{moved}apad=whole_len={length},atrim=end_sample={length}"
    inputs = ["-i", stretched_path]
    if missing:
        inside = inside_missing_scenes(missing, hz)
        chunks = "asetnsamples=n=256"
        graph += f",{chunks},volume='1-{inside}':eval=frame"
        if fill == "target":
            inputs += ["-i", target_path]
            graph += (
                f"[s];[1:a:0]{chunks},volume={gain_db:.2f}dB,"
                f"volume='{inside}':eval=frame[t];"
                "[s][t]amix=inputs=2:duration=first:normalize=0"
            )
    if end_filter:
        graph += f",{end_filter}"
    return [
        ffmpeg, "-y", *inputs, "-filter_complex", graph, "-vn", *codec_args,
        output_path,
    ]  # fmt: skip


def write_timemap(path, timecodes):
    """Write the source/target sample pairs in the format of rubberband --timemap."""
    with open(path, "w") as out_file:
        out_file.writelines(f"{pair[0]} {pair[1]}\n" for pair in timecodes)


def rubberband_command(rubberband, timemap_path, ratio, input_path, output_path):
    """Command that stretches the audio following the timemap.

    By default rubberband stretches each channel on its own, so the two channels
    of a stereo track drift apart in phase; --centre-focus keeps them together.
    """
    return [
        rubberband,
        "--centre-focus",
        "--timemap", timemap_path,
        "-t", str(ratio),
        input_path,
        output_path,
    ]  # fmt: skip


def main():
    parser = argparse.ArgumentParser(
        description="Fit the source audio to the target video scene by scene, following speed changes and missing scenes."
    )

    parser.add_argument(
        "-sp", "--source-path", help="video with wrong timing", default="INPUT"
    )
    parser.add_argument(
        "-tp", "--target-path", help="video with right timing", default="INPUT"
    )
    parser.add_argument(
        "-scb",
        "--source-cut-borders",
        help="remove black borders from source frames",
        action="store_true",
    )
    parser.add_argument(
        "-tcb",
        "--target-cut-borders",
        help="remove black borders from target frames",
        action="store_true",
    )
    parser.add_argument(
        "-fdp",
        "--frame-diff-percentage",
        help="difference between frames to start a new scene",
        type=int,
        default=30,
    )
    parser.add_argument(
        "-ih",
        "--image-hash",
        help="how frames are compared; dhash16 matches more frames and copes "
        "better with brightness changes and black borders",
        choices=list(IMAGE_HASHES),
        default="average8",
    )

    parser.add_argument(
        "-ms",
        "--missing-scenes",
        help="what to put in the target scenes the source lacks: silence, "
        "or the audio of the target",
        choices=["silence", "target"],
        default="silence",
    )
    parser.add_argument(
        "-ar",
        "--audio-reference",
        help="which audio is in sync with its own picture when the stretched "
        "audio and the audio of the target are offset; asked if not given",
        choices=["source", "target"],
    )

    parser.add_argument(
        "-oc",
        "--output-codec",
        help="codec of the result; default: FLAC for a lossless source, else Opus",
        choices=["opus", "flac"],
    )
    parser.add_argument(
        "-ob",
        "--output-kbps",
        help="Opus bit rate of the result in kb/s; default: 1.25 times the source",
        type=int,
    )

    parser.add_argument(
        "-ff",
        "--ffmpeg",
        help="ffmpeg binary path; ffprobe is taken from the same folder",
        default="ffmpeg",
    )
    parser.add_argument(
        "-rb", "--rubberband", help="rubberband binary path", default="rubberband"
    )
    parser.add_argument(
        "-im",
        "--imagemagick",
        help="ImageMagick binary, magick (7) or mogrify (6); "
        "default: magick if found, else mogrify",
    )

    ARGS = parser.parse_args()

    ffmpeg_script = ARGS.ffmpeg
    ffprobe = ffprobe_path(ffmpeg_script)
    rubberband_script = ARGS.rubberband

    source_path = ARGS.source_path
    target_path = ARGS.target_path
    source_cut_borders = ARGS.source_cut_borders
    target_cut_borders = ARGS.target_cut_borders
    mogrify = mogrify_command(ARGS.imagemagick)
    frame_diff_percentage = ARGS.frame_diff_percentage
    missing_scenes_fill = ARGS.missing_scenes
    audio_reference = ARGS.audio_reference

    # Check if source_path and target_path are valid video files
    if not os.path.isfile(source_path):
        print(f"The source video file '{source_path}' does not exist.")
        sys.exit(1)

    if not os.path.isfile(target_path):
        print(f"The target video file '{target_path}' does not exist.")
        sys.exit(1)

    # Define output folders for source and target frames
    source_frames_folder = "SOURCE_FRAMES"
    target_frames_folder = "TARGET_FRAMES"

    # one timemap per part between missing scenes: timecodes_1.txt, ...
    timemap_prefix = os.path.join(os.path.dirname(source_path), "timecodes")

    # Create output folders if they don't exist
    os.makedirs(source_frames_folder, exist_ok=True)
    os.makedirs(target_frames_folder, exist_ok=True)

    # Clean frame directories
    delete_frame_cache_files(source_frames_folder)
    delete_frame_cache_files(target_frames_folder)

    # Get FPS and TBN for the source video
    source_fps = get_fps(source_path, ffprobe)
    source_tbn = get_tbn(source_path, ffprobe)
    source_pos_per_frame = source_tbn / source_fps
    source_audio_hz = get_audio_hz(source_path, ffprobe)
    source_audio_start = get_audio_start(source_path, ffprobe)
    output_extension, output_codec_args, output_end_filter = output_audio_format(
        get_audio_ext(source_path, ffprobe),
        get_audio_bitrate(source_path, ffprobe),
        get_audio_channels(source_path, ffprobe),
        source_audio_hz,
        ARGS.output_codec,
        ARGS.output_kbps,
    )

    # Get FPS and TBN for the target video
    target_fps = get_fps(target_path, ffprobe)
    target_tbn = get_tbn(target_path, ffprobe)
    target_pos_per_frame = target_tbn / target_fps
    target_duration = get_duration(target_path, ffprobe)

    # Print the FPS and TBN for both videos
    print()
    print(
        f"Source video - FPS: {source_fps:.3f}, TBN: {source_tbn}, PPF: {source_pos_per_frame:.3f}, AUDIO_HZ: {source_audio_hz}"
    )
    print(
        f"Target video - FPS: {target_fps:.3f}, TBN: {target_tbn}, PPF: {target_pos_per_frame:.3f}",
        end="\n\n",
    )

    # Run FFmpeg commands and capture frame information for both videos
    open_folder(source_frames_folder)
    source_frame_info = capture_frame_info(
        video_path=source_path,
        output_folder=source_frames_folder,
        mogrify=mogrify if source_cut_borders else None,
        frame_diff=frame_diff_percentage,
        video_tbn=source_tbn,
        video_fps=source_fps,
        video_pos_per_frame=source_pos_per_frame,
        audio_hz=source_audio_hz,
        audio_start=source_audio_start,
        ffmpeg_script=ffmpeg_script,
        hash_name=ARGS.image_hash,
    )
    open_folder(target_frames_folder)
    target_frame_info = capture_frame_info(
        video_path=target_path,
        output_folder=target_frames_folder,
        mogrify=mogrify if target_cut_borders else None,
        frame_diff=frame_diff_percentage,
        video_tbn=target_tbn,
        video_fps=target_fps,
        video_pos_per_frame=target_pos_per_frame,
        audio_hz=0,
        audio_start=0,
        ffmpeg_script=ffmpeg_script,
        hash_name=ARGS.image_hash,
    )

    print()
    # Prompt the user to input the start frame index for the source video
    source_start_frame = input(
        f"Check the {source_frames_folder} directory and enter the start frame number for the source video: "
    )
    # Prompt the user to input the start frame index for the target video
    target_start_frame = input(
        f"Check the {target_frames_folder} directory and enter the start frame number for the target video: "
    )

    # Convert the input values to integers
    source_start_frame = int(source_start_frame) - 1
    target_start_frame = int(target_start_frame) - 1

    print("Source video safe start frame infos:")
    describe_frame_infos(source_frame_info[source_start_frame])
    print("Target video safe start frame infos:")
    describe_frame_infos(target_frame_info[target_start_frame])
    print("Hamming distance between frames:")
    print(
        target_frame_info[target_start_frame]["hash"]
        - source_frame_info[source_start_frame]["hash"]
    )
    print("\n")

    # Prompt the user to input the end frame index for the source video
    source_end_frame = input("Enter the end frame index for the source video: ")
    # Prompt the user to input the end frame index for the target video
    target_end_frame = input("Enter the end frame index for the target video: ")

    # Convert the input values to integers
    source_end_frame = int(source_end_frame) - 1
    target_end_frame = int(target_end_frame) - 1

    print("Source video safe end frame infos:")
    describe_frame_infos(source_frame_info[source_end_frame])
    print("Target video safe end frame infos:")
    describe_frame_infos(target_frame_info[target_end_frame])
    print("Hamming distance between frames:")
    print(
        target_frame_info[target_end_frame]["hash"]
        - source_frame_info[source_end_frame]["hash"]
    )
    print("\n")

    if (
        source_frame_info[source_end_frame]["scene_frame_index"] != source_end_frame
        or target_frame_info[target_end_frame]["scene_frame_index"] != target_end_frame
    ):
        print("SOMETHING IS WRONG WITH FRAME INDEXES!")
        sys.exit(1)

    # Find twin frames
    twins = None
    if target_end_frame - target_start_frame < source_end_frame - source_start_frame:
        twins = find_twin_frames(
            target_frame_info[target_start_frame : target_end_frame + 1],
            source_frame_info[source_start_frame : source_end_frame + 1],
            reverse_main_and_twin=True,
        )
    else:
        twins = find_twin_frames(
            source_frame_info[source_start_frame : source_end_frame + 1],
            target_frame_info[target_start_frame : target_end_frame + 1],
            reverse_main_and_twin=False,
        )

    twins = add_manual_twins(
        twins,
        (source_start_frame, target_start_frame),
        (source_end_frame, target_end_frame),
    )
    twins = drop_stray_pairs(twins, source_frame_info, target_frame_info)

    # Timecodes
    timecodes = frame_index_to_timecodes(
        twins, source_frame_info, target_frame_info, source_audio_hz
    )

    # Build html to show pairs in the browser
    with open("test.html", "w"):
        pass
    with open("test.html", "a") as pair_preview_file:
        for pair_index, pair in enumerate(twins):
            old_time = timecodes[pair_index][0] / source_audio_hz
            new_time = timecodes[pair_index][-1] / source_audio_hz
            old_time_string = format_time(old_time)
            new_time_string = format_time(new_time)

            pair_preview_file.write(
                """
            <div style="min-height: 450px;">
                <h1>Association index {pair_index}</h1>
                <img src="{source_frames_folder}/img{source_index:05d}.jpg" loading="lazy" style="width: 48%;">
                <img src="{target_frames_folder}/img{target_index:05d}.jpg" loading="lazy" style="width: 48%;">
                <p>{old_frame_index}frame {old_sample}sample ({old_time}) --> {new_sample}sample ({new_time})</p>
            </div>
            """.format(
                    pair_index=pair_index,
                    source_frames_folder=source_frames_folder,
                    target_frames_folder=target_frames_folder,
                    source_index=pair["main"] + 1,
                    target_index=pair["twin"] + 1,
                    old_frame_index=source_frame_info[pair["main"]]["index"],
                    old_sample=timecodes[pair_index][0],
                    new_sample=timecodes[pair_index][-1],
                    old_time=old_time_string,
                    new_time=new_time_string,
                )
            )

    # Open the html
    webbrowser.open("file://" + os.path.realpath("test.html"))

    # Manually remove bad indexes
    removing_twins = input(
        "If you want to manually remove twins, write their index separated by comma (ex: '5,20'):\n"
    )
    removing_indexes = removing_twins.split(",")
    int_numbers = []
    for num in removing_indexes:
        try:
            int_value = int(num)
            int_numbers.append(int_value)
        except ValueError:
            pass
    sorted_numbers = sorted(int_numbers, reverse=True)
    for index in sorted_numbers:
        print(f"Removing the pair with index {index}")
        twins.pop(index)
        timecodes.pop(index)

    print("Looking for where the source cuts around the missing scenes...")
    cuts = source_cuts(
        twins,
        source_frame_info,
        target_frame_info,
        lambda start, end: sample_frames(
            ffmpeg_script,
            source_path,
            start,
            end,
            os.path.join(source_frames_folder, "cut"),
            mogrify if source_cut_borders else None,
            ARGS.image_hash,
            source_audio_start,
            source_audio_hz,
        ),
    )

    # Initial timecode to cut off the beginning
    timecodes, pad_samples = add_start_timecode(timecodes)

    # no pair for the end: rubberband keeps the speed of the last pairs, see the
    # ratio; the first timecode is not a pair but the start at speed 1
    end_pairs = timecodes[1:]
    parts, missing_scenes, repeated_spans = split_missing_scenes(
        timecodes,
        {pair + pad_samples: cut + pad_samples for pair, cut in cuts.items()},
        round(MIN_GAP_S * source_audio_hz),
    )
    if pad_samples:
        # the target starts before the source: its first samples are missing too
        missing_scenes.insert(0, (0, pad_samples))

    # Print commands to run
    print(
        "I'm going to run these commands, but you can copy-paste it to run it yourself:",
        end="\n\n",
    )

    extracted_path = f"{source_path}.wav"
    ffmpeg_get_audio_command = audio_extract_command(
        ffmpeg_script, source_path, pad_samples
    )
    print("--------------------------")
    print(command_line(ffmpeg_get_audio_command))
    print("--------------------------")
    subprocess.run(ffmpeg_get_audio_command, check=True, stdin=subprocess.DEVNULL)
    print("--------------------------")

    # The stretched audio ends where the extracted audio, padding included, ends
    # at the speed of the last pair. The container duration can be longer than
    # the audio, so it is measured on the audio itself.
    source_samples = round(get_duration(extracted_path, ffprobe) * source_audio_hz)
    stretched_samples = stretched_length(
        end_pairs, source_samples, round(MIN_GAP_S * source_audio_hz)
    )
    target_samples = round(target_duration * source_audio_hz)

    output_path = f"{os.path.splitext(target_path)[0]}.{output_extension}"
    # the stretched audio still gets moved and filled by a last ffmpeg pass
    stretched_path = f"{os.path.splitext(target_path)[0]}.stretched.wav"
    # each part between missing scenes is stretched on its own, then they are
    # put in place on the target timeline
    part_paths, part_starts = [], []
    plans = plan_parts(parts, source_samples, stretched_samples)
    for number, (source_start, source_end, target_start, ratio, timemap) in enumerate(
        plans, 1
    ):
        part_timemap_path = f"{timemap_prefix}_{number}.txt"
        write_timemap(part_timemap_path, timemap)
        sliced_path = f"{extracted_path}.{number}.wav"
        part_path = f"{stretched_path}.{number}.wav"
        commands = [
            slice_command(
                ffmpeg_script, extracted_path, source_start, source_end, sliced_path
            ),
            rubberband_command(
                rubberband_script, part_timemap_path, ratio, sliced_path, part_path
            ),
        ]
        for command in commands:
            print("--------------------------")
            print(command_line(command))
            print("--------------------------")
            subprocess.run(command, check=True, stdin=subprocess.DEVNULL)
        os.remove(sliced_path)
        part_paths.append(part_path)
        part_starts.append(target_start)
    os.remove(extracted_path)

    join = join_command(ffmpeg_script, part_paths, part_starts, stretched_path)
    print("--------------------------")
    print(command_line(join))
    print("--------------------------")
    subprocess.run(join, check=True, stdin=subprocess.DEVNULL)
    for part_path in part_paths:
        os.remove(part_path)
    print("--------------------------")

    offset = 0
    if audio_reference != "source":
        # the picture pairs cannot see a file whose audio is off its own picture:
        # compare the two audios, the user tells which file is the right one
        print("Measuring the offset against the audio of the target...")
        source_sync, target_sync = (
            np.frombuffer(
                subprocess.run(
                    sync_audio_command(ffmpeg_script, path),
                    check=True,
                    capture_output=True,
                    stdin=subprocess.DEVNULL,
                ).stdout,
                np.float32,
            ).astype(np.float64)
            for path in (stretched_path, target_path)
        )
        measured = measure_offset(
            source_sync,
            target_sync,
            SYNC_RATE,
            # half of each repeated segment is out of place
            [
                (start / source_audio_hz, end / source_audio_hz)
                for start, end in missing_scenes + repeated_spans
            ],
        )
        if measured is None:
            print("No clear offset found: the audio stays where the pictures put it.")
        elif abs(measured) < OFFSET_WARNING_S:
            print(f"Offset {measured * 1000:+.0f} ms: too small to matter.")
        else:
            if audio_reference is None:
                audio_reference = ask_audio_reference(measured)
            if audio_reference == "target":
                offset = measured
                print(f"Moving the source audio by {-offset * 1000:+.0f} ms.")

    # the target parts that the moved audio does not reach are missing too
    shift = round(offset * source_audio_hz)
    if shift < 0:
        missing_scenes.insert(0, (0, -shift))
    if stretched_samples - shift < target_samples:
        missing_scenes.append((stretched_samples - shift, target_samples))

    if missing_scenes:
        print(
            f"Target scenes missing from the source, filled with {missing_scenes_fill}:"
        )
        for start, end in missing_scenes:
            start_time = format_time(start / source_audio_hz)
            end_time = format_time(end / source_audio_hz)
            print(f"  {start_time} --> {end_time}")

    gain_db = 0
    if missing_scenes and missing_scenes_fill == "target":
        # bring the target audio to the loudness of the stretched audio,
        # both measured where they cover the same scenes
        loudness = [
            parse_loudness(
                subprocess.run(
                    loudness_command(
                        ffmpeg_script, path, missing_scenes, source_audio_hz
                    ),
                    check=True,
                    capture_output=True,
                    text=True,
                    stdin=subprocess.DEVNULL,
                ).stderr
            )
            for path in (stretched_path, target_path)
        ]
        if min(loudness) > -70:
            gain_db = loudness[0] - loudness[1]
        print(
            f"Loudness outside the missing scenes: source {loudness[0]} LUFS, "
            f"target {loudness[1]} LUFS; target gain {gain_db:+.1f} dB"
        )

    final_command = finish_command(
        ffmpeg_script,
        stretched_path,
        target_path,
        output_path,
        source_audio_hz,
        target_samples,
        offset=offset,
        missing=missing_scenes,
        fill=missing_scenes_fill,
        gain_db=gain_db,
        codec_args=output_codec_args,
        end_filter=output_end_filter,
    )
    print("--------------------------")
    print(command_line(final_command))
    print("--------------------------")
    subprocess.run(final_command, check=True, stdin=subprocess.DEVNULL)
    os.remove(stretched_path)
    print("--------------------------")

    # Open folder with results
    open_folder(os.path.dirname(target_path))
    print(f"The output file name is {output_path}")

    # Clean frame directories?
    clean_frame_dir = input("Do you want to clean frame directories? [Y/N]: ")

    if clean_frame_dir.lower() == "y":
        delete_frame_cache_files(source_frames_folder)
        delete_frame_cache_files(target_frames_folder)


if __name__ == "__main__":
    run_cli(main)
