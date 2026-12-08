# From a reference clip to an editable scene plan

This is the first example for
[gflow-cli #1644](https://github.com/ffroliva/gflow-cli/issues/1644).
A short original paper-bridge illustration supplies the pacing. The new story
shows a different situation, how to keep a charging cable from falling off a
desk. The clip plan works with the existing movie manifest parser.

- [report.json](report.json) records what is on screen and what is said, with
  the original cut points in seconds. The narration starting at 0.35s crosses
  the cut at 1.8s.
- [story.json](story.json) holds the editable shots. The `inspired_by` values
  refer to beat IDs in the report. Narration stays here as an editorial note.
- [movie.toml](movie.toml) is the corresponding gflow shot plan. It uses
  stock manifest fields and leaves the reference notes and narration in the
  editable story.

## Preview and edit

From this directory, use `uv` to preview the checked-in manifest.

```sh
uv run gflow movie run movie.toml --out-dir out/clips --dry-run
```

It should report four pending text-to-video operations. The example's
`project` is a placeholder. The dry run works without a profile and doesn't
submit any generation. It prints the plan, including model and duration.
A live quote is a separate step.

Create the ignored `out/` directory and copy `story.json` to
`out/my-story.json`. Change the `attach` shot's duration from 6 to 8, then
export and preview it as a new run. A new manifest filename or directory
gives this run its own state file. The `attach` line should show 8s and be
pending, even if the earlier run completed that shot.

```sh
uv run python export_movie.py out/my-story.json out/retimed/movie.toml
uv run gflow movie run out/retimed/movie.toml --out-dir out/retimed/clips --dry-run
```

Choose another unused manifest path and clip directory for each retiming
of a completed shot.

Use manifest fields such as `camera`, `lighting` and `negative` on each
shot, and `style.palette` for the whole movie. You can omit optional fields
such as `model`. The exporter validates the result with the movie manifest
parser before writing it.

To inspect the frame and audio evidence, render the original illustration
on macOS. This optional step needs ffmpeg, the `say` voice Samantha, and
Pillow 10.1 or newer. It writes the MP4, stills, and audio under `out/reference/`.

```sh
uv run --with "Pillow>=10.1" python render_reference.py out/reference
```

The report and story use an illustrative format. The `inspired_by` links let
an editor change the shot order while retaining the original reference beats.
For a live run in a new Flow project, copy the edited story into its own
directory under `out/`, for example `out/project-b/story.json`, and set
`project` in that copy to the new Flow project ID. Export and preview it
using a fresh manifest and clip directory so it has its own run state.

```sh
uv run python export_movie.py out/project-b/story.json out/project-b/movie.toml
uv run gflow movie run out/project-b/movie.toml --out-dir out/project-b/clips --dry-run
```

After checking the plan, run without `--dry-run` with a signed-in gflow
profile. The live run writes a sibling `movie-state.json` for resuming
that run.
Keep the checked-in `movie.toml` as the reference export.
