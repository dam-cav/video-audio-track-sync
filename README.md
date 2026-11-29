# video-audio-track-sync

Scripts that stretch and trim the audio (or the subtitles) of a source video to match the timing of a target video.

A common use case is taking the audio of a video in one language and fitting it to the same video in another language that has better picture quality and may contain extra scenes missing from the first one.

Naming used below and in the code:

- **source**: the video with the right language but the wrong timing; its audio or subtitles get retimed.
- **target**: the video with the right timing.

## What it does

- Detects scene changes in both videos with ffmpeg and saves a frame for each one in `SOURCE_FRAMES/` and `TARGET_FRAMES/` (in the current directory).
- Asks you to pick a pair of matching frames near the start and one near the end, using the number in the file name.
- Stretches and trims the source audio (or subtitles) so that it fits the target video.

## Scripts

Every script prints its options with `-h` / `--help`.

### `video_audio_track_sync_scenes_fixed_speed`

- Looks for scene changes only in the first and last minutes of both videos (`-efsm`, 15 by default).
- Stretches the audio at a single fixed speed, the ratio between the durations of the two picked segments.
- Trims or pads the beginning of the source audio so that the start pair lines up.
- Writes `<target name>_synced.opus` (or `.flac`, see below) next to the target video.

Simpler and faster; use it when the two videos have the same scenes and differ only in speed and start offset.

![fixed_speed_image](docs/video_audio_track_sync_scenes_fixed_speed.png)

```
video_audio_track_sync_scenes_fixed_speed -sp source.mkv -tp target.mkv
```

### `video_audio_track_sync_scenes_dynamic_speed`

- Detects scene changes over the whole videos and matches the scenes in between the picked pairs by image similarity.
- Shows the matched pairs in a browser page, where wrong ones can be spotted and removed by index.
- Retimes the audio scene by scene with rubberband, so it can follow speed changes and scenes missing from one of the videos (within limits).
- Writes the retimed audio next to the target video, named after it (`.opus` or `.flac`, see below).

Use it when the videos have different or varying speeds, or scenes missing from either of them.

![dynamic_speed_image](docs/video_audio_track_sync_scenes_dynamic_speed.png)

```
video_audio_track_sync_scenes_dynamic_speed -sp source.mkv -tp target.mkv
```

`-scb` / `-tcb` trim black borders from the source / target frames before comparing them (needs ImageMagick).

`-ih` picks how frames are compared (`average8` by default). `dhash16` finds more matching frames and copes better with changes in brightness, contrast or black borders between the two versions.

A stretch between two pairs that is more than 15% longer in the target than the typical ratio of the episode is taken as a target scene the source lacks. Those scenes, including a target that starts before the source, are silent by default; `-ms target` fills them with the audio of the target instead, brought to the loudness of the source audio.

The frame pairs do not tell where the source cuts between the last pair before such a scene and the first one after it. When the missing scene is long enough, that piece of source audio plays twice: right after the first pair and again ending on the second; one of the two is in the right place, the other may hold a few words early or late around the cut. When it is too short for that, the script looks at the source frames in that piece, five a second, and splits it where they start to look like the scene after the gap.

Some files have their audio a little late or early compared to their own picture, which the frame pairs cannot see. The script compares the retimed audio with the audio of the target, as dubs share music and effects. That tells how far apart the two audios are, not which file is off: when they differ by more than 80 ms, it asks whether the target (move the source audio to match it) or the source (leave it where the pairs put it) is right. `-ar target|source` answers in advance; `source` skips the comparison.

The fixed-speed script does not measure it: `-sm <ms>` moves its result by hand, negative for earlier (`-sm -500` for a source audio half a second late).

### Audio output

Both audio scripts encode the result once, at the end, so that it is not worse than the source audio: Opus at 1.25 times the bit rate of a lossy source (Opus at least matches the usual lossy codecs at the same rate), FLAC for a lossless one. The dynamic script keeps everything in between as uncompressed WAV. `-oc opus|flac` forces the codec and `-ob <kb/s>` the Opus bit rate.

### `video_subs_track_sync_scenes_dynamic_speed`

Same matching as `video_audio_track_sync_scenes_dynamic_speed` (`-ih` included), but it retimes a subtitle file instead of the audio. The output is always SubRip: `<subtitle path>.srt`.

```
video_subs_track_sync_scenes_dynamic_speed -sp source.mkv -tp target.mkv -ssp source.ass
```

## Required software

The scripts call these programs, which must be installed separately (or passed by path with the `-ff`, `-rb`, `-im` options):

- **[ffmpeg](https://ffmpeg.org/) 5.1 or later** and **ffprobe** (all scripts): scene detection, video information and audio conversion. The fixed-speed script uses ffmpeg's `rubberband` filter, so ffmpeg must be built with librubberband (the Debian/Ubuntu package is).
- **[rubberband](https://breakfastquay.com/rubberband/)** command line tool (dynamic-speed audio script): applies the scene-by-scene speed changes.
- **[ImageMagick](https://imagemagick.org/) 6 or later** (only for `-scb` / `-tcb`): removes black borders from the frames. Version 7 is used through `magick` when it is on the `PATH`, otherwise the standalone `mogrify` of version 6; `-im` takes the path of either.

On Debian/Ubuntu:

```
sudo apt install ffmpeg rubberband-cli imagemagick
```

On Windows, download the builds from the sites above and put them on the `PATH`.

## Download

The GitHub Actions workflows build each script with PyInstaller on every push to `master` and `dev`; the builds are attached to the workflow runs as artifacts.

## Development

The toolchain is pinned with [mise](https://mise.jdx.dev/) in `mise.toml`, which also creates a virtualenv in `.venv`:

```
mise install
mise x -- pip install -r requirements-dev.txt
mise x -- python video-audio-track-sync-scenes-dynamic-speed/video_audio_track_sync_scenes_dynamic_speed.py --help
```

`requirements-dev.txt` pulls in the dependencies of all the scripts plus the test tools.

Tests, lint and formatting:

```
mise x -- python -m pytest
mise x -- ruff check .
mise x -- ruff format .
```

The tests that probe real media need `ffmpeg` and `ffprobe` on the `PATH` and are skipped otherwise.

## License

GPL-3.0, see [LICENSE](LICENSE).
