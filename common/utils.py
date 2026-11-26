import os
import platform
import subprocess


def open_folder(path):
    if platform.system() == "Windows":
        subprocess.Popen(["explorer", path])
    elif platform.system() == "Linux":
        # Adjust this line for the file manager in your Linux distribution.
        subprocess.Popen(["xdg-open", path])
    else:
        print("Unsupported operating system")


def delete_frame_cache_files(directory_path):
    # List all files in the directory
    files = os.listdir(directory_path)

    # Delete the frame images and the scene time files written by ffmpeg
    for file in files:
        if (file.startswith("img") and file.endswith(".jpg")) or file in (
            "time.txt",
            "start_time.txt",
            "end_time.txt",
        ):
            file_path = os.path.join(directory_path, file)
            os.remove(file_path)


def get_fps(video_path):
    print("Getting video fps via ffprobe...")
    fps_cmd = f'ffprobe -loglevel quiet -v error -select_streams v:0 -of default=noprint_wrappers=1:nokey=1 -show_entries stream=r_frame_rate "{video_path}"'
    fps = subprocess.check_output(fps_cmd, shell=True, universal_newlines=True)
    fps_numerator = fps.strip().split("/")[0]
    fps_denominator = fps.strip().split("/")[1]
    return round(float(fps_numerator) / float(fps_denominator), 3)


def get_tbn(video_path):
    print("Getting video tbn via ffprobe...")
    tbn_cmd = f'ffprobe -loglevel quiet -v error -select_streams v:0 -of default=noprint_wrappers=1:nokey=1 -show_entries stream=time_base "{video_path}"'
    tbn = subprocess.check_output(tbn_cmd, shell=True, universal_newlines=True)
    tbn_int_string = tbn.strip().split("/")[1]
    return int(tbn_int_string)


def get_duration(video_path):
    print("Getting video duration via ffprobe...")
    duration_cmd = f'ffprobe -v error -show_entries format=duration -of default=noprint_wrappers=1:nokey=1 "{video_path}"'
    duration = subprocess.check_output(
        duration_cmd, shell=True, universal_newlines=True
    )
    return float(duration)


def get_audio_hz(video_path):
    print("Getting audio hz via ffprobe...")
    hz_cmd = f'ffprobe -v error -select_streams a:0 -show_entries stream=sample_rate -of default=noprint_wrappers=1:nokey=1 "{video_path}"'
    hz = subprocess.check_output(hz_cmd, shell=True, universal_newlines=True)
    return int(hz)


def get_audio_ext(video_path):
    print("Getting video audio extension via ffprobe...")
    audio_ext_cmd = f'ffprobe -v error -select_streams a:0 -show_entries stream=codec_name -of default=noprint_wrappers=1:nokey=1 "{video_path}"'
    audio_ext = subprocess.check_output(
        audio_ext_cmd, shell=True, universal_newlines=True
    )
    return audio_ext.strip()


def format_time(seconds):
    """Format seconds as HH:MM:SS."""
    seconds = int(seconds)
    return f"{seconds // 3600:02d}:{seconds // 60 % 60:02d}:{seconds % 60:02d}"
