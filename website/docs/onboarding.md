---
title: "Set up Google Flow and connect AI assistants with gflow-cli"
description: "Use gflow setup to sign in to Google Flow, select MCP clients and check your installation. Follow the manual steps to generate your first image."
---

# Set up Google Flow and connect AI assistants with gflow-cli

Run `gflow setup` to sign in to Google Flow and choose which MCP clients to connect.
You can also follow the manual steps below to generate your first image.

!!! warning "Before you begin"
    gflow-cli is an **independent project, not affiliated with Google**. It drives a browser on *your own* Google Flow session — treat it as your own account risk. It works with any Google account that has Flow access, and every video generation bills your Flow credits (images spend none but count against a daily image quota).

## Prerequisites

- Python 3.11 to 3.14 (`uv` installs a managed Python — no global install needed)
- A Google account with Flow access (a paid AI Pro/Ultra plan only affects credit allowances)
- Google Chrome installed
- A display for the one-time browser login

## Guided setup

With uv installed, run `uv tool install gflow-cli` and then `gflow setup`.
You can sign in, choose which assistants to connect and read the diagnostic results.
Run setup again to connect another assistant. For a machine without uv, see
[installation instructions](installation.md).

If you already signed in through the wizard, skip the manual installation
and authentication steps.

---

## Step 1 — Install

Install the CLI:

```bash
uv tool install gflow-cli
```

Install Playwright Chromium once if you plan to use the bundled browser.
The wizard uses Google Chrome for sign-in and does not install Chromium.

```bash
uv tool run --from gflow-cli playwright install chromium
```

Verify the installation:

```bash
gflow --version
```

```
gflow, version X.Y.Z
```

---

## Step 2 — Authenticate

Use `--browser chrome` — the default `auto` picks the same real Chrome when it is installed, and only this strategy marks the profile as a real-Chrome profile.

```bash
gflow auth login --browser chrome
```

A Chrome window opens at the Flow sign-in page. Sign in with your Google account (2FA included) and keep going until the Flow editor loads — **gflow closes the window for you** and verifies the session automatically. Closing it yourself also works.

```
Session saved.
Profile dir: ~/.local/share/gflow-cli/profile_default
Renamed profile from default to your-name (derived from Google account).
```

On first run, the profile is created as `default` then auto-renamed to your email's local-part (e.g. `your.name@gmail.com` → `your-name`). Single-account users never have to think about profiles. To use a custom name, pass `--profile myname`.

---

## Step 3 — Generate

### Your first image

Generate a text-to-image with the `--tool creative-director` flag, which expands your prompt with Google's 5-component formula before any credits are spent. Prompt tools call an LLM, so set `GFLOW_CLI_LLM_API_KEY` first ([configuration](CONFIGURATION.md#gflow_cli_llm_api_key)).

```bash
gflow image t2i \
  "a lighthouse in a storm, moody, cinematic" \
  --tool creative-director
```

```
Flow project created: project/abc123
Generating images…
✓ ~/Downloads/gflow-cli/images/2026-07-20/8f3a1b2c_1.png
```

Files are saved to the output directory automatically — by default `~/Downloads/gflow-cli/images/`. Route outputs to S3, MinIO, or GCS with [external storage](EXTERNAL_STORAGE.md).

### Turn it into a video

Turn that still into an 8-second Veo clip. This step costs 1 Veo credit.

```bash
gflow video i2v \
  ~/Downloads/gflow-cli/images/2026-07-20/8f3a1b2c_1.png \
  "slow cinematic push-in" \
  --aspect 9:16
```

```
Generating video… (~60-90s)
✓ ~/Downloads/gflow-cli/videos/2026-07-20/9e4d7f2a.mp4
```

Video outputs land in `~/Downloads/gflow-cli/videos/`.

---

## Step 4 — Success!

Your first generation is ready. Image generations are free — only Veo video costs credits.

**Try next:**

- `gflow video t2v "..."` — text-to-video
- `gflow character create` — reusable face + body reference
- `gflow image batch` — manifest-driven batch generation
- `gflow mcp run` — let your AI assistant drive it

---

## Troubleshooting

If something goes wrong on this path, here are the most common errors and exactly how to fix them.

### AuthBrowserRejectedError (exit 14)

Google's sign-in rejected the login browser for advertising automation (`navigator.webdriver`).

**Fix:** Install Google Chrome from [chrome.com](https://chrome.com), then restart your terminal and run:

```bash
gflow auth login --browser chrome
```

### No profiles found (exit 2)

You ran a generation command before authenticating.

**Fix:** Run the one-time login first:

```bash
gflow auth login --browser chrome
```

### Authentication expired (exit 3)

Your browser session is no longer valid.

**Fix:** Re-authenticate:

```bash
gflow auth login --browser chrome
```

### Profile locked (exit 11)

Another process holds this profile directory.

**Fix:** Close any running `gflow serve` daemon or stray Chrome windows, then retry.

---

## Let your assistant drive it

Everything above, an agent can do for you. Start the MCP server and point Claude Code, Cursor, Codex, or VS Code at it.

```bash
gflow mcp run
```

```
serving over stdio:
  • gflow_generate_image
  • gflow_generate_video
ready — your assistant can drive Flow.
```

Just ask in plain language — the agent picks the model, aspect, and prompt tooling. See [Agent-driven](agents.md) for the full setup.

---

## Where to next

- [**Authentication →**](AUTHENTICATION.md) — profiles, reCAPTCHA, and the headed-browser transport in depth.
- [**User Guide →**](USER_GUIDE.md) — 15 task-oriented walkthroughs.
- [**Agent-driven (MCP) →**](agents.md) — wire gflow-cli into your agent.
- [**Known issues →**](KNOWN_ISSUES.md) — WAF/403 pacing, credit traps, and current limitations.
