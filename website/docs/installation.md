---
title: "Install gflow-cli on Windows, macOS and Linux"
description: "Install the Google Flow CLI with uv, run gflow setup to sign in and connect MCP clients, and check diagnostic exit codes on Windows, macOS and Linux."
---

# How to install gflow-cli on Windows, macOS and Linux

Install the Google Flow CLI with `uv tool install gflow-cli`. Run `gflow setup`
to sign in with Chrome, connect selected AI assistants through MCP and check
your installation. Setup spends no Flow credits. You can skip either optional
step and run the wizard again later.

## Can I install gflow-cli without Python or uv?

You do not need a system Python installation. uv can download a compatible
Python interpreter. If you do not have uv, check the assets of the
[latest stable release](https://github.com/ffroliva/gflow-cli/releases/latest)
for **INSTALL.md**. Review the script, then copy the command for PowerShell
on Windows or Bash on macOS and Linux. It verifies the script's SHA-256
checksum before running it.

If the release has no installer assets, [install uv](https://docs.astral.sh/uv/getting-started/installation/)
and use the commands below. If your release lacks `gflow setup`, use the
[manual sign-in instructions](AUTHENTICATION.md).

## Requirements

- A Google account with Flow access — every video generation bills your own Flow credits, and images count against a daily image quota (a paid AI Pro/Ultra plan only affects credit allowances).
- Google Chrome for interactive sign-in. Installing Playwright Chromium alone
  does not install Google Chrome.
- A display for the one-time browser login (headless CI without a prerecorded profile won't work — see [Known issues](KNOWN_ISSUES.md)).

## Install the CLI

```bash
uv tool install gflow-cli
```

If the terminal cannot find `gflow`, add the directory printed by
`uv tool dir --bin` to your PATH and reopen the terminal. Check the version
and start guided setup.

```bash
gflow --version
gflow setup
```

## What does exit code 33 mean after setup?

Exit code 33 means `gflow doctor` found an issue to check. The CLI may
already be installed. For a missing profile, run `gflow auth login --browser chrome`
from a desktop session. For a missing Playwright browser, follow the step below.
Run `gflow doctor` again to check the result.

For automated checks use `gflow setup --non-interactive`. It runs diagnostics
without opening a browser for sign-in or editing assistant settings.
See [setup options and exit codes](USAGE.md#gflow-setup).

## Install Playwright Chromium

Install Chromium once before using Playwright's bundled browser, including
`gflow auth login --browser internal`. The wizard does not download Chromium.
`gflow doctor` reads the browser registry, so a clean report alone cannot
confirm the executable is on disk. Use Google Chrome for the guided sign-in.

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
