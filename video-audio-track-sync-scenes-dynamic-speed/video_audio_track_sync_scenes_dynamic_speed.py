# source - right language wrong timing
# target - wrong language right timing

import argparse
import math
import os
import re
import shutil
import subprocess
import sys
import webbrowser
from pathlib import PureWindowsPath

import imagehash
from PIL import Image

# Lets "python script.py" find the common package; PyInstaller bundles it anyway.
sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), ".."))
from common.twins import describe_frame_infos, find_twin_frames
from common.utils import (
    delete_frame_cache_files,
    get_audio_ext,
    get_audio_hz,
    get_duration,
    get_fps,
    get_tbn,
    open_folder,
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
        ]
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
    audio_samples_per_frame,
    ffmpeg_script,
):
    print("Getting video new scene frame information via ffmpeg...")
    ffmpeg_cmd = (
        f'{ffmpeg_script} -loglevel quiet -i "{video_path}" '
        f"-filter_complex \"select='gt(scene,{frame_diff / 100})',metadata=print:file={output_folder}/time.txt\" "
        f'-vsync vfr "{output_folder}/img%05d.jpg"'
    )
    subprocess.run(ffmpeg_cmd, shell=True)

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
                audio_sample = audio_samples_per_frame * (pts / video_pos_per_frame)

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
                    hash = imagehash.average_hash(img)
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
    pairs,
    source_frame_infos,
    target_frame_infos,
    source_fps,
    target_fps,
    source_audio_samples_per_frame,
):
    timecodes = []
    for pair in pairs:
        current_source_frame = source_frame_infos[pair["main"]]
        matching_target_frame = target_frame_infos[pair["twin"]]

        # first of the pair
        original_audio_sample_index = int(current_source_frame["audio_sample"])
        # second of the pair
        second_using_target_fps = matching_target_frame["index"] / target_fps
        corresponding_fps_in_source = round(second_using_target_fps * source_fps)
        new_audo_sample_index = round(
            source_audio_samples_per_frame * corresponding_fps_in_source
        )

        timecodes.append([original_audio_sample_index, new_audo_sample_index])

    return timecodes


def write_timemap(path, timecodes):
    """Write the source/target sample pairs in the format of rubberband --timemap."""
    with open(path, "w") as out_file:
        out_file.writelines(f"{pair[0]} {pair[1]}\n" for pair in timecodes)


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

    parser.add_argument("-ff", "--ffmpeg", help="ffmpeg binary path", default="ffmpeg")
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
    rubberband_script = ARGS.rubberband

    source_path = ARGS.source_path
    target_path = ARGS.target_path
    source_cut_borders = ARGS.source_cut_borders
    target_cut_borders = ARGS.target_cut_borders
    mogrify = mogrify_command(ARGS.imagemagick)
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

    timemap_path = os.path.join(os.path.dirname(source_path), "timecodes.txt")

    # Create output folders if they don't exist
    os.makedirs(source_frames_folder, exist_ok=True)
    os.makedirs(target_frames_folder, exist_ok=True)

    # Clean frame directories
    delete_frame_cache_files(source_frames_folder)
    delete_frame_cache_files(target_frames_folder)

    source_audio_ext = get_audio_ext(source_path)

    # Get FPS and TBN for the source video
    source_fps = get_fps(source_path)
    source_tbn = get_tbn(source_path)
    source_pos_per_frame = source_tbn / source_fps
    source_audio_hz = get_audio_hz(source_path)
    source_audio_samples_per_frame = source_audio_hz / source_fps
    source_duration = get_duration(source_path)

    # Get FPS and TBN for the target video
    target_fps = get_fps(target_path)
    target_tbn = get_tbn(target_path)
    target_pos_per_frame = target_tbn / target_fps
    target_duration = get_duration(target_path)

    # Print the FPS and TBN for both videos
    print()
    print(
        f"Source video - FPS: {source_fps}, TBN: {source_tbn}, PPF: {source_pos_per_frame}, AUDIO_HZ: {source_audio_hz}"
    )
    print(
        f"Target video - FPS: {target_fps}, TBN: {target_tbn}, PPF: {target_pos_per_frame}",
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
        audio_samples_per_frame=source_audio_samples_per_frame,
        ffmpeg_script=ffmpeg_script,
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
        audio_samples_per_frame=0,
        ffmpeg_script=ffmpeg_script,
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

    # Re-add manual inserted twins
    if (
        twins[0]["main"] > source_start_frame
    ):  # if it was removed as a duplicate, re-add the manually provided safe start
        twins.insert(
            0, {"main": source_start_frame, "twin": target_start_frame, "distance": 0}
        )
    if (
        twins[-1]["main"] < source_end_frame
    ):  # if it was removed as a duplicate, re-add the manually provided safe end
        twins.append(
            {"main": source_end_frame, "twin": target_end_frame, "distance": 0}
        )

    # Timecodes
    timecodes = frame_index_to_timecodes(
        twins,
        source_frame_info,
        target_frame_info,
        source_fps,
        target_fps,
        source_audio_samples_per_frame,
    )

    # Build html to show pairs in the browser
    with open("test.html", "w"):
        pass
    with open("test.html", "a") as pair_preview_file:
        for pair_index, pair in enumerate(twins):
            old_time = timecodes[pair_index][0] / source_audio_hz
            new_time = timecodes[pair_index][-1] / source_audio_hz
            old_time_string = f"{math.floor(old_time / 3600):02d}:{math.floor(old_time / 60):02d}:{int(old_time % 60):02d}"
            new_time_string = f"{math.floor(new_time / 3600):02d}:{math.floor(new_time / 60):02d}:{int(new_time % 60):02d}"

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

    # Initial timecode to cut off the beginning
    new_start_timecode = timecodes[0][0] - timecodes[0][1]
    timecodes.insert(0, [new_start_timecode, 1])

    # Final timecode to keep the speed of the last safe segment until the end
    timecodes_last_index = len(timecodes) - 1
    last_safe_speed = (
        timecodes[timecodes_last_index][1] - timecodes[timecodes_last_index - 1][1]
    ) / (timecodes[timecodes_last_index][0] - timecodes[timecodes_last_index - 1][0])
    source_end = round(source_duration * source_audio_hz)
    new_end = round(
        ((source_end - timecodes[timecodes_last_index][0]) * last_safe_speed)
        + timecodes[timecodes_last_index][1]
    )
    timecodes.append([source_end - 1, new_end - 1])

    # For speedups > 1.5, instead of stretching the audio a lot, keep the same speed and silence the surplus
    previous_retiming = 1
    high_retime_index = 0
    append_retime_timecodes = []
    while high_retime_index < len(timecodes) - 1:
        current_retiming = (
            timecodes[high_retime_index][1] - timecodes[high_retime_index + 1][1]
        ) / (timecodes[high_retime_index][0] - timecodes[high_retime_index + 1][0])
        if current_retiming > 1.5:
            retimed_scene_with_target_previous_part = (
                timecodes[high_retime_index + 1][0] - timecodes[high_retime_index][0]
            ) * previous_retiming + timecodes[high_retime_index][1]
            append_retime_timecodes.insert(
                0,
                {
                    "index": high_retime_index + 1,
                    "pair": [
                        timecodes[high_retime_index + 1][0] - 1,
                        round(retimed_scene_with_target_previous_part),
                    ],
                },
            )  # watch out for chunks
            high_retime_index += 1
        else:
            previous_retiming = current_retiming
        high_retime_index += 1

    for retime in append_retime_timecodes:
        timecodes.insert(retime["index"], retime["pair"])

    write_timemap(timemap_path, timecodes)

    # Print commands to run
    print(
        "I'm going to run these commands, but you can copy-paste it to run it yourself:",
        end="\n\n",
    )

    ffmpeg_get_audio_command = f'{ffmpeg_script} -i "{source_path}" -vn -acodec copy "{source_path}.{source_audio_ext}"'
    print("--------------------------")
    print(ffmpeg_get_audio_command)
    print("--------------------------")

    ffmpeg_convert_audio_command = None
    if (
        source_audio_ext != "opus" and source_audio_ext != "wav"
    ):  # check here for format supported by rubberband
        if (
            source_audio_ext != "ac3"
            and source_audio_ext != "aac"
            and (
                source_audio_hz == 48000
                or source_audio_hz == 24000
                or source_audio_hz == 16000
                or source_audio_hz == 12000
                or source_audio_hz == 8000
            )
        ):
            # 48000hz
            # 24000hz
            # 16000hz
            # 12000hz
            # 8000hz
            ffmpeg_convert_audio_command = f'{ffmpeg_script} -i "{source_path}.{source_audio_ext}" -ar {source_audio_hz} -c:a libopus -b:a 320000 "{source_path}.opus"'
            print("--------------------------")
            print(ffmpeg_convert_audio_command)
            print("--------------------------")
            source_audio_ext = "opus"
        else:
            # 44100hz
            ffmpeg_convert_audio_command = f'{ffmpeg_script} -i "{source_path}.{source_audio_ext}" -ar {source_audio_hz} "{source_path}.wav"'
            print("--------------------------")
            print(ffmpeg_convert_audio_command)
            print("--------------------------")
            source_audio_ext = "wav"

    timing_difference_from_matching_start = target_duration / source_duration

    rubberband_command = (
        f"{rubberband_script} "
        f'--timemap "{timemap_path}" '
        f'-t {timing_difference_from_matching_start} "{source_path}.{source_audio_ext}" "{os.path.splitext(target_path)[0]}.{source_audio_ext}"'
    )
    print("--------------------------")
    print(rubberband_command)
    print("--------------------------")

    # Run commands
    subprocess.run(ffmpeg_get_audio_command, shell=True)
    print("--------------------------")
    if ffmpeg_convert_audio_command is not None:
        subprocess.run(ffmpeg_convert_audio_command, shell=True)
        print("--------------------------")

    subprocess.run(rubberband_command, shell=True)
    print("--------------------------")

    # Open folder with results
    open_folder(os.path.dirname(target_path))
    print(
        f"The output file name is {os.path.splitext(target_path)[0]}.{source_audio_ext}"
    )

    # Clean frame directories?
    clean_frame_dir = input("Do you want to clean frame directories? [Y/N]: ")

    if clean_frame_dir.lower() == "y":
        delete_frame_cache_files(source_frames_folder)
        delete_frame_cache_files(target_frames_folder)


if __name__ == "__main__":
    main()
