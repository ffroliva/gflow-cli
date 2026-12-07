# Direct video upscale at every measured scale

**Branch:** `feature/direct-video-upscale-all-scales` (off `develop`) · **Refs:** #1554 ·
**Evidence:** [spike 2026-12-07](../../spikes/2026-12-07-direct-video-upscale-scales.md)

## Goal

`gflow video upscale` (and its MCP twin `gflow_upscale_video`) sends 1080p, 720p
and the 270p GIF over direct HTTP for any catalogued clip with a workflow id and a
landscape or portrait aspect. The browser runs headless and mints a reCAPTCHA token only
for a `p0UkFb` submit. 4K goes direct by decision, not measured (no Ultra account): a credit
cap keeps the menu, a refusal before acceptance falls back to it, an accepted request is never
resent.

## Predict (transport change)

| Persona | Concern | Answer | Verdict |
|---|---|---|---|
| Wire | the aspect slot was fixed at 16:9 | slot from the catalog's aspect; a square or unknown aspect routes to the menu | GO |
| Credits | an export could bill | 1080p and 720p measured at 0 credits; 4K (billed, unmeasured) direct by decision, menu under a credit cap; no `p0UkFb` is resent after it was posted | CAUTION: 4K never sent in tests |
| Idempotency | a second run resubmits | the derived record is read first; an existing record is polled, not resubmitted | GO |
| Fallback | a direct read fails | every failure before the submit ends `NotSent`, so the retry loop runs the menu | GO |
| Parity | MCP drifts from the CLI | both call `upscale_route` and `FlowApiClient.upsample_video`; one change covers both | CAUTION: run both live |

## Scenarios

```gherkin
Scenario: 1080p of a 9:16 clip goes direct with the portrait slot
Scenario: 720p of a 360p clip is upscaled with omni_upsampler_360p and polls <wf>_720p_upsampled
Scenario: 720p of a 720p clip is the original, read with as29s, no token minted
Scenario: 270p GIF is read with QZasKb, no token minted, GIF8 header checked
Scenario: an existing derived record is downloaded with no p0UkFb sent
Scenario: a read before the submit fails and the download menu runs instead
Scenario: 4K sends veo_3_1_upsampler_4k and polls the record id Flow's reply names
Scenario: a capped 4K, a square clip, or a clip with no workflow id routes to the menu
Scenario: a 4K or 720p request Flow refuses before accepting it falls back to the menu
```

Bound offline in `tests/api/transports/test_direct_http_upscale.py` and
`tests/api/test_generation_route.py`; live in `tests/e2e/test_direct_upscale_scales_e2e.py`.

## Task 1 — route

- [x] `choose_upscale_route`: 1080p, 720p, 270p and 4K (by decision; capped 4K to the menu) direct; workflow id and a measured aspect
  required; model and duration gate removed.

## Task 2 — transport

- [x] Per-scale table (key, `item[6]`, record suffix); aspect slot from the catalog.
- [x] Read the derived record before the submit; skip the submit when it exists.
- [x] 720p: original first (`as29s` + GET); upscale only a source below 720p.
- [x] 270p: `QZasKb` read, base64 decode, `GIF8` check.
- [x] Generalise the 1080p wording in errors.

## Task 3 — docs and e2e

- [x] BROWSER_MODES, AGENTS.md, FLOW_WIRE_RPCS (`QZasKb`), CHANGELOG, website mirror.
- [x] Live e2e per scale over CLI and MCP.
