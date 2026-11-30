# Spike: `movie run` and the agent-only composer in a headless browser (#1554)

**Date:** 2026-11-30 · **Cost:** 12 credits (one probe, two e2e runs)

## Question

The last surface of #1554 has two parts: `movie run`, which drives each scene through Flow's
composer, and the agent-only composer (#799), which some accounts are served instead of the
classic composer. Do they behave the same headless as headed?

## `movie run`

**Method.** A one-scene manifest with no characters and no instruction cards (Omni 1.2 Flash,
4 s, 9:16), run through the real CLI with `--max-credits 10` and `--browser-visibility headless`
on an account served flow.google.com (Windows 11, Chrome stable). Scene requests carry no
resolution, so the scene takes the UI route; the composer path is the one the $0 stage of
[the billed video UI spike](2026-11-29-headless-billed-video-ui.md) measured for text-to-video
(2/2 headless matching a headed control up to the submit).

| Run | Visibility | Result |
|---|---|---|
| probe | headless (explicit) | completed in 64 s, 4 credits, MP4 saved |
| e2e (`tests/e2e/test_credit_cap_refusal_bdd.py`, plain movie scenario) | `auto` | completed headless in 79 s, 4 credits; the scene's result reports `headless` |
| e2e re-run (asserting the route as well) | `auto` | completed in 70 s, 4 credits; the scene's result reports route `ui`, visibility `headless` |

One further attempt, made while another process had just held the profile, ended with the scene
failed and nothing charged; `movie run` continues past a failed scene and exits 0, so the cause was
not captured. The e2e now passes `--fail-fast` and prints the CLI output on failure.

Under `auto`, a scene's direct attempt ends not-sent and the retry loop falls back to the UI. The
caller marks the client as a measured headless UI surface (`measured_ui_surface`), so the fallback
keeps the headless browser instead of relaunching headed.

**Verdict.** A plain `movie run` (no characters, no instruction cards) launches headless under
`auto`. A movie with characters (created or attached in the UI; `character create` cannot be
driven on flow.google.com yet, #1587) or instruction cards (#639) stays headed: those surfaces
are unmeasured.

## The agent-only composer

No account available to the project is served the agent-only composer; the same was recorded on
2026-11-21 ([agent settings on the new build](2026-11-21-agent-settings-on-the-new-build.md)),
where a classic account held in agent mode stood in for it. A stand-in is not the surface, so
headless is **unmeasured**. gflow recognises the agent-only composer only after the page loads,
so it runs in the browser the command launched: headed for most UI commands, headless for a
measured headless surface (a plain `movie run`, a capped text-to-video of an explicit measured
key). Measuring it needs an account the rollout has reached.

## Not measured

macOS, Linux, accounts Flow serves on labs.google, a movie of several scenes, scenes on other
models, a configured proxy.
