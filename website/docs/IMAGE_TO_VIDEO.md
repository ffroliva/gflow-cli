---
description: "Turn an image into a video with Google Flow from the command line or an AI assistant: gflow video i2v, start and end frames, models and credits."
---

# Google Flow image to video from the command line

gflow-cli turns a still image into a video with Google Flow (Veo 3.1 and Omni).
It runs from a terminal, a script or an AI assistant, and is an independent, unofficial project.
The default model spends the Flow credits of the signed-in Google account.

## Set up once

You need a Google account with access to Flow and enough Flow credits, and Google Chrome
installed: the sign-in opens in it.

```bash
uv tool install gflow-cli
uv tool run --from gflow-cli playwright install chromium
gflow auth login --browser chrome
```

[Installation](USER_GUIDE.md) and [authentication](AUTHENTICATION.md) are covered in full
elsewhere.

## Make a video from an image

```bash
gflow video i2v ./hero.png "slow camera push-in, leaves moving in the wind"
```

The first argument is the start frame, the second describes the motion. The default model is
Veo 3.1 Lite and the default aspect is portrait (9:16).

| Goal | Option |
|---|---|
| Landscape video | `--aspect 16:9` |
| Morph between two frames | `--end-frame end.png` (the image argument stays the start frame) |
| Another model | `--model omni-1.2-flash` or `veo-lite-lp`, only when Flow offers it (`gflow models list` shows them all) |
| Clip length | `--duration`: 4, 6 or 8 on Veo 3.1, where Flow shows a duration control; 3 to 15 on `omni-1.2-flash` (above 10 needs a Google AI plan; at most 10 with `--end-frame`) |
| Several takes | `--count 2` (multiplies the credit cost) |
| Credit limit | `--max-credits 20` (refuses before submitting if Flow quotes more) |
| Output file | `--out-file clip.mp4` |

An image already in a Flow project can also be the start frame, by its media ID with the same
`--project`, if gflow has recorded the image and its Flow caption. The
[command reference](USAGE.md) lists every option, condition and limit.

Flow asks each account to confirm upload rights once. If a command stops with exit code 46,
upload any image in Flow on the web, accept the confirmation and run the command again.

## From an AI assistant (MCP)

The MCP server offers the same operation as the `gflow_generate_video` tool, with
`mode: "i2v"` and `initial_frame`. See [the MCP server](MCP.md) for setup in Claude Code, Claude
Desktop, Cursor and other clients.
