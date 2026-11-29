# Spike: the video download-menu upscales in a headless browser (#1554)

**Date:** 2026-11-29 · **Script:**
[`scripts/dev/spike_headless_video_upscale.py`](../../../scripts/dev/spike_headless_video_upscale.py)

## Method

The real CLI, `gflow video upscale <clip> --scale <s> --project <id> --json`, with
`--browser-visibility` set to the mode, headless first and then the headed control, on one
catalogued clip of one account served flow.google.com (Windows 11, Chrome stable). Readings
were pre-registered in the script. The credit balance was read before and after.

## Observations

| Scale | Headless | Headed (control) | Note |
|---|---|---|---|
| `720p` | **2/2**, `route: ui`, 13–14 s | **2/2**, 13 s | |
| `270p` (GIF) | **2/2**, 21–23 s | **2/2**, 20–22 s | |
| `4k` | exit 22 (not offered, `charged: no`) | the same | Ultra only; the account is Pro |
| `1080p` through the menu (forced with `GFLOW_CLI_TRANSPORT=ui_automation`) | exit 22 (not offered) ×2 | the same ×2 | the menu offered no 1080p on this clip |

The balance stayed at 50 credits across all runs: the 720p and 270p exports spent nothing.

Later the same evening, the same account refused headless 2K image upscales while accepting a
headed one ([image spike addendum](2026-11-29-headless-image-ui.md)); in that window the 270p
and 720p exports (CLI and MCP e2e) still passed headless.

## Verdict

- `video upscale --scale 720p` and `--scale 270p` behave the same headless: they join the
  measured headless UI surfaces.
- `video upscale --scale 4k` could not be measured without an Ultra account. It follows the
  measured video download-menu path headless by an explicit decision, recorded as unmeasured;
  4K video bills on the click, and a failure after it is never retried. The image 4K upscale
  stays headed with the image 2K upscale, which was refused headless on one account
  ([image spike](2026-11-29-headless-image-ui.md)).
- 1080p through the menu is unmeasured and stays headed (the direct 1080p route for a
  catalogued measured clip was already headless).

## Not measured

4K on an Ultra account, 1080p through the menu (planned, or a planned direct 1080p that falls
back to the menu in the browser it launched headless), macOS, Linux, a second account, accounts Flow
serves on labs.google.
