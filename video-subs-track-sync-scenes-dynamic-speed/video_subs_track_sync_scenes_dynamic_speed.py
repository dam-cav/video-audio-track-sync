# source - right language wrong timing
# target - wrong language right timing

import argparse
import itertools
import os
import re
import subprocess
import sys
import webbrowser

import pysubs2
from PIL import Image

# Lets "python script.py" find the common package; PyInstaller bundles it anyway.
sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), ".."))
from common.speeds import MIN_GAP_S, end_speed
from common.twins import (
    IMAGE_HASHES,
    add_manual_twins,
    describe_frame_infos,
    drop_stray_pairs,
    find_twin_frames,
    image_hash,
)
from common.utils import (
    delete_frame_cache_files,
    ffprobe_path,
    format_time,
    get_duration,
    get_fps,
    get_tbn,
    open_folder,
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
                        "hash": hash,
                    }
                )

    return frame_info


def frame_index_to_timecodes(
    pairs, source_frame_infos, target_frame_infos, source_fps, target_fps
):
    timecodes = []
    for pair in pairs:
        current_source_frame = source_frame_infos[pair["main"]]
        matching_target_frame = target_frame_infos[pair["twin"]]

        # [MS SOURCE, MS TARGET] pair:
        # first of the pair
        # current_source_frame['pts_ms']
        # second of the pair
        # matching_target_frame['pts_ms']
        timecodes.append(
            [current_source_frame["pts_ms"], matching_target_frame["pts_ms"]]
        )

    return timecodes


def find_bounds_and_interpolate(pairs, ms):
    """Map a source time to the target, extrapolating past the first and last pair."""
    for lower, upper in itertools.pairwise(pairs):
        if ms < upper[0]:
            break
    # Past the last pair the loop ends on the last segment, before the first on the first
    time_diff_ratio = (ms - lower[0]) / (upper[0] - lower[0])
    return lower[1] + time_diff_ratio * (upper[1] - lower[1])


def end_timecode(timecodes, source_end):
    """The pair for the end of the source, source_end ms, at the speed of the last
    pairs (see end_speed); the first timecode is not a pair but the start at speed 1."""
    last_source, last_target = timecodes[-1]
    speed = end_speed(timecodes[1:], MIN_GAP_S * 1000)
    return [source_end - 1, (source_end - last_source) * speed + last_target - 1]


def process_subtitles(input_file, output_file, pairs):
    subs = pysubs2.load(input_file)

    for line in subs:
        line.start = int(find_bounds_and_interpolate(pairs, line.start))
        line.end = int(find_bounds_and_interpolate(pairs, line.end))

    # Lines that fall before the start of the target are cut off with it
    subs.events = [line for line in subs if line.end > 0]
    for line in subs:
        line.start = max(0, line.start)

    # Save the modified subtitle file
    subs.save(output_file)

    return output_file


def main():
    parser = argparse.ArgumentParser(
        description="Fit the source subtitles to the target video scene by scene, following speed changes and missing scenes."
    )

    parser.add_argument(
        "-sp", "--source-path", help="video with wrong timing", default="INPUT"
    )
    parser.add_argument(
        "-tp", "--target-path", help="video with right timing", default="INPUT"
    )
    parser.add_argument(
        "-ssp", "--source-sub-path", help="subtitles with wrong timing", default="INPUT"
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
    source_sub_path = ARGS.source_sub_path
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
    source_duration = get_duration(source_path, ffprobe)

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
    open_folder(source_frames_folder)
    source_frame_info = capture_frame_info(
        video_path=source_path,
        output_folder=source_frames_folder,
        frame_diff=frame_diff_percentage,
        video_tbn=source_tbn,
        video_fps=source_fps,
        video_pos_per_frame=source_pos_per_frame,
        ffmpeg_script=ffmpeg_script,
        hash_name=ARGS.image_hash,
    )
    open_folder(target_frames_folder)
    target_frame_info = capture_frame_info(
        video_path=target_path,
        output_folder=target_frames_folder,
        frame_diff=frame_diff_percentage,
        video_tbn=target_tbn,
        video_fps=target_fps,
        video_pos_per_frame=target_pos_per_frame,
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
        twins, source_frame_info, target_frame_info, source_fps, target_fps
    )

    # Build html to show pairs in the browser
    with open("test.html", "w"):
        pass
    with open("test.html", "a") as pair_preview_file:
        for pair_index, pair in enumerate(twins):
            old_time = timecodes[pair_index][0] / 1000
            new_time = timecodes[pair_index][-1] / 1000
            old_time_string = format_time(old_time)
            new_time_string = format_time(new_time)

            pair_preview_file.write(
                """
            <div style="min-height: 450px;">
                <h1>Association index {pair_index}</h1>
                <img src="{source_frames_folder}/img{source_index:05d}.jpg" loading="lazy" style="width: 48%;">
                <img src="{target_frames_folder}/img{target_index:05d}.jpg" loading="lazy" style="width: 48%;">
                <p>{old_frame_index}frame {old_sample}ms ({old_time}) --> {new_sample}ms ({new_time})</p>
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

    # Initial timecode to cut off the beginning
    new_start_timecode = timecodes[0][0] - timecodes[0][1]
    timecodes.insert(0, [new_start_timecode, 1])

    # Final timecode to keep the speed of the last pairs until the end
    timecodes.append(end_timecode(timecodes, source_duration * 1000))

    # Generate subtitles, force them to be srt
    output_sub_path = process_subtitles(
        source_sub_path, source_sub_path + ".srt", timecodes
    )

    # Open folder with results
    open_folder(os.path.dirname(output_sub_path))
    print(f"The output file name is {os.path.basename(output_sub_path)}")

    # Clean frame directories?
    clean_frame_dir = input("Do you want to clean frame directories? [Y/N]: ")

    if clean_frame_dir.lower() == "y":
        delete_frame_cache_files(source_frames_folder)
        delete_frame_cache_files(target_frames_folder)


if __name__ == "__main__":
    run_cli(main)
