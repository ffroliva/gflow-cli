---
description: "Turn an image into a video with Google Flow from the command line or an AI assistant: gflow video i2v, start and end frames, models and credits."
---

# Google Flow image to video from the command line

gflow-cli turns a still image into a video with Google Flow (Veo 3.1 and Omni), from a
terminal, a script or an AI assistant. It is an independent, unofficial project. The default model
spends the Flow credits of the signed-in Google account.

## Set up once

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
| Morph between two frames | `--initial-frame start.png --end-frame end.png` |
| Another model | `--model veo-fast`, `veo-quality`, `omni-flash`, `omni-1.2-flash` |
| Clip length | `--duration`: 4, 6 or 8 on Veo 3.1; 3 to 15 on `omni-1.2-flash` |
| Several takes | `--count 2` (multiplies the credit cost) |
| Credit limit | `--max-credits 20` (refuses before submitting if Flow quotes more) |
| Output file | `--out-file clip.mp4` |

The start frame can also be the media ID of an image gflow has recorded in the same
`--project`. The [command reference](USAGE.md) lists every option and limit.

## From an AI assistant (MCP)

The MCP server offers the same operation as the `gflow_generate_video` tool, with
`mode: "i2v"` and `initial_frame`. See [the MCP server](MCP.md) for Claude Code, Claude
Desktop, Cursor and Codex setup.
