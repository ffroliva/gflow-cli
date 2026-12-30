<!-- mcp-name: io.github.ffroliva/gflow-cli -->

<p align="center">
  <a href="https://ffroliva.github.io/gflow-cli/"><img src="https://raw.githubusercontent.com/ffroliva/gflow-cli/develop/docs/assets/social/logo.png" alt="gflow" width="260"></a>
</p>

# gflow (gflow-cli): Google Flow MCP server and CLI (Veo 3.1, Omni, Nano Banana)

**English** | [简体中文](https://github.com/ffroliva/gflow-cli/blob/develop/README.zh-CN.md) | [Türkçe](https://github.com/ffroliva/gflow-cli/blob/develop/README.tr.md) | [Português (Brasil)](https://github.com/ffroliva/gflow-cli/blob/develop/README.pt-BR.md) | [日本語](https://github.com/ffroliva/gflow-cli/blob/develop/README.ja.md) · **[Documentation](https://ffroliva.github.io/gflow-cli/docs/)**

> **gflow (`gflow-cli`) is an open-source MCP server and command-line tool that automates [Google Flow](https://labs.google/fx/tools/flow).** It generates Veo 3.1 and Omni video and Nano Banana images from Claude Code, Claude Desktop, Cursor, Codex, VS Code or your terminal, billed to your own Google account's Flow credits. Use `gflow` as a Google Flow CLI or a Veo MCP server. Install it from PyPI with `uv tool install gflow-cli` (MIT, macOS, Windows and Linux).

<!-- Gold sponsors appear here: filled by scripts/ci/update_sponsors.py, empty until there is one. -->
<!-- sponsors-gold:start -->

<!-- sponsors-gold:end -->

## Run the installer

From the root of a [develop checkout](https://github.com/ffroliva/gflow-cli/tree/develop), run the setup wizard now with [uv](https://docs.astral.sh/uv/getting-started/installation/).

```bash
uv run --frozen gflow setup
```

If you connect an MCP client this way, keep the checkout and its `.venv` in place. If you move the checkout, recreate the environment with `uv sync` and edit the client’s `gflow` server command to point to the new absolute path to `.venv/bin/gflow` (`.venv\Scripts\gflow.exe` on Windows). Restart the client. Setup preserves existing entries.

> **PyPI v0.124.0** does not include `gflow setup`. On a fresh install of that version, the scripts below install the CLI and then exit with code 11. Use the command above for guided setup.

From the repository root, choose the command for your system.

**Windows · PowerShell** · [install.ps1](https://github.com/ffroliva/gflow-cli/blob/develop/install.ps1)

```powershell
.\install.ps1
```

**macOS / Linux · Bash** · [install.sh](https://github.com/ffroliva/gflow-cli/blob/develop/install.sh)

```bash
bash ./install.sh
```

[![Indexed on TensorBlock MCP Index](https://mcp-index.tensorblock.co/v1/servers/github-ffroliva-gflow-cli-9b16404d/badge.svg)](https://www.tensorblock.co/mcp/servers/github-ffroliva-gflow-cli-9b16404d)

[![PyPI version](https://img.shields.io/pypi/v/gflow-cli.svg)](https://pypi.org/project/gflow-cli/)
[![CI](https://github.com/ffroliva/gflow-cli/actions/workflows/ci.yml/badge.svg)](https://github.com/ffroliva/gflow-cli/actions/workflows/ci.yml)
[![Python versions](https://img.shields.io/pypi/pyversions/gflow-cli.svg)](https://pypi.org/project/gflow-cli/)
[![PyPI downloads](https://static.pepy.tech/badge/gflow-cli/month)](https://pepy.tech/project/gflow-cli)
[![License: MIT](https://img.shields.io/badge/License-MIT-blue.svg)](LICENSE)
[![Status: beta](https://img.shields.io/badge/status-beta-blue.svg)](docs/PROJECT_STATUS.md)
[![Coverage](https://sonarcloud.io/api/project_badges/measure?project=ffroliva_gflow-cli&metric=coverage)](https://sonarcloud.io/component_measures?id=ffroliva_gflow-cli&metric=coverage)
[![OpenSSF Scorecard](https://api.scorecard.dev/projects/github.com/ffroliva/gflow-cli/badge)](https://scorecard.dev/viewer/?uri=github.com/ffroliva/gflow-cli)
[![Listed on mcpservers.org](https://mcpservers.org/badge.svg)](https://mcpservers.org/servers/ffroliva/gflow-cli)
[![锦造房 in the Chinese MCP Directory](https://img.shields.io/badge/%E4%B8%AD%E6%96%87MCP%E7%9B%AE%E5%BD%95-%E9%94%A6%E9%80%A0%E6%88%BF-8EA88D)](https://yuanshu.huodouai.com/mcp/entry/io.github.ffroliva--gflow-cli.html)

<p align="center">
  <a href="https://trendshift.io/repositories/51593?utm_source=repository-badge&amp;utm_medium=badge&amp;utm_campaign=badge-repository-51593" target="_blank" rel="noopener noreferrer"><img src="https://trendshift.io/api/badge/repositories/51593" alt="ffroliva/gflow-cli on Trendshift" width="250" height="55"/></a>
  <a href="https://trendshift.io/repositories/51593?utm_source=trendshift-badge&amp;utm_medium=badge&amp;utm_campaign=badge-trendshift-51593" target="_blank" rel="noopener noreferrer"><img src="https://trendshift.io/api/badge/trendshift/repositories/51593/daily?language=Python" alt="ffroliva/gflow-cli daily Trendshift rank, Python" width="250" height="55"/></a>
</p>

**Why it exists: automation.** gflow-cli lets agents, harnesses and scripts generate images and videos on a user's own Google Flow account, predictably, and spend the credits the user pays for along a correct, accountable path. For these users Flow's web interface is noise. The browser is used only where it is strictly necessary, to mint the reCAPTCHA token each request carries, and it runs headless by default; the measured request shapes then go to Flow over direct HTTP. Which commands use a browser, and how, is listed per command in [BROWSER_MODES](https://ffroliva.github.io/gflow-cli/docs/BROWSER_MODES/). The remaining limits are stated under [Architecture & current limitations](#architecture--current-limitations).

<!-- browser-modes-table -->

Which commands open a browser, with the default `GFLOW_CLI_BROWSER_VISIBILITY=auto` (copied from [BROWSER_MODES](docs/BROWSER_MODES.md), the single source):

**Headless** (direct HTTP; the browser only mints the reCAPTCHA token)

| Command | Browser mode in v0.124.0 | Why |
|---|---|---|
| `image t2i` | headless | Text-to-image with `nano2` (count 1-4) or `nano3` (count 1) at one of the five classic measured aspects, or `nano2-lite` at 9:16, count 1, no reference; no `--thinking-level`; `--resolution 1k` or `--resolution 2k` (`nano3` only) uses Flow’s headed UI. These are the measured image shapes (the nine dropdown ratios use Flow’s headed UI) |
| `image generate` | headless | Resolves to `t2i` or `i2i`; the same rules apply to the resolved command |
| `image i2i` | headless | The measured uploaded-UUID reference shapes ([DIRECT_TRANSPORT](docs/DIRECT_TRANSPORT.md)): with `nano2`, one image reference (in the project, captioned or not, or from another project; count 1-4) or 2 to 4 distinct captioned ones (9:16, count 1); with `nano3` (count 1), one image (in-project or cross-project, captioned or not) at 9:16, one captioned in-project image at 16:9, 1:1, 4:3, or 3:4, 2 to 5 distinct captioned images (including cross-project) at 3:4, or 2 distinct captioned in-project images at 9:16, 16:9, 1:1, or 4:3; with `nano2-lite`, one image of this or another project (9:16, count 1); or one saved character passed as `--reference-entity` with its `--reference-entity-name` (`nano2`, count 1-4); none with `--thinking-level` or `--resolution`, and only at the five classic measured aspects. Raw local `--ref` files follow the `image i2i --ref` row below |
| `run` | per row | Each image row routes on its own shape; a row with a `"ref"` or a character takes the UI path, and a run with any UI row launches headed for the whole run |
| `video t2v` | headless | `--model omni-1.2-flash --duration 4 --resolution 360p`, 9:16 or 16:9, count 1: the measured text-to-video key. With no `--model`, the key is built from the model selected in the account's Flow settings, and the command goes direct when that selection forms a measured key |
| `video i2v` | headless | A **local** start frame, 9:16, the default model (Veo 3.1 Lite) or `--model veo-lite`, no `--duration` / `--resolution`: the measured image-to-video key. A JPEG whose EXIF orientation is a quarter turn (a phone photo taken upright) takes the UI path |
| `video generate` | headless | Resolves to `t2v` / `i2v` / `r2v`; the rules of the resolved command apply |
| `video upscale` | headless | A catalogued clip with a workflow id and a 16:9 or 9:16 aspect, any model: 1080p and 720p over Flow's export request (token minted in the browser), the 720p original and the 270p GIF read with no token. 4K goes the same way by decision, not measured (no Ultra account; spends credits); with `GFLOW_CLI_MAX_CREDITS` set it keeps the menu ([#1554](https://github.com/ffroliva/gflow-cli/issues/1554)) |
| `image upscale` | headless | 2K over Flow's upscale request with a token minted in the browser, measured on two accounts, 0 credits ([#1592](https://github.com/ffroliva/gflow-cli/issues/1592)). An account that refuses the headless token is retried once headed. 4K and 8K go the same way (each measured once on one Ultra account, 0 credits) |
| `image layers` | headless | Single-request multi-layer split (`b7qELb`) over direct HTTP on `flow.google.com` with a headless token mint, 0 Veo credits (in-page headless fallback under a proxy; auto-creating a project stays headed) |
| `image svg` | headless | Single-request layered SVG (`NY6MHc`) over direct HTTP on `flow.google.com` with a headless token mint, 0 Veo credits (in-page headless fallback under a proxy; auto-creating a project stays headed) |
| `video chain` | per clip | Direct when every clip is a measured shape; a chain with any UI clip launches headed for the whole chain |
| `serve` | same rules | The MCP tools and the HTTP endpoint route each request exactly as the CLI does; `browser_visibility` is the per-call twin of `--browser-visibility` |
| `mcp run` | same rules | As `serve` |

**Headless** (Flow's UI, measured headless)

| Command | Browser mode | Why |
|---|---|---|
| `video extend` | headless on `flow.google.com`; headed on labs.google | Drives Flow's Extend control; a billed headless extend was measured ([#1554](https://github.com/ffroliva/gflow-cli/issues/1554)). `GFLOW_CLI_TRANSPORT=ui_automation` keeps it headed |
| `media trash` | none or headless | Sent with no browser when the direct read is available; otherwise from a flow.google.com page, measured headless ([#1554](https://github.com/ffroliva/gflow-cli/issues/1554)). Also `media restore`. `GFLOW_CLI_TRANSPORT=ui_automation` keeps the page fallback headed |
| `image i2i --ref` | headless for one qualifying `nano2` file | Under `auto`, one local file in an existing project launches headless if the request qualifies for direct HTTP after upload ([#1554](https://github.com/ffroliva/gflow-cli/issues/1554)). Other local-file requests launch headed. An upload or a reused image ID can still allow direct submission, including with `nano3`. |
| `image upload --project` | headless into an existing project | The same upload a local `image i2i --ref` file takes; it follows that row by decision ([#1200](https://github.com/ffroliva/gflow-cli/issues/1200)). Without `--project` the new project is created in Flow's UI, headed |
| `video upscale --scale 720p` (menu) | headless on `flow.google.com` | A clip the direct row does not cover drives the download menu; 720p and the 270p GIF measured headless, 0 credits ([#1554](https://github.com/ffroliva/gflow-cli/issues/1554)) |
| `video upscale --scale 4k` (menu) | headless on `flow.google.com` (not measured) | A clip the direct row does not cover, or a capped 4K. Ultra only; spends credits on the click; follows the measured menu path by decision ([#1554](https://github.com/ffroliva/gflow-cli/issues/1554)) |
| `video t2v --max-credits` | headless when only the cap needs the UI | A capped explicit measured key (for example `--model omni-1.2-flash --duration 4 --resolution 360p`) reads Flow's quote headless ([#1554](https://github.com/ffroliva/gflow-cli/issues/1554)) |
| `video r2v --ref` | headless with one local image | A reference-to-video from exactly one local image (no saved asset, character or `@` mention, one output) runs Flow's composer headless; measured headless against a headed control, and a billed headless run completed ([#1554](https://github.com/ffroliva/gflow-cli/issues/1554)) |
| `movie run` | headless for a plain movie | A manifest with no characters and no instruction cards runs each scene through Flow's composer headless; a billed headless run and the e2e completed ([#1554](https://github.com/ffroliva/gflow-cli/issues/1554)) |

**Headed** (Flow's UI)

| Command | Browser mode in v0.124.0 | Why |
|---|---|---|
| `auth login` | headed | Interactive sign-in; needs a display once |
| `auth accept-upload-terms` | headed | The account owner records Flow's video upload terms once per profile, in a terminal; headless persistence of the value is unmeasured |
| `auth open` | headed | Interactive browser session on an existing profile without auto-closing ([#1788](https://github.com/ffroliva/gflow-cli/issues/1788)) |
| `image batch` | headed | The stay-mounted UI batch drives the composer; on an account served flow.google.com, gflow cannot drive it yet (exit 36, [#639](https://github.com/ffroliva/gflow-cli/issues/639)) |
| `image upscale` (menu) | headed | The download menu runs under the kill switch, with a proxy, or when the direct request could not be sent (labs.google sends `upsampleImage` from a headed browser instead); headless was refused on one of two accounts while headed passed ([#1554](https://github.com/ffroliva/gflow-cli/issues/1554)) |
| `movie run` (with characters or instruction cards) | headed | Characters and instruction cards are set up in Flow's UI, which is not measured headless |
| agent-only composer | the command's own launch (unmeasured) | Recognised only after the page loads, so it runs in the browser the command launched; no account available was served it ([#799](https://github.com/ffroliva/gflow-cli/issues/799)), so headless on it is unmeasured |
| `video r2v` (other shapes) | headed | Two or more references, a saved asset, a character or an `@` mention is not measured headless |
| `video edit` | headed | On an account served flow.google.com, the edit driver reaches the checked `jIps6` request with the submit aborted: for an existing clip by media id, headed in a $0 e2e and headless in a $0 spike; for a local clip, headed in the $0 e2e only (2026-12-08, [#1605](https://github.com/ffroliva/gflow-cli/issues/1605)); a billed headless edit is unmeasured |
| `video i2v --end-frame` | headed | Not a measured shape; a billed headless run was refused while headed completed ([#1554](https://github.com/ffroliva/gflow-cli/issues/1554)) |
| `video upscale --scale 1080p` (menu) | headed | 1080p of a clip the direct row does not cover drives the download menu; not measured headless |
| `scene create` | headed | Scenes are built in the UI; refused on an account served flow.google.com, headless and headed alike |
| `scene show` | headed | Reads the scene in the UI; refused on flow.google.com, as `scene create` |
| `character create` | headed | Character creation is a UI surface |
| `character list` | headed | Reads the project's characters in the UI (also `character show` and `character rm`) |
| `instructions add` | headed | Agent-mode instruction cards are a UI surface (every `instructions` subcommand); refused on an account served flow.google.com, headless and headed alike |
| `project create` | headed | Creates the project in the UI (also `project rename`); with `GFLOW_CLI_WIRE_WRITES=1` (off by default) a standalone create sends Flow's create request with no browser ([BROWSER_MODES](https://ffroliva.github.io/gflow-cli/docs/BROWSER_MODES/)) |
| `doctor --composer` | headed | Opens one project and reads which composer rendered, clicking nothing on the project page; plain `doctor` opens no browser |
| `video t2v --max-credits` (other shapes) | headed | A credit-capped video of an unmeasured shape reads Flow's quote in the UI; direct video has no wire quote |

**No browser**

| Command | Browser mode in v0.124.0 | Why |
|---|---|---|
| `video assemble` | none | Local ffmpeg processing |
| `video seam` | none | Local video analysis |
| `video captions` | none | Local ffmpeg processing |
| `image pptx` | none | Local SVG to PowerPoint conversion |
| `video transcribe` | none | Calls the configured transcription endpoint |
| `voice tts` | none | Calls the configured text-to-speech service |
| `audio narrate` (deprecated) | none | Calls the configured text-to-speech service |
| `audio generate` | none | Calls ElevenLabs (`ELEVENLABS_API_KEY`), Openverse (free, no key) or Google Flow Music (`www.flowmusic.app`, renewing the saved bearer session over HTTP after a one-time headed `gflow auth login --music`) |
| `docs` | none | Bundled documentation |
| `data list` | none | Local catalog (every `data` subcommand except `data sync`) |
| `data sync` | none on flow.google.com; headed on labs.google | Project titles, then captions and presence, read directly on flow.google.com ([#1799](https://github.com/ffroliva/gflow-cli/issues/1799), [#1815](https://github.com/ffroliva/gflow-cli/issues/1815)); on labs.google, reads each project in the profile's browser |
| `telemetry status` | none | Local settings and one weekly upload (every `telemetry` subcommand) |
| `update` | none | Runs the installer |
| `models list` | none | Live retirement dates, read at most once a day through the default profile (its cookies); the static table is the fallback; `--refresh` forces a read (also `models show`) |
| `capabilities` | none | Static capability report |
| `request-key` | none | Reads a command line and the local files it names |
| `cancel` | none | Local job queue |
| `reconcile` | none | Reads the job's Flow project directly to settle a queued job whose outcome is unknown ([#1199](https://github.com/ffroliva/gflow-cli/issues/1199)) |
| `auth renew` | none or headless | Refreshes saved sessions headlessly, with no sign-in |
| `credits user` | none or headless | Read directly when the saved session is accepted; otherwise in the profile's browser (also `credits list`) |
| `collection list` | none or headless | Uses the direct read when available; otherwise a headless flow.google.com page. Also `create`, `move`, `rename` and `delete`; making a new folder (`create`, `move --create-if-missing`) uses the headless page unless `GFLOW_CLI_WIRE_WRITES=1` and the direct write is available |
| `setup` | none, or headed for sign-in | Diagnostics open no window; choosing Chrome sign-in opens one |
| `video upscale` | none, else as above | The 270p GIF, the 720p original and an export Flow already holds are read directly with the saved session; anything needing a token runs headless, and so does any failed read ([#1554](https://github.com/ffroliva/gflow-cli/issues/1554)) |

A direct submit that Flow refuses as unusual activity is retried **once** from a new headless browser; a second refusal is final, and a headed window opens only when `--browser-visibility headed` (or `GFLOW_CLI_BROWSER_VISIBILITY=headed`) is set. Measured on Windows; macOS and Linux are unmeasured. The route rule and the conditions that force the UI path: [BROWSER_MODES](https://ffroliva.github.io/gflow-cli/docs/BROWSER_MODES/).

<!-- /browser-modes-table -->

An independent project, not affiliated with Google. It works on your own signed-in Flow session, so Google's terms apply to your account: read the [DISCLAIMER](DISCLAIMER.md) and [ACCOUNT_SAFETY](https://ffroliva.github.io/gflow-cli/docs/ACCOUNT_SAFETY/).

## gflow-cli at a glance

| | |
|---|---|
| **What it is** | One Python package that is both a CLI (`gflow`) and an MCP server (`gflow mcp run`, `gflow serve`) for Google Flow |
| **Agent surface** | **48 MCP tools** plus resources and prompts, over stdio and Streamable HTTP; listed in the [official MCP Registry](https://registry.modelcontextprotocol.io/) as `io.github.ffroliva/gflow-cli` |
| **Terminal surface** | 70+ commands with typed exit codes, most with `--json` output; `gflow --help --json` prints the whole tree for agents |
| **Video models** | Veo 3.1 Lite and Omni 1.2 Flash (up to 15 s, up to 7 reference images) |
| **Image models** | Nano Banana 2.1, Nano Banana 2 Lite, Nano Banana 3 |
| **Works with** | Claude Code (plugin), Claude Desktop, Cursor, VS Code, Codex, any MCP client, shell scripts and CI |
| **Cost** | Free and MIT-licensed. Video bills your own Flow credits; images spend no credits (they count against a daily image quota) |
| **Maturity** | Releases are listed in the [changelog](https://github.com/ffroliva/gflow-cli/blob/main/CHANGELOG.md); every release since v0.54.0 is live-verified against real Google Flow before it ships |

## What can gflow-cli do?

- **Generate video**: text-to-video, image-to-video with a start and an end frame, and reference-to-video, on Veo 3.1 and Omni (`gflow video t2v | i2v | r2v`, or `gflow video generate` to pick the mode for you).
- **Make long videos**: `gflow video extend --segments N` continues a clip past Flow's 8 s limit with a continuous join, `gflow video chain` links shots frame to frame, and `gflow scene create` stitches clips server-side for free.
- **Generate images**: text-to-image and image-to-image, 1–4 per call, 14 aspect ratios (`gflow image t2i | i2i`); the nine dropdown ratios exit 11 on accounts without Flow's dropdown. With a paid Google AI plan, split an image into layers (`gflow image layers`) or generate a layered SVG (`gflow image svg`), then turn layered SVGs into an editable PowerPoint deck locally (`gflow image pptx`).
- **Keep characters consistent**: `gflow character create` makes a reusable Flow Character (face, body, voice), and prompts can mention it as `@Name`.
- **Upscale**: video to 4K where Flow offers it for the item, 1080p or a GIF; images to 2K, or 4K and 8K on an Ultra plan.
- **Run batches and pipelines**: JSON batch runs where a row can build on an earlier row (`gflow run`), multi-scene films from a manifest (`gflow movie run`), and persistent Agent-Mode briefs (`gflow instructions`).
- **Rewrite prompts**: `--tool creative-director` and two other built-in prompt tools (`reverse-engineer`, `storyboard`), or your own ([TOOLS](https://ffroliva.github.io/gflow-cli/docs/TOOLS/)).
- **Track spend and media**: the Veo credit balance (`gflow credits`), a local media catalog (`gflow data`), a health check (`gflow doctor`), a bug report drafted from a local incident bundle (`gflow feedback`), and output to S3, MinIO or Google Cloud Storage.

Features on the way are tracked in [#1367](https://github.com/ffroliva/gflow-cli/issues/1367).

## How do I install gflow-cli on Windows, macOS or Linux?

For stable releases that include the wizard, install the Google Flow CLI with `uv` and run setup.

```bash
uv tool install gflow-cli
gflow setup
```

Sign in to Google in Chrome and choose which AI assistants to connect via MCP. Press Enter to skip either step. You can rerun setup at any time. Setup spends no Flow credits.

Without uv, look for `INSTALL.md` in the [latest stable release](https://github.com/ffroliva/gflow-cli/releases/latest). The PowerShell and Bash commands verify the installer checksum. If the file or `gflow setup` is unavailable, use the manual instructions below.

For CI, `gflow setup --non-interactive` runs diagnostics only. Exit code 33 means `gflow doctor` found something to check, such as a missing profile. [Installation and troubleshooting](https://ffroliva.github.io/gflow-cli/docs/installation/)

## How do I connect Claude Code, Cursor or Codex to Google Flow?

Install gflow-cli, sign in once, register the MCP server, then restart your app.

```bash
uv tool install gflow-cli
gflow auth login --browser chrome
gflow mcp setup            # every client it finds; --target configures one
```

After the first two commands, Cursor and VS Code users can click instead of running the third:

[![Add gflow to Cursor](https://cursor.com/deeplink/mcp-install-dark.svg)](https://cursor.com/en/install-mcp?name=gflow&config=eyJjb21tYW5kIjoidXZ4IiwiYXJncyI6WyJnZmxvdy1jbGkiLCJtY3AiLCJydW4iXX0%3D) [![Add gflow to VS Code](https://img.shields.io/badge/VS_Code-Add_gflow_MCP-0098FF)](https://vscode.dev/redirect?url=vscode%3Amcp%2Finstall%3F%257B%2522name%2522%253A%2522gflow%2522%252C%2522command%2522%253A%2522uvx%2522%252C%2522args%2522%253A%255B%2522gflow-cli%2522%252C%2522mcp%2522%252C%2522run%2522%255D%257D)

The server these register can spend your Veo credits on video. Other clients:

| Client | One step |
|---|---|
| **Claude Code** | `/plugin marketplace add ffroliva/gflow-cli` then `/plugin install gflow@gflow-cli` (adds the MCP server plus the `gflow-cli` and `video-production` skills; it installs disabled, then `/plugin enable gflow@gflow-cli`). [Claude Code setup](https://ffroliva.github.io/gflow-cli/docs/GOOGLE_FLOW_CLAUDE_CODE/) |
| **Claude Desktop** | `gflow mcp setup --target claude-desktop` |
| **Cursor** | `gflow mcp setup --target cursor` |
| **VS Code** | `gflow mcp setup --target vscode` |
| **Antigravity** | `agy mcp add gflow gflow mcp run` ([Antigravity setup](https://ffroliva.github.io/gflow-cli/docs/GOOGLE_FLOW_ANTIGRAVITY/)) |
| **Codex** | Skills: from a clone, `codex plugin marketplace add .` then `codex plugin add gflow@gflow-cli`; MCP: `gflow mcp setup --target codex` ([Codex setup](https://ffroliva.github.io/gflow-cli/docs/GOOGLE_FLOW_CODEX/)) |
| **Any MCP client** | command `uvx`, arguments `gflow-cli mcp run`; or `gflow serve` for Streamable HTTP at `/mcp` |
| **OpenAI SDK code** | `gflow serve`, then `base_url="http://127.0.0.1:8000/v1"`: `POST /v1/images/generations` and `POST /v1/images/edits` with Flow image models, `b64_json` responses, and `GET /v1/models` ([docs/MCP.md](https://ffroliva.github.io/gflow-cli/docs/MCP/#openai-compatible-image-endpoint)) |

The Claude Code plugin ships disabled, because enabling it starts a server that can spend your Veo credits. For a hard guarantee, register `gflow mcp run --no-spend`, which never registers the credit-spending tools. Setup page: [Google Flow MCP server](https://ffroliva.github.io/gflow-cli/docs/GOOGLE_FLOW_MCP/); scripting and HTTP: [Google Flow API](https://ffroliva.github.io/gflow-cli/docs/GOOGLE_FLOW_API/); many images at once: [Google Flow bulk image generator](https://ffroliva.github.io/gflow-cli/docs/GOOGLE_FLOW_BULK_IMAGE_GENERATOR/). Full setup: [docs/MCP.md](https://ffroliva.github.io/gflow-cli/docs/MCP/).

## 60-second quick start

**Before you install**, check that you have:

- Python 3.12 to 3.14 (3.11 still works but is deprecated; see [Which Python version?](#which-python-version)) and [`uv`](https://docs.astral.sh/uv/getting-started/installation/), which fetches Python for `uv tool install`;
- Google Chrome (it mints the reCAPTCHA token, headless by default, and hosts the sign-in);
- a display only for the one-time sign-in and for the commands that still drive Flow's interface ([BROWSER_MODES](https://ffroliva.github.io/gflow-cli/docs/BROWSER_MODES/));
- a Google account with Flow access, in a [region where Google offers Flow](https://support.google.com/flow/answer/16353544).

If PyPI, the Chromium download or Google is not reachable directly, read [Behind a proxy or a package mirror](https://ffroliva.github.io/gflow-cli/docs/USER_GUIDE/#15-behind-a-proxy-or-a-package-mirror) first.

Compatible with **macOS** (Apple Silicon & Intel), **Windows**, and **Linux** (x86_64). The headless mint and direct HTTP transport were measured on Windows; macOS and Linux are unmeasured.

```bash
# 1 · Install (uv recommended; also: pip install gflow-cli)
uv tool install gflow-cli
uv tool run --from gflow-cli playwright install chromium     # one-time, ~150 MB
# optional extras: 'gflow-cli[tts]' for `voice tts` (Edge), 'gflow-cli[chain]' for `video chain`/`assemble`/`captions`, 'gflow-cli[pptx]' for `image pptx`
# later: `gflow update` upgrades in place (other commands show a banner when a newer release is out)
# Windows pip install at 0.99.0 or older? Upgrade once by hand first (#1298):
#   close every gflow process, then <venv>\Scripts\python.exe -m pip install --upgrade gflow-cli
#   (keep your extras in the spec, e.g. "gflow-cli[patchright]", or their pins stay behind)
#   (a --user install: py -3.X -m pip install --user --upgrade gflow-cli; see https://github.com/ffroliva/gflow-cli/blob/main/docs/USAGE.md#gflow-update)

# 2 · Authenticate (one-time, opens a real Chrome window)
# Behind a proxy (e.g. Clash)? Set GFLOW_CLI_BROWSER_PROXY=http://127.0.0.1:7897 first; mirrors and details: docs/USER_GUIDE.md#15-behind-a-proxy-or-a-package-mirror
gflow auth login --browser chrome

# Check the session (spends nothing)
gflow auth status
gflow credits user          # Veo credit balance (no browser when the direct read is on and the saved session is accepted; spends nothing)
gflow capabilities          # what gflow can drive here: yes/no/partial per capability (no call to Flow)
gflow models list           # image and video models, aliases, durations, live or static retirement dates (no browser, no spend)
gflow doctor                # read-only pre-flight check; exit 33 means it found something to fix, not a crash
# Every error says whether Flow may have charged you and what to do next: docs/ERRORS.md

# 3 · Generate
gflow image t2i "a hot air balloon over Tokyo at sunrise"
# or:
gflow video t2v "Slow cinematic push-in on a sunlit forest clearing" --aspect 16:9
# or mint a reusable Character (face + body reference); it needs a project id:
# `gflow project create` makes a project; `gflow project list` shows the projects recorded in the local catalog
gflow character create --project <project-id> --name "Aria" --face-prompt "..." --body-prompt "..."
# or build one from your own images (free; see docs/USAGE.md, `gflow character create`):
gflow character create --project <project-id> --name "Aria" --image face.png --body-image body.png
```

Outputs land under `$GFLOW_CLI_OUTPUT_DIR` (default: `gflow-cli` in your platform's Downloads folder, typically `~/Downloads/gflow-cli`), or you can route them to S3, MinIO, or Google Cloud Storage with [`GFLOW_CLI_STORAGE_URI`](https://ffroliva.github.io/gflow-cli/docs/EXTERNAL_STORAGE/). Each command that needs a browser starts its own, so separate commands do not share a warm session.

To save one result at an exact path, pass `--out-file PATH` (for example `gflow image t2i "..." --out-file hero.png`). Use `-o/--output` to select the output format (`json|table|id`). Non-format arguments to `-o` fail fast with exit 2 reminding you to use `--out-file`. See [USAGE](https://ffroliva.github.io/gflow-cli/docs/USAGE/#gflow-image-t2i).

Scripts that branch on exit codes can opt in to the stable core now (0 ok, 1 error, 2 usage, 3 auth, 130 interrupted) by setting `GFLOW_CLI_EXIT_CODES=2`. It becomes the default in a later release. See [ERRORS: the stable core](https://ffroliva.github.io/gflow-cli/docs/ERRORS/#exit-codes-the-stable-core-opt-in-in-this-release).

> **Why `--browser chrome`?** It is the only strategy that marks the profile as a real-Chrome profile, which is what later generation runs open it with. The default `auto` picks it whenever Chrome is installed — see [docs/AUTHENTICATION.md](https://ffroliva.github.io/gflow-cli/docs/AUTHENTICATION/).

> **Installing from a local checkout?** `uv tool install <path>` **ignores `uv.lock`** and resolves dependencies from the `pyproject.toml` ranges, so it can hand you a Playwright build this project has never tested. Playwright ships the browser driver, and an untested minor can wedge a generation silently. Carry the locked version explicitly:
>
> ```bash
> uv tool install --force --with playwright==1.66.0 .
> ```
>
> Installing from PyPI (`uv tool install gflow-cli`) is unaffected — the published range is upper-bounded. Check what you actually have with `uv tool run --from gflow-cli python -c "import importlib.metadata as m; print(m.version('playwright'))"`.

For the full 10-minute walkthrough with troubleshooting and multi-account setup, see **[USER_GUIDE: Journey 1](https://ffroliva.github.io/gflow-cli/docs/USER_GUIDE/#journey-1-first-time-setup-10-minutes)**.

## Which Google Flow models does gflow-cli support?

`gflow models list` prints the full list from the installed version (including `veo-lite-lp`, a lower-priority Veo 3.1 Lite). Its `retires on` column reads retirement dates from Flow's live model catalog (page-free, cached 24 h per profile; pass `--refresh` to re-read) when a saved session is available, falling back to the built-in static dates with no browser and no spend.

| Kind | Model | Alias | Max length / refs |
|---|---|---|---|
| Video | Omni 1.2 Flash | `omni-1.2` | 15 s, 7 reference images |
| Video | Veo 3.1 Lite | `veo-lite` | 8 s, 3 reference images |
| Image | Nano Banana 2.1 | `nano2` | 10 reference images |
| Image | Nano Banana 2 Lite | `nano2-lite` | 3 reference images |
| Image | Nano Banana 3 | `nano3` | 14 reference images |

Flow has retired Omni 1.1 Flash, Veo 3.1 Fast, Veo 3.1 Quality, Nano Banana Pro and Imagen 4. gflow refuses them before submit and names a replacement ([known issue](KNOWN_ISSUES.md#models-flow-has-retired)). Nano Banana Pro still works with `--provider gemini`.

Video comes in 16:9 and 9:16; images in 16:9, 4:3, 1:1, 3:4, 9:16 plus Flow's 9 aspect-dropdown ratios (8:1, 4:1, 21:9, 3:2, 5:4, 1:8, 1:4, 2:3, 4:5 on `flow.google.com`). Which models and durations your account sees depends on your Flow plan; `gflow capabilities` reports what this install can drive.

## How does gflow-cli protect my Flow credits and my account?

- **Only video spends credits.** Image generation spends no credits (it counts against a daily image quota), and Scene stitching is free.
- **A server that cannot spend.** `gflow mcp run --no-spend` never registers the credit-spending tools, so an agent cannot call them at all.
- **Cost before commitment on multi-clip runs.** `video chain`, `video extend` and `movie run` take `--dry-run` to show the plan without submitting anything, and `chain` and `extend` ask before they spend.
- **Never billed twice.** A billed request is sent once and never retried automatically, and `gflow run --resume` skips a row only when every file it wrote still exists and matches the local catalog, and generates the rest again.
- **Every error says whether you were charged.** Errors that gflow raises carry `charged: yes | no | maybe` and, in nearly every case, a `next_action` (`retry`, `reauth`, `reconcile`, `fix_input`), in both the CLI's `--json` output and MCP replies ([ERRORS](https://ffroliva.github.io/gflow-cli/docs/ERRORS/)). One exception: the CLI's `media trash` confirmation error has no `next_action` (its MCP twin returns `fix_input`). A call the MCP schema rejects before gflow runs gets the MCP SDK's own error.
- **Paced, not disguised.** gflow paces its submissions, and the commands that still drive Flow's interface use randomised interaction timing. The headless browser reports itself as `HeadlessChrome`. It does no IP rotation, uses no proxy unless you set one, and does no fingerprint spoofing by default ([ACCOUNT_SAFETY](https://ffroliva.github.io/gflow-cli/docs/ACCOUNT_SAFETY/)).
- **Fails loudly.** When Flow's interface changes, the run stops with a distinct exit code (selector drift is exit 23) instead of guessing.

## How does gflow-cli compare with other Google Flow automation tools?

Compared from each project's own README on 2026-11-25. "—" means that README does not state it.

| | gflow-cli | [GTAI-1/flow-mcp](https://github.com/GTAI-1/flow-mcp) | [ByteLandTechnology/flow-mcp](https://github.com/ByteLandTechnology/flow-mcp) | [kodelyx/flow-agent](https://github.com/kodelyx/flow-agent) | [swissmarley/gflow-cli](https://github.com/swissmarley/gflow-cli) | [crisng95/flowkit](https://github.com/crisng95/flowkit) |
|---|---|---|---|---|---|---|
| Surfaces | CLI and MCP server (48 tools), parity enforced in CI | MCP server, local web panel | MCP server | CLI, MCP server (5 tools), OpenAI-compatible REST API | CLI | Chrome extension, local REST API, dashboards |
| Install | `uv tool install gflow-cli` (PyPI) | git clone, npm build | npm, binaries | clone, `pip install -e`, unpacked Chrome extension, bridge process | npm | git clone, load unpacked extension |
| Official MCP Registry | Yes | — | — | — | no MCP | no MCP |
| MCP over HTTP | Yes (`gflow serve`) | — | — | SSE (per its `docs/MCP_GUIDE.md`) | no MCP | no MCP |
| macOS / Windows / Linux | All three | macOS, Windows | All three | — | — | macOS, Linux; Windows through WSL or Git Bash |
| Licence | MIT | — | MIT | MIT (README; no licence file in the repository) | MIT | MIT |
| Video, image, start/end frames, references | Yes | Yes | Yes | Text- and image-to-video, text-to-image | Yes | Yes |
| Extend past 8 s | Yes | Yes | Yes | — | Yes (to 148 s) | — |
| Characters | Yes | Yes, with edit | Yes, with edit | — | Yes | Yes |
| Upscale | Video 4K/1080p, image 2K/4K/8K | 1080p, 2K | — | — | 2K, 4K | Image 2K/4K export; video upscale not ported |
| OpenAI-compatible API | Images (`POST /v1/images/generations` and `/v1/images/edits` on `gflow serve`); video planned ([#1365](https://github.com/ffroliva/gflow-cli/issues/1365)) | — | — | Yes | — | — |
| Pool credits across Google accounts | No (one profile per call; switch with `gflow auth use`) | — | — | Yes | — | — |
| Spend lockout for agents (`--no-spend`) | Yes | — | — | — | — | — |
| `charged` field on every error | Yes | — | — | — | — | — |
| Per-call credit cap | Yes (`--max-credits`, read from Flow's own quote) | Yes (`max_credits`) | — | — | — | — |
| Video-to-video edit | Yes (`video edit`, flow.google.com; local file with up to 5 references, or a clip) | Yes | Yes | — | — | — |
| Narration audio | Yes (voice tts: edge-tts, Gemini or ElevenLabs voices) | Yes | — | — | — | Yes |
| Captions | Yes (`video captions`, `.srt` export) | Yes | — | — | — | — |
| Join clips | Yes, server-side (`scene create`) or local with music and voiceover (`video assemble`) | Yes, with music and voiceover | — | — | Yes (scene) | Yes, with music and narration |
| Bulk agent-mode image batch | Planned ([#1361](https://github.com/ffroliva/gflow-cli/issues/1361)) | Yes | — | — | — | — |
| Web control panel | Planned ([#1364](https://github.com/ffroliva/gflow-cli/issues/1364)) | Yes | — | — | — | Yes |
| Machine-readable self-description | `capabilities`, `--help --json`, `models`, `llms.txt`, agent skills | — | — | — | — | Agent skills |
| Live-verified against real Flow every release | Yes (since v0.54.0) | — | — | — | — | — |

The full list of planned items is in [#1367](https://github.com/ffroliva/gflow-cli/issues/1367). A correction to a cell is welcome as an issue or a pull request. For which tool fits which job, see [Google Flow automation tools compared](https://ffroliva.github.io/gflow-cli/docs/COMPARISON/).

## Frequently asked questions

### Is gflow-cli an official Google tool?

No. It is an independent, MIT-licensed project that drives your own signed-in Google Flow session.

### Is this the gflow-cli package on npm or JSR?

No. Other projects use the name, including Node.js packages on npm and JSR. This gflow-cli is the Python package on PyPI, maintained at [github.com/ffroliva/gflow-cli](https://github.com/ffroliva/gflow-cli) and listed in the MCP Registry as `io.github.ffroliva/gflow-cli`.

### Do I need a Gemini or Vertex AI API key?

No. By default gflow-cli uses your Google account's Flow access and Flow credits, not the pay-per-use API. Optionally, [`image t2i` / `i2i --provider gemini`](docs/USAGE.md#images-through-the-gemini-api) uses your own Gemini API key, billed by Google.

### Does it cost anything?

The tool is free. Video generation spends your Flow credits; image generation spends none but counts against a daily image quota.

### Can an AI agent spend my credits without asking?

Not when you register `gflow mcp run --no-spend`: the credit-spending tools are never registered. The Claude Code plugin also ships disabled.

### Does it run headless or on a server?

Mostly, yes. Sign-in needs a display once. After that, the measured image and video shapes mint their reCAPTCHA token in a headless Chrome and go to Flow over direct HTTP, with no visible window. Commands that still drive Flow's interface (for example `video edit`, `character create`, `video r2v` with more than one reference) open a headed window and need a display (`video extend`, `media trash`/`restore`, `image i2i` with one local reference, the 720p and 270p video exports, capped text-to-video of an explicit measured key, reference-to-video from one local image and a plain `movie run` also drive the interface, but headless); on a Linux server that means Xvfb. `gflow serve` reads local input files only from the output directory and the directories in `GFLOW_CLI_MCP_INPUT_DIRS`. The per-command list is in [BROWSER_MODES](https://ffroliva.github.io/gflow-cli/docs/BROWSER_MODES/); macOS, Linux and accounts Flow serves on labs.google are unmeasured (see [Architecture](#architecture--current-limitations)).

### Does it work with flow.google.com as well as labs.google?

Yes. It drives both Flow frontends and chooses the driver from the host that Flow serves for your account. On flow.google.com it supports text-to-video, image-to-video and reference-to-video from local files. It also supports Nano Banana image generation, a single-segment extend, image and video upscale, and characters by `@Name`. Features that are not ported yet still use the labs driver ([Architecture](#architecture--current-limitations)).

### Which Python version?

Python 3.12, 3.13 or 3.14 are supported. The browser-backed tests run on 3.13; 3.11, 3.12 and 3.14 run
the rest of the offline suite. Python 3.11 is **deprecated**: it keeps working, and
support ends with the first release after its upstream end of life in October 2027. Python 3.15 is not
supported yet: the package declares `<3.15`, because `lz4` (a dependency of `browser-cookie3`) publishes no
wheel for it, so an install there needs a C compiler. A Python version is supported once every dependency
installs from wheels on it. `uv tool install gflow-cli` picks a supported Python on its own; to choose one:
`uv tool install --python 3.13 gflow-cli`. `pip` and `pipx` use the Python they run on, so on 3.15 they
install the newest release that does not carry the bound: use `pipx install --python python3.14 gflow-cli`.

### Is there a Google Flow API?

Google does not publish a public Flow API. gflow-cli drives your own signed-in Flow session and exposes it as a command-line tool, MCP tools and an OpenAI-compatible image endpoint (`gflow serve`: `POST /v1/images/generations`, `/v1/images/edits`, `GET /v1/models`).

### Is there a Veo 3 CLI?

Yes. `gflow video t2v`, `i2v` and `r2v` generate Veo 3.1 video from the terminal, and the same operations are MCP tools. Omni models use the same commands.

### Where is Google Flow available?

Google lists the supported countries and territories in [Where you can use Google Flow](https://support.google.com/flow/answer/16353544). gflow-cli adds no regional access. If your network needs a proxy or a package mirror, see [Behind a proxy or a package mirror](https://ffroliva.github.io/gflow-cli/docs/USER_GUIDE/#15-behind-a-proxy-or-a-package-mirror).


## Made with gflow-cli: a talking avatar

[![Avalyn, a Google Flow avatar made with gflow-cli: watch on YouTube](https://img.youtube.com/vi/4In3FZYw5S4/maxresdefault.jpg)](https://youtu.be/4In3FZYw5S4)

Avalyn is one consistent character, speaking three lines across three camera angles. Every shot was generated on Google Flow by gflow-cli (Nano Banana 2 for the portrait, Veo Omni 1.2 Flash for the takes), with no clicks in the Flow UI: a character with a voice, three reference-to-video takes, a lip-sync check per take, and `gflow video assemble` to join them. The TV graphics are a [Remotion composition](https://github.com/ffroliva/gflow-cli-remotion).

**Make your own:** the [avatar video recipe](https://ffroliva.github.io/gflow-cli/docs/AVATAR_VIDEO_RECIPE/) lists the requirements, the engines and every command, and [`examples/avatar-video/`](examples/avatar-video/) has the prompts and a script that runs it end to end (at most 48 Flow credits). The script checks lip sync unless `SKIP_QA` is set, and does not check the words: watch each take before you publish the cut.

## Examples

One command in, real Flow output back. Left: `gflow image t2i` generating a photorealistic scene in your library. Right: a frame-to-frame transform.

![gflow-cli examples: text-to-image generation, and a before/after frame transform](https://raw.githubusercontent.com/ffroliva/gflow-cli/main/docs/assets/examples.webp)

## Demo

![gflow image t2i runs a single 9:16 prompt, streams structlog output, and writes a PNG to disk](https://raw.githubusercontent.com/ffroliva/gflow-cli/main/docs/assets/example-run.gif)

A single `gflow image t2i "..." --aspect 9:16 --model nano2` call against a logged-in Flow profile. The terminal streams the run's `structlog` JSON, then lists the written PNG. Chrome starts headless only to mint the reCAPTCHA token; the request itself goes to Flow over direct HTTP, so no browser window opens.

Reproduce the recording with [`scripts/record_demo.ps1`](scripts/record_demo.ps1) (Windows, OBS, ffmpeg, gifski). More formats, including the side-by-side split-screen: **[docs/DEMOS.md](docs/DEMOS.md)**.

## Documentation

[**docs/INDEX.md**](docs/INDEX.md) is the master routing layer. Quick links:

**Usage data:** gflow stores local usage counters and, after an interactive notice (and explicit consent in the EU/EEA), uploads weekly totals without an identifier. See [the privacy notice](https://ffroliva.github.io/gflow-cli/docs/TELEMETRY/) and [how to turn it off](https://ffroliva.github.io/gflow-cli/docs/TELEMETRY/#turn-usage-uploads-off-or-on).

| Topic | Read |
|---|---|
| 🎯 **Getting started** | [User Guide](https://ffroliva.github.io/gflow-cli/docs/USER_GUIDE/) · [Usage](https://ffroliva.github.io/gflow-cli/docs/USAGE/) · [Configuration](https://ffroliva.github.io/gflow-cli/docs/CONFIGURATION/) |
| **Storage & catalog** | [External Storage](https://ffroliva.github.io/gflow-cli/docs/EXTERNAL_STORAGE/) · [Data Layer](https://ffroliva.github.io/gflow-cli/docs/DATA_LAYER/) |
| 🎭 **Characters** | [Characters](https://ffroliva.github.io/gflow-cli/docs/CHARACTER/), reusable subjects (`gflow character`) |
| 🤖 **Agentic & automation** | [Instructions](https://ffroliva.github.io/gflow-cli/docs/INSTRUCTIONS/) (`gflow instructions`, persistent brief cards) · [Movie](https://ffroliva.github.io/gflow-cli/docs/MOVIE/) (`gflow movie`, multi-scene manifests) · [Tools](https://ffroliva.github.io/gflow-cli/docs/TOOLS/) (`--tool`, prompt rewriting) · [MCP server](https://ffroliva.github.io/gflow-cli/docs/MCP/) (`gflow mcp run` / `gflow serve`) |
| 🔐 **Auth & sessions** | [Authentication](https://ffroliva.github.io/gflow-cli/docs/AUTHENTICATION/) · [Known issues](KNOWN_ISSUES.md) |
| 📣 **Where to install from** | [Marketplaces](docs/MARKETPLACES.md) (every channel and what each actually delivers) · [Container](docs/CONTAINER.md) (why the image introspects but cannot generate) |
| 🏗️ **Internals** | [Architecture](https://ffroliva.github.io/gflow-cli/docs/ARCHITECTURE/) · [Security](https://ffroliva.github.io/gflow-cli/docs/SECURITY/) · [Usage data notice](https://ffroliva.github.io/gflow-cli/docs/TELEMETRY/) · [Debugging](https://ffroliva.github.io/gflow-cli/docs/DEBUGGING/) |
| 📦 **Releases** | [Changelog](CHANGELOG.md) · [Roadmap](ROADMAP.md) · [Release protocol](RELEASE.md) · [Project status](docs/PROJECT_STATUS.md) |
| 🤝 **Contributing** | [Contributing](CONTRIBUTING.md) · [Development](https://ffroliva.github.io/gflow-cli/docs/DEVELOPMENT/) · [GitHub workflow](docs/GITHUB.md) |

## For AI agents & LLMs

gflow-cli ships four agent entry points. Pick the one your tool reads first.

| File | Audience | Tools |
|---|---|---|
| [**AGENTS.md**](AGENTS.md) | Universal coding-agent spec | Cursor · Codex · Aider · Antigravity · Jules · Devin · Windsurf · Zed · Warp · opencode · Copilot |
| [**CLAUDE.md**](CLAUDE.md) | Claude Code's auto-loaded memory | Claude Code |
| [**llms.txt**](llms.txt) | LLM-readable summary (llmstxt.org format) | Paste into ChatGPT, Claude, or Gemini to onboard the model |
| [`skills/gflow-cli/SKILL.md`](skills/gflow-cli/SKILL.md) | Claude Code Skill | Symlink into `~/.claude/skills/` |

An agent can also read the whole command tree from the CLI itself: `gflow --help --json`. Once per session, it should read `gflow docs overview` (the MCP server sends the same brief as its initialization instructions); MCP clients read every published page (or individual `##` sections) as the resources `gflow://docs`, `gflow://docs/{topic}`, and `gflow://docs/{topic}/{section}`, and each error's `docs` member names the topic to read next.

To connect an MCP client, see [How do I connect Claude Code, Cursor or Codex to Google Flow?](#how-do-i-connect-claude-code-cursor-or-codex-to-google-flow)

Onboard any agent in one line. Paste this into your agent of choice:

> *"Read [AGENTS.md](https://github.com/ffroliva/gflow-cli/blob/main/AGENTS.md) and [docs/INDEX.md](https://github.com/ffroliva/gflow-cli/blob/main/docs/INDEX.md), then help me with my Flow batch."*

## Architecture & current limitations

```text
gflow CLI / MCP server
   ├─ measured shapes ─→ headless Chrome mints the reCAPTCHA token ─→ direct HTTP ─→ Flow
   └─ other surfaces  ─→ headed Chrome drives Flow's interface (ui_automation)    ─→ Flow
```

**Current transport.** For the request shapes that have been measured, gflow-cli starts Chrome headless only to mint the reCAPTCHA token and sends the request to Flow over direct HTTP: text-to-image, image-to-image with a measured image-reference shape or one saved character, the image rows of `gflow run` that carry no reference, text-to-video at measured settings, image-to-video from a local start frame, the 1080p video upscale, and the 2K image upscale. `gflow serve` and `gflow mcp run` follow the same rules. Flow refuses some submits as unusual activity without billing them; such a refusal is retried once, from a new headless browser process (a headed one for an image upscale under `auto`). `GFLOW_CLI_BROWSER_VISIBILITY` (`auto`, `headless`, `headed`; default `auto`) or `--browser-visibility headed` shows the window. The per-command list is in [BROWSER_MODES](https://ffroliva.github.io/gflow-cli/docs/BROWSER_MODES/); the evidence is the [direct video and headless mint spike](https://github.com/ffroliva/gflow-cli/blob/main/docs/superpowers/spikes/2026-11-27-direct-video-and-headless-mint.md) ([#1371](https://github.com/ffroliva/gflow-cli/issues/1371)). How the product worked before v0.108.0 is recorded once, in [ARCHITECTURE § Before v0.108.0](https://ffroliva.github.io/gflow-cli/docs/ARCHITECTURE/#before-v01080-a-headed-browser-for-generation).

**Two Flow frontends:** Google is moving accounts from `labs.google` to `flow.google.com` ([#639](https://github.com/ffroliva/gflow-cli/issues/639)). It is the same product with a different widget toolkit and wire protocol (`batchexecute` instead of `aisandbox-pa`). The migrated driver covers:

- text-to-video, image-to-video from local start/end frames or image UUIDs catalogued in the same `--project` (caption optional, [#2280](https://github.com/ffroliva/gflow-cli/issues/2280)), and reference-to-video from local files;
- text-to-image and image-to-image from local files;
- a single-segment `video extend`.

Image generation supports Nano Banana 2.1 (`nano2`, [#958](https://github.com/ffroliva/gflow-cli/issues/958)), 2 Lite, and 3 (`nano3`, [#1922](https://github.com/ffroliva/gflow-cli/issues/1922)). It supports the five classic aspect ratios (16:9, 4:3, 1:1, 3:4, 9:16) plus the nine additional aspect-dropdown ratios (8:1, 4:1, 21:9, 3:2, 5:4, 1:8, 1:4, 2:3, 4:5, [#1967](https://github.com/ffroliva/gflow-cli/issues/1967); UI-routed, and refused with exit 11 on accounts without Flow's dropdown) and counts 1–4. An existing project is required at the transport boundary. Images can tag a character by `@Name`. Reference-to-video takes a named character with `--reference-entity` and `--reference-entity-name` ([#723](https://github.com/ffroliva/gflow-cli/issues/723)). An account that is served the **agent-only** composer ([#799](https://github.com/ffroliva/gflow-cli/issues/799)) gets text-to-image and text-to-video only. An image `--ref <uuid>` ([#995](https://github.com/ffroliva/gflow-cli/issues/995), with a stored Flow caption) or a video `i2v` `--initial-frame` / `--end-frame <uuid>` ([#1542](https://github.com/ffroliva/gflow-cli/issues/1542); caption optional since [#2280](https://github.com/ffroliva/gflow-cli/issues/2280)) is bound in place, with no upload, when the catalog records it in the same `--project` (with `nano3` at count 1, 1 or 2 distinct captioned same-project UUIDs also route over direct HTTP across the five classic aspects). Image `--ref <uuid>`s from another project, ones gflow never catalogued, or uncaptioned in-project UUIDs can only be sent by id over direct HTTP (never with `--thinking-level` or `--resolution`): with `nano2`, one reference at one of the five classic measured aspects (16:9, 4:3, 1:1, 3:4, 9:16; count 1–4) or 2 to 4 distinct captioned references at 9:16 and count 1; with `nano3`, one reference at 9:16 or 2 to 5 distinct captioned references at 3:4 (count 1); with `nano2-lite`, one reference at 9:16 and count 1 ([#933](https://github.com/ffroliva/gflow-cli/issues/933), [#1906](https://github.com/ffroliva/gflow-cli/issues/1906), [#1922](https://github.com/ffroliva/gflow-cli/issues/1922), [#2111](https://github.com/ffroliva/gflow-cli/issues/2111), [#2142](https://github.com/ffroliva/gflow-cli/pull/2142)). At a dropdown ratio such a UUID is refused (exit 36).

These keep the labs driver until they are ported: other UUID media references, an entity id without a name, instructions, and the rest of the matrix (`GFLOW_CLI_FLOW_HOST`, see [CONFIGURATION](https://ffroliva.github.io/gflow-cli/docs/CONFIGURATION/#gflow_cli_flow_host)).

**Remaining limits.**

- The one-time `auth login` is interactive and needs a display.
- Reference-to-video beyond one local image, `video edit`, image-to-video with an end frame, 1080p upscales of clips the direct route does not cover, `scene create`, `character create`, `instructions`, `movie run` with characters or instruction cards, and any other video run with a credit cap (`--max-credits`, MCP `max_credits`) other than a text-to-video of an explicit measured key still drive Flow's interface in a headed browser; `video extend` on flow.google.com drives it headless, `media trash`/`restore` run with no browser or in a headless one, image-to-image from one local `--ref` file in an existing project with `nano2` runs headless when the uploaded shape goes direct, reference-to-video from one local image and a plain `movie run` run headless, and the 720p, GIF and (unmeasured) 4K video upscales run headless. Each UI surface was measured headless in [#1554](https://github.com/ffroliva/gflow-cli/issues/1554); the evidence for those that stay headed is in [BROWSER_MODES](https://ffroliva.github.io/gflow-cli/docs/BROWSER_MODES/).
- Request shapes that have not been measured fall back to the interface path.
- The headless mint was measured on Windows only, on accounts served flow.google.com. macOS, Linux and accounts Flow serves on labs.google are unmeasured.
- The headless browser reports itself as `HeadlessChrome`. It is not a stealth technique, and Google may treat it differently in future.

## Project status

**Beta.** These features run end-to-end on `ui_automation`:

- images: t2i, i2i, upload, upscale and batch;
- video: t2v, i2v, r2v, chain, extend and upscale;
- `image generate` and `video generate`, which pick the mode from the inputs;
- a six-model video picker (Veo 3.1 and Omni), plus `--duration` and `--count`.

Beyond single generations:

- `gflow movie` renders multi-scene manifests;
- `gflow instructions` manages persistent Agent-Mode brief cards (credits-free);
- `gflow character` handles reusable subjects;
- `gflow scene` does credit-free server-side stitching;
- `--tool` applies prompt-rewriting tools.

An MCP server (`gflow mcp run` for stdio, `gflow serve` for Streamable HTTP) exposes the core surface to AI agents. A CI-enforced CLI↔MCP parity contract keeps the two surfaces in step.

Full milestone history lives in [CHANGELOG.md](CHANGELOG.md). Where the project is heading: [ROADMAP.md](ROADMAP.md).

## Support gflow-cli

gflow-cli is maintained by one person. Every release is verified against real Google Flow, which spends real AI credits. Sponsorship pays for that verification.

[![Sponsor $5 one-time](https://img.shields.io/badge/☕_sponsor-$5_one--time-ea4aaa?logo=githubsponsors&logoColor=white)](https://github.com/sponsors/ffroliva/sponsorships?frequency=one-time&amount=5)
[![Sponsor $5 a month](https://img.shields.io/badge/💖_sponsor-$5_a_month-ea4aaa?logo=githubsponsors&logoColor=white)](https://github.com/sponsors/ffroliva/sponsorships?frequency=monthly&amount=5)

Relying on gflow-cli at work, or want to reach its users? Companies can sponsor a featured banner or a sponsor row here, each with a tracked link. Details: [docs/SPONSORS.md](https://ffroliva.github.io/gflow-cli/docs/SPONSORS/).

Patched gflow-cli in your fork? Please [open an issue](https://github.com/ffroliva/gflow-cli/issues) or a pull request — a fix that lands upstream helps everyone.

### Hall of fame

<!-- sponsors:start -->
No sponsors yet. <a href="https://github.com/sponsors/ffroliva/sponsorships?frequency=one-time&amp;amount=5">Be the first</a> — every public sponsor is listed here.
<!-- sponsors:end -->

## License & legal

[MIT License](LICENSE) © 2026 Flavio Oliva (`ffroliva`). The MIT license covers `gflow-cli`'s code only. It grants no rights to Flow, Veo model output, or any Google service. Google's own terms (Labs Additional Terms and any plan-specific subscription terms) govern your generations. See the [DISCLAIMER](DISCLAIMER.md).

## Acknowledgements

- [`edge-tts`](https://github.com/rany2/edge-tts), design inspiration for community SDKs over private cloud APIs.
- [`googleapis/python-genai`](https://github.com/googleapis/python-genai), the official Veo SDK that a future provider release may alias.
- [Keysight, *Google Labs – Flow AI with Veo3: A Network Traffic Analysis*](https://www.keysight.com/blogs/en/tech/nwvs/2025/08/04/google-flow-ai-har-analysis), an independent capture that helped validate the route patterns.

---

## Stats

[![GitHub stars](https://img.shields.io/github/stars/ffroliva/gflow-cli?style=social&cacheSeconds=3600)](https://github.com/ffroliva/gflow-cli/stargazers)
[![GitHub forks](https://img.shields.io/github/forks/ffroliva/gflow-cli?style=social&cacheSeconds=3600)](https://github.com/ffroliva/gflow-cli/network/members)
[![GitHub watchers](https://img.shields.io/github/watchers/ffroliva/gflow-cli?style=social&cacheSeconds=3600)](https://github.com/ffroliva/gflow-cli/watchers)
[![GitHub issues](https://img.shields.io/github/issues/ffroliva/gflow-cli?cacheSeconds=3600)](https://github.com/ffroliva/gflow-cli/issues)
[![GitHub pull requests](https://img.shields.io/github/issues-pr/ffroliva/gflow-cli?cacheSeconds=3600)](https://github.com/ffroliva/gflow-cli/pulls)
[![GitHub last commit](https://img.shields.io/github/last-commit/ffroliva/gflow-cli?cacheSeconds=3600)](https://github.com/ffroliva/gflow-cli/commits/main)
[![GitHub repo size](https://img.shields.io/github/repo-size/ffroliva/gflow-cli?cacheSeconds=3600)](https://github.com/ffroliva/gflow-cli)
[![PyPI downloads](https://static.pepy.tech/badge/gflow-cli/month)](https://pepy.tech/project/gflow-cli)

### Project quality

[![Quality Gate Status](https://sonarcloud.io/api/project_badges/measure?project=ffroliva_gflow-cli&metric=alert_status)](https://sonarcloud.io/summary/new_code?id=ffroliva_gflow-cli)
[![Release](https://github.com/ffroliva/gflow-cli/actions/workflows/release.yml/badge.svg)](https://github.com/ffroliva/gflow-cli/actions/workflows/release.yml)
[![Type checked: pyright](https://img.shields.io/badge/type%20checked-pyright-blue.svg)](https://github.com/microsoft/pyright)
[![Code style: ruff](https://img.shields.io/badge/code%20style-ruff-000000.svg)](https://github.com/astral-sh/ruff)
[![Tests: TDD](https://img.shields.io/badge/tests-TDD-brightgreen.svg)](CONTRIBUTING.md)
[![Platforms: macOS · Windows · Linux](https://img.shields.io/badge/platforms-macOS%20%C2%B7%20Windows%20%C2%B7%20Linux-lightgrey.svg)](https://ffroliva.github.io/gflow-cli/docs/CONFIGURATION/)
[![Ask DeepWiki](https://img.shields.io/badge/Ask-DeepWiki-1f6feb.svg)](https://deepwiki.com/ffroliva/gflow-cli)

### Star history

<!-- DO NOT strip `sealed_token` from the URLs below. GitHub restricted the public
     /stargazers endpoint (2026-06-30), so star-history can only build this chart from a
     token-authenticated request. Its per-repo cache expires in <3 days, so a tokenless
     URL renders a "GitHub restricted access to star data" placard — served as HTTP 200,
     which is why nothing catches it. `.github/workflows/star-history-watch.yml` probes
     for exactly that. The token is sealed with star-history's key and grants metadata
     read on a public repo; it is safe in a public README, and they recommend it. -->
<picture>
  <source media="(prefers-color-scheme: dark)" srcset="https://api.star-history.com/chart?repos=ffroliva/gflow-cli&type=date&theme=dark&legend=top-left&sealed_token=7kTiE_HExjjY2aT7O-_hMxY_Mf6n-ET17mi_RXcRjCSS5rHSBDMd7xFYCzT_yaXhAXrgF8AGTQc6mny_qfuJc7473KGqb-5U41Dpu-tpZIS1IYl-xVQR9ziGJtL0KWQVyWZU1IoUmLWwo43PhgVTo4MJfmWOvluFJq2zlGxE_iLl9wMRgpwQaiC4ufOK" />
  <img alt="Star history chart for ffroliva/gflow-cli" src="https://api.star-history.com/chart?repos=ffroliva/gflow-cli&type=date&legend=top-left&sealed_token=7kTiE_HExjjY2aT7O-_hMxY_Mf6n-ET17mi_RXcRjCSS5rHSBDMd7xFYCzT_yaXhAXrgF8AGTQc6mny_qfuJc7473KGqb-5U41Dpu-tpZIS1IYl-xVQR9ziGJtL0KWQVyWZU1IoUmLWwo43PhgVTo4MJfmWOvluFJq2zlGxE_iLl9wMRgpwQaiC4ufOK" />
</picture>

If `gflow-cli` saves you time, please ⭐ the repo. It is the cheapest way to support the project.
