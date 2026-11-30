# Spike: the billed video UI surfaces in a headless browser (#1554)

**Date:** 2026-11-29 · **Script:**
[`scripts/dev/spike_headless_billed_ui.py`](../../../scripts/dev/spike_headless_billed_ui.py)

## Method

Two stages per surface, on accounts served flow.google.com (Windows 11, Chrome stable):

1. **$0, up to the submit.** The production migrated-host path (`run_video_edit` /
   `run_video`) launched through `FlowApiClient(visibility=…)`, the page minting its own
   reCAPTCHA token, and the billed request aborted before it left the browser by the billing
   guard of `scripts/dev/spike_1228_route_abort_drift.py` (`jIps6` added to its billed set). Two
   runs per mode, headless first, then the headed control; the balance read before and after.
2. **One billed headless run** through the real CLI under `--max-credits 10`, with a headed
   control when the headless run was refused.

## Observations

### Stage 1 ($0; balance unchanged)

| Surface | Headless | Headed | Billed RPC reached |
|---|---|---|---|
| `video edit` (existing clip) | 0/2, exit 23 | 0/2, exit 23 | none: "a video edit control did not respond" |
| `video r2v` (one local image) | 2/2 | 2/2 | `MZZa6b` |
| `video i2v --end-frame` (local frames) | 2/2 | 2/2 | `nprQif` |
| capped `video t2v` (the account's selected model, no duration or resolution) | 2/2 | 2/2 | `YhhmEf` |

The real CLI reproduced the edit failure in both modes under a 1-credit cap (exit 23, nothing
charged): [#1605](https://github.com/ffroliva/gflow-cli/issues/1605).

### Stage 2 (billed, `--max-credits 10`)

| Surface | Account | Headless | Headed control |
|---|---|---|---|
| capped `video t2v` (Omni 1.2 Flash, 4 s, 360p) | A (free plan, after a day of runs) | refused, `PUBLIC_ERROR_UNUSUAL_ACTIVITY`, unbilled | **refused the same way** (later the same evening) |
| capped `video t2v` (same shape) | B | completed, quoted 4 credits (3/3 headless with the CLI and MCP e2e below) | — |
| `video i2v --end-frame` | B | refused, unbilled | completed, quoted 10 credits |
| `video r2v` (Omni 1.2 Flash, 4 s, 360p) | B | completed, quoted 4 credits | — |

Under `auto`, the capped text-to-video first ran headed in the live e2e: the direct transport
attempts first, the cap ends that attempt not-sent, and the retry loop's UI fallback relaunched
headed. With the fallback keeping the headless launch for this surface, the CLI and MCP e2e
completed headless (2/2).

## Verdict

- **Capped `video t2v` of an explicit measured key: headless.** Account A refused it headed as
  well, so its refusal reflects the account's state, not the headless launch. Same up to the submit (stage 1
  used the account's selected model), a billed headless run of Omni 1.2 Flash, 4 s, 360p
  completed, and the e2e passes headless. A bare text-to-video (no model: its key is the
  account's selection, unread before the quote) and capped videos of other shapes stay headed.
- **`video r2v` from one local image: headless** (same up to the submit, a billed headless run
  completed), shipped in its own change with CLI and MCP e2e.
- **`video i2v --end-frame`: stays headed.** The billed headless run was refused while the headed
  control completed.
- **`video edit`: stays headed**, unmeasured until #1605 is resolved.

## Not measured

macOS, Linux, a third account, accounts Flow serves on labs.google; r2v with several
references or a character; other capped shapes.
