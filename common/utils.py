import os
import platform
import shlex
import subprocess
import sys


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


def command_line(cmd):
    """Command as a string to show to the user, quoted for the current OS."""
    return subprocess.list2cmdline(cmd) if os.name == "nt" else shlex.join(cmd)


def ffprobe_path(ffmpeg):
    """The ffprobe next to the given ffmpeg, or the one on the PATH."""
    directory, name = os.path.split(ffmpeg)
    if not directory or "ffmpeg" not in name:
        return "ffprobe"
    return os.path.join(directory, name.replace("ffmpeg", "ffprobe"))


def probe(ffprobe, video_path, *args):
    """Run ffprobe on a file and return its bare output."""
    return subprocess.check_output(
        [
            ffprobe, "-v", "error", *args,
            "-of", "default=noprint_wrappers=1:nokey=1", str(video_path),
        ],
        text=True,
    ).strip()  # fmt: skip


def get_fps(video_path, ffprobe="ffprobe"):
    print("Getting video fps via ffprobe...")
    fps = probe(
        ffprobe,
        video_path,
        "-select_streams",
        "v:0",
        "-show_entries",
        "stream=r_frame_rate",
    )
    fps_numerator, fps_denominator = fps.split("/")
    return float(fps_numerator) / float(fps_denominator)


def get_tbn(video_path, ffprobe="ffprobe"):
    print("Getting video tbn via ffprobe...")
    tbn = probe(
        ffprobe,
        video_path,
        "-select_streams",
        "v:0",
        "-show_entries",
        "stream=time_base",
    )
    # Ticks per second: the inverse of the time base, which is not always 1/N
    numerator, denominator = tbn.split("/")
    return int(denominator) / int(numerator)


def get_duration(video_path, ffprobe="ffprobe"):
    print("Getting video duration via ffprobe...")
    return float(probe(ffprobe, video_path, "-show_entries", "format=duration"))


def get_audio_hz(video_path, ffprobe="ffprobe"):
    print("Getting audio hz via ffprobe...")
    return int(
        probe(
            ffprobe,
            video_path,
            "-select_streams",
            "a:0",
            "-show_entries",
            "stream=sample_rate",
        )
    )


def get_audio_start(video_path, ffprobe="ffprobe"):
    """Time in seconds at which the first audio track starts."""
    print("Getting audio start time via ffprobe...")
    start = probe(
        ffprobe,
        video_path,
        "-select_streams",
        "a:0",
        "-show_entries",
        "stream=start_time",
    )
    return 0.0 if start == "N/A" else float(start)


def get_audio_ext(video_path, ffprobe="ffprobe"):
    print("Getting video audio extension via ffprobe...")
    return probe(
        ffprobe,
        video_path,
        "-select_streams",
        "a:0",
        "-show_entries",
        "stream=codec_name",
    )


def format_time(seconds):
    """Format seconds as HH:MM:SS."""
    seconds = int(seconds)
    return f"{seconds // 3600:02d}:{seconds // 60 % 60:02d}:{seconds % 60:02d}"


def run_cli(main):
    """Run a script's main(), turning failures of external commands into an
    error message and exit code 1."""
    try:
        main()
    except subprocess.CalledProcessError as error:
        sys.exit(
            f"Command failed with exit code {error.returncode}: {command_line(error.cmd)}"
        )
    except FileNotFoundError as error:
        sys.exit(f"Not found: {error.filename}")
    except KeyboardInterrupt:
        sys.exit(130)
