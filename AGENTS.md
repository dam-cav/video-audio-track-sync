# Working on this project

House rules. They override any default behaviour of the agent.

## Talking

- Speak to the developer in their native language. Code, comments, commit messages, UI strings and docs are in English.
- When asked a question or shown a problem, answer and stop; apply a fix only when asked.
- Report outcomes plainly: failing tests, skipped steps and unverified parts are stated as such.

## Commits

- No `Co-Authored-By` or other attribution lines.
- Message at most 60 characters, imperative, no body unless really needed.
- One commit per self-contained step; never bundle unrelated changes.
- Commit after each step without being asked; push only when asked.

## Code

- Keep it simple: no abstractions, options or dependencies that the feature does not need.
  Less code that does the job beats a flexible design for needs that are not there.
- Every change comes with tests where the code can be tested.
- Indentation: 2 spaces for Kotlin, JS, TS, HTML, CSS, YAML and similar. Go uses `gofmt` as is.
  Ruby and Python follow their standard formatters.
- Run the linter and formatter of each language before committing; a project without one gets
  one set up in the first commit that touches that language.
- Toolchains are pinned with mise (`mise.toml`); run tools through `mise x --`, never rely on
  whatever happens to be on the PATH.

## CLI

- Every application that can sensibly be driven without a screen exposes its functions from the
  command line too: subcommands, plain or JSON output, meaningful exit codes. A human can script
  it and an agent can operate it without the GUI. `-h` and `--help` always print the usage, at
  the top level and for every subcommand.

## Verifying

- Before saying a change is done: tests, lint and a build of the artefacts the owner will
  actually run (binary, APK, image, ...).
- When something looks broken, find the cause before changing state: a symptom that matches a
  known failure may have another cause.
- Do not launch GUI programs or touch the owner's running processes on the dev machine during
  tests when it can be avoided; never kill processes by a pattern that may match your own shell.

## UI (when the project has one)

- Beautiful but simple and fast: solid colours, clean spacing, good typography. No gradients,
  shadows, flashy effects or costly animations, unless the project is purely aesthetic.
- Fast on old or cheap devices: no heavy frameworks for small pages, no needless work on the UI thread.
- Light and dark themes both readable; test contrast where possible.
- Controls that belong together are aligned and centred.
- Desktop apps work from the keyboard wherever it makes sense: what a user expects to work
  does (arrows move between items in lists, tables and menus, Enter activates, Escape closes,
  shortcuts for the common actions). Tab through everything is not keyboard support.
- Anything that is not a web site shows which version is running somewhere, even out of the way
  (an About dialog, a footer): release version, and commit or build date for development builds.

## Project specifics

- Targets are Windows and Debian/Ubuntu: end users run the PyInstaller builds that the GitHub
  Actions workflows produce on every push to `master`/`dev`. Development happens on Linux; file
  paths, shell quoting and the "open folder" helper must work on both.
- Three standalone CLI scripts, one folder each with its own `requirements.txt` and `.spec`,
  sharing the `common` package. Each script puts the repo root on `sys.path` so that
  `python script.py` finds `common`; PyInstaller finds it through `pathex=['..']` in the `.spec`
  files. Both the frozen build and the source run must keep working.
- `common` must stay importable without third-party packages: the fixed-speed script has none.
- Naming used throughout: *source* is the video with the right language but wrong timing (its
  audio or subtitles get retimed), *target* is the video with the right timing.
- The scripts are interactive: they dump scene-change frames to `SOURCE_FRAMES/` and
  `TARGET_FRAMES/` in the current directory and ask the user to pick frames by the number in
  the file name (1-based, while the internal lists are 0-based).
- ffmpeg/ffprobe, rubberband and ImageMagick are external binaries the user installs; they are
  not Python dependencies and are not bundled in the builds.
- ImageMagick 6 and later must work: version 7 has the `magick` command, 6 (still the one in
  Ubuntu 24.04) only the standalone tools such as `mogrify`.
- The dynamic audio script drives rubberband through `--timemap`: a text file with one
  `source_sample target_sample` pair per line, in samples at the source audio rate, both
  columns strictly increasing. The subtitle script uses the same pairs in milliseconds.
- rubberband cannot jump over a target scene missing from the source: it maps whole chunks of
  a few hundred samples and drops a pair in the same chunk as the next one (`mapPeaks`, still
  so in 4.0), stretching the audio before the gap over it. The parts between missing scenes
  are stretched one by one and joined with ffmpeg; never put two pairs that close.
- Audio goes through one lossy encoding only, at the end, chosen by `output_audio_format` from
  the source (Opus at 1.25x its bit rate, FLAC if lossless); intermediate files are 32-bit float
  WAV. libopus only accepts 48/24/16/12/8 kHz and a limited set of channel layouts: hence the
  `-ar 48000` and the `aformat` at the end of the filter chain when encoding Opus.
- rubberband stretches each channel on its own by default, which makes the channels of a
  (near-mono) stereo track drift apart: the CLI gets `--centre-focus`, the ffmpeg filter
  `channels=together`.
- Stay on rubberband's default R2 engine: R3 (`-3`) does not follow `--timemap` (it ignores
  missing scenes and lags behind speed changes). R2 loses well under 1 dB with real timemaps.
