---
description: "A gflow-cli recipe for a talking-avatar video: one Google Flow character speaking across three camera angles, joined into one cut, with prompts and a script."
---

# Make a talking-avatar video with gflow

[![Avalyn, a Google Flow avatar made with gflow-cli: watch on YouTube](https://img.youtube.com/vi/4In3FZYw5S4/maxresdefault.jpg)](https://youtu.be/4In3FZYw5S4)

This recipe makes a short video like the one above: one consistent character speaking three lines across three camera angles, joined into one cut, with optional TV-style graphics on top. Every image and clip comes from Google Flow through gflow-cli, driven from the terminal or by an AI agent over MCP. Nobody clicks in the Flow UI, although some steps open a Chrome window that gflow drives.

The files to copy are in [`examples/avatar-video/`](https://github.com/ffroliva/gflow-cli/tree/develop/examples/avatar-video): the prompts and a script that runs every step.

## What you need

| Requirement | Why |
|---|---|
| A Google account with Flow access and 48 Flow credits | `--max-credits` caps the three video takes at 15 + 15 + 18 = 48 credits, so a run cannot spend more. Flow has quoted `omni-1.2-flash` at about 1 credit per second, so the takes usually cost less. Images use the daily image quota, not credits. |
| Python 3.11 to 3.14 and gflow-cli 0.115.0 or later, with the `chain` extra | `uv tool install "gflow-cli[chain]"` or `pip install "gflow-cli[chain]"`. The extra adds PyAV, which `gflow video assemble` needs to join the takes. |
| A signed-in gflow profile | `gflow auth login --browser chrome`, once per account |
| ffmpeg and ffprobe on `PATH` | The completeness and lip-sync checks read the takes with them. |
| A display | Creating the character and the reference-to-video takes open a visible Chrome window. |
| Bash (Git Bash on Windows) | The example script |
| A gflow-cli checkout (or a download of `examples/avatar-video/`) | The script and prompts are not in the installed package. The checkout also holds `skills/video-production/clip_qa.py`, the lip-sync check. |
| `python3` on `PATH` | The script reads gflow's JSON with it; set `PYTHON` if yours is called `python`. |
| Optional: Node 22 and pnpm | The TV overlay, rendered with Remotion. |

Check the account before you start:

```bash
gflow auth status
gflow credits user
gflow doctor
```

## Engines used

| Step | Engine | gflow command | Cost |
|---|---|---|---|
| Portrait and teaser still | Nano Banana 2 (`nano2`) on Flow | `gflow image t2i` | Image quota |
| Character: face, voice, personality | Flow Characters, voice Sulafat | `gflow character create` | None |
| Three spoken takes | Veo Omni 1.2 Flash (`omni-1.2-flash`), reference-to-video | `gflow video r2v --reference-entity` | Flow's quote, capped at 48 credits in total |
| Lip-sync and completeness check | ffmpeg and `clip_qa.py` | none | None |
| Joining the takes | PyAV (FFmpeg) | `gflow video assemble` | None |
| TV graphics (optional) | Remotion 4 | none | None |

## The structure

```text
examples/avatar-video/
├── make_video.sh          every step below, resumable
└── prompts/
    ├── portrait.txt       the face the character keeps
    ├── personality.txt    how the character carries itself
    ├── teaser.txt         a still of the character in the set
    ├── take1.txt          wide shot:   "Hi. I'm a Google Flow avatar, made with gflow."
    ├── take2.txt          medium shot: "Skip the UI. Let gflow's MCP drive Flow."
    └── take3.txt          close-up:    "Talk to your agent. It builds someone like me."
```

Run it all at once, from the root of a gflow-cli checkout:

```bash
PROFILE=my-profile OUT=avatar-out bash examples/avatar-video/make_video.sh
```

A step whose output file already exists is skipped, so a re-run after a failure does not pay again for a take that was saved. If Flow billed a take but the download failed, recover the clip with `gflow data media <id> --check` and `gflow download <id> --out avatar-out`, then rename the downloaded file to the take's name (`avatar-out/tk01.mp4` for take 1) before re-running; otherwise the script submits that take again. The script stops before joining the takes when the lip-sync check reports `DRIFT` or `REFUSED`; it does not check that every word was spoken or that the take ends on a silent hold, so watch each take (step 6) before you use the cut. It rebuilds the cut whenever a take is newer than it. The prompt files describe Avalyn; to use another name, set `AVATAR_NAME`, edit the prompts to match, and set a new `OUT` folder, because the script reuses every file already in the old one.

The steps below explain what the script does and how to change it. Run their commands from the same checkout root, in one shell:

```bash
export P=examples/avatar-video/prompts
mkdir -p avatar-out
```

## 1. Create a project and a portrait

```bash
PROJECT=$(gflow project create --name "Avalyn avatar" --json | python3 -c 'import json,sys; print(json.load(sys.stdin)["project_id"])')
gflow image t2i "$(cat $P/portrait.txt)" --model nano2 --aspect 1:1 \
  --project "$PROJECT" --out-file avatar-out/portrait.png
```

gflow names the file after the bytes Flow sends: if Flow returns a JPEG, the file is `avatar-out/portrait.jpg`, and step 2 takes that path.

The portrait is front-on, evenly lit, on a plain background, with a plain outfit and no jewellery or logos. Anything distinctive in it shows up in every take.

## 2. Create the character

```bash
gflow character create --project "$PROJECT" --name Avalyn \
  --image "$(ls -t avatar-out/portrait.* | head -1)" --voice Sulafat \
  --personality "$(cat $P/personality.txt)" --json > avatar-out/character.json
ENTITY=$(python3 -c 'import json; print(json.load(open("avatar-out/character.json"))["character"]["entity_id"])')
```

`gflow character voices` lists the voices. To lock the outfit as well as the face, add `--body-image` with a full or half-body image of the character. The teaser still from step 3 works for this, but it needs the character to exist first: after step 3, create a second character with the same options plus `--body-image "$(ls -t avatar-out/teaser.* | head -1)"` (the teaser can be saved as a JPEG too), and use its `entity_id` in the takes.

## 3. Make a teaser still

```bash
gflow image t2i "$(cat $P/teaser.txt)" --aspect 16:9 --project "$PROJECT" \
  --reference-entity "$ENTITY" --reference-entity-name Avalyn --out-file avatar-out/teaser.png
```

The still shows whether the character holds up in the set before any credits are spent. It also makes a thumbnail, with empty space on the right for a title.

## 4. Write lines that fit the take

Each take prompt follows the same order: style, setting, camera, the character's description, the spoken line, and what to avoid. The setting and the character's description are identical in every take; only the camera and the action change. That is what keeps the room and the person consistent across angles.

Three rules keep the voice whole and in sync:

- **At most 2.5 spoken words per second.** A 5-second take holds about 10 words. Above that, delivery rushes and the last words are cut. Count an acronym by how it is said: "MCP" is three syllables, so it costs more time than one word.
- **End every line with a silent hold** ("Then she smiles and holds the gaze in silence."). The take then ends on a closed mouth, not mid-word.
- **List what to avoid**: letterbox bars, on-screen text, captions, extra people, background music.

To say more, add another short take, or continue a clip with `gflow video extend`, rather than lengthening a line.

## 5. Generate the takes

```bash
take() { # take N SECONDS CAP
  gflow video r2v "$(cat $P/take$1.txt)" --project "$PROJECT" \
    --reference-entity "$ENTITY" --reference-entity-name Avalyn \
    --model omni-1.2-flash --duration "$2" --aspect 16:9 --max-credits "$3" \
    --out-file "avatar-out/tk0$1.mp4" --json > "avatar-out/tk0$1.json"
}
take 1 5 15
take 2 5 15
take 3 6 18
```

`--max-credits` makes gflow read Flow's quote first and refuse a take that would cost more (exit 45, nothing charged). `omni-1.2-flash` accepts any whole number of seconds from 3 to 15; other models accept fewer durations, so change the durations and caps with the model. Run one command per profile at a time; a second one on the same profile stops with exit 11.

## 6. Check each take

Two checks, both deterministic:

1. **The line is complete.** The last half second of the take should be close to silent (a silent hold), not speech. `ffmpeg -i avatar-out/tk01.mp4 -af silencedetect=noise=-32dB:d=0.25 -f null -` shows where speech ends. A take can also drop its last words and still end in silence, so listen to it against the prompt's line.
2. **The lips are in sync.** `python3 skills/video-production/clip_qa.py avatar-out` checks every take in the folder and prints, per take, a verdict (`fluid`, `DRIFT` or `CHECK`) followed by `sync=<lag>s r=<correlation>`, or `REFUSED` when a take is truncated or has no audio (re-download or regenerate it). It accepts a lag from −0.045 s to +0.125 s when `r` is at least 0.3. It judges a file as a single take only when its name is two letters and two digits (`tk01.mp4`), which is why the takes are named that way; the cut is skipped. When `r` is below 0.3, as on a wide shot where the face is small, the verdict ignores sync and can still say `fluid`: read `r` yourself, and watch that take.

A take with the audio late by `<lag>` seconds is fixed without a new generation:

```bash
ffmpeg -i avatar-out/tk02.mp4 -af "atrim=start=<lag>,asetpts=PTS-STARTPTS,apad" -c:v copy -c:a aac -shortest avatar-out/tk02_synced.mp4
```

Move the synced file over `tk02.mp4` and re-run `clip_qa.py`; it should report a lag near 0. Delete `avatar-out/cut.mp4` if you joined the takes already, because `assemble` refuses an existing output. In the video, one take came back 0.167 s late and measured 0.000 s after this fix.

## 7. Join the takes

```bash
gflow video assemble avatar-out/tk01.mp4 avatar-out/tk02.mp4 avatar-out/tk03.mp4 --out-file avatar-out/cut.mp4
```

`assemble` costs nothing. It trims each clip's audio to that clip's own length, so the sync measured on each take carries into the cut.

## 8. Add TV graphics (optional)

The title, live bug, camera labels, name lower third, captions, ticker and end card in the video come from the `FlowAvatarTV` composition in [gflow-cli-remotion](https://github.com/ffroliva/gflow-cli-remotion). Its README section *Avatar overlay: FlowAvatarTV* has the steps. In short:

1. Copy `cut.mp4` and its last frame into the composition's `public/flow-avatar/`.
2. Set the take boundaries and one caption cue per spoken phrase in `src/remotion/flow-avatar/timing.ts`, timed from `silencedetect`.
3. Render with `pnpm exec remotion render src/remotion/index.ts FlowAvatarTV out/flow-avatar-tv.mp4`.
4. Put the cut's own audio back on the render, so the sound is the one you measured:

```bash
ffmpeg -i out/flow-avatar-tv.mp4 -i cut.mp4 -map 0:v -map 1:a -c:v copy -af apad -c:a aac -shortest flow-avatar-tv-synced.mp4
```

Remotion's own audio track measured 43 ms late on this composition; after step 4 the audio matched the cut at 0 ms.

## Let an agent do it

With the MCP server connected (`gflow mcp setup`), an assistant such as Claude Code, Cursor or Codex can create the character, generate the takes and join them from a request like the one below. The lip-sync check is `clip_qa.py` in this repository, not an MCP tool, so that step needs an assistant with a shell and a checkout.

> Create a character called Avalyn from a front-on portrait, give her the Sulafat voice, and make three 5 to 6 second takes from three angles where she introduces gflow. Cap each take at 18 credits, check the lip sync of every take, and join them.

## Related

- [Characters](CHARACTER.md): how Flow characters are created, listed and attached.
- [Referencing assets](https://github.com/ffroliva/gflow-cli/blob/develop/docs/REFERENCE_STRATEGIES.md): `--reference-entity` against `@Name` mentions and `--ref` files.
- [MCP server](MCP.md): connecting Claude Code, Cursor, Codex or VS Code.
- [The video-production skill](https://github.com/ffroliva/gflow-cli/blob/main/skills/video-production/SKILL.md): the full rule set for multi-shot and dialogue videos that this recipe follows.
- [gflow-cli-remotion](https://github.com/ffroliva/gflow-cli-remotion): the overlay composition and the other gflow-cli films.

## When something goes wrong

| Symptom | Cause and fix |
|---|---|
| The last words are cut off | The line is too long for the take. Shorten it to 2.5 words per second, or add a take. |
| Voice and lips drift apart | Measure with `clip_qa.py` and shift the audio as in step 6. |
| Exit 45 | Flow's quote is above `--max-credits`. Nothing was charged. Raise the cap or shorten the take. |
| Exit 11 | A configuration problem; the error's detail names it. Common causes: another gflow command is using the same profile, or the composer does not offer the requested duration for the model. |
| A refusal for unusual activity | Flow did not bill it. Stop and wait before the next take, then send one small probe (recovery time varies and has been measured to take hours, as [Account safety](ACCOUNT_SAFETY.md) describes); retrying at once raises the risk to the account. |
| The face or outfit changes between takes | Keep the character description identical in every prompt, and add `--body-image` to the character. |
