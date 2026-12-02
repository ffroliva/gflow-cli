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

From this directory, preview the checked-in manifest with a stock gflow CLI.

```sh
gflow movie run movie.toml --dry-run
```

It should report four pending text-to-video operations. The example's
`project` is a placeholder. The dry run works without a profile and doesn't
submit any generation. It prints the plan, including model and duration.
A live quote is a separate step.

Copy `story.json` to `my-story.json`, change the `attach` shot's duration from
6 to 8, then export and preview again. The `attach` line should now show 8s.
The other shots keep their lengths and IDs.

```sh
python3 export_movie.py my-story.json my-movie.toml
gflow movie run my-movie.toml --dry-run
```

To inspect the frame and audio evidence, render the original illustration
locally. This optional step uses Pillow, ffmpeg and the macOS `say` voice
Samantha. It writes the MP4 and stills under the supplied output directory.

```sh
python3 render_reference.py reference-output
```

The report and story fields here are proposals for discussion. In particular,
a stable beat ID lets an editor move a cut while retaining the link from the
new shot back to the reference. The stock manifest stays the executable
format on the other side of that edit.
