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

- `image upscale --scale 2k` behaves the same headless: it joins the measured headless UI
  surfaces (`"image upscale 2k"`). 4K (Ultra) was not run and stays headed.
- `image upload` and `image batch` cannot be driven on an account served flow.google.com in
  either mode, so their headless behaviour is **unmeasured**; they stay headed.

## Not measured

`--scale 4k`, macOS, Linux, a second account, accounts Flow serves on labs.google.
