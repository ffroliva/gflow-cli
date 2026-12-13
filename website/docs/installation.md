---
description: "Install gflow-cli with uv, add the Chromium it drives through Playwright, and sign in to Google Flow once. Requirements and a check that it works."
---

# Installation

## Requirements

- A Google account with Flow access — every video generation bills your own Flow credits, and images count against a daily image quota (a paid AI Pro/Ultra plan only affects credit allowances).
- [`uv`](https://docs.astral.sh/uv/) to install the tool.
- A Chromium the browser transport can drive (installed via Playwright, below).
- A display for the one-time browser login (headless CI without a prerecorded profile won't work — see [Known issues](KNOWN_ISSUES.md)).

## Install the CLI

```bash
uv tool install gflow-cli
```

This puts `gflow` on your `PATH`. Verify:

```bash
gflow --version
```

## Install the browser engine

gflow-cli drives Flow through a real Chrome session managed by Playwright. Install Chromium once:

```bash
uv tool run --from gflow-cli playwright install chromium
```

!!! note "Why a browser at all?"
    Google's sign-in and reCAPTCHA checks need a real browser, so you sign in once to a Chrome profile that gflow keeps. Many generations then go over direct HTTP, with the browser only minting the reCAPTCHA token (headless by default); other commands drive Flow's page. The first login needs a display, and so do the commands that drive a headed browser. See [Browser modes](BROWSER_MODES.md) and [Known issues](KNOWN_ISSUES.md).

## Configuration

- **Output directory** — CLI outputs default to `gflow-cli` in your platform's Downloads folder, typically `~/Downloads/gflow-cli`; override with `GFLOW_CLI_OUTPUT_DIR`. Scripts/tests write to `./tmp/`.
- **Batch pacing** — `GFLOW_CLI_JITTER_RANGE` (or `--jitter MIN-MAX`) tunes the delay between batch submissions.
- **Environment** — copy the project's `.env.template` to **`.env`**, either beside where you run `gflow` or at `$GFLOW_CLI_HOME/.env`; the CWD one wins on conflict. It lists every variable. Both are gitignored; never commit either. A `.env.local` is **not** read by gflow.

## Upgrade

```bash
gflow update            # runs the installer that put gflow-cli here: uv tool / pipx / pip
gflow update --check    # only report installed vs latest
```

Every other command shows a banner when a newer release is on PyPI (`GFLOW_CLI_UPDATE_CHECK=0`
silences it). Installed from a checkout? `gflow update` refuses (exit 11) — `git pull` and
reinstall instead. Full behaviour: [USAGE § `gflow update`](USAGE.md#gflow-update).

Next: [**Authentication →**](AUTHENTICATION.md).
