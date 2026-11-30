# Spike: `media trash` / `media restore` in a headless browser (#1554)

**Date:** 2026-11-29 · **Cost:** 0 credits, 0 quota · **Script:**
[`scripts/dev/spike_headless_media_trash.py`](../../../scripts/dev/spike_headless_media_trash.py)

## Question

`gflow media trash` and `media restore` send Flow's trash mutation `pGCYOe` directly when the
direct read is on and available (`GFLOW_CLI_WIRE_READS`). Otherwise they fall back to
`FlowApiClient.trash_media` / `restore_media`, which load flow.google.com, read the page's
`at` / `fsid` / `bl` tokens and send `pGCYOe` from the page
(`_media_trash_wire.page_set_archived`). The fallback clicks nothing and mints no reCAPTCHA
token. Before this change it launched headed under `auto`. Does it behave the same headless?

## Method

The production service, unchanged: `trash_media_service` then `restore_media_service` on one
catalogued image, with `GFLOW_CLI_WIRE_READS=0` (forces the fallback) and
`GFLOW_CLI_BROWSER_VISIBILITY` set to the mode under test. Two runs per mode, headless first,
then the headed control. Readings were pre-registered in the script's docstring.

## Observations

| Round | Input | Headless | Headed control | Reading |
|---|---|---|---|---|
| 1 | the image's media id sent to `FlowApiClient` directly | 0/2, `pGCYOe` `code=5` | 0/2, same error | control failed: **unmeasured**. An image is trashed by its workflow id ([#1451](https://github.com/ffroliva/gflow-cli/issues/1451)); the round bypassed that resolution. The committed script runs round 2's method only |
| 2 | the same image through the production service | **2/2** trash and restore parsed (`archived` true, then false), 15.8 s and 16.9 s | **2/2**, 17.8 s and 18.8 s | same behaviour |

One account, served flow.google.com, Windows 11, Chrome stable.

## Verdict

The page-side fallback of `media trash` and `media restore` behaves the same headless as
headed. It joins the measured headless UI surfaces: `auto` launches it headless, an explicit
setting wins, and `GFLOW_CLI_TRANSPORT=ui_automation` keeps it headed.

## Not measured

macOS, Linux, a second account, and accounts Flow serves on labs.google. A video item (the
measured item is an image; a video is sent by its media id over the same RPC).
