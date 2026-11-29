# source - right language wrong timing
# target - wrong language right timing

import argparse
import os
import re
import subprocess
import sys

# Lets "python script.py" find the common package; PyInstaller bundles it anyway.
sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), ".."))
from common.utils import (
    command_line,
    delete_frame_cache_files,
    ffprobe_path,
    get_audio_bitrate,
    get_audio_channels,
    get_audio_ext,
    get_audio_hz,
    get_duration,
    get_fps,
    get_tbn,
    open_folder,
    output_audio_format,
    run_cli,
)


# Function to run FFmpeg command and capture frame information
def capture_frame_info(
    video_path,
    output_folder,
    frame_diff,
    video_tbn,
    video_fps,
    video_pos_per_frame,
    edges_frame_search_minutes,
    ffmpeg_script,
    ffprobe,
):
    print("Getting video new scene frame information via ffmpeg...")
    # check just first and last edges_frame_search_minutes min (ex: 60 * 15 min = 900 seconds)
    search_range = edges_frame_search_minutes * 60
    subprocess.run(
        [
            ffmpeg_script, "-loglevel", "error",
            "-ss", "0", "-t", str(search_range), "-i", video_path,
            "-filter_complex",
            f"select='gt(scene,{frame_diff / 100})',metadata=print:file={output_folder}/start_time.txt",
            "-fps_mode", "vfr", f"{output_folder}/img%03d.jpg",
        ],
        check=True,
        stdin=subprocess.DEVNULL,
    )  # fmt: skip

    matches = []
    with open(f"{output_folder}/start_time.txt", "r") as time_file:
        lines = time_file.readlines()
        for index, line in enumerate(lines):
            match = re.match(r"frame:(\d+)\s+pts:(\d+)\s+pts_time:(\d+.?\d*)", line)
            if match:
                matches.append(match)

    duration = get_duration(video_path, ffprobe)

    start_matches_len = len(matches)
    ss_end_frame_search = duration - search_range
    subprocess.run(
        [
            ffmpeg_script, "-loglevel", "error",
            "-ss", str(ss_end_frame_search), "-t", str(search_range), "-i", video_path,
            "-filter_complex",
            f"select='gt(scene,{frame_diff / 100})',metadata=print:file={output_folder}/end_time.txt",
            "-fps_mode", "vfr", "-start_number", str(len(matches) + 1),
            f"{output_folder}/img%03d.jpg",
        ],
        check=True,
        stdin=subprocess.DEVNULL,
    )  # fmt: skip

    # Parse end_time.txt to capture frame information
    frame_info = []
    with open(f"{output_folder}/end_time.txt", "r") as time_file:
        lines = time_file.readlines()
        for index, line in enumerate(lines):
            match = re.match(r"frame:(\d+)\s+pts:(\d+)\s+pts_time:(\d+.?\d*)", line)
            if match:
                matches.append(match)

    for index, match in enumerate(matches):
        pts = int(match.group(2))
        if index >= start_matches_len:
            pts += round(ss_end_frame_search * video_tbn)
        full_video_index = round(pts / video_pos_per_frame)
        frame_info.append(
            {
                "scene_frame_index": int(match.group(1)),
                "index": full_video_index,
                "second_index": round(full_video_index % video_fps),
                "pts": pts,
                "pts_s": pts / video_tbn,
                "pts_ms": pts / video_tbn * 1000,
                "pts_time": float(match.group(3))
                if index < start_matches_len
                else float(match.group(3)) + ss_end_frame_search,
            }
        )

    return frame_info


# ffmpeg decodes the packets one after the other whatever their timestamps; this
# inserts silence where the timestamps jump forward by more than 0.1 s (recordings
# with lost packets), or the audio after the hole would come early
FILL_TIMESTAMP_HOLES = "aresample=async=1"


def stretch_filter(speed):
    """ffmpeg filter that changes the audio speed, keeping stereo channels together."""
    return f"rubberband=tempo={speed}:channels=together"


def delay_filter(ms):
    """ffmpeg filter that delays every channel by ms milliseconds."""
    return f"adelay=delays={ms}:all=1"


def sync_command(
    ffmpeg, source_path, speed, start_delta, end_filter, codec_args, output_path
):
    """Command that stretches the source audio by speed and delays it by
    start_delta ms (cuts its start if negative); end_filter starts with a comma."""
    if start_delta > 0:
        return [
            ffmpeg, "-i", source_path,
            "-filter_complex",
            f"[0:a]{FILL_TIMESTAMP_HOLES},{stretch_filter(speed)}[a1]; "
            + f"[a1]{delay_filter(start_delta)}{end_filter}[aout]",
            "-map", "[aout]", *codec_args, output_path,
        ]  # fmt: skip
    return [
        ffmpeg, "-i", source_path,
        "-filter_complex",
        f"[0:a]{FILL_TIMESTAMP_HOLES},{stretch_filter(speed)}{end_filter}[a1]",
        "-map", "[a1]", "-ss", f"{abs(start_delta)}ms",
        *codec_args, output_path,
    ]  # fmt: skip


def main():
    parser = argparse.ArgumentParser(
        description="Fit the source audio to the target video at a single fixed speed, from a pair of matching scenes near the start and one near the end."
    )

    parser.add_argument(
        "-sp", "--source-path", help="video with wrong timing", default="INPUT"
    )
    parser.add_argument(
        "-tp", "--target-path", help="video with right timing", default="INPUT"
    )
    parser.add_argument(
        "-efsm",
        "--edges-frame-search-minutes",
        help="number of minutes at the beginning and end of videos to search for scene changes",
        type=int,
        default=15,
    )
    parser.add_argument(
        "-fdp",
        "--frame-diff-percentage",
        help="difference between frames to start a new scene",
        type=int,
        default=30,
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
        "-sm",
        "--shift-ms",
        help="move the result by this many milliseconds, for a source whose audio "
        "is off its own picture: negative = earlier (-500 for audio 0.5 s late)",
        type=float,
        default=0,
    )

    parser.add_argument(
        "-ff",
        "--ffmpeg",
        help="ffmpeg binary path; ffprobe is taken from the same folder",
        default="ffmpeg",
    )

    ARGS = parser.parse_args()

    ffmpeg_script = ARGS.ffmpeg
    ffprobe = ffprobe_path(ffmpeg_script)

    source_path = ARGS.source_path
    target_path = ARGS.target_path
    edges_frame_search_minutes = ARGS.edges_frame_search_minutes
    frame_diff_percentage = ARGS.frame_diff_percentage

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
    output_extension, output_codec_args, output_end_filter = output_audio_format(
        get_audio_ext(source_path, ffprobe),
        get_audio_bitrate(source_path, ffprobe),
        get_audio_channels(source_path, ffprobe),
        get_audio_hz(source_path, ffprobe),
        ARGS.output_codec,
        ARGS.output_kbps,
    )
    end_filter = f",{output_end_filter}" if output_end_filter else ""

    # Get FPS and TBN for the target video
    target_fps = get_fps(target_path, ffprobe)
    target_tbn = get_tbn(target_path, ffprobe)
    target_pos_per_frame = target_tbn / target_fps

    # Print the FPS and TBN for both videos
    print()
    print(
        f"Source video - FPS: {source_fps:.3f}, TBN: {source_tbn}, PPF: {source_pos_per_frame:.3f}"
    )
    print(
        f"Target video - FPS: {target_fps:.3f}, TBN: {target_tbn}, PPF: {target_pos_per_frame:.3f}",
        end="\n\n",
    )

    # Run FFmpeg commands and capture frame information for both videos
    source_frame_info = capture_frame_info(
        video_path=source_path,
        output_folder=source_frames_folder,
        frame_diff=frame_diff_percentage,
        video_tbn=source_tbn,
        video_fps=source_fps,
        video_pos_per_frame=source_pos_per_frame,
        edges_frame_search_minutes=edges_frame_search_minutes,
        ffmpeg_script=ffmpeg_script,
        ffprobe=ffprobe,
    )
    target_frame_info = capture_frame_info(
        video_path=target_path,
        output_folder=target_frames_folder,
        frame_diff=frame_diff_percentage,
        video_tbn=target_tbn,
        video_fps=target_fps,
        video_pos_per_frame=target_pos_per_frame,
        edges_frame_search_minutes=edges_frame_search_minutes,
        ffmpeg_script=ffmpeg_script,
        ffprobe=ffprobe,
    )

    open_folder(source_frames_folder)
    open_folder(target_frames_folder)

    print()
    # Prompt the user to input the start frame number for the source video
    source_start_frame = input(
        f"Check the {source_frames_folder} directory and enter the start frame number for the source video: "
    )
    # Prompt the user to input the start frame number for the target video
    target_start_frame = input(
        f"Check the {target_frames_folder} directory and enter the start frame number for the target video: "
    )
    print("\n")

    # Convert the input values to integers
    source_start_frame = int(source_start_frame) - 1
    target_start_frame = int(target_start_frame) - 1

    print("Source video safe start frame info:")
    print(source_frame_info[source_start_frame])
    print("Target video safe start frame info:")
    print(target_frame_info[target_start_frame])
    print("\n")

    # Prompt the user to input the end frame number for the source video
    source_end_frame = input("Enter the end frame number for the source video: ")
    # Prompt the user to input the end frame number for the target video
    target_end_frame = input("Enter the end frame number for the target video: ")
    print("\n")

    # Convert the input values to integers
    source_end_frame = int(source_end_frame) - 1
    target_end_frame = int(target_end_frame) - 1

    print("Source video safe end frame info:")
    print(source_frame_info[source_end_frame])
    print("Target video safe end frame info:")
    print(target_frame_info[target_end_frame])
    print("\n")

    # Calculate speed delta
    source_safe_duration_ms = (
        (
            source_frame_info[source_end_frame]["pts"]
            - source_frame_info[source_start_frame]["pts"]
        )
        * 1000
        / source_tbn
    )
    target_safe_duration_ms = (
        (
            target_frame_info[target_end_frame]["pts"]
            - target_frame_info[target_start_frame]["pts"]
        )
        * 1000
        / target_tbn
    )

    speed_delta = source_safe_duration_ms / target_safe_duration_ms
    speed_delta_for_positon = target_safe_duration_ms / source_safe_duration_ms

    # Calculate start delta
    retimed_start = (
        source_frame_info[source_start_frame]["pts_ms"] * speed_delta_for_positon
    )
    start_delta = target_frame_info[target_start_frame]["pts_ms"] - (retimed_start)

    # Print commands to run and run them
    print(
        "I'm going to run this command, but you can copy-paste it to run it yourself:",
        end="\n\n",
    )

    output_path = f"{os.path.splitext(target_path)[0]}_synced.{output_extension}"
    ffmpeg_command = sync_command(
        ffmpeg_script,
        source_path,
        speed_delta,
        start_delta + ARGS.shift_ms,
        end_filter,
        output_codec_args,
        output_path,
    )

    print(command_line(ffmpeg_command), end="\n\n")

    subprocess.run(ffmpeg_command, check=True, stdin=subprocess.DEVNULL)

    open_folder(os.path.dirname(target_path))

    # Clean frame directories?
    clean_frame_dir = input("Do you want to clean frame directories? [Y/N]: ")

    if clean_frame_dir.lower() == "y":
        delete_frame_cache_files(source_frames_folder)
        delete_frame_cache_files(target_frames_folder)


if __name__ == "__main__":
    run_cli(main)
