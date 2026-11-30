# Spike: `image upload`, `image upscale` and `image batch` in a headless browser (#1554)

**Date:** 2026-11-29 · **Cost:** 0 credits (image quota) · **Script:**
[`scripts/dev/spike_headless_image_ui.py`](../../../scripts/dev/spike_headless_image_ui.py)

## Method

The real CLI as a subprocess, two runs per command and mode (headless first, then the headed
control), with `GFLOW_CLI_BROWSER_VISIBILITY` set to the mode, on one account served
flow.google.com (Windows 11, Chrome stable). Readings were pre-registered in the script.

## Observations

| Command | Headless | Headed (control) | Error |
|---|---|---|---|
| `image upscale <id> --scale 2k --json` | **2/2**, file saved, 27 s / 14 s | **2/2**, 14 s / 15 s | — |
| `image upload <file>` | 0/2 | 0/2 | exit 3 on route `auth/session`: the retired labs.google session token ([#1023](https://github.com/ffroliva/gflow-cli/issues/1023)) |
| `image batch <manifest>` (one prompt) | 0/2 | 0/2 | exit 36: the batch composer is not ported to flow.google.com ([#639](https://github.com/ffroliva/gflow-cli/issues/639)) |

## Verdict

- `image upscale --scale 2k` behaved the same headless in this run. It was not shipped headless:
  later the same day the account refused headless 2K upscales (see the addendum).
- `image upload` and `image batch` cannot be driven on an account served flow.google.com in
  either mode, so their headless behaviour is **unmeasured**; they stay headed.

## Not measured

`--scale 4k`, macOS, Linux, a second account, accounts Flow serves on labs.google.

## Addendum: a headless refusal on the same day

| Time (UTC) | Account | Headless | Headed |
|---|---|---|---|
| 21:09 | the measured account (free tier, after a day of runs) | 0/2, `PUBLIC_ERROR_UNUSUAL_ACTIVITY` on `SPrCad` (e2e, CLI and MCP) | — |
| 21:34 | a second account | 1/1 | 1/1 |
| 21:45 (after a 36 min cooldown) | the measured account | 0/1, the same refusal | 1/1 |

All refusals were unbilled. In the same window the video download-menu exports (720p, 270p)
passed headless on the measured account, so the refusal is specific to the image upscale RPC.
Reading: on an account whose score has risen, headless is the extra signal that tips `SPrCad`;
the 2K image upscale stays headed.
