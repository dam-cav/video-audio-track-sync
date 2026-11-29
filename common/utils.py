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
    """Seconds from the start of the file to that of its first audio track.

    ffmpeg moves every stream back by the start of the file (that of its first
    stream), so frame times count from there, not from 0."""
    print("Getting audio start time via ffprobe...")
    audio = probe(
        ffprobe,
        video_path,
        "-select_streams",
        "a:0",
        "-show_entries",
        "stream=start_time",
    )
    file = probe(ffprobe, video_path, "-show_entries", "format=start_time")
    if "N/A" in (audio, file):
        return 0.0
    return float(audio) - float(file)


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


def get_audio_channels(video_path, ffprobe="ffprobe"):
    """Number of channels of the first audio track."""
    print("Getting audio channels via ffprobe...")
    return int(
        probe(
            ffprobe,
            video_path,
            "-select_streams",
            "a:0",
            "-show_entries",
            "stream=channels",
        )
    )


def get_audio_bitrate(video_path, ffprobe="ffprobe"):
    """Bit rate of the first audio track in bit/s, or None when unknown.

    Matroska and WebM do not store it: then it is the size of the audio packets
    over their duration."""
    print("Getting audio bit rate via ffprobe...")
    rate = probe(
        ffprobe,
        video_path,
        "-select_streams",
        "a:0",
        "-show_entries",
        "stream=bit_rate",
    )
    if rate.isdigit():
        return int(rate)
    packets = probe(
        ffprobe, video_path, "-select_streams", "a:0",
        "-show_entries", "packet=size,pts_time",
    ).split()  # fmt: skip
    sizes = [int(value) for value in packets[1::2] if value.isdigit()]
    times = [float(value) for value in packets[0::2] if value != "N/A"]
    if len(times) < 2 or max(times) <= min(times):
        return None
    return round(sum(sizes) * 8 / (max(times) - min(times)))


LOSSLESS_CODECS = ("flac", "alac", "wavpack", "tta", "truehd", "mlp", "ape")
OPUS_RATES = (48000, 24000, 16000, 12000, 8000)


def output_audio_format(
    codec, bitrate, channels, hz, forced_codec=None, forced_kbps=None
):
    """How to encode the result so that it is not worse than the source audio.

    A lossless source gives FLAC. A lossy one gives Opus at 1.25 times its bit
    rate: Opus is at least as good as the usual lossy codecs at the same rate,
    and the margin covers the loss of encoding again. forced_codec ("opus" or
    "flac") and forced_kbps (Opus kb/s) override the choice.

    Returns the file extension, the ffmpeg encoder arguments and a filter for
    the end of the audio filter chain ("" when none is needed).
    """
    lossless = codec.startswith("pcm_") or codec in LOSSLESS_CODECS
    if forced_codec == "flac" or (
        forced_codec is None and forced_kbps is None and lossless
    ):
        return "flac", ["-c:a", "flac"], ""
    if forced_kbps:
        kbps = forced_kbps
    elif bitrate and not lossless:
        kbps = -(-bitrate * 1.25 // 8000) * 8
    else:
        # unknown or lossless source: transparent Opus
        kbps = 128 * channels
    # the range libopus takes
    kbps = int(min(max(kbps, 16 * channels), 256 * channels))
    args = ["-c:a", "libopus", "-b:a", f"{kbps}k"]
    if hz not in OPUS_RATES:
        args += ["-ar", "48000"]
    # libopus rejects layouts like 5.1(side)
    return "opus", args, "aformat=channel_layouts=7.1|5.1|stereo|mono"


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
