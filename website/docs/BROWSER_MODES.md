---
description: "When gflow-cli opens a browser: headless to mint reCAPTCHA tokens or drive measured Flow surfaces, a visible window for the rest, and the mode of each command."
---

# Browser modes: does this command open a window?

Since v0.108.0, gflow-cli uses a browser only where it is strictly necessary. For the request
shapes that have been measured, Chrome starts **headless** and does one thing: it mints the
reCAPTCHA token. The request itself goes to Flow over direct HTTP. Surfaces that still need
Flow's own interface open a **headed** (visible) Chrome window. Local commands open no browser.

This page is the single source of the per-command list. The wire details of the direct path are
in [DIRECT_TRANSPORT](https://github.com/ffroliva/gflow-cli/blob/develop/docs/DIRECT_TRANSPORT.md); the settings are in
[CONFIGURATION](CONFIGURATION.md#gflow_cli_browser_visibility).

All rows below describe the default, `GFLOW_CLI_BROWSER_VISIBILITY=auto`.

## Headless (direct HTTP, the browser only mints the token)

| Command | Browser mode in v0.126.0 | Why |
|---|---|---|
| `image t2i` | headless | Text-to-image with `nano2` (the 5 measured direct aspects: 9:16, 16:9, 1:1, 4:3, 3:4; count 1-4), `nano3` (the 5 measured direct aspects, count 1), or `nano2-lite` (9:16, count 1), no reference; no `--thinking-level` or `--resolution`: the measured image shapes (the 9 aspect-dropdown ratios route via Flow's headed UI; an explicit `--resolution` 1k/2k, `nano3` only, also takes the UI and runs headed under `auto`, because a direct request carrying it is not measured, #1985) |
| `image generate` | headless | Resolves to `t2i` or `i2i`; the same rules apply to the resolved command |
| `image i2i` | headless | The measured uploaded-UUID reference shapes ([DIRECT_TRANSPORT](https://github.com/ffroliva/gflow-cli/blob/develop/docs/DIRECT_TRANSPORT.md)): with `nano2`, one image reference (in the project, captioned or not, or from another project; count 1-4) or 2 to 4 distinct captioned ones (9:16, count 1); with `nano3` (count 1), one image (in-project or cross-project, captioned or not) at 9:16, one captioned in-project image at 16:9, 1:1, 4:3, or 3:4, 2 to 5 distinct captioned images (including cross-project) at 3:4, or 2 distinct captioned in-project images at 9:16, 16:9, 1:1, or 4:3; with `nano2-lite`, one image of this or another project (9:16, count 1); or one saved character passed as `--reference-entity` with its `--reference-entity-name` (`nano2`, count 1-4); none with `--thinking-level` or `--resolution`, and only at the five classic measured aspects. Raw local `--ref` files follow the `image i2i --ref` row below |
| `run` | per row | Each image row routes on its own shape; a row with a `"ref"` or a character takes the UI path, and a run with any UI row launches headed for the whole run |
| `video t2v` | headless | `--model omni-1.2-flash --duration 4 --resolution 360p`, 9:16 or 16:9, count 1: the measured text-to-video key. With no `--model`, the key is built from the model selected in the account's Flow settings, and the command goes direct when that selection forms a measured key; an explicit `--duration` or `--resolution` that no measured key carries (for example `--resolution 720p`) takes the headed UI path from the start |
| `video i2v` | headless | A **local** start frame, 9:16, the default model (Veo 3.1 Lite) or `--model veo-lite`, no `--duration` / `--resolution`: the measured image-to-video key. A JPEG whose EXIF orientation is a quarter turn (a phone photo taken upright) takes the UI path |
| `video generate` | headless | Resolves to `t2v` / `i2v` / `r2v`; the rules of the resolved command apply |
| `video upscale` | headless | A clip in the local catalog with a workflow id and a 16:9 or 9:16 aspect, any model or duration ([spike](https://github.com/ffroliva/gflow-cli/blob/develop/docs/superpowers/spikes/2026-12-07-direct-video-upscale-scales.md)), or a clip whose workflow id and aspect Flow's project listing (`Zzl0ze`, read with no browser while `GFLOW_CLI_WIRE_READS` is on) names when the catalog lacks them or names an older workflow (a clip extended since it was catalogued, [#1900](https://github.com/ffroliva/gflow-cli/issues/1900)). `--scale 1080p`, and `--scale 720p` of a clip below 720p, send Flow's export request (`p0UkFb`), which needs the browser's reCAPTCHA token; `--scale 720p` of a 720p clip reads the original and `--scale 270p` reads the GIF (`QZasKb`), with no token. A 1080p or 720p export Flow already holds is downloaded without a new request. `--scale 4k` goes the same way by decision, not measured (no Ultra account; it spends credits, about 50 measured through the menu): with `GFLOW_CLI_MAX_CREDITS` set it keeps the download menu, whose item carries the quote, and so does a clip whose catalogued workflow and aspect the project listing did not confirm (the listing unreadable or naming another version, or the direct read off, [#1900](https://github.com/ffroliva/gflow-cli/issues/1900)), and a 4K request Flow refuses before accepting it falls back to the menu ([#1554](https://github.com/ffroliva/gflow-cli/issues/1554)). A read that fails before any request is sent falls back to the download menu. The reads that need no token run first with no browser at all (see [No browser](#no-browser)) |
| `image upscale` | headless | `--scale 2k` sends `SPrCad` with a token minted in a headless browser; measured three times on each of two accounts, 0 credits ([#1592](https://github.com/ffroliva/gflow-cli/issues/1592)). One account refuses a headless token for this request, in Flow's page as much as over direct HTTP, and accepts a headed one: under `auto` a refused token is retried once with a headed browser, so on that account a window opens. `--scale 4k` and `--scale 8k` (Ultra) go direct (measured once on one Ultra account); a 4K or 8K request Flow refuses before upscaling anything falls back to the download menu |
| `image layers` | headless | Splits one flat image (local file or Flow media UUID) into full-canvas layers (`b7qELb`) over direct HTTP on `flow.google.com` with a headless `IMAGE_GENERATION` token mint (0 Veo credits, paid Google AI plan required); under a configured proxy or `GFLOW_CLI_TRANSPORT=ui_automation` runs the same RPC from a headless `flow.google.com` page context (auto-creating a missing project without `--project` opens headed) |
| `image svg` | headless | Generates a layered SVG (`NY6MHc`) with `<g>` groups, `<text>`, and companion RGBA PNGs over direct HTTP on `flow.google.com` with a headless `IMAGE_GENERATION` token mint (0 Veo credits, paid Google AI plan required); under a configured proxy or `GFLOW_CLI_TRANSPORT=ui_automation` runs the same RPC from a headless `flow.google.com` page context (auto-creating a missing project without `--project` opens headed) |
| `video chain` | per clip | Direct when every clip is a measured shape; a chain with any UI clip launches headed for the whole chain |
| `serve` | same rules | The MCP tools and the HTTP endpoint route each request exactly as the CLI does; `browser_visibility` is the per-call twin of `--browser-visibility` |
| `mcp run` | same rules | As `serve` |

A zero video balance ends a planned direct video with exit 37 before any browser starts.

## Headless (Flow's UI, measured headless)

These commands drive Flow's own page, as the headed ones below do, but a run in a headless
browser has been measured, so `auto` runs them headless.

| Command | Browser mode | Why |
|---|---|---|
| `video extend` | headless on `flow.google.com`; headed on labs.google | Drives Flow's Extend control. A billed extend in a headless browser completed, with Flow's own quote read and enforced by `--max-credits` ([#1554](https://github.com/ffroliva/gflow-cli/issues/1554)). The labs.google path is unmeasured. `GFLOW_CLI_TRANSPORT=ui_automation` keeps it headed |
| `media trash` | none or headless | Sends Flow's trash mutation (`pGCYOe`) with no browser when the direct read is on and available (`GFLOW_CLI_WIRE_READS`; skipped while a proxy is configured); otherwise sends it from a flow.google.com page, which clicks nothing and was measured headless, trash and restore 2/2 in each mode ([#1554](https://github.com/ffroliva/gflow-cli/issues/1554)). Also `media restore`. `GFLOW_CLI_TRANSPORT=ui_automation` keeps the page fallback headed |
| `image i2i --ref` | headless for one qualifying `nano2` file | Under `auto`, the browser starts headless when the only reference is one local file, `--model nano2` is in effect, `--project` names an existing project and the post-upload request qualifies for direct HTTP ([#1554](https://github.com/ffroliva/gflow-cli/issues/1554)). Other local-file requests launch headed, including `nano3`. The upload or a reused in-project image can supply the ID for direct HTTP in that same browser session. `GFLOW_CLI_TRANSPORT=ui_automation` keeps the browser headed. |
| `image upload --project` | headless into an existing project | Uploads with the same `maseQ` write a local `image i2i --ref` file takes (its reCAPTCHA token minted in the browser), and falls back to that measured headless UI upload when the direct write cannot start; it follows the `image i2i --ref` row by decision ([#1200](https://github.com/ffroliva/gflow-cli/issues/1200)). Without `--project` (or `GFLOW_CLI_PROJECT`) the new project is created through Flow's UI and the run stays headed. `GFLOW_CLI_TRANSPORT=ui_automation` keeps it headed |
| `video upscale --scale 720p` (menu) | headless on `flow.google.com` | A clip the direct row does not cover (not catalogued and not named by the project listing, or the direct read unavailable) drives the video's download menu; 720p and the 270p GIF (`--scale 270p`) each ran twice in a headless browser matching a headed control, 0 credits, including on an account that was refusing headless image upscales at the time ([#1554](https://github.com/ffroliva/gflow-cli/issues/1554)). `GFLOW_CLI_TRANSPORT=ui_automation` or an explicit `GFLOW_CLI_FLOW_HOST=labs.google` keeps it headed |
| `video upscale --scale 4k` (menu) | headless on `flow.google.com` (not measured) | A clip the direct row does not cover, a capped 4K, or a 4K Flow refused over direct HTTP. Ultra only, so not measured: it follows the measured video download-menu path by an explicit decision ([#1554](https://github.com/ffroliva/gflow-cli/issues/1554)). It spends credits on the click, and a failure after the click is never retried. `--browser-visibility headed` shows the window |
| `video t2v --max-credits` | headless when only the cap needs the UI | A capped text-to-video whose uncapped request is an explicit measured key (for example `--model omni-1.2-flash --duration 4 --resolution 360p`; with no `--model` the key is the account's selection and it stays headed) reads Flow's quote in a headless browser: it reached the submit 2/2 headless matching a headed control with the submit aborted, and billed headless runs of that key on one account completed at the quoted 4 credits (3/3), and the other measured keys follow it by decision; an account that refused it headless refused the headed control too ([#1554](https://github.com/ffroliva/gflow-cli/issues/1554)). A capped video of any other shape and a capped image-to-video stay headed; a capped reference-to-video follows the `video r2v --ref` row. `GFLOW_CLI_TRANSPORT=ui_automation` keeps it headed |
| `video r2v --ref` | headless with one local image | A reference-to-video from exactly one local image (no saved asset, character, voice or `@` mention, one output) drives Flow's composer in a headless browser: it reached the submit 2/2 headless matching a headed control with the submit aborted, and a billed headless run (Omni 1.2 Flash, 4 s, 360p) completed at the quoted 4 credits; other models and durations follow it by decision, and a configured proxy is unmeasured ([#1554](https://github.com/ffroliva/gflow-cli/issues/1554)). An MCP reference given as a catalogued asset id resolves to its local file and counts as that file. An explicit `GFLOW_CLI_FLOW_HOST=labs.google` or `GFLOW_CLI_TRANSPORT=ui_automation` keeps it headed |
| `movie run` | headless for a plain movie | A manifest with no characters and no instruction cards drives each scene, on any model, through Flow's composer in a headless browser, and the retry loop's UI fallback keeps that browser: a billed one-scene headless run (Omni 1.2 Flash, 4 s) completed at 4 credits, and the e2e completed headless ([#1554](https://github.com/ffroliva/gflow-cli/issues/1554), [spike](https://github.com/ffroliva/gflow-cli/blob/develop/docs/superpowers/spikes/2026-11-30-headless-movie-and-agent-only.md)). Characters or instruction cards keep the whole run headed; an explicit `GFLOW_CLI_FLOW_HOST=labs.google` or `GFLOW_CLI_TRANSPORT=ui_automation` keeps it headed |

## Headed (Flow's UI)

| Command | Browser mode in v0.126.0 | Why |
|---|---|---|
| `auth login` | headed | Interactive sign-in; needs a display once |
| `auth accept-upload-terms` | headed | The account owner records Flow's video upload terms once per profile, in a terminal; headless persistence of the value is unmeasured |
| `auth open` | headed | Interactive browser session on an existing profile without auto-closing ([#1788](https://github.com/ffroliva/gflow-cli/issues/1788)) |
| `image batch` | headed | The stay-mounted UI batch drives the composer; on an account served flow.google.com, gflow cannot drive it yet in either mode (exit 36, [#639](https://github.com/ffroliva/gflow-cli/issues/639)), so headless is unmeasured |
| `image upscale` (menu) | headed | The download menu runs under the kill switch (`GFLOW_CLI_TRANSPORT=ui_automation`), with a proxy, or when the direct request could not be sent; an account served labs.google instead sends Flow's `upsampleImage` request from a headed browser. Headless was refused on one of two accounts while headed passed: after a day of runs, `SPrCad` answered `PUBLIC_ERROR_UNUSUAL_ACTIVITY` to three headless 2K upscales and accepted the headed one (unbilled); the other account passed both ([#1554](https://github.com/ffroliva/gflow-cli/issues/1554)). `--scale 4k` follows the same path |
| `movie run` (with characters or instruction cards) | headed | Characters are created or attached and instruction cards are synced in Flow's UI, which is not measured headless; scene requests carry no resolution, so no scene goes direct |
| agent-only composer | the command's own launch (unmeasured) | gflow recognises the agent-only composer ([#799](https://github.com/ffroliva/gflow-cli/issues/799)) only after the page loads, so it runs in the browser the command launched: headed for most UI commands, headless for a measured headless surface such as a plain `movie run`. No account available was served it, so headless on it is unmeasured ([spike](https://github.com/ffroliva/gflow-cli/blob/develop/docs/superpowers/spikes/2026-11-30-headless-movie-and-agent-only.md)). `--browser-visibility headed` shows the window |
| `video r2v` (other shapes) | headed | Two or more references, a saved asset, a character, an `@` mention, more than one output or `--ui-mode agentic` is not measured headless; reference-to-video is not measured over direct HTTP |
| `video edit` | headed | On an account served flow.google.com, the edit driver reaches the checked `jIps6` request with the submit aborted: for an existing clip by media id, headed in the $0 e2e and headless in a $0 spike; for a local clip, headed in the $0 e2e only (2026-12-08, [#1605](https://github.com/ffroliva/gflow-cli/issues/1605), `scripts/dev/spike_1605_clip_editor_dom.py`); a billed headless edit is unmeasured |
| `video i2v --end-frame` | headed | An end frame, or a start frame that is already in the project, is not a measured shape. A billed headless run was refused as unusual activity (unbilled) while the headed control completed ([#1554](https://github.com/ffroliva/gflow-cli/issues/1554)) |
| `video upscale --scale 1080p` (menu) | headed | 1080p of a clip the direct row does not cover is planned through the download menu and launches headed; not measured headless (the menu offered no 1080p on the clip tried). A planned direct 1080p that falls back to the menu at run time stays in the headless browser it launched |
| `scene create` | headed | Reads the retired labs.google session token; refused identically headless and headed on an account served flow.google.com (HTTP 410), so headless is unmeasured ([#1554](https://github.com/ffroliva/gflow-cli/issues/1554), [#639](https://github.com/ffroliva/gflow-cli/issues/639)) |
| `scene show` | headed | As `scene create` |
| `character create` | headed | On an account served flow.google.com, `--image` / `--body-image` creates the character in Flow's editor; `--face-prompt` / `--body-prompt` generate the images in the same editor ([#1587](https://github.com/ffroliva/gflow-cli/issues/1587)); headless is unmeasured |
| `character list` | headed | Reads the project's characters (also `character show` and `character rm`, which moves a character to Flow's Trash on flow.google.com); headless is unmeasured |
| `instructions add` | headed | Every `instructions` subcommand reads a labs.google route that an account served flow.google.com refuses, identically headless and headed, so headless is unmeasured ([#639](https://github.com/ffroliva/gflow-cli/issues/639)) |
| `project create` | headed | Creates the project in the UI (also `project rename`). With [`GFLOW_CLI_WIRE_WRITES=1`](CONFIGURATION.md#gflow_cli_wire_writes), the default `direct_http` transport and no `GFLOW_CLI_FLOW_HOST=labs.google`, it creates the project directly, with no browser, when Flow accepts the request; a stop before the send or a definite refusal falls back to this headed path, a throttle (HTTP 429, RPC code 8) is reported with no fallback, and a reply lost after the send exits 7 (`next_action: reconcile`) with no browser retry ([#1798](https://github.com/ffroliva/gflow-cli/issues/1798)) |
| `doctor --composer` | headed | Opens one project in the profile's browser and reads which composer rendered, clicking nothing on the project page ([#1386](https://github.com/ffroliva/gflow-cli/issues/1386)); not measured headless. Plain `doctor` opens no browser |
| `video t2v --max-credits` (other shapes) | headed | A credit-capped video (`--max-credits`, `GFLOW_CLI_MAX_CREDITS`, MCP `max_credits`) whose shape is not a measured direct key reads Flow's quote in the UI; direct video has no wire quote |

These conditions also send a request that would otherwise go direct to the headed UI path:

- a proxy (`GFLOW_CLI_BROWSER_PROXY`, or one the environment or the operating system configures);
- an account Flow serves on labs.google, or `GFLOW_CLI_FLOW_HOST=labs.google`;
- `GFLOW_CLI_UI_MODE=agentic` (or `--ui-mode agentic`), and the agent-only composer;
- an `@Name` mention in the prompt;
- `GFLOW_CLI_TRANSPORT=ui_automation` (the kill switch, below).

## No browser

| Command | Browser mode in v0.126.0 | Why |
|---|---|---|
| `video assemble` | none | Local ffmpeg processing |
| `video seam` | none | Local video analysis |
| `video captions` | none | Local ffmpeg processing |
| `image pptx` | none | Local SVG to PowerPoint conversion |
| `video transcribe` | none | Calls the configured transcription endpoint |
| `voice tts` | none | Calls the configured text-to-speech service |
| `audio narrate` (deprecated) | none | Calls the configured text-to-speech service |
| `audio generate` | none | Calls ElevenLabs (`ELEVENLABS_API_KEY`) or Google Flow Music (`www.flowmusic.app`, renewing the saved bearer session over HTTP after a one-time headed `gflow auth login --music`) |
| `docs` | none | Bundled documentation |
| `data list` | none | Local catalog (every `data` subcommand except `data sync`) |
| `data sync` | none on the title route; headed on the labs sync | The flow.google.com route reads project titles from Flow's listing (`UpteDb`), then each nameless project's captions and presence (`Zzl0ze`), directly, with no browser ([#1799](https://github.com/ffroliva/gflow-cli/issues/1799), [#1815](https://github.com/ffroliva/gflow-cli/issues/1815)); it runs when `GFLOW_CLI_FLOW_HOST=flow.google.com`, or under `auto` when the profile's last observed host is flow.google.com. Otherwise, including `auto` with no observed host, the labs sync reads each project in the profile's browser |
| `telemetry status` | none | Local settings and one weekly upload (every `telemetry` subcommand) |
| `update` | none | Runs the installer |
| `models list` | none | Live retirement dates, read at most once a day through the default profile (its cookies); the static table is the fallback; `--refresh` forces a read (also `models show`) |
| `capabilities` | none | Static capability report |
| `request-key` | none | Reads a command line and the local files it names |
| `cancel` | none | Local job queue |
| `reconcile` | none | Reads the job's Flow project (`Zzl0ze`) directly to settle a queued job whose outcome is unknown ([#1199](https://github.com/ffroliva/gflow-cli/issues/1199)); there is no browser fallback |
| `auth renew` | none or headless | Refreshes saved sessions headlessly, with no sign-in |
| `credits user` | none or headless | Read directly when the saved session is accepted; otherwise in the profile's browser (also `credits list`) |
| `collection list` | none or headless | Uses the direct read when available; otherwise a headless flow.google.com page. Also `create`, `move`, `rename` and `delete`; making a new folder (`create`, `move --create-if-missing`) uses the headless page unless `GFLOW_CLI_WIRE_WRITES=1` and the direct write is available |
| `setup` | none, or headed for sign-in | Diagnostics open no window; choosing Chrome sign-in opens one |
| `video upscale` | none, else as above | With the direct read on (`GFLOW_CLI_WIRE_READS`; skipped while a proxy is configured), `--scale 270p` (the GIF, `QZasKb`), `--scale 720p` of a 720p clip (the original, `as29s` and a download) and a 1080p, 720p or 4K export Flow already holds (`jwpduf`, `as29s`) are read with the profile's saved cookies and no browser; the result's `visibility` is `null`. Measured on two accounts, 0 credits (`scripts/dev/spike_upscale_browserless_reads.py`, [#1554](https://github.com/ffroliva/gflow-cli/issues/1554)). Anything that needs a token launches the browser as in the rows above; for the reads, any failure, a throttle (HTTP 429, or Flow's in-band code 8) included, runs the browser path, which decides. A 4K of a clip the catalog lacks keeps the menu |

## The route rule

The route is decided **before** the browser starts, from the request alone: the command, its
options, the local catalog, and the settings above. A request goes direct only when every slot
of the frame it needs has been measured against Flow's own submit; anything else takes the UI
path. A run that holds any UI item (a chain, a `gflow run` config, a batch) launches headed for
the whole run. The route a request took is reported as `route` (`direct` / `ui`), with
`visibility` (`headless` / `headed`) and `retried`, in `--json` output, in MCP results and in the
local catalog.

## The retry rule

When Flow refuses a direct submit as `PUBLIC_ERROR_UNUSUAL_ACTIVITY`, nothing was billed. gflow
closes that browser process, starts a new one (`headless` under `auto` or `headless`, `headed`
under `headed`; direct `image upscale` under `auto` retries `headed`), mints a new token and
sends the request **once** more, logging the `mint.retried` warning. No setting disables this
single retry on `direct_http` (`GFLOW_CLI_TRANSPORT=ui_automation` switches off direct HTTP
altogether), so each refused direct submit can be sent twice. A
second refusal is final: `WafRejectionError` (exit 10) with `charged: "no"`, `retryable: false`
and `next_action: "wait"`. Wait for recovery (which varies and has been measured to take hours;
see [ACCOUNT_SAFETY](ACCOUNT_SAFETY.md#when-google-does-push-back)) and send one small probe
before resuming, or run with `--browser-visibility headed`. For a video upscale, first check that the clip's download options
in Flow offer the scale ([DIRECT_TRANSPORT § Refusals observed](https://github.com/ffroliva/gflow-cli/blob/develop/docs/DIRECT_TRANSPORT.md#refusals-observed)). With no scale given, a twice-refused video upscale continues in the download menu at 720p or the 270p GIF only, never 1080p again; a menu offering neither, or a UI that cannot start (exit 28 or 15), keeps the exit-10 refusal ([#1911](https://github.com/ffroliva/gflow-cli/issues/1911)). A failure after the request was sent is never resent: it reports
`charged: "maybe"` and `next_action: "reconcile"`. If the new browser process cannot start,
the run ends with `RelaunchFailed` (exit 15, `charged: "no"`), whose detail names the refusal. When a request that reached no Flow endpoint falls back
to the UI path and its headed browser cannot start, the run ends with `RelaunchFailed` (exit
15, `charged: "no"`).

```mermaid
flowchart TD
    A[Request] --> B{Route decided before launch}
    B -->|measured shape| C[Headless Chrome mints the reCAPTCHA token]
    C --> D[Direct HTTP submit]
    D -->|accepted| E[Poll and download]
    D -->|refused, not billed| F[New headless browser process, new token]
    F --> G[Direct HTTP submit, once]
    G -->|accepted| E
    G -->|refused again| H[Final refusal: exit 10, charged no, retryable false]
    B -->|needs Flow's UI| I[Headed Chrome drives the Flow UI]
    B -->|local command| J[No browser]
```

## Platforms

The headless mint is measured on Windows. **On macOS and Linux it is unmeasured**: it is
attempted there too, and a refusal is retried once as above. Accounts Flow serves on labs.google are unmeasured
and take the UI path. A headed launch on Linux with neither `DISPLAY` nor `WAYLAND_DISPLAY` set
fails with `UiModeUnavailableError` (exit 28); a headless launch needs no display. The headless
browser announces `HeadlessChrome`; it is not stealth ([ACCOUNT_SAFETY](ACCOUNT_SAFETY.md)).

**The headed window on macOS.** macOS keeps every window on a display, so the off-screen
[`GFLOW_CLI_BROWSER_WINDOW_POSITION`](CONFIGURATION.md#gflow_cli_browser_window_position)
lands in the top-left corner, and Chrome makes itself the active app at launch and whenever
gflow opens a page or brings one to the front. When that position lies on no display (the
default does), gflow hides the generation Chrome process, as `Cmd-H` would, and keeps it
hidden until it exits; this hands keyboard focus back to the app you were using. Your own
Chrome is a different process and is not touched. The window can still show briefly: at
launch, until gflow's hiding helper first hides it, and each time Chrome
makes itself active again, until the helper's next check (it checks every 100 ms). Keystrokes
typed in those moments can reach it. The page keeps
rendering while hidden, so Flow sees the same headed browser. A position on a display, such
as `0,0`, shows the window. Hiding is best effort: if gflow cannot find the Chrome process or
cannot start `osascript`, it logs `browser.macos_hide_skipped` and the window stays visible for
that run, and a helper that fails after starting leaves it visible with no warning. Measured on
macOS 26.6 with Chrome 159, one display.

## Limits per command or job

Each limit belongs to one browser session: one CLI command, or one MCP tool call or worker job.
A long-running `gflow serve` or `gflow mcp run` opens a new session for every job, so nothing
below (the in-flight count, the start history, the armed page) carries from one job to the next.

| Value | Design value |
|---|---|
| Direct submits in flight per command or job | at most 4 (`GFLOW_CLI_CONCURRENCY` cannot raise it) |
| Start-rate warning | `direct.start_rate_high` is logged when more than 8 submits start within 120 s in one command or job; nothing is blocked, and separate jobs are not counted together |
| Re-arm | a page idle for more than 600 s (wall clock, so a resumed laptop counts) re-arms before it mints |
| Refused page | discarded; the next mint uses a new page |
| Relaunch after a refusal | at most one per refusal window: submits refused together share one fresh browser process |

## Forcing a mode

- **Show the window:** `--browser-visibility headed` on a generation command,
  `browser_visibility="headed"` on an MCP tool, or `GFLOW_CLI_BROWSER_VISIBILITY=headed`. The
  deprecated `GFLOW_CLI_HEADLESS=false` is `auto` (the old `.env.template` value), not
  `headed`; `gflow doctor` flags it. On macOS also set
  [`GFLOW_CLI_BROWSER_WINDOW_POSITION`](CONFIGURATION.md#gflow_cli_browser_window_position) to
  a position on a display, such as `0,0`: at the default off-screen position gflow tries to
  hide the headed window (see [Platforms](#platforms)).
- **Kill switch:** `GFLOW_CLI_TRANSPORT=ui_automation` (in the environment or `.env`) sends
  every request through Flow's UI, headed, as before v0.108.0.
- An explicit `--browser-visibility headless` (or `GFLOW_CLI_BROWSER_VISIBILITY` / the deprecated
  `GFLOW_CLI_HEADLESS=true`) also runs the other Flow UI shapes headless at the user's choice; this is
  unsupported, see [#1554](https://github.com/ffroliva/gflow-cli/issues/1554).

Evidence: [the direct video and headless mint spike](https://github.com/ffroliva/gflow-cli/blob/develop/docs/superpowers/spikes/2026-11-27-direct-video-and-headless-mint.md)
([#1371](https://github.com/ffroliva/gflow-cli/issues/1371)).

## `CHROME_BINARY`

Names the Chromium-based browser gflow drives, for sign-in and for every Flow command. Set it when
your browser is not Google Chrome: Chromium, Helium, Brave, Vivaldi, Edge.

It is read from the process environment only (`os.environ`): `CHROME_BINARY=... gflow ...` and an
exported shell variable work, a line in `.env` does not. `~` expands, and the value must be an
executable file or gflow exits 11 naming the variable rather than falling back to a browser you did
not choose.

- **One browser, both paths.** Sign-in and generation must drive the same browser, or the profile one
  writes is not the profile the other reads. With the variable set, `gflow auth login` signs in
  through it (gflow still owns the window, closes it on success and polls the session) and generation
  launches it with the profile.
- **Not a channel.** `channel="chrome"` accepts Google Chrome alone, so a configured binary reaches
  Playwright as `executable_path`, and the two are mutually exclusive.
- **Without it**, sign-in needs Google Chrome at the paths Playwright hardcodes and otherwise probes
  `/usr/bin/{google-chrome,chrome,chromium,chromium-browser}`; generation launches Google Chrome, or
  Playwright's bundled Chromium when no channel is available - and that bundled build must match the
  installed Playwright (`playwright install chromium` for that version).
- **Downgrade guard.** When the browser reports a Chromium milestone, gflow refuses to open a profile
  last written by a newer one, exactly as it does for the bundled engine.
- `gflow doctor` reports the value as `env.browser_binary` and stops recommending
  `playwright install chromium` while one is set.

```bash
CHROME_BINARY=/usr/bin/helium-browser gflow auth login --browser chrome
CHROME_BINARY=/usr/bin/helium-browser gflow image t2i "a red cube"
```

On Linux with AppArmor user namespace restrictions, the launches for sign-in, `gflow auth renew`,
the migrated-host session check, and Flow generation commands keep Chromium's sandbox enabled, so
they require the selected binary to have an AppArmor profile. A launch the host refuses fails with
`BrowserSandboxUnavailableError` (exit 11). The remedies are to use a browser that ships an AppArmor
profile (Google Chrome, or the distribution's Chromium), to add an AppArmor profile for the binary,
or, as an administrator, to set `kernel.apparmor_restrict_unprivileged_userns=0`.
