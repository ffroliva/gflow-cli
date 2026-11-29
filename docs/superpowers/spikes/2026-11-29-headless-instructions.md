# Spike: `gflow instructions` in a headless browser (#1554)

**Date:** 2026-11-29 · **Cost:** 0 credits, 0 quota · **Script:**
[`scripts/dev/spike_headless_instructions.py`](../../../scripts/dev/spike_headless_instructions.py)

## Question

Every `gflow instructions` subcommand opens `FlowApiClient` (headed under `auto`) and sends its
requests from the page's context: the brief is read from the `flow.projectInitialData` tRPC
query and written with `PATCH /v1/projects/{id}/agentInfo`; a local `--ref` is uploaded first.
No step clicks the UI or mints a reCAPTCHA token. Does the sequence work headless?

## Method

The real CLI as a subprocess, once per mode (headless, then the headed control), on one project:
`list`, `add` (plain card, an in-project image UUID reference, a local file reference),
`disable`, `enable`, `list`, `rm` for each card, `list`. Readings were pre-registered in the
script's docstring.

## Observations

| Mode | Steps passed | Error |
|---|---|---|
| headless | 0/11 | every step exit 7 on route `projectInitialData` |
| headed (control) | 0/11 | the same, on every step |

One account, served flow.google.com, Windows 11, Chrome stable.

## Verdict

Not a headless finding: the command cannot be driven on an account served flow.google.com in
either mode, because the brief is read from a labs.google route that host refuses. This is the
"not ported to flow.google.com" gap tracked in
[#639](https://github.com/ffroliva/gflow-cli/issues/639). Headless behaviour is **unmeasured**;
measuring it needs an account Flow serves on labs.google. `instructions` stays headed.

## Not measured

Any account Flow serves on labs.google; macOS; Linux.
