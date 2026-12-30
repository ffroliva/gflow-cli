---
description: "Reference for the gflow-cli MCP server: every tool, stdio and HTTP transports, client configuration, credit controls and the security model."
---

# Model Context Protocol (MCP) Server for gflow-cli

The gflow-cli MCP server connects Claude Code, Claude Desktop, Cursor, VS Code, Codex and any other MCP client to Google Flow. Its tools generate Veo 3.1 and Omni video and Nano Banana images, create local speech narration, manage reusable Characters, upscale, download, and read the Flow credit balance, over stdio (`gflow mcp run`) or Streamable HTTP (`gflow serve`). `gflow mcp run --no-spend` registers no credit-spending tool. Quick setup: `uv tool install gflow-cli`, `gflow auth login --browser chrome`, then `gflow mcp setup` (every client it finds) or the Claude Code plugin ([§ 4](#4-setup-instructions)).

This document describes the design, configuration, security model, and developer setup for the `gflow-cli` MCP server.

## Quick start

For a short setup guide, see the [Google Flow MCP server](GOOGLE_FLOW_MCP.md) page.

Run these three commands, then restart the app:

```bash
uv tool install gflow-cli
gflow auth login --browser chrome
gflow mcp setup            # every client it finds; --target configures one
```

After the first two commands, Cursor and VS Code users can click a button instead of running the
third, and confirm in the app:

[![Add gflow to Cursor](https://cursor.com/deeplink/mcp-install-dark.svg)](https://cursor.com/en/install-mcp?name=gflow&config=eyJjb21tYW5kIjoidXZ4IiwiYXJncyI6WyJnZmxvdy1jbGkiLCJtY3AiLCJydW4iXX0%3D) [![Add gflow to VS Code](https://img.shields.io/badge/VS_Code-Add_gflow_MCP-0098FF)](https://vscode.dev/redirect?url=vscode%3Amcp%2Finstall%3F%257B%2522name%2522%253A%2522gflow%2522%252C%2522command%2522%253A%2522uvx%2522%252C%2522args%2522%253A%255B%2522gflow-cli%2522%252C%2522mcp%2522%252C%2522run%2522%255D%257D)

The server can spend Veo credits on video generation. For one that cannot, see
[Read-only server](#read-only-server). For other clients and manual configuration, see
[Setup Instructions](#4-setup-instructions).

---

## 1. Architecture

The `gflow-cli` MCP server acts as a type-safe JSON-RPC interface, supporting two transport mechanisms:
1. **stdio Subprocess Transport (`gflow mcp run`):** Runs over standard input/output (`stdio`), ideal for direct integration with local desktop agents like Claude Desktop, Cursor, or VS Code.
2. **Streamable HTTP Transport (`gflow serve`):** Runs as a background web daemon over HTTP at `/mcp`, ideal for decoupled web UI dashboards, concurrent scripts, or external clients. The legacy HTTP+SSE transport remains available for one deprecation cycle via `gflow serve --transport sse`.

### Protocol versions

The server is built on the `mcp>=2` Python SDK and negotiates the protocol
**per connection**, serving both eras from one binary:

| Era | Versions | Notes |
| :--- | :--- | :--- |
| Handshake (legacy) | `2024-11-05`, `2025-03-26`, `2025-06-18`, `2025-11-25` | `initialize`/`initialized` exchange, `Mcp-Session-Id` |
| Modern (stateless) | `2026-07-28` | No handshake, no session id; protocol version and client capabilities ride in `_meta` on every request |

We write almost no protocol code for this — the SDK's low-level `Server.run` drives
`serve_dual_era_loop`, and the client's first request decides the era. The one exception
is over stdio (`gflow mcp run`): a client that opens with `initialize` and then stamps the
2026-07-28 `io.modelcontextprotocol/protocolVersion` key on every request (reported for Claude
Desktop) would have each call refused by the SDK, so that key is dropped from the requests that
follow an `initialize` and the connection stays in the handshake era (#2218). A connection that
opens with an enveloped request is served in the modern era untouched. `gflow serve` (Streamable
HTTP) needs no such adapter: its session manager routes by the `MCP-Protocol-Version` header and
does not refuse the key. The deprecated `--transport sse` path is not changed.

The 2026-07-28 stateless core costs us nothing structurally: the server holds no
per-connection state. Cross-call continuity lives in SQLite (`gflow.db`) and the
Chromium profile directory, keyed by the `profile` argument that every tool
already takes — which is exactly the "server-minted handle passed as an ordinary
tool argument" pattern the spec now prescribes. `ProfileLease` is a cross-process
file lock, not a session, so it is unaffected. We use none of the features the
spec deprecated (Roots, Sampling, Logging).

**Dependency bound.** `pyproject.toml` pins `mcp>=2.0.0,<3`. The upper bound is
mandatory, not cosmetic: MCP SDK majors carry breaking protocol-era changes
(2.0.0 deleted `mcp.server.fastmcp` outright, which an unbounded `mcp>=1.0.0`
happily resolved into — breaking every fresh install of this surface while CI
stayed green on the lockfile). The `resolve-drift` CI job installs from the
declared ranges *without* the lockfile and smoke-imports this surface, so the
next such break fails CI instead of reaching users.

**Response caching.** 2026-07-28 added `ttlMs`/`cacheScope` to list results. Our
listing surfaces are decided at import time by decorators, so `tools/list`,
`prompts/list`, and `resources/list` advertise a one-hour TTL. `resources/read`
gets five minutes because it is not static — the known-issues resource reads
`KNOWN_ISSUES.md` off disk. `cacheScope` is `private` throughout: gflow is a
local, single-user daemon driving one user's authenticated browser profile, so
`public` would authorize shared caching of user-scoped responses.

```
┌────────────────────────────────────────────────────────────┐
│      Client AI Agent (Claude / Cursor / Web Dashboard)     │
└─────────────┬───────────────────▲──────────────────────────┘
              │ JSON-RPC          │ JSON-RPC
              │ (stdio / HTTP)    │ (stdout / SSE)
┌─────────────▼───────────────────┴──────────────────────────┐
│        MCP Server Adapter (MCPServer / FastAPI app)         │
│  Exposes: Tools, Prompts, Resources                        │
└─────────────┬──────────────────────────────────────────────┘
              │ internal calls
              ▼
┌────────────────────────────────────────────────────────────┐
│                       gflow-cli Core                       │
│  - FlowApiClient (Playwright / REST requests)               │
│  - SQLite operations catalog (DataStore)                   │
├──────────────────────────────┬─────────────────────────────┤
│   Chromium Profile Lock      │      Direct SQLite Read     │
│   (asyncio & file-based)     │      (Fast read paths)      │
└─────────────┬────────────────┴──────────────┬──────────────┘
              │ writes cookies                │ queries history
              ▼                               ▼
     [profile_<name>/]                  [gflow.db]
```

### Adapters side-by-side
Both Click CLI (`src/gflow_cli/cli.py`) and MCP Server (`src/gflow_cli/mcp/`) are thin adapter layers that drive the core application services (`FlowApiClient` and `repository.py`), ensuring zero duplication of business logic.

---

## 2. Tools, Prompts, and Resources

`gflow_video_transcribe(file, out_file, language, profile)` transcribes a local video or
catalog UUID to timed SRT using the configured OpenAI-compatible `/audio/transcriptions`
route. `gflow_video_captions(file, srt, language, out_file, profile, position, margin, font_size, box_opacity)` burns an authored SRT
into a local clip or transcribes first when `srt` is omitted (`position`: `'bottom'`/`'top'`/`'middle'`, `margin` px from edge, explicit `font_size` px, `box_opacity` `0.0`–`1.0`). The input schema declares those bounds
(`margin >= 0`, `font_size` `1`–`1000`, `box_opacity` `0.0`–`1.0`), and a value outside them, or a boolean, is refused by
the protocol's argument validation with `isError: true` and a plain validation message rather
than a problem-details envelope; nothing is rendered or spent. Both tools are direct,
credit-free calls and need the `chain` extra ([install](USAGE.md#gflow-video-transcribe-and-gflow-video-captions)); output files stay inside `GFLOW_CLI_OUTPUT_DIR`. The Google Gemini default
is refused before audio is sent. Configure an OpenAI, Groq, or local Whisper-compatible URL.
`gflow_video_assemble` needs the `chain` extra too.

`gflow_voice_tts(text, out_file, provider, voice, rate, pitch, max_credits, timings)` mirrors `gflow voice tts` (Edge `[tts]`, [USAGE](USAGE.md#gflow-voice-tts)); `gflow_narrate` is its deprecated alias. Both allow `--no-spend`, except `elevenlabs` (403, `charged: "no"`). `elevenlabs` needs `ELEVENLABS_API_KEY`, `voice`, `max_credits`; `gemini` needs `GFLOW_CLI_GEMINI_TTS_API_KEY`. `timings=true` writes `<out_file>.words.json` (`words/1`) for Edge and ElevenLabs with PyAV (`[chain]`). Without PyAV these requests fail before synthesis. With `timings=true`, Gemini bills for synthesis and saves audio, then returns a configuration error because timings are unavailable. Output stays in `GFLOW_CLI_OUTPUT_DIR`.

`gflow_generate_audio(plan, force, dry_run, max_credits, profile, allow_public_clips)` is the twin of `gflow audio generate`
([plan format](USAGE.md#gflow-audio-generate)). `plan` is a TOML plan file resolved inside
`GFLOW_CLI_OUTPUT_DIR`; its output folder stays inside the plan's folder. Each sound is sent to
ElevenLabs (`source = "elevenlabs"`, `ELEVENLABS_API_KEY`, ElevenLabs credits) or Flow
Music (`source = "flow-music"`: sign in with `gflow auth login --music`, 5 Flow Music credits per
song, needs `allow_public_clips: true`) or Openverse (`source = "openverse"`, free). No Flow video/image
credit is used. Because it spends provider credits, `--no-spend` removes it. `dry_run: true`
needs no key or session, sends nothing and returns `seconds` and `expected_cost`. `max_credits` is
checked against each sound's estimate (ElevenLabs 10 credits per second, Flow Music 5 per song; refused
on mixed-provider plans) and a request that would pass it is refused. The estimate does not
bound the charge: a sound estimated at 20 credits and charged 25 passes a cap of 20 by 5, and the run
then stops. A reply that states no charge leaves that sound's `cost` null (its `estimated_cost` is kept),
makes `spent` a lower bound (`spent_is_lower_bound: true`) and, with `max_credits`, stops the
run with exit 45 only if a later sound needs a request; otherwise the run succeeds. A refused plan returns just the error. A dry run caps
the expected cost. An authentication or validation refusal
(`ConfigurationError`, exit 11), an exhausted quota (`ProviderCreditsError`, exit 37) or any other
provider error halts the run: the result is the standard failure envelope (`status: "error"`,
with the CLI's `exit_code` and problem `type`, and `message` and `docs` under `error`) alongside the run report (`sounds`, `spent`), with the sound that
failed as `failed` and sounds still needing a request as `skipped`. A billed call is rate limited like all
spending tools (`status: "rate_limited"`). Cancelling the
call stops the run before its next request, and a second run on the same output folder is refused
meanwhile. Each sound's outcome and provenance go to `manifest.json` in the
output folder per sound. If a pending record fails to write, the paid `.part` keeps its name
and the run returns the typed error (recorded if the later result write succeeds). A pending publication resumes without a request and replaces the
target even without `force=true`: copy it first. A dry run reports it
as kept and moves nothing. If the rename succeeded but the final manifest write failed, the
record stays pending with its `.part` gone; the next run, with or without `force=true`, keeps
the published file with that attempt's provenance and makes no request. If its digest
mismatches and the target is absent, the next run may make another paid request. Manual
recovery by renaming a `.part` is adopted only when exactly one matching attempt has a missing
part file and the recorded digest no longer matches the file; ambiguous attempts retain their
records. A dry run
takes no lock on the output folder and writes no manifest.

The server registers three protocol surfaces:

### Tools (Executable actions)
* `gflow_extend_video(source, prompt, duration, reference_images, aspect, max_credits, profile, project, project_name, out_file, wait, browser_visibility, idempotency_key)`: Worker-queued single-segment video extend on `flow.google.com`. `source` accepts either a local video path (`.mp4`/`.m4v`/`.mov`/`.3gp`/`.avi`, auto-creating a project if `project` is omitted) or an existing Flow clip UUID (requires `project` or a catalogued clip). Supports optional `duration` (`3-10` seconds; omitted, Flow's current setting is kept and the result reports the length sent), `0-3` `reference_images` (local image paths or catalogued UUIDs in caller order), optional `aspect` (`9:16`/`16:9` verification), and `max_credits` pre-submit quote cap. Gated by `--no-spend`; `out_file` must resolve inside the configured output directory.
* `gflow_video_assemble(clips, out_file, music, voiceover, clip_volume, music_volume, voiceover_volume, duck, profile)`: Direct, credit-free local processing; joins local files or catalog video IDs with verified local copies, optionally mixes local music and voiceover audio files, and returns the same result fields as `gflow video assemble --json`. Ducking lowers music and clip audio while voiceover is present by default. `out_file` must be inside the configured output directory, uses the first clip's size and frame rate, and refuses existing files (an empty file left by an interrupted run is cleared once older than 60 s). It runs in-process on a background thread, not through the worker queue.
  Example: `{"clips":["clip-a.mp4","clip-b.mp4"],"out_file":"assembled.mp4","music":"score.wav","voiceover":"narration.wav","duck":true}`. `out_file` is relative to the configured output directory; music and voiceover are local audio paths.
* `gflow_svg_to_pptx(svgs, out_file)`: `image pptx` (`pptx` extra; credit-free).

`gflow_generate_video` and `gflow_edit_video` add `max_credits: int | null = null` as a per-command cap. The worker checks
Flow's own pre-submit quote and returns `CreditCapExceededError` (exit 45, `charged: no`) if
the quote is missing or above the cap; queued payloads preserve the parameter. It defaults to
the `GFLOW_CLI_MAX_CREDITS` setting when omitted.
An omitted parameter cannot clear that environment default for one MCP call.

**Browser visibility.** `gflow_generate_image`, `gflow_generate_video`, `gflow_extend_video`,
`gflow_upscale_video` and `gflow_movie_run` take `browser_visibility` (`auto` / `headless` / `headed`, case-insensitive; any other value is a
400 problem-details envelope), the twin of the CLI's `--browser-visibility`; omitted, the
server's `GFLOW_CLI_BROWSER_VISIBILITY` applies. Under `auto`, a measured shape runs with a
headless browser that only mints the reCAPTCHA token and is sent over direct HTTP; any other
shape, and every video with a `max_credits` cap, opens a headed browser, except a capped text-to-video of an explicit measured model, duration and resolution, which runs headless (#1554). A `gflow_generate_video` reference-to-video from exactly one local image (no saved asset, character or `@` mention, count 1) runs headless too. Another exception is
`gflow_extend_video` on `flow.google.com`: it drives Flow's UI, which is measured headless, so
`auto` runs it headless ([#1554](https://github.com/ffroliva/gflow-cli/issues/1554)), as do the page fallback of
`gflow_media_trash` / `gflow_media_restore`, a `gflow_generate_image` call with `model="nano2"` whose only reference
is one local file in an existing project when the uploaded shape qualifies for direct routing (local files with other models, including `nano3`, launch headed under `auto` even when the uploaded in-project shape submits over direct HTTP after upload),
and the `gflow_upscale_video` download-menu scales (720p, 270p, and 4K, whose headless run is unmeasured). A refusal Flow did not
charge is retried once from a new headless browser; a second one is final (`WafRejectionError`,
`charged: "no"`, `retryable: false`, `next_action: "wait"`). `headless` for any other Flow UI shape is
unsupported ([#1554](https://github.com/ffroliva/gflow-cli/issues/1554)). The
completed result (blocking and queued alike) carries `route` (`direct` / `ui`), `visibility`
(`headless` / `headed`) and `retried` (`true` when the single retry ran). The per-command list
is [BROWSER_MODES](BROWSER_MODES.md).

* `gflow_generate_image(prompt, provider, model, aspect, count, reference_images, reference_entities, reference_entity_names, tools, profile, project, project_name, collection, instructions, ui_mode, thinking_level, resolution, out_file, wait, browser_visibility, idempotency_key)`: Triggers text-to-image / image-to-image (Imagen / Nano Banana). `resolution` (`1k`/`2k`, #1985): `nano3` only, UI route only (a direct-only UUID ref exits 36); omitted leaves the pane as is. `thinking_level` (`low`/`medium`/`high`, matched case-insensitively, mirroring CLI `--thinking-level`) binds Flow's image thinking-level toggle in the settings pane (omitting leaves Flow's existing setting untouched). `out_file` sets an explicit destination file path (CLI `--out-file`). There is no `seed` parameter: Flow picks the seed and the image request cannot carry one. A completed result reports the catalogued seed under `seed`: the seed Flow chose on the classic image paths, `0` on the agentic / agent-only arms (which observe none), `null` if none was recorded. `instructions` is an optional list of ephemeral agent-instruction strings (agentic cohort only). `reference_images` switches to i2i and accepts **either a local file path or a generated image's Flow media UUID**. Eligible direct requests send the media UUID without using the picker. On the UI path the picker can select an existing in-project asset by its thumbnail ID. If the picker cannot locate it, a verified local copy can be uploaded where the command supports that fallback. `project` generates into an existing Flow project id (mirrors CLI `--project`; when omitted, [`GFLOW_CLI_PROJECT`](CONFIGURATION.md#gflow_cli_project) is used unless `project_name` asks for a new project, #1039) — pass the reference's project to keep it selectable in place. `ui_mode` selects the Flow UI arm (`auto`/`classic`/`agentic`, mirroring CLI `--ui-mode`, matched case-insensitively). Since [#595](https://github.com/ffroliva/gflow-cli/issues/595) `auto` means "no arm was asked for" and **resolves to `classic`** — the arm that can satisfy an image request — so an account in Flow's agentic cohort aborts pre-submit (exit-28 equivalent envelope, zero credits) instead of failing mid-run with selector drift or video bytes; the agentic arm is bound only when named. Passing `instructions` forces `agentic` automatically, so `ui_mode="classic"` + `instructions` is a hard conflict rather than a silent drop. An unknown value returns a 400 problem-details envelope. See [CONFIGURATION § GFLOW_CLI_UI_MODE](CONFIGURATION.md#gflow_cli_ui_mode). `nano-pro` and `image4` are retired by Flow and refused (exit 11, `charged: no`, #2068); `provider="gemini"` still takes `nano-pro`.
  `model` is `nano2` (Nano Banana 2.1 on flow.google.com; `nano2.1` also accepted), `nano2-lite` (Nano Banana 2 Lite), or `nano3` (Nano Banana 3); other aliases are accepted too. On migrated `flow.google.com` accounts, T2I and local-file I2I are supported with Nano Banana 2.1 (`nano2`, #958) / 2 Lite / 3, all five classic aspects (`16:9`, `4:3`, `1:1`, `3:4`, `9:16`) plus Flow's nine additional aspect-dropdown ratios (`8:1`, `4:1`, `21:9`, `3:2`, `5:4`, `1:8`, `1:4`, `2:3`, `4:5`, [#1967](https://github.com/ffroliva/gflow-cli/issues/1967); UI-routed when Flow serves the dropdown, refused pre-submit with exit 11 on legacy 5-radio/agent-only/labs surfaces) ; the measured shapes are sent as `ogiZ0b` request with a token from the browser in its [selected launch mode](BROWSER_MODES.md), and others use Flow's page ([DIRECT_TRANSPORT](https://github.com/ffroliva/gflow-cli/blob/develop/docs/DIRECT_TRANSPORT.md)). `@Name` character mentions in the prompt are attached through the composer's `@` picker and verified as character chips before submit (#723). each explicit `reference_entities` id needs its `reference_entity_names` entry or a matching `@Name` in the prompt (otherwise exit 36); a `reference_images` UUID is referenced in place when the catalog records it in the same `project` (#995; with `nano3` at count 1, 1 or 2 distinct captioned in-project UUIDs also route over direct HTTP across the five classic measured aspects). Cross-project or uncatalogued UUIDs go by id over direct HTTP only: `nano2` accepts 1 ref across the five classic measured aspects (`16:9`, `4:3`, `1:1`, `3:4`, `9:16`; count 1–4), or 2–4 distinct captioned refs at `9:16` and count 1; `nano3` accepts 1 ref at `9:16` or 2–5 distinct captioned refs at `3:4` (count 1); `nano2-lite` accepts 1 ref at `9:16` and count 1 only; direct also requires no `thinking_level`, `resolution`, character, `@` mention or agentic mode ([#1906](https://github.com/ffroliva/gflow-cli/issues/1906), [#1922](https://github.com/ffroliva/gflow-cli/issues/1922), [#2142](https://github.com/ffroliva/gflow-cli/pull/2142)). An uncaptioned in-project UUID (1 ref only) needs direct HTTP too — `nano2` across the five classic measured aspects (count 1–4), or `nano3` / `nano2-lite` at `9:16` and count 1 — because the UI refuses it, and an unknown id fails as reference-not-found (exit 32, `next_action: fix_input`) when Flow does not find it ([#933](https://github.com/ffroliva/gflow-cli/issues/933)); and a local `reference_images` file is uploaded into the project once and mentioned in place on later calls with the same file, like the CLI's `--ref` ([#772](https://github.com/ffroliva/gflow-cli/issues/772)); an output path gflow cannot write ends in the exit-11-equivalent envelope, with the image still in the Flow project ([#1091](https://github.com/ffroliva/gflow-cli/issues/1091)); other UUID references and instructions remain pre-submit refusals there. An agent-only composer (see below) takes T2I only. When Flow returns fewer images than `count`, the reply is still `completed`, `files` lists the images produced, and the `warnings` list includes the object `{"type": "images_missing", "requested": 4, "returned": 3}` (a `failed` reply carries it too when the images came back short before the failure) ([#1489](https://github.com/ffroliva/gflow-cli/issues/1489)). Each saved image is checked against the request at no cost, and a mismatch adds a `warnings` entry carrying its `media_name`: `aspect_mismatch` (decoded `width`/`height` more than 5 % off the `requested` aspect), `echoed_reference` (byte-identical to a local reference image) or `tiny_file` (under 8 KB, with `bytes` and `min_bytes`); the reply stays `completed` and the file is kept, and `wait=true` and `tasks/get` report the same entries ([#1534](https://github.com/ffroliva/gflow-cli/issues/1534)). A path that reads the images off the page (Agent mode, an agent-only composer, or a lost reply) fails instead when some are missing. The queued (`wait=false`) and blocking (`wait=true`) calls use the same typed payload and worker path.
* `gflow_generate_video(prompt, mode, aspect, initial_frame, end_frame, reference_images, reference_entities, reference_entity_names, model, duration, resolution, count, tools, profile, project, project_name, ui_mode, out_file, max_credits, wait, browser_visibility, idempotency_key)`: Triggers vertical or landscape video generation (Veo). `out_file` sets an explicit destination file path (CLI `--out-file`). `mode` is `t2v`/`i2v`/`r2v`; `model` (`veo_lite`/`omni_1_2_flash`, aliases accepted), `duration` (seconds — 4/6/8 for Veo 3.1, every integer 3–15 for omni_1_2_flash, at most 10 with an `end_frame`; with no `model`, 4/6/8/10), `resolution` ('360p' or '720p', supported on the Omni models; on any other model, or on the labs editor, the job fails pre-submit with the exit-11-equivalent envelope and no credits spent). **Whether Flow renders a duration control at all is account/cohort-dependent**: on an account that renders none, the job is accepted here and fails in the worker pre-submit (exit 23 equivalent on the labs driver, exit 11 equivalent on the migrated `flow.google.com` host — no credits spent either way) rather than being rejected up front — see [KNOWN_ISSUES](https://github.com/ffroliva/gflow-cli/blob/main/KNOWN_ISSUES.md) (#451/#288/#630), and `count` mirror the CLI `gflow video` flags — an omitted `model` lets the transport apply its i2v veo-lite default (issue #125), and every model accepts i2v with a start frame and with an end frame; `i2v` requires `initial_frame`, `r2v` requires `reference_images` **or** `reference_entities`; `project` generates into an existing Flow project id (mirrors CLI `--project`; when omitted, [`GFLOW_CLI_PROJECT`](CONFIGURATION.md#gflow_cli_project) is used unless `project_name` asks for a new project, #1039); on an account Google has moved to `flow.google.com` (`GFLOW_CLI_FLOW_HOST`, read from the server/daemon environment, not per call — see [CONFIGURATION § GFLOW_CLI_FLOW_HOST](CONFIGURATION.md#gflow_cli_flow_host)) omitting `project` creates one there first (#864); there, on the classic migrated composer (an agent-only one takes text-to-video only — see below), the ported modes are text-to-video; image-to-video with a **local** `initial_frame` (at the measured key, 9:16 with the default Veo 3.1 Lite and no `duration` / `resolution` / `end_frame`, the frame is uploaded and the request sent over direct HTTP with a headless browser; see [DIRECT_TRANSPORT](https://github.com/ffroliva/gflow-cli/blob/develop/docs/DIRECT_TRANSPORT.md)), optionally with a **local** `end_frame` (start+end interpolation, #639 — on the UI path local files are uploaded under a **run-unique** name like `hero-a1b2c3d4.png`, [#792](https://github.com/ffroliva/gflow-cli/issues/792)), **or** image UUIDs the local catalog records in the same `project` ([#1542](https://github.com/ffroliva/gflow-cli/issues/1542), caption optional since #2280, bound in place on the UI path via `/asb/<token>` — the UUID frame skips upload, including Start+End and mixed local+UUID pairs where only the local frame uploads); and reference-to-video with local `reference_images` (each file is uploaded the same way — run-unique name included — and attached as an `@` mention of *that* name in the prompt; `duration` there accepts every integer from `3` through `15` with explicit `model="omni_1_2_flash"` (set through its duration slider; Google AI plans are required above `10`); Veo or an unspecified model accepts only `8`, because measured shorter Veo requests dropped the references and billed text-to-video, so any other value returns the exit-11-equivalent envelope. An omitted r2v duration still pins `8` to avoid inheriting the editor's previous setting). A cross-project Flow media UUID as `initial_frame`/`end_frame`, a character on `t2v` or `i2v`, and a character id missing its display name return the exit-36-equivalent envelope (an uncatalogued/unusable UUID or a non-path string such as `@Name` returns 400 before dispatch); `r2v` takes named characters with or without local `reference_images`. An explicit id's display name can come from its `reference_entity_names` entry or a matching `@Name` in the prompt ([#723](https://github.com/ffroliva/gflow-cli/issues/723)). `initial_frame`, `end_frame`, and `reference_images` each accept **either a local file path or the Flow image UUID of a generated asset** — pass a generated image's id straight in to chain image→video, and gflow attaches it for you. Since v0.58.0 (#529) the CLI and MCP surfaces are unified for i2v frames: the UUID keeps its identity and is enriched with the catalog's recorded display name plus an integrity-verified local fallback, so both transports prefer **selecting the exact asset in the project's media picker** (no duplicate upload). On `labs.google`, a missing tile falls back to re-uploading the recorded local file only if its byte count/SHA-256 still match; on `flow.google.com` (#1542), there is no local-file upload fallback — a missing or unrendered same-project tile reloads the grid up to ~90 s (plus at most one reload cycle) and fails with the exit-32-equivalent envelope. A UUID that isn't in your local asset catalog is rejected up front with a clear "Reference Not Found" error; a catalogued asset with neither a display name nor a verified local file (and not recorded in the same `project`) gives a "Reference Not Usable" error (re-generate it or pass a local path). A video clip, or the media UUID of a catalogued clip, in `reference_images` returns a 400 naming `gflow_edit_video`, which edits a local clip with reference images ([#1540](https://github.com/ffroliva/gflow-cli/issues/1540)). For `r2v`, MCP resolves a catalogued image UUID to a verified local file before queuing the job. The flow.google.com driver receives the file for upload. A UUID without a local copy cannot be used this way. `ui_mode` selects the Flow UI arm (#299 PR-A, mirroring CLI `--ui-mode`) and **applies to every mode of this tool, including `r2v`** — unlike the CLI, where `video r2v`/`chain` have no flag and follow the env-only path. On labs and the classic migrated composer, video generation has **only a classic driver**, so `auto` ≡ `classic`: both verify the classic editor pre-submit and abort before spending credits if it is unreachable. `ui_mode="agentic"` is rejected with a 400 problem-details envelope, because no agentic video driver exists yet. (An agent-only migrated composer is routed before this check: text-to-video runs through its chat agent under `ui_mode` `auto` or `classic` — `"agentic"` is still rejected with the 400 above, before any browser work — and other video forms return the exit-36-equivalent envelope before anything is clicked.) Values are matched case-insensitively. (MCP tools return envelopes, never process exit codes — the CLI equivalents of these aborts are exit 28 and exit 2 respectively.) See [CONFIGURATION § GFLOW_CLI_UI_MODE](CONFIGURATION.md#gflow_cli_ui_mode). On a model Flow is retiring, the reply (the `wait=true` result and the queued task's `tasks/get` result alike) also carries `"warnings": [{"type": "model_retiring", "model": "<name>", "retires_on": "<ISO date>"}]` ([#1375](https://github.com/ffroliva/gflow-cli/issues/1375)); the job still runs. `omni_flash`, `veo_3_1_fast` and `veo_3_1_quality` are retired and always refused (exit 11, `charged: no`, #2068). A model gflow has a retirement date for is refused the same way from that date, once the profile's complete catalog snapshot, at most 24 hours old, no longer lists it.

* `gflow_edit_video(source, prompt, reference_images, model, aspect, resolution, count, max_credits, tools, profile, project, project_name, out_file, wait, idempotency_key)`: Edits a local video or Flow clip UUID on `flow.google.com` (flags/formats in [USAGE.md](USAGE.md#gflow-video-edit)). Local files accept `0–5` `reference_images`, `aspect`, `resolution`, and `count` (`1–4`, [#1948](https://github.com/ffroliva/gflow-cli/issues/1948)), returning `files`; above `count` 1 also `results[]`, `requested`, `returned`, `failed_count`, plus `pending_count`/`fallback_files` when non-empty. A partial run adds `partial: true`, `missing_media_ids`, `charged`, `next_action`, `retryable`. UUID edits refuse `reference_images` (exit 11) and `count > 1` (exit 36) pre-queue. Enforces `max_credits`, keeps `out_file` inside `GFLOW_CLI_OUTPUT_DIR`, and honors `--no-spend`.

> **Attaching a saved character (the identity axis).** Three routes reach Flow's
> `referenceEntities` wire and they dedupe against each other: an `@Name` mention inside
> the prompt, `reference_entities` by entity id, and `reference_entity_names` as the
> display names paired with those ids. Prefer the **id** when a display name
> could be ambiguous — Flow does not enforce unique names. `reference_images` is a
> different axis entirely: it buys a *look*, not an identity. For `r2v`, supply `reference_images` or `reference_entities` alongside a prompt mention. Use
> `gflow_character_list` to discover ids and display names on `flow.google.com`. On that host,
> each id needs its display name in `reference_entity_names` or a matching `@Name` in the prompt.
> An id with neither is exit 36. See [REFERENCE_STRATEGIES](https://github.com/ffroliva/gflow-cli/blob/develop/docs/REFERENCE_STRATEGIES.md).

> **`wait` and long generations ([#481](https://github.com/ffroliva/gflow-cli/issues/481), [#1097](https://github.com/ffroliva/gflow-cli/issues/1097)).**
> With `wait=true` (the default), both generation tools normally run the job **inside the
> call**. This can outlast an MCP client's tool timeout. Raise the timeout or use `wait=false`.
> If a `wait=true` call without an `idempotency_key` returns before the job finishes,
> the reply has `status: "failed"` plus `task_status: "pending"` or `"processing"`.
> Check the same `task_id` later. With an [idempotency key](#repeating-a-call-safely-idempotency_key),
> another process can be running the job. Even `wait=true` can then return
> `status: "pending"` with the same `task_id`.
>
> With `wait=false` the tool returns `{"status": "pending", "task_id": ...}`
> for a new job and runs it in the background of the same server process, one job at a
> time per profile within that server. Read it back with the SEP-2663 Tasks extension
> (`io.modelcontextprotocol/tasks`) by polling `tasks/get`. Without that declaration, an
> initialized client gets `-32021` on `tasks/get`, `tasks/update` and `tasks/cancel`.
> Such clients should use `wait=true`. gflow never requests additional task input, so
> `tasks/update` still returns method not found (`-32601`) for clients that declare Tasks.
> Neither response reads or changes the queued job.
> On protocol `2026-07-28` a declaring client gets
> `resultType: "task"` with a `taskId` in place of the `pending` reply. While the job runs it answers
> `working`; once it has finished it answers `completed`, and its `result` field holds the
> same reply `wait=true` returns (files, project id, seed). **A failed generation is
> `completed` too, with `result.isError: true`** — SEP-2663 keeps `failed` for protocol
> errors — so check `isError` before you use the files.
>
> For example, with the Tasks extension declared, call `gflow_generate_image` once
> with `wait=false`. Poll `tasks/get` with the same `taskId` until it leaves `working`.
> On successful completion, read `result.structuredContent.files`. A live check with
> the Python SDK on 29 December 2026 returned a path to one 2048×2048 JPEG for a
> square Nano Banana 3 image at `resolution="2k"`. Polling required no second submission.
>
> `tasks/cancel` aborts the job locally
> and answers with an empty acknowledgement; `tasks/get` then answers `cancelled`. It is the
> same abort as the CLI's `gflow cancel <id>` (#1198), whichever server runs the job: a job
> not yet submitted to Flow (pending, or claimed but stopped at its submit gate) is stored
> `cancelled`, `statusMessage` saying nothing was charged; a job a gflow worker already
> submitted is stored `abandoned`, `statusMessage` saying it may still be charged, because
> Flow cannot be told to cancel it; a finished job is left as it is. Either way the task
> stays `cancelled`, even if its generation finishes later. `tasks/get` reports the charge
> only in `statusMessage`; the `charged`/`next_action` members are on the CLI's `--json`.
> There is no
> `tasks/result`: SEP-2663 removed it, and the server answers it `-32601`.
> A task id is a bearer capability: any client that can reach the server and knows
> the id can read or cancel it. **Server shutdown.** When the client closes a stdio server
> or `gflow serve` stops, gflow stops its running jobs. It records `failed` before submission
> or `indeterminate` after submission (a credit may
> have been spent, so check the Flow project for Flow tasks or the Gemini API key's usage
> for Gemini images before you retry); `tasks/get` reads both as
> `cancelled`. A job that fails with an unexpected (untyped) error follows the same rule:
> after its submit it is stored `indeterminate` with `next_action: reconcile`; `tasks/get` reads that job as
> `completed` (an `isError` result), with a `statusMessage` saying a credit may have been spent. A gflow
> error keeps the job `failed` with its own `charged` and `next_action`.
>
> A `wait=false` repeat with the same `idempotency_key` can pick up a queued job that no
> server claimed. If the recovery server stops before claiming it, the job can stay
> `pending` with no runner. `tasks/get` reports `working` and never starts the job.
> To resume it, repeat the generation call with the same arguments and **the same key**.
> A server killed after claiming a job can leave its row `processing` — see
> [Known issues](https://github.com/ffroliva/gflow-cli/blob/main/KNOWN_ISSUES.md). Jobs
> queued with `wait=false` by v0.90.0 or earlier were never run and are not picked up now:
> they stay `pending`, and `tasks/cancel` clears them. `tasks/get` sends `ttlMs: null`:
> rows never expire. Repeating a call: [6.4](#repeating-a-call-safely-idempotency_key).

* `gflow_auth_status(profile)`: Credit-free, non-interactive Flow session probe (#497) — wraps the same fail-closed `verify_flow_profile` check as `gflow auth status`. Returns `{"status": "authenticated", "profile", "user_email"}` or a problem-details error with a `remediation`, and only `authenticated` has `isError: false` ([#1464](https://github.com/ffroliva/gflow-cli/issues/1464)); a `verification_error` outcome (HTTP 503, `retryable: true`) means a network/endpoint problem, which re-login does not fix, and a `profile_marker_missing` outcome (HTTP 409, `retryable: false`, #796) means the profile lost its `.gflow_browser_strategy` marker so its cookies cannot be read — a retry does not help, and neither does a plain `gflow auth login`; re-run `gflow auth login --browser chrome` for that profile. A `cookie_store_unreadable` outcome (HTTP 409, `retryable: false`, #796) means the profile's Chrome cookie database is corrupt or unreadable — a local file fault, not the network; close any Chrome window using that profile, then re-run `gflow auth login` for it. A `profile_unavailable` outcome (HTTP 409, `retryable: true`, #1400) means the headless Chrome cookie read, or the flow.google.com session probe, could not run (#1640); `detail` names the error class. It is local, not the network; close any Chrome window using that profile and retry. A profile another gflow process or a Chrome window holds returns the `profile-locked` error (`next_action: wait`) with that holder's remediation. Any other unauthenticated outcome is a dead session (HTTP 401). Call it before a generation tool to fail fast on dead auth, before a long blocking generation call. Every session result also carries `wire: {status, build}` ([#1229](https://github.com/ffroliva/gflow-cli/issues/1229)): the health of the direct, browser-free credits read, probed first with one GET and one POST to flow.google.com; nothing is sent while `GFLOW_CLI_WIRE_READS` is off, while any proxy is configured, or inside a throttle window. `status` is `accepted`, or the reason credit reads fall back to the browser (`signed_out_shell`, `http_401`, `store_unreadable`, `disabled`, `proxy_configured`, `throttled`, `no_chrome_version`, `network`, `redirect`, `http_400`, `http_error`, `unparseable`, `unexpected`); `build` is Flow's build label, else `null`. A profile a failed `gflow auth login --account` marked returns the exit-38 `flow-account-chooser` error (`status: "error"`) naming the account to sign in as, without probing the session or the wire; every tool that generates, edits or reads with it returns the same problem until a `gflow auth login` signs in as that account ([#773](https://github.com/ffroliva/gflow-cli/issues/773)). Apart from that mark, `wire.status` never changes the session `status`, except `throttled`: Flow is rate-limiting the account, so the browser probe is skipped and the tool returns `status: "throttled"` with a retryable 429 `error` carrying `retry_after` seconds. `store_unreadable` means the profile's cookies could not be read (Chrome has it open, it has no saved session, or the read did not finish within 5 s). `gflow doctor` reports the same probe for the default profile as its `auth.wire_read` check (doctor itself has no MCP twin, #542). Login/logout remain CLI-only (genuinely interactive).
* `gflow_get_credits(profile, all_profiles, refresh)`: Current Flow balance query; spends no credits. With `all_profiles=true`, inspects every saved profile sequentially and preserves successful balances plus `total_credits` when another profile fails. The balance is the number flow.google.com itself loads, which is the one Flow's account menu shows (#795). A zero balance returns `credits: 0`, not a wire-format error ([#1632](https://github.com/ffroliva/gflow-cli/issues/1632)). It is read directly, with no browser, when Flow accepts the profile's saved session; otherwise it is read in the profile's browser, one browser launch per profile (#1229; when the direct read runs, and how to turn it off with `GFLOW_CLI_WIRE_READS=0`: [CONFIGURATION](CONFIGURATION.md#gflow_cli_wire_reads)). When Flow throttles the account (HTTP 429/503) the read for that profile fails with the rate-limit or network error rather than falling back to the browser, which would send the same requests. The tier fields (`sku`, `service_tier`, `user_paygate_tier`, `subscription_credits`) are always `null`. With `refresh=true`, a profile that lands on a sign-in page is renewed in a headless browser and read again: one more Chrome launch per such profile, no credits. This is the MCP twin of `gflow credits user|list --refresh`. It runs the same renewal as `gflow auth renew`, but only for a profile whose credits read lands on a sign-in page. `auth renew` itself has no MCP tool; see the exemption in `tests/mcp/test_cli_parity.py`. Without `refresh` the call is read-only; with it, an expired profile's saved cookies are rewritten. This tool spends no credits and returns no cookies, bearer tokens, or browser API keys. The balance funds Veo video generation; image generation uses separate per-model daily quotas. A page that loads but never fetches the balance is a `FlowAppError` (exit 31), never an auth error.
* `gflow_character_list(project, profile)`: Lists a project's saved Flow CHARACTER entities with their **entity ids** — read-only, spends no credits, drives a browser session. On `flow.google.com`, returns each character's `entity_id`, `display_name`, `voice`, `personality`, `workflow_ids`, and `thumbnail_media_id` ([#875](https://github.com/ffroliva/gflow-cli/issues/875), [#987](https://github.com/ffroliva/gflow-cli/pull/987)). This is how an agent discovers what it can attach: pass `entity_id` in `reference_entities` paired with `display_name` at the same position in `reference_entity_names` (for image generation and video r2v on `flow.google.com`). Trashed characters are omitted from this catalog and from `@Name` lookup. An unmatched mention returns `reference-not-found` (CLI exit 32) when this catalog is available. If the catalog is unavailable, an image mention can use the composer's `@` picker, and a video mention returns exit 29 (mention index unavailable).
* `gflow_character_show(project, entity_id, name, profile)`: Shows one character by id or exact display name (exactly one selector required), returning its `entity_id`, `display_name`, `voice`, `personality`, `workflow_ids`, and `thumbnail_media_id` on `flow.google.com` ([#875](https://github.com/ffroliva/gflow-cli/issues/875), [#987](https://github.com/ffroliva/gflow-cli/pull/987)). An ambiguous name is refused rather than resolved arbitrarily — which is the reason to prefer the id. Read-only; drives a browser session.
* `gflow_character_create(project, name, image, body_image, face_prompt, body_prompt, voice, personality, format_prompt, locale, profile)`: Creates a character on `flow.google.com` (the twin of `gflow character create`), from exactly one source. From local files (`--image`): `image` is the portrait and `body_image` an optional body image, both paths on the machine running the server; nothing is generated, so it spends no credits and stays available under `GFLOW_MCP_NO_SPEND`. From prompts (`--face-prompt`, [#1587](https://github.com/ffroliva/gflow-cli/issues/1587)): `face_prompt` generates the portrait in Flow's character editor and `body_prompt` an optional body; `format_prompt` asks Flow to rewrite each prompt before submission, and `locale` selects the editor language through its `hl` URL parameter using the primary BCP-47 subtag; underscores are normalised to hyphens, invalid locale syntax is rejected as a bad parameter, and when omitted flow.google.com receives no `hl` parameter and uses the account locale. Prompt generation spends image quota (no credits) and is refused under `GFLOW_MCP_NO_SPEND` ("Generation Disabled"). Mixing the sources (`image` with `face_prompt`, `body_image` without `image`, `body_prompt` without `face_prompt`) or giving neither is refused before a browser opens ("Invalid Character Source"); `format_prompt` and `locale` require a prompt source. Returns `status`, `project` and a nested `character` object holding `entity_id`, `name`, `voice`, `workflow_ids` and `primary_media_ids`, plus `warnings` (`character_media_unread`) when a slot's media id could not be read; with `GFLOW_CLI_FLOW_HOST=labs.google` it is refused (exit 11, `charged: no`), because the editor path is not ported there yet (#639); a failure after the character is created names the character's entity id in `remediation` when it is known, otherwise says a character may exist, and is marked not retryable (`next_action` `reconcile`): check `gflow_character_list` before calling again. From prompts it reads `charged: maybe` (image quota; `reauth` is kept). gflow deletes nothing. An unknown `voice` is refused before a browser opens. A blank `face_prompt` or `body_prompt` is refused before a browser opens. Flow has retired Nano Banana Pro, so the CLI refuses `--model nanopro` (exit 11); no MCP model option is exposed ([#1908](https://github.com/ffroliva/gflow-cli/issues/1908)).
* `gflow_character_voices()`: Lists the preset voices available for Character TTS (name, description, sample URL). A static in-process lookup — no network, no browser, no profile, no cost. Call it to pick a valid voice name.
* `gflow_list_projects(profile, limit, offset)`: Queries the SQLite catalog for recent generation folders, paginated — the response carries `count` (rows in this page), `offset`, `has_more`, and `next_offset` (pass it back as `offset` for the next page; `null` on the last page).
* `gflow_image_usage(profile)`: twin of `gflow data usage`, local counts, not Flow's quota.
* `gflow_usage_stats(weeks)`: Summarize local gflow-cli usage statistics over the last N weeks (default 12, range 1..53). Returns command invocation counts across surfaces from local telemetry (or null when telemetry is off) and generation counts by command, model, status, and month from the local catalog. Its `telemetry` block includes `state`, `switch`, `upload` (`enabled` and `reason`), and the current report (#1164). The tool reads local data and spends no credits; like other MCP calls, its telemetry hook may start a separate weekly upload when eligible. MCP does not expose telemetry `on` or `off`; those controls are CLI-only by design.
* `gflow_feedback(incident_id)`: Drafts a GitHub issue from the newest complete local incident bundle, or from `incident_id` (1-80 letters, digits, `_` or `-`; anything else is a `bad-parameter` error before any file is read). Returns `{status, title, body, url}`, the same draft as `gflow feedback --json`: allow-listed manifest fields only (versions, OS, command and flag names, error class, exit code, Flow host), each checked against the values gflow writes, never a prompt, path, project or media id, token or error text; the incident id is a local correlation id. The `url` opens the repository's Bug report form, prefilled. It reads local files only, sends no incident data, has no parameter that files the issue and spends no credits; like other MCP calls, its telemetry hook may start the separate weekly usage upload when eligible. No bundle is a `configuration` error (CLI exit 11) naming `GFLOW_CLI_INCIDENT_CAPTURE`. Over `gflow serve`, a remote client can read this allow-listed metadata (#1803).
* `gflow_show_media(media_id, profile)`: the recorded prompts and tool steps of an image or video (twin of `gflow data media ID`).
* `gflow_reconcile_task(task_id)`: settles a `wait=false` job whose outcome is unknown, from one read of its Flow project; 0 credits, no browser, submits and downloads nothing (twin of `gflow reconcile`, see [6.4](#64-a-job-whose-outcome-is-unknown)).
* `gflow_check_media(media_id, profile)`: Reads the catalog row to resolve the profile and project, then opens the clip's Flow route and reads the generation record `gflow data download` uses. No download, no credits. Returns `status: "ok"` as the MCP envelope and the [`--check --json` fields](USAGE.md#gflow-data-media). `state` is Flow's answer (`generated`, `still_running`, `failed`, `unknown` or `not_found_on_flow`); an unreadable reply on every load, or an error reply in place of a record, raises the typed wire-format error rather than reporting absence. A clip in Flow's Trash still reads as `generated`, since Trash keeps it restorable. The check waits for other work of this server on the same profile. `local_state` gives an existing local file priority (`stored`), then a successful asset status (`generated_not_stored`), then failed or pending catalog state. An ID missing from the catalog or ambiguous across profiles returns the standard error envelope.
* `gflow_download_media(media_id, out_dir, profile)`: Fetches an already-generated video by its Flow media ID and writes it to disk, like `gflow data download` — the recovery path for a billed generation whose download failed. A different file already there is kept: the download is saved as `<media_id>_<tag>.mp4`. Spends no credits. The bytes are checked against Flow's reported size before writing, and the catalog's `local_files` row is updated. The asset and its operation are marked successful. Returns `path`, `bytes`, `media_id`, `workflow_id`, `project_id` and `profile`. The transfer retries a dropped connection ([#895](https://github.com/ffroliva/gflow-cli/issues/895)), so a failure marked `retryable` means pause, then call again, never in a tight loop: each call opens a browser under a per-profile lease, and a second concurrent call fails on that lease instead (exit 11).
* `gflow_upscale_image(media_id, scale, project, out_dir, profile)`: Upscales a generated image to 2K, 4K or 8K over direct HTTP (`SPrCad`, headless token, #1592); under `auto` a refused token is retried once headed; the result's `route` is `direct` or `ui` (menu). `scale` is `2k`, `4k` or `8k` (4K and 8K need Ultra; Pro accounts support 2K). A 2K upscale refused with a named reason, or a scale the menu does not list, is exit 22 (`upscale-unavailable`, `charged: no` for the direct refusal); a throttle is `rate-limit`, `charged: no`. 2K spends no credits. No-spend mode refuses 4K and 8K before profile lookup (`configuration`, 403, `charged: no`, `next_action: fix_input`). Outside no-spend mode, a 4K or 8K request Flow refuses before upscaling goes on to the menu; a lost or unreadable reply is `charged: maybe`, `next_action: reconcile`; an unusual-activity refusal on both attempts is `charged: no`, `next_action: wait`.
* `gflow_decompose_image_layers(source, prompt, project, out_dir, profile, browser_visibility)`: Splits one image (`source`: local file or Flow UUID) into Layer 0 background + transparent RGBA PNGs (`b7qELb` + `as29s`, `flow.google.com`, paid AI plan, 0 Veo credits). With a project/pin, proxy/`ui_automation` uses headless page context; omitting `project` with no pin auto-creates a project headed under `auto`. `out_dir` stays inside `GFLOW_CLI_OUTPUT_DIR`.
* `gflow_generate_svg_layers(prompt, aspect, image, reference_images, embed, project, out_dir, profile, browser_visibility)`: Generates a layered SVG (`NY6MHc`, `<g>`, `<text>`, RGBA PNGs; up to 14 `image`+`reference_images`, `flow.google.com`, paid AI plan, 0 Veo credits). `embed=true` inlines `data:` URIs. Same headless page/headed-create rule; `out_dir` stays inside `GFLOW_CLI_OUTPUT_DIR`.
* `gflow_upscale_video(media_id, scale, project, out_dir, profile, browser_visibility)`: Upscales or exports an already-generated video to 4K Ultra (spends credits), 1080p Full HD, downloads it at 720p (the original, or for a clip with a smaller original Flow's 720p upscale), or exports a 270p animated GIF. `scale` is `4k`, `1080p`, `720p`, or `270p`. Flow decides which scales each clip offers (a Veo 3.1 Lite clip lists no 1080p; `4k` requires Flow Ultra); a scale the clip's download menu does not list returns `UpscaleUnavailableError` (exit 22) naming the listed scales (#1338). With `scale` omitted, the tool exports 1080p, else 720p, else the 270p GIF, whichever the clip's menu lists enabled (never `4k`, which needs an explicit `scale`), and the result's `scale` names the scale exported (#1344). If Flow refuses both direct 1080p attempts as unusual activity, the omitted-`scale` export continues in the download menu at 720p or the 270p GIF only, never 1080p again, and returns the exit-10 refusal when neither is offered or the browser for the menu cannot start (#1911). Driven on `flow.google.com` only; 1080p was measured free (2026-10-07), as were 720p and the 270p GIF (2026-11-29) while 4K spends credits (measured 50 credits on Omni 1.2 Flash, 2026-11-23).

  A catalogued clip with a workflow id and a 16:9 or 9:16 aspect can use direct HTTP. For a new direct 1080p export or a 720p export of a smaller original, a headless browser mints the reCAPTCHA token. The 720p original and the 270p GIF (`QZasKb`) need no token. The tool can download an existing 1080p or 720p export without another submission (spike 2026-12-07). `4k` goes the same way by decision, not measured (no Ultra account); with `GFLOW_CLI_MAX_CREDITS` set it keeps the menu, and a 4K request Flow refuses before accepting it falls back to the menu.

  With `GFLOW_CLI_WIRE_READS` on (the default everywhere except macOS, and only with no proxy configured), every direct upscale first reads Flow's project listing (`Zzl0ze`): its current workflow and aspect win over the catalog row, so a clip extended since it was catalogued exports its current version. That read shares Flow's throttle window; when it fails (a throttle included), the catalog row routes the scales below 4K as before, with no browser for the token-free reads, and 4K keeps the download menu. `4k` goes direct only when the listing confirms the catalogued workflow and aspect; when the listing names another version, cannot be read, or `GFLOW_CLI_WIRE_READS` is off, it keeps the download menu ([#1900](https://github.com/ffroliva/gflow-cli/issues/1900)). With the read off, the catalog row alone routes the other scales and can name a pre-extension workflow. A 1080p export planned through the menu opens a headed browser under `auto`. For a clip missing from the catalog or missing its workflow id or aspect, Flow's listing can supply the missing values below 4K.

  With `GFLOW_CLI_WIRE_READS` on (no proxy configured), the token-free reads (the 270p GIF, the 720p original, an export Flow already holds) run first with the profile's saved cookies and no browser at all; the result's `visibility` is then `null` (2026-12-08, two accounts). The result names the `route` the upscale took (`ui` when a planned direct attempt fell back to the menu) and the `visibility` (`null` when no browser ran). Under `auto`, the download-menu scales (720p, 270p, and 4K unmeasured) for a clip the direct route does not cover run in a headless browser (#1554).

  If the listing confirms the catalogued workflow but cannot confirm its aspect, the tool may open the menu for 720p or 1080p when the initial check fails or finds no usable export. Once the tool identifies a running or completed export, it polls or downloads it without a browser (`visibility` is `null`). A later poll or download failure ends the call without another export request ([#1929](https://github.com/ffroliva/gflow-cli/issues/1929)).
* `gflow_list_tools()`: Lists the prompt tools (name/title/description/category, option keys, styles with the category each applies to, and `requires_env`, the settings each tool names, as `gflow tools list --json` reports them; an LLM endpoint is `GFLOW_CLI_LLM_API_KEY` or a non-default `GFLOW_CLI_LLM_BASE_URL` alone) accepted by the generate tools' `tools` param. Each `tools` item is `{"name": <slug>, "options": {...}}`, e.g. `[{"name": "creative-director"}]` or `[{"name": "storyboard", "options": {"panels": "6"}}]` (integers 1 to 20, default 4). If a requested expansion falls back, completed and failed task replies include a `prompt_tool_fallback` warning and continue with the original prompt.
* `gflow_list_models(profile, refresh)`: The image and video model catalog, the same object as `gflow models --json` ([#883](https://github.com/ffroliva/gflow-cli/issues/883)); each model entry is what `gflow models show <id> --json` prints ([#1196](https://github.com/ffroliva/gflow-cli/issues/1196)): per model `name`, `label` (image: Flow's menu name), the CLI's `--model` `aliases` (the generate tools accept each of them as `model`, plus wider spellings such as `narwhal` or `veo_lite`), `ref_cap`, `default` and `providers` (image: `flow`, plus `gemini` when `provider="gemini"` takes the model), and `max_duration`, `durations` (video: the clip lengths `duration` accepts for that model), `retires_on` (video: the ISO date Flow retires the model, or `null`; [#1375](https://github.com/ffroliva/gflow-cli/issues/1375)), `retires_on_source` (`"live"` or `"static"`), and `retires_on_observed_at` (UTC ISO-8601 timestamp or `null`). Top-level `provenance` records `{"source": "live" | "static", "observed_at": ...}`. `aspects` and video `tiers` sit on each section (`image` / `video`), not on the per-model entry, so `models show --json` does not carry them. Retirement dates are read from Flow's live `HTrJv` catalog (page-free, cached 24 h per profile under `GFLOW_CLI_HOME`) when direct reads are enabled and a profile is available, falling back to the static table; pass `refresh=true` to bypass a fresh snapshot. Dates in an incomplete reply are cached too. Never opens a browser and spends no credits. Built from the same enums the generate tools use, so every alias it lists is accepted back.
* `gflow_instructions_list(project, profile)`: Lists a project's persistent Agent-Mode instruction cards (live server brief; credits-free).
* `gflow_instructions_add(project, title, text, refs, enabled, profile)`: Adds a persistent instruction card. Each ref is classified automatically — local image path → uploaded image reference, asset UUID → image reference, anything else → character id/name (mirrors CLI `instructions add --ref`).
* `gflow_instructions_set_enabled(project, enabled, title|card_id, profile)`: Enables/disables one card selected by title or stable card id (covers CLI `instructions enable`/`disable`).
* `gflow_instructions_rm(project, title|card_id, profile)`: Removes one card from the brief.
* `gflow_instructions_toggle_mode(project, enabled, profile)`: Flips the brief-level master switch; cards are left untouched.
* `gflow_instructions_apply(project, cards, profile)`: Declarative **full-sync** — REPLACES all cards with the given set (destructive; same entry shape as the CLI `instructions apply` file).
* `gflow_doctor_composer(project, profile)`: Read-only, credit-free twin of `gflow doctor --composer` ([#1386](https://github.com/ffroliva/gflow-cli/issues/1386)). Opens the project on flow.google.com in the profile's browser under the profile lease, waits at most 30 s, clicks nothing on the project page (browser startup may pick the profile's account on Google's chooser), and returns `{status, project, composer}`, `composer` one of `classic`, `direct_command` (refused, exit 11, unless `GFLOW_CLI_AGENT_CENTRIC_COMPOSER=1`), `agent_mode` (Agent switch on), `agent_panel` (panel open), `agent_only` ([#799](https://github.com/ffroliva/gflow-cli/issues/799): t2i and t2v only) or `unknown`. It never closes the panel or switches agent mode off; one page load is a snapshot. The rest of `gflow doctor` has no MCP twin (#542).
* `gflow_movie_run(manifest_path, manifest_toml, run_id, max_credits, fail_fast, out_dir, profile, wait, browser_visibility)`: Runs a multi-scene movie manifest, the twin of `gflow movie run` ([#1459](https://github.com/ffroliva/gflow-cli/issues/1459)); the manifest format is [MOVIE](MOVIE.md) (`gflow://docs/movie`). It spends credits for every scene it generates, so it is gated by `--no-spend`. Pass exactly one of `manifest_path` (a `movie.toml` under the configured output directory; state and handoff are written beside it) or `manifest_toml` (the manifest as text, at most 64 KiB) with a `run_id` (`[A-Za-z0-9._-]{1,64}`, not only dots, not a Windows device name such as `NUL`); an inline manifest is written to `<out>/movies/<run_id>/movie.toml`, and its state and handoff stay in that folder, as do its clips unless `out_dir` or the manifest's `output_dir` names another folder under the output directory. **The same manifest or `run_id` resumes**: a scene already on disk is skipped, a scene Flow billed whose clip is not on disk is downloaded by media id with no new generation, and a delivered scene whose prompt changed is generated (and billed) again and listed in `regenerated`; a scene a stopped run left submitted is fetched, never resubmitted. `max_credits` (else `GFLOW_CLI_MAX_CREDITS`) is required and caps what the call spends (a resumed call starts a new cap); there is no twin of `--no-max-credits`. `fail_fast` is the CLI's `--fail-fast` (default `false`, i.e. `--continue-on-error`). Refused with a 400 envelope (`next_action: fix_input`, nothing spent) before any browser starts: both or neither manifest input; an inline manifest with no `run_id`; a `manifest_path`, `out_dir` or manifest `output_dir` outside the configured output directory, or any network (UNC) path, refused before the filesystem is touched; an instruction card that references a file (over MCP a card reference must be a Flow media id: a name or a path would be looked up on the server's disk); instruction cards or face-prompt characters while `GFLOW_CLI_FLOW_HOST` is not `labs.google` (on an account served flow.google.com gflow cannot drive them yet, #639, #1587); a manifest with characters or instruction cards, which need a headed browser, or an explicit `browser_visibility="headed"`, on a server with no display; and a `run_id` another task is running (the refusal names that task). One call is one queued task: it holds the profile until the movie ends, every scene's submit passes the task's submit gate (so `tasks/cancel` stops the run before the next scene is sent), and a scene is recorded as submitted the moment Flow accepts it, so a run stopped mid-scene is fetched, never billed again, on the next call. The completed reply carries `status: "completed"`, `partial` (`true` when some scenes are not on disk, as a partial image result does), `run_id`, `scenes` (each `id`, `status` — `ok`, `billed_not_downloaded`, `unconfirmed` (sent, but Flow did not answer or IP-filtered it; never sent again automatically: see [MOVIE](MOVIE.md)), `failed` or `not_started` — `media_id`, `downloaded` and `path`), `completed_media_ids`, `regenerated`, `files`, `state_path` and `handoff_path`. A run that delivered no scene, or one stopped by `fail_fast` or the cap, is `failed` with that scene's error and still lists `scenes` and the media ids it billed; while the task runs, `tasks/get` reports each scene's progress in `statusMessage`. A run takes minutes per scene: call it with `wait=false` and read it back with `tasks/get`. `--dry-run` and `--stitch` stay CLI-only. A scene left `submitted` whose render failed in Flow cannot be fetched; give it a new scene `id` in the manifest to generate it again.
* `gflow_media_trash(media_id, project_id, profile, confirm)`: Moves a generated media item to Flow's Trash over the wire using batchexecute RPC `pGCYOe`. Credit-free (0 credits). With the direct read off or unavailable, the RPC is sent from a headless flow.google.com page under `auto`; the result reports `route` (`direct` / `ui`) and `visibility` (both apply to `gflow_media_restore` too). Requires explicit `confirm=true` (returns a 400 `confirmation-required` Problem Details error if `false` or omitted) to guard against accidental deletion. Trashed items are hidden from Flow project views and collections without permanent deletion, and can be restored using `gflow_media_restore`.
* `gflow_media_restore(media_id, project_id, profile)`: Restores a trashed media item back to its Flow project over the wire using batchexecute RPC `pGCYOe`. Credit-free (0 credits). Clears the `metadata.archived` flag, and restores the catalog asset status to `ready`.

CLI↔MCP parity is enforced programmatically: `tests/mcp/test_cli_parity.py` walks every CLI leaf command and fails when one has neither a mapped MCP tool nor an explicit exemption with a stated reason. Note the deliberate asymmetry: `gflow_generate_video` has **no** `instructions` param (unlike `gflow_generate_image`) because the video pipeline (`GenerateVideoRequest` / the worker) has no instructions support — agentic-video is a typed divergence, and a dead parameter would be silently dropped. Both `gflow_generate_image` and `gflow_generate_video` support an `out_file` parameter mirroring the CLI `--out-file` flag (#414, #415, #1158), decoding explicit output destinations in the worker path (legacy `output` parameter removed in #1158). Both tools refuse an output path that names a directory (including the output directory itself) with a 400 `Invalid Output` envelope before anything is queued, as the CLI's `--out-file` refuses one ([#1114](https://github.com/ffroliva/gflow-cli/issues/1114)). Unlike the CLI's `--out-file`, an MCP `out_file` — and the `out_dir` of `gflow_download_media`, `gflow_upscale_image`, `gflow_upscale_video`, `gflow_decompose_image_layers` and `gflow_generate_svg_layers` — must resolve **inside the configured output directory** ([`GFLOW_CLI_OUTPUT_DIR`](CONFIGURATION.md#gflow_cli_output_dir)): a relative value is taken relative to it, and a value that resolves outside it (`..`, an absolute path elsewhere, a link leading out) is refused with a 400 `Invalid Output` / `Invalid out_dir` envelope before anything runs. An MCP client may be steered by untrusted content, so it cannot choose where on disk the server writes; for the same reason a tool that opens a browser profile takes `profile` only as a plain name, never a path ([GHSA-hqfj-4jww-76f2](https://github.com/ffroliva/gflow-cli/security/advisories/GHSA-hqfj-4jww-76f2)). `gflow update` is a considered exemption, not a backlog item: the package manager would replace the venv under a live `gflow mcp run` and write its output onto the JSON-RPC stdout channel — the operator runs it and restarts the server. A read-only twin of `gflow update --check` would be harmless; it is the upgrade path if agents ever need version awareness beyond the `initialize` handshake.

When an image, extend or edit task, or a video task given `project_name`, creates a
project on `flow.google.com` and Flow keeps a different saved title, its reply includes a warning
`{"type": "project_title_unconfirmed", "project_id": ..., "saved_title": ..., "message": ...}`.
The generation uses that project.

A `project_name` that titles a new project (`gflow_generate_image`, `gflow_generate_video`,
`gflow_edit_video`, `gflow_extend_video`), the `name` of `gflow_character_create` and a
`name` of a manifest character with `identity = "entity"` in `gflow_movie_run` follow the CLI's name rule
([USAGE.md](USAGE.md)): stripped, then refused when empty, over 255 code points, or holding a
control character (Unicode Cc), a lone surrogate, a bidi embedding, override or isolate
(U+202A–U+202E, U+2066–U+2069), U+FEFF, U+2060–U+2064, U+2028 or U+2029. Zero-width joiners
(U+200C, U+200D), the directional marks and tag characters are accepted. The tool returns the `bad-parameter` envelope
before any Flow request, with an `errors` member of `{"field", "rule", "limit"}` and no echo
of the value ([#1808](https://github.com/ffroliva/gflow-cli/issues/1808)).
`gflow_character_show` looks a name up and refuses only an empty one.

## MCP prompts and resources

### Prompts (Orchestration templates)
* `expand_prompt`: Helps the agent structure simple ideas into Google's official 5-component prompt formula (Subject + Action + Location + Composition + Style) before sending them to the generation tools.
* `create_character`: Assists agents in defining face, body, and voice parameters for consistent subject generation.

### Initialization `instructions`
The server sends a once-per-session agent overview (`instructions`) during MCP initialization
([#1604](https://github.com/ffroliva/gflow-cli/issues/1604)), loaded from
`docs/OVERVIEW.md` through `gflow_cli.docs_catalog`. It covers discovery
surfaces, frame/reference/character rules, spend safety (`max_credits`, `charged`,
`next_action`), and exit-code families in ~3k tokens so clients can cache it across turns.
Under `--no-spend` / `GFLOW_MCP_NO_SPEND=1`, the brief switches to a dedicated no-spend
version that names only the registered credit-free tools and never advertises removed spend
tools.

### Resources (Context feeds)
* `gflow://docs`: Bounded index of published documentation topics (`MCP_DOC_SLUGS`, excluding dated `live-verification-*` logs and unpublished maintainer specs — [#1604](https://github.com/ffroliva/gflow-cli/issues/1604)).
* `gflow://docs/{topic}`: Reads any published topic (slug or filename, e.g. `gflow://docs/overview` or `gflow://docs/errors`), raising an MCP not-found resource error on unknown or excluded slugs. Pages over 64 KB are truncated with fence-safe Markdown cleanup and a bounded footer naming `gflow://docs/{topic}/{section}` URIs for mid-cut and omitted `##` sections (with an overflow count if more remain); path-traversal is refused via dictionary lookup. Error envelopes carry the matching resource URI in `error.docs`.
* `gflow://docs/{topic}/{section}`: Reads a single `##` section of any published topic by heading slug (e.g. `gflow://docs/mcp/6-troubleshooting-a-failed-tool-call` or `gflow://docs/usage/exit-codes`), capped at 64 KB with fence-safe cleanup ([#1685](https://github.com/ffroliva/gflow-cli/issues/1685)). Unknown topics, excluded topics, or unknown section slugs raise an MCP not-found resource error (with closest-match suggestions and bounded valid section URIs). Section slugs come from the heading text, so a renamed heading changes its URI; read them from the topic or its footer rather than storing them.
* `gflow://docs/mcp-guide`: A specialized, agent-targeted guide instructing the LLM to use the registered MCP tools (rather than running raw shell wrapper commands).
* `gflow://docs/known-issues`: Bounded index of KNOWN_ISSUES.md (titles + status, a few KB — #501); read `gflow://docs/known-issues/{slug}` for one issue's full text (capped at 16 KB). The old behavior injected the whole ~70 KB file per fetch.
* `gflow://db/schema`: Exposes SQLite schema definitions, allowing agents to understand project and media tables.
* `gflow://config`: The resolved gflow configuration with the origin of each value (`env`, `./.env`, `env-file`, `<home>/.env`, `config.toml`, `telemetry` or `default`), the same document as `gflow config list --show-origin --json` (keys left at their default are omitted, except `GFLOW_CLI_HOME` when a `<home>/.env` line sets it to no effect; each row carries `state`, the stored `value` and the `effective` value gflow applies, so a key set only by a deprecated key, such as `GFLOW_CLI_BROWSER_VISIBILITY` by `GFLOW_CLI_HEADLESS`, is listed with `value: null`, `via` naming that key, and a `note`): the files on disk, read on each call; a running server keeps the values it started with until restarted. Read-only; secrets are masked. `./.env` is the working directory of the server process, not of the client. When `GFLOW_CLI_LEASE_WAIT_SECONDS` is set neither in the environment nor in a `.env` file, `gflow mcp run` sets it to `180` in its own environment, so a read from a running server lists that key with origin `env`; a value the operator set, such as `0` in `./.env`, is kept and keeps its origin.

  **Writes are CLI-only.** `gflow config set` and `unset` have no MCP tool, so an agent cannot change the operator's spending caps, credentials or browser visibility through the protocol. This exemption is not a security boundary: an agent that has a shell can run `gflow config set` itself, or edit the `.env` files directly. Treat it as the absence of a convenient path, and restrict shell access where the settings must hold.
* `capabilities://self` and `capabilities://self/{profile}`: What gflow can drive, as `yes`/`no`/`partial`/`unknown` per capability with a note on every `partial` — the same JSON document as `gflow capabilities --json` and `gflow capabilities --profile <name> --json` ([#1197](https://github.com/ffroliva/gflow-cli/issues/1197), [#1212](https://github.com/ffroliva/gflow-cli/issues/1212)), except on a no-spend server, where `generate.image`, `generate.video` and `submit.no_wait` are `no` (no generate tool is registered). Read it before planning: `cancel.server` is `no`, and `submit.no_wait`/`status`/`wait` are reached here through `wait=false` and `tasks/get`, which need a client with the SEP-2663 Tasks extension. Makes no call to Flow: `host` reports the `GFLOW_CLI_FLOW_HOST` setting, and `host_observed` reports the last Flow host recorded on disk for the active/default profile (`capabilities://self`) or named profile (`capabilities://self/{profile}`) as `{"host", "observed_at", "age_seconds"}` — or `null` when unobserved. `host_observed` is a dated observation only and never alters capability values. Key meanings: [CAPABILITIES.md](CAPABILITIES.md).

## Collections (Folders) Tools

Credit-free (0 credits) wire tools for managing Flow project collections (nested folders) with automatic headless page-evaluation fallback when direct HTTP is unavailable:

* `gflow_list_collections(project, profile, include_items, collection)`: Lists nested project collections (`Zzl0ze`) with reconstructed slash paths (`World/Locs/Area/Assets`) and item counts; optional `include_items=true` returns non-archived items and `collection` filters to a subtree.
* `gflow_create_collection(project, name, parent, profile)`: Idempotently creates a collection or nested slash path (`Uxbujd`; direct HTTP gated by `GFLOW_CLI_WIRE_WRITES=1`, otherwise headless page evaluation).
* `gflow_move_to_collection(project, media_ids, collection, profile, create_if_missing)`: Moves one or more media items (`flow_media_id`, `flow_workflow_id`, or local catalog IDs) into a target collection UUID/slash path or back to project root (`collection=""`, `pGCYOe` with `collection_id` mask). `gflow_generate_image` also accepts optional `collection` (with `wait=true`, Flow provider only) to auto-move generated images after completion.
* `gflow_rename_collection(project, collection, new_name, profile)`: Renames an existing collection in place (`O2COMe`).
* `gflow_delete_collection(project, collection, profile, confirm)`: Moves a collection and its items to Flow's Trash (`cz8Z4b`). Requires explicit `confirm=true` (returns a 400 `confirmation-required` error otherwise).
* `gflow_upload_image(path, project, collection, profile)`: Uploads one local image and returns its `media_id`; optional `collection` files it. Uploading a file flagged out of sync clears the flag.

`collection` and `parent` take a UUID or the full path from the project root; a bare name is a root folder, never a search. Create, move, rename and delete wait until Flow's listing shows the change (about 10 s, about 45 s at most; a later step still reads once); `listing_pending: true` means it did not yet, so list the collections before creating the same path again.

Local folders follow collections: files generated with `collection` are saved under `<output dir>/<collection path>/` and move with `gflow_move_to_collection` and `gflow_rename_collection` (reported in `local_files`; an explicit `output_file` is never moved). Items deleted in Flow keep their local files and are flagged: `out_of_sync` in `gflow_list_collections`, `out_of_sync_at` in `gflow_show_media`.

## Video Seam Tool

Only frames starting inside the overlap qualify. If either window contains no frame, the tool
returns `VideoAssemblyError`. See [video seam](USAGE.md#gflow-video-seam) for cut times and scoring.
Use self-contained clips. Playlists are refused and `overlap × sample_fps` must be at most 240.

Read-only, credit-free local tool (requires the `chain` extra; optional NumPy acceleration):

* `gflow_video_seam(clip_a, clip_b, overlap, max_score=0.2, sample_fps=24.0)`: Compares the last `overlap` seconds of `clip_a` against the first `overlap` seconds of `clip_b` at 96×54 grayscale and returns `a_from`, `cut_a`, `cut_b`, `drift`, `score`, `nominal_score`, `max_score`, `sample_fps`, `frames_a`, and `frames_b`. Input paths are confined to `GFLOW_CLI_OUTPUT_DIR` and `GFLOW_CLI_MCP_INPUT_DIRS` over HTTP, or over stdio when `GFLOW_CLI_MCP_INPUT_DIRS` is set. Fails with `VideoAssemblyError` (`charged: "no"`) when `score > max_score`.

---

## 3. The Dilemma: Why we need the MCP Server (vs. Pure Skill)

We analyzed whether a terminal-driven CLI guided by a text skill (e.g., `skills/gflow-cli/SKILL.md`) is sufficient. The LLM Council concluded that the MCP server is fully justified for these reasons:

| Dimension | Direct CLI via Terminal Execution | Native MCP Server Daemon |
| :--- | :--- | :--- |
| **Output Fragility** | Ephemeral `stdout`/`stderr` log outputs are fragile to format adjustments, progress bars, and ANSI colors. | Strictly structured JSON payloads containing explicit metadata and absolute output file URIs. |
| **Process Lifecycle**| High process startup overhead (Python import latency) on every individual execution. | Warm daemon process. Retains active caching of database metadata. |
| **Concurrency** | A second concurrent process against the same profile is rejected immediately by the cross-process `ProfileLease` with `ProfileLockedError` (exit code 11) — a clean fail-fast, never a crash, never a wait. Different profiles run fully in parallel. | Calls on one profile inside one server run one at a time — a second call waits for the first instead of failing. A profile held by a *different* process (a CLI run, another server) is waited out for up to 180 s (`GFLOW_CLI_LEASE_WAIT_SECONDS`, which a value you set yourself overrides) before `ProfileLockedError`; different profiles still run fully in parallel. |
| **Error Handling** | Agent must scan logs for strings or parse exit codes to check status. | A failed call is a tool result, not a JSON-RPC error: its `structuredContent` is a typed error envelope with mapped codes and clear remediation, and a plain call whose envelope has a failure status (`error`, `failed`, `rate_limited`, `invalid_tools`, or an unverified `gflow_auth_status`; see [Error envelope](#error-envelope)) sets `isError: true`. A queued failure carries `exit_code` (in the server's active mode, `GFLOW_CLI_EXIT_CODES`, #1202) and `exit_code_legacy`. |
| **Transport Safety** | Volatile console printing. | Stdout is strictly isolated for JSON-RPC; all logs and warnings route to stderr. |

### Error envelope

A failed tool call is a tool result, not a JSON-RPC error. A plain (not
task-augmented) `tools/call` whose envelope has a failure status (`error`, `failed`,
`rate_limited` or `invalid_tools`, and every `gflow_auth_status` status but
`authenticated`, `throttled` included) comes back with **`isError: true`**, and
`structuredContent` carries the same envelope
([#1453](https://github.com/ffroliva/gflow-cli/issues/1453),
[#1464](https://github.com/ffroliva/gflow-cli/issues/1464)); a successful call has
`isError: false`. These are the statuses the tool-use telemetry counts as failures,
so a `wait=true` generation that ends `failed` reads `isError: true`, as the same job
does on `tasks/get`. Other statuses keep `isError: false`, including `pending`, so
read `status` as well. A `wait=false` job reports its own flag: its
finished result on `tasks/get` has `isError: true` unless the job completed (see
[Tools](#tools-executable-actions)).

MCP tool failures return a structured error object built from the same RFC 9457
Problem Details as the CLI, plus a **`retryable`** boolean. Beside `type`, `title`, `detail`
and `remediation` (also sent as the deprecated `remediation_hint`), the object carries `charged` (`no` / `maybe` / `yes`), `next_action`,
`docs` (a `gflow://docs/<topic>` resource to read) and, when Flow accepted clips before the
failure, `completed_media_ids`; [ERRORS](ERRORS.md) is the full member table. `retryable: true`
marks a transient failure a scheduler can re-run without operator intervention —
WAF/reCAPTCHA bounce (`WafRejectionError`), rate-limit (`RateLimitError`),
transport timeout (`TransportTimeoutError` — but one raised after a submit click is
`false`, see below), network blip (`NetworkError` — but not a failed download of media Flow already made,
see below), a
dropped browser session (`BrowserSessionClosedError`), a Flow web-app crash
(`FlowAppError`), an agentic-cohort flap (`FlowAgentUiError` — but see the
agent-only exception in § 6.1, which overrides it to `false`), an unreachable
UI arm (`UiModeUnavailableError`), and a partially-completed sync
(`SyncPartialError`). That list is `errors.RETRYABLE_ERRORS`, but it is no longer
the whole answer: `errors.is_retryable` consults the **instance** first, so a raise
site can override its class. Among them, Flow's `/about` redirect raises
`FlowAppError` with `retryable: false`, and since 2026-09-11 that is a **measurement**, not a
preserved default: caught during a live occurrence, 5/5 consecutive attempts over ~3 minutes
landed on `/about` again, on the account's own project with a healthy session — so a retry is
doomed and costs ~35 s each ([#756](https://github.com/ffroliva/gflow-cli/issues/756)). The
A video submit gflow refuses on flow.google.com ([#1178](https://github.com/ffroliva/gflow-cli/issues/1178)) is
`WireFormatError`, `retryable: false`, aborted before it was sent (its hint says nothing was
billed): re-running the same inputs usually repeats the refusal, so check the frames or
references first. The
second is the migrated **agent-only composer** ([#799](https://github.com/ffroliva/gflow-cli/issues/799)),
which gflow drives through its chat agent: there `FlowAgentUiError` carries `retryable: false`
because it means the agent did something other than what was asked — a credit
confirmation quoting more than requested (gflow rejects it, nothing is approved;
[#988](https://github.com/ffroliva/gflow-cli/issues/988)), a video confirmation whose count
gflow cannot read (not approved, and left open in Flow for you to reject), a second credit
confirmation, more results than requested, or an image turn that made nothing (a video turn
that makes nothing ends in `TransportTimeoutError`, also `retryable: false` there, since the
request was already sent) — and a blind re-run repeats the ask. Its `detail` may include the
agent's last reply. The
*cause*, and whether it ever clears, remain unmeasured. The same holds on the classic
flow.google.com composer for any `TransportTimeoutError` raised **after the submit click**
([#1010](https://github.com/ffroliva/gflow-cli/issues/1010)): an unreadable or missing
submit reply, or a generation that is not terminal in time, is `retryable: false`, because
Flow may already have made and billed it. An unreadable reply on a video run that uploaded a
file (`reference_images`, `initial_frame` or `end_frame`) is followed to its clip instead and completes
normally ([#1112](https://github.com/ffroliva/gflow-cli/issues/1112)). So is a video edit
([#2041](https://github.com/ffroliva/gflow-cli/issues/2041)): a local-file edit is followed by its
`reference_images` uploads, or by the video it uploaded when there are none, and an edit of an existing clip by the version it edited and its prompt. So is a one-clip
text-to-video run, found by its exact prompt and model ([#1141](https://github.com/ffroliva/gflow-cli/issues/1141)). Text-to-video with `count`
above 1, a character-only run, or a clip the project listing cannot name exactly once still gets
the `retryable: false` error. Likewise a failed download of a finished
generation (`MediaDownloadError`, exit 6, `type` `…/errors/media-download`) is
`retryable: false` ([#941](https://github.com/ffroliva/gflow-cli/issues/941)): the clip
exists and was billed, so the recovery is `gflow_download_media` with its `media_id`, which
spends nothing and stays `retryable: true`. The override also runs the other
way: a reCAPTCHA mint failure (`type` `…/errors/recaptcha-mint`, exit 1, no request sent,
no credit spent) is `retryable: true` when a navigation raced the mint or the page was a
Flow page whose script had not loaded yet, and `false` on a page that is not a web page —
each measured live ([#915](https://github.com/ffroliva/gflow-cli/issues/915)).
Read the flag off the envelope; never re-derive it from the class list.
Everything
else (auth, content-policy, configuration, security) is terminal
(`retryable: false`): retrying the identical request fails the same way. This
flag is the **same shared classification** the CLI `--json` payload and the
worker-queue error record use (`errors.is_retryable`) — the three surfaces
cannot drift. On a captured failure the envelope also carries a remote-safe
`incident` object (`{id, capture_status}` only — never a local path); see
[DEBUGGING § Automatic incident bundles](DEBUGGING.md#automatic-incident-bundles).

The envelope also carries **`charged`** (`no` / `maybe` / `yes`: whether Flow may have
billed) and **`next_action`** (`retry`, `retry_after`, `wait`, `reauth`, `fix_input`,
`reconcile`, `consent`, `none`), plus `operation_id` when an id exists ([#1201](https://github.com/ffroliva/gflow-cli/issues/1201)).
`consent` (exit 46, [#1496](https://github.com/ffroliva/gflow-cli/issues/1496); a dialog other than Flow's own confirmation that held the upload is exit 27 with `none`, and a dialog already open before the file was chosen is exit 27 with `fix_input`: close it by hand, [#1914](https://github.com/ffroliva/gflow-cli/issues/1914)) means an upload met Flow's one-time upload-rights confirmation: ask the account owner. For video they run `gflow auth accept-upload-terms --profile NAME` in a terminal; that command is CLI-only, because the affirmation is the account owner's and no MCP client can prove a person gave it. An agent never runs it, including through a terminal emulator.
`next_action` always agrees with `retryable`: a billed clip's failed download reads
`charged: yes`, `next_action: reconcile`, with its media id as `operation_id`. Envelopes
the server builds by hand (bad parameter, no profile, an interrupted task) carry them too. Every `type`,
its exit code and its defaults are listed in [ERRORS.md](ERRORS.md).

Every tool routes through one error funnel. **Unexpected (non-gflow) exceptions
are masked**: the client sees only the exception class name
(`"Unexpected RuntimeError; details were logged server-side."`, `status: 500`,
`retryable: false`) — raw exception text can embed filesystem paths, profile
names, or token material and never leaves the server; the full message and
traceback go to the server-side structured log (`mcp.tool.unexpected_error`).

**The `params` echo of `gflow_generate_video` is the request as the caller made it.** Its
`model`, `duration` and `resolution` are the arguments passed, `null` when omitted. They are
not the values the direct path resolved and sent; the CLI `--json` payload reports those
(`resolution` and the sent request, see [USAGE](USAGE.md)).

**A failed generation task can still name its media.** When Flow generated the media and
only the download failed (a video whose transfer dropped, #895; an image whose local write
failed, #1035), the `status: "failed"` reply of `gflow_generate_image` /
`gflow_generate_video` also carries `flow_media_id` and, when the catalog knows it,
`flow_project_id`. Both keys are absent when the task failed before Flow named any media.
With `count` > 1, `flow_media_id` is the first image's id only; every image's id is in the
catalog (`gflow data list images`; there is no MCP twin for that listing).
A video is then recoverable with `gflow_download_media`; an image is not (that tool is
video-only, #877), so open the project in Flow. The catalog keeps the image's asset row,
with no local copy, under one FAILED operation.

**A multi-image task that saved some of its images completes as a partial result**
([#1477](https://github.com/ffroliva/gflow-cli/issues/1477)). When `gflow_generate_image`
asks for `count` > 1 and a download fails after at least one image was saved, the task is
`completed`, not `failed`: `files` lists the saved images, and the reply (on `wait=true` and
`tasks/get` alike) adds `partial: true`, `requested`, `returned` (images saved),
`missing_media_ids`, `charged: "no"`, `next_action: "reconcile"` and `retryable: false`. The missing images
stay in the Flow project; fetch them from there rather than generating again, which spends
the daily image quota again. A complete task carries none of these keys. When no image was
saved the task still fails as described above. The CLI reports the same run with exit 80
([ERRORS](ERRORS.md#partial-image-results)).

An output stored in a bucket (`GFLOW_CLI_STORAGE_URI`) is listed in `files` / `fallback_files` by
its `gs://` or `s3://` URI ([EXTERNAL_STORAGE](EXTERNAL_STORAGE.md)).

### Gemini API images

`gflow_generate_image(provider="gemini")` is the twin of
[`--provider gemini`](USAGE.md#images-through-the-gemini-api). Each image is billed by Google to
the key in `GFLOW_CLI_GEMINI_MEDIA_API_KEY` of the server's configuration, not in Flow credits.
The default is `flow`. `reference_images` takes local paths or catalogued media
ids, sent in order. Invalid local paths are rejected before queueing; media ids are
resolved against the catalog in the worker, so an unknown id fails after queueing. A successful
reply carries `provider: "gemini"`, `route: "api"` and `files`.

A `profile` other than `default`, `project`, `project_name`, `reference_entities`,
`reference_entity_names`, `tools`, `instructions`, `ui_mode`, `thinking_level`,
`browser_visibility` and `@Name` mentions are refused with the `bad-parameter` envelope before
anything is queued. Errors carry the members listed in
[ERRORS](ERRORS.md#gemini-api-images).

A partial result differs from a Flow one: the reply is `status: "failed"`, and `error` carries
`partial: true`, `requested`, `returned`, `media_ids`, `files`, `exit_code: 80`,
`charged: "yes"` and `next_action`. The listed `files` are saved; do not request them again.

---

## 4. Setup Instructions

### Claude Code — the plugin (one step)

```
/plugin marketplace add ffroliva/gflow-cli
/plugin install gflow@gflow-cli
```

This installs the `gflow-cli` and `video-production` skills **and** registers this MCP server,
so there is nothing further to configure.

> **It ships disabled on purpose.** Claude Code starts a plugin's MCP servers automatically
> when the plugin is enabled — there is **no separate prompt for the server itself**. This server
> drives your own signed-in Google account, and Veo video generation bills your credits. So the
> plugin sets `defaultEnabled: false`: installing it does not start anything, and enabling it is
> a deliberate act. Flow images and composition spend no credits; `provider="gemini"` images are
billed by Google to your own key.
>
> The plugin also declares a required `userConfig` acknowledgement, which Claude Code prompts for
> when you enable it in the UI. Be aware that it is a **prompt, not an enforcement gate** —
> `claude plugin enable` on the command line succeeds without it. `defaultEnabled: false` is the
> control that actually holds.
>
> **The hard guarantee, if you want one, is `--no-spend`.** It is not a policy the model is asked
> to respect: the credit-spending tools are never registered, so they do not appear in
> `tools/list` at all. Register the server yourself with `gflow mcp run --no-spend` (see
> [Read-only server](#read-only-server)) instead of using the bundled entry.

The plugin runs `gflow mcp run`, so `gflow` must be on your `PATH` (`uv tool install gflow-cli`)
and you must have authenticated once with `gflow auth login --browser chrome`.

> **Which revision you get.** `/plugin marketplace add ffroliva/gflow-cli` reads the marketplace
> from the repository's **default branch**, which in this project is `develop` — the integration
> branch, not the last release. So the plugin you install tracks `develop`, while the version
> string in its manifest and the documentation links inside its skills both point at the last
> released state. If you want a released revision, install from a tag instead of the default
> branch, or use the manual MCP setup below and a pinned `gflow-cli` from PyPI.

### Claude Desktop, Cursor and VS Code

There are two ways to register the server, and both have the same result: an entry in the client's
MCP config file that tells the client to start `gflow mcp run`. There is no need to run
`gflow mcp run` yourself, because the client launches it. Restart the client after either method.

#### Option 1: the setup command

For a guided choice, run `gflow setup` in a terminal. Select the clients to configure
and confirm the list, or press Enter to skip. Restart the clients you changed.
The standalone `gflow mcp setup` command below targets **all** detected clients by default.

```bash
gflow mcp setup                            # every client found on this machine
gflow mcp setup --target claude-desktop    # Claude Desktop only
gflow mcp setup --target cursor            # Cursor
gflow mcp setup --target vscode            # VS Code (user profile)
gflow mcp setup --target codex             # Codex
gflow mcp setup --target claude-code       # Claude Code (user scope)
```

Without `--target`, a client counts as found when its config folder exists, or, for Claude Code,
when the `claude` command is on `PATH`.

The command adds a `gflow` entry whose `command` is the full path to `gflow`, because desktop apps
often do not inherit the terminal's `PATH`. It preserves the rest of the file, backing up a
pre-existing file as `<name>.gflow-backup` first. A corrupt config fails loud (exit 11) and is never
overwritten; the other clients are still configured. Claude Code is the exception: its own
`claude mcp add` makes the change, and gflow writes no backup.

> **Existing entries are preserved:** if the config already has a `gflow` or `gflow-cli` server
> entry, `gflow mcp setup` leaves it untouched and reports "Already configured".

#### Option 2: edit the config file

Add the same entry by hand.

| Client | Config file |
|---|---|
| Claude Desktop, Windows | `%APPDATA%\Claude\claude_desktop_config.json` (Microsoft Store build: `%LOCALAPPDATA%\Claude-Data\<package>\claude_desktop_config.json`) |
| Claude Desktop, macOS | `~/Library/Application Support/Claude/claude_desktop_config.json` |
| Claude Desktop, Linux | `~/.config/Claude/claude_desktop_config.json` |
| Cursor | `~/.cursor/mcp.json` |
| VS Code, Windows | `%APPDATA%\Code\User\mcp.json` |
| VS Code, macOS | `~/Library/Application Support/Code/User/mcp.json` |
| VS Code, Linux | `~/.config/Code/User/mcp.json` |

On Windows, `gflow mcp setup` prefers an existing `claude_desktop_config.json` under
`%LOCALAPPDATA%\Claude-Data\<package>` (first folder by case-insensitive name) over
`%APPDATA%\Claude\claude_desktop_config.json`, uses the `%LOCALAPPDATA%\Claude-Data\<package>` folder (named like `claude_` and a 13-character id)
when it is the only package-named folder there and holds no config file yet (even if an older setup wrote the `%APPDATA%\Claude`
file, which the Store build is reported not to read), and otherwise falls back to
`%APPDATA%\Claude\claude_desktop_config.json`. With both a Store and a classic config present, only the
Store one is written; the command prints the path it chose. On Linux, `$XDG_CONFIG_HOME`, when set, takes the
place of `~/.config`; `gflow mcp setup` follows it.

Claude Desktop and Cursor:

```json
{
  "mcpServers": {
    "gflow": {
      "command": "gflow",
      "args": ["mcp", "run"]
    }
  }
}
```

VS Code uses the root key `servers` and requires `type`:

```json
{
  "servers": {
    "gflow": {
      "type": "stdio",
      "command": "gflow",
      "args": ["mcp", "run"]
    }
  }
}
```

If the file already lists other servers, add only the `gflow` entry inside the existing
`mcpServers` or `servers` object.

### Codex

```bash
gflow mcp setup --target codex
```

This appends the server to `~/.codex/config.toml` (or `$CODEX_HOME/config.toml`) with a longer tool
timeout, because Codex allows a tool call 60 seconds by default and video generation takes longer:

```toml
[mcp_servers.gflow]
command = "/full/path/to/gflow"
args = ["mcp", "run"]
tool_timeout_sec = 900
```

An entry that already exists is not changed. If it was added with `codex mcp add`, add the
`tool_timeout_sec` line to it by hand.

### Claude Code without the plugin

```bash
gflow mcp setup --target claude-code
```

This runs `claude mcp add --scope user gflow -- <full path to gflow> mcp run`. It changes nothing
when a user-scope entry exists or the gflow plugin is enabled. Before enabling the plugin later,
remove the entry with `claude mcp remove gflow -s user`, or every tool appears twice.

### Variations

These apply to any client. The examples use the `mcpServers` shape.

- **The client reports that `gflow` is not found.** Desktop apps often do not inherit the terminal's
  `PATH`. Use the full path as `command`, as printed by `which gflow` (Windows: `where.exe gflow`).
- **`gflow` is not installed.** Set `"command": "uvx"` and `"args": ["gflow-cli", "mcp", "run"]`.
  Sign in once with `uvx gflow-cli auth login --browser chrome`.
- **Local clone (development).** Set `"command": "uv"` and
  `"args": ["--directory", "/path/to/gflow-cli", "run", "gflow", "mcp", "run"]`.

#### Read-only server

Use this when the agent must never be able to spend credits (#496). The nine
credit-spending tools (`gflow_generate_image`, `gflow_decompose_image_layers`, `gflow_generate_svg_layers`, `gflow_generate_video`, `gflow_upscale_video`, `gflow_extend_video`, `gflow_edit_video`, `gflow_movie_run`, `gflow_generate_audio`) are then
**never registered**, so they do not appear in `tools/list` at all — invisible
rather than refused. Every read-only tool stays available. Image upscale stays available for `2k` only.

In VS Code, keep the `servers` root key and `"type": "stdio"`, and add `"--no-spend"` to `args`.

Replace any existing `gflow` or `gflow-cli` entry with this one. A second entry kept beside it can
still spend credits.

```json
{
  "mcpServers": {
    "gflow": {
      "command": "gflow",
      "args": ["mcp", "run", "--no-spend"]
    }
  }
}
```

Setting `GFLOW_MCP_NO_SPEND=1` in the environment, or in a `.env` file, does the same
thing and also covers `gflow serve`. An MCP client starts the server from a working
directory it chooses, so put the line in the home `.env` file, whose location `gflow config path` prints, rather than a project `.env`. A project `.env` that sets it to `0` still wins over the home file; the server's startup line on stderr says when no-spend is on. A value in the process environment, such as one the client sets, wins over every `.env` file, so use the `--no-spend` flag when no-spend must hold. `gflow mcp setup` writes the plain (spending) entry —
add the flag or the env var yourself if you want the read-only server.

### HTTP Daemon Setup (`gflow serve`)
For decoupled clients, local web interfaces, or multi-process frontends, run the daemon as an HTTP service:
```bash
gflow serve --port 8000 --host 127.0.0.1 --profile default

# Read-only daemon — the credit-spending tools are never registered (#496):
gflow serve --port 8000 --host 127.0.0.1 --profile default --no-spend
```
This serves the MCP server over **Streamable HTTP**, the current spec transport:
* **Endpoint:** `http://127.0.0.1:8000/mcp`

The legacy HTTP+SSE transport is still available for one deprecation cycle:
```bash
gflow serve --transport sse --port 8000   # deprecated; logs a warning
```
* **Connection endpoint (SSE stream):** `http://127.0.0.1:8000/sse`
* **Command posting endpoint:** `http://127.0.0.1:8000/messages/`

> **Deprecated:** the MCP 2026-07-28 spec reclassified HTTP+SSE as deprecated.
> Prefer the default `--transport http`. The spec's lifecycle policy guarantees a
> minimum twelve months between deprecation and removal.

`stateless_http` is deliberately **not** enabled. The stateless core exists so
servers can scale out across interchangeable instances; gflow's value is the
opposite — a warm daemon holding one live Chromium profile, serialized by
`ProfileLease`. The *protocol* is stateless either way; that flag only governs
transport bookkeeping we want to keep.

### Authentication

Set `GFLOW_DAEMON_TOKEN` (alias `GFLOW_CLI_DAEMON_TOKEN`) and **every** request
to the daemon must present it:

```http
Authorization: Bearer <token>
```

A missing header, a non-`Bearer` scheme, or a wrong token is answered `401` with
`WWW-Authenticate: Bearer` — on `/mcp` and on both halves of the deprecated SSE
surface (`/sse`, `/messages/`). The comparison is constant-time
(`hmac.compare_digest`), and auth is the outermost layer, so an unauthenticated
caller learns nothing about the transport's DNS-rebinding allow-list. The same
token guards the OpenAI-compatible route below.

Non-loopback binds (e.g. `--host 0.0.0.0`) **require** the token — `gflow serve`
refuses to start without one (exit 11). A loopback bind with no token stays
unauthenticated, which is the local single-user default.

`gflow serve` speaks plain HTTP. On a network, anyone on the path can read the token and
use your Flow account and its credits, so a non-loopback bind prints a warning. To reach the
server from another machine, keep it on loopback and put encryption in front of it:

- **SSH tunnel** (one user): `ssh -L 8000:127.0.0.1:8000 you@server`, then connect to
  `http://127.0.0.1:8000/mcp`.
- **TLS reverse proxy** (nginx, Caddy, a cloud load balancer): proxy to `127.0.0.1:8000`, pass
  `Authorization` through and send `Host: 127.0.0.1:8000` upstream, because the server
  refuses a `Host` it does not expect.

Set the token in both cases, and generate it: `openssl rand -hex 32`. There is one token and
no per-client identity, so every holder can spend; pair it with
[`GFLOW_CLI_MAX_CREDITS`](CONFIGURATION.md#gflow_cli_max_credits) or `--no-spend`.

### Local input files

A tool parameter that names a local file (`reference_images`, `initial_frame`, `source`,
`clips`, `svgs`, instruction `refs`, …) is a path on the machine running the server. Under
`gflow serve`, that path must be inside the output directory or a directory listed in
[`GFLOW_CLI_MCP_INPUT_DIRS`](CONFIGURATION.md#gflow_cli_mcp_input_dirs); anything else is refused with
a `400` envelope before the job is queued or the file is opened. The refusal is the same whether or
not the file exists. A Flow media id is not a path and is not affected, and neither are the images a
client uploads to `/v1/images/edits`. In an instruction card, a bare word outside those directories
is read as a character name, never as a file.

Under `gflow mcp run` (stdio) the same rule applies only when the setting is set.
`gflow_movie_run` and `gflow_generate_audio` accept a manifest or plan inside the output directory
only, on every transport.

### OpenAI-compatible image endpoint

`gflow serve` (either transport) also answers `POST /v1/images/generations` and
`POST /v1/images/edits` in the OpenAI Images schema, and `GET /v1/models` as an OpenAI model list ([#1365](https://github.com/ffroliva/gflow-cli/issues/1365)), so
OpenAI SDK code can generate Flow images by changing its base URL:

```python
import base64

from openai import OpenAI

# max_retries=0: the route keeps generating after a client disconnect, so an SDK retry on
# a timeout or proxy error can bill a second generation.
client = OpenAI(
    base_url="http://127.0.0.1:8000/v1",
    api_key="<GFLOW_DAEMON_TOKEN or any string>",
    max_retries=0,
)
image = client.images.generate(prompt="a paper boat", size="1792x1024", n=1)
png_bytes = base64.b64decode(image.data[0].b64_json)
```

It is the `gflow_generate_image` tool behind another door: the same profile resolution,
rate limit (429 when the bucket is empty) and `GFLOW_MCP_NO_SPEND` (403 `no_spend`).
Without `GFLOW_CLI_PROJECT` set on the daemon, every request creates
a new Flow project, as the tool does when it is given no `project`. The account is the
daemon's: `gflow serve --profile <name>` pins it (it sets `GFLOW_CLI_PROFILE` for the
server process, as `gflow mcp run --profile` does), otherwise the default profile is used.

The route refuses up front, before any quota is spent:

- **A prompt with an `@`-mention and no pinned project.** gflow reads `@Name` as a Flow
  character name, and names resolve inside a project, so `"a logo for @acme"` is 400
  `param: "prompt"` unless the daemon sets `GFLOW_CLI_PROJECT`; with a pinned project,
  mentions resolve as they do on the CLI. An `@` inside a word (`user@example.com`) is
  not a mention.
- **Cloud storage.** With `GFLOW_CLI_STORAGE_URI` set to `s3://` or `gs://`, outputs have
  no local file to read back, so every request is 500 `server_misconfigured` naming the
  setting.

| Field | Accepted |
|---|---|
| `prompt` | required, non-empty |
| `model` | Google Flow image models only: `nano2` (default), `nano2-lite`, `nano3` and their aliases; anything else is 400: OpenAI's own names, and the retired `nano-pro` and `image4`, whose error names a replacement |
| `n` | 1–4 |
| `size` | `WIDTHxHEIGHT` → the nearest of the five classic aspects (`1:1`, `9:16`, `16:9`, `4:3`, `3:4`); an explicit aspect string passes through, including all nine dropdown ratios (`8:1`, `4:1`, `21:9`, `3:2`, `5:4`, `1:8`, `1:4`, `2:3`, `4:5`); `auto` or absent → `1:1` |
| `response_format` | `b64_json` only (the default here; OpenAI's default `url` is 400 — gflow does not host files) |
| `stream` | absent, `null`, `false` or `0`; `true` is 400 (streaming is not supported), any other value is 400 (not a boolean) |
| `quality`, `style`, `user`, `background`, `output_format` | ignored |

An explicit JSON `null` counts as an absent field. Video is not exposed yet. Flow can
return fewer images than `n`; the response is then still 200 with the images produced
(they are billed), and the `x-gflow-images-returned` header, present on every 200,
carries the count, so `data` stays in OpenAI's schema.

A 200 also carries a top-level `warnings` array when the image tool has one to report:
`model_retiring` (the model and its `retires_on` date), `images_missing`, `aspect_mismatch`,
`echoed_reference` or `tiny_file`, with the same fields as the MCP reply. The key is absent
when there is nothing to report. The OpenAI Python SDK accepts it and keeps it in
`model_extra`.

`GET /v1/models` lists the three names `model` accepts, one per Flow image model, so a
client that lists models before it generates (Open WebUI, LibreChat) can pick one:
`nano2`, `nano2-lite`, `nano3`, each as OpenAI's model object with
`owned_by: "google-flow"` and `created: 0`. The list is static, needs no Flow session and
spends nothing; it sits behind the same daemon token, and other methods are 405.
`GET /v1/models/{id}` is not served.

`POST /v1/images/edits` is image-to-image: a `multipart/form-data` body as the OpenAI SDK's
`client.images.edit(image=..., prompt=...)` sends it. Each file under `image` (or `image[]`,
the SDK's name for a list) becomes a reference image of `gflow_generate_image`, uploaded
into the project like `gflow image i2i --ref`. `prompt`, `model`, `n`, `size`,
`response_format` and `stream` take the values in the table above; form strings such as
`n=2` and `stream=false` are read as their types. Differences:

| Field | Accepted |
|---|---|
| `image` / `image[]` | required: 1 or more PNG, JPEG, WebP or GIF files, up to the model's reference cap (14 for `nano3`, 10 for `nano2`, 3 for `nano2-lite`), 50 MiB for the whole body (413 above it) |
| `mask` | 400 `param: "mask"`: Flow redraws the whole image from the prompt and has no inpainting |
| `size` | absent or `auto` → the aspect nearest the first image's own shape; otherwise as above |

The uploaded files are written to a temporary folder for the request and deleted when it
returns. One reference image in a pinned project is a measured headless shape only for
`nano2`; for `nano2-lite` and `nano3`, for more references, and for a request
that has to create a project, the request opens a visible browser
([BROWSER_MODES](BROWSER_MODES.md)), which fails with exit 28 on a machine without a
display.

**Contract decision — Flow models only.** The endpoint is a facade over Google Flow, not
an OpenAI emulator: it speaks OpenAI's request and response schema, but the images come
from Flow's models. A request naming an OpenAI model (`gpt-image-1`, `dall-e-3`, …) is
refused with 400 `param: "model"` and a message listing the accepted Flow model names, rather than
silently substituting one. A caller that keeps OpenAI's model name gets an error that
says what to send instead, and a generation is never billed under a model it did not
name.

**Request checks.** `POST /v1/images/generations` must be a `POST` (405 otherwise) with
`Content-Type: application/json` (415) and a body of at most 4 MiB, the MCP SDK's own
request-body cap, whether the length is declared or the body is chunked (413).
`POST /v1/images/edits` takes `multipart/form-data` (415) and up to 50 MiB, and `GET /v1/models`
takes no body and skips the Host and Origin checks. With no token
configured, the route also refuses a non-loopback `Host` (421, DNS rebinding) and a
non-loopback `Origin` (403): a web page in the user's browser can send a `text/plain`
POST without a CORS preflight, and these checks keep it from starting a generation.
With a token, a browser cannot attach the `Authorization` header cross-site.

**Errors.** gflow's RFC 9457 problem details stay the source of truth; the route
translates them at the edge into OpenAI's error object, which the OpenAI SDKs parse into
their exception classes:

```json
{"error": {"message": "...", "type": "server_error", "param": null, "code": "generation_timeout",
           "gflow_type": "https://gflow-cli.dev/errors/transport-timeout", "charged": "maybe",
           "retryable": false, "next_action": "reconcile", "task_id": "..."}}
```

`gflow_type`, `exit_code`, `charged`, `retryable`, `next_action`, `operation_id`,
`retry_after` and `task_id` are gflow's facts, present when known; OpenAI clients ignore keys they do not
know. The mapping (`src/gflow_cli/mcp/openai_errors.py`):

| gflow problem | HTTP | `type` | `code` |
|---|---|---|---|
| `content-policy` | 400 | `invalid_request_error` | `content_policy_violation` |
| `bad-parameter`, `reference-not-found`, `model-access-denied` | 400 | `invalid_request_error` | `invalid_value` |
| `rate-limit`, a 429, `status: rate_limited` | 429 | `rate_limit_error` | `rate_limit_exceeded` |
| `insufficient-credits`, `model-quota-reached` | 429 | `rate_limit_error` | `insufficient_quota` |
| `auth-expired`, `auth-missing`, `aisandbox-auth`, `auth-browser-rejected`, any other 401/403 from Flow | 502 | `server_error` | `upstream_auth_failed` |
| `flow-account-chooser` (the daemon's profile stops at Google's account chooser, or a failed `gflow auth login --account` marked it, #773) | 409 | `invalid_request_error` | `account_mismatch` |
| `waf-rejection`, `recaptcha-mint` | 502 | `server_error` | `upstream_rejected` |
| any other 4xx from Flow | 502 | `server_error` | `upstream_error` |
| `no-profile`, `no-default-profile`, `configuration`, `profile-access`, `profile-engine-downgrade`, `browser-engine-unavailable`, and a `bad-parameter` about the profile or `GFLOW_CLI_PROJECT` | 500 | `server_error` | `server_misconfigured` |
| `transport-timeout`, a task `wait=true` left `pending`/`processing` (`task_status`) | 504 | `server_error` | `generation_timeout` |
| any 5xx, or no usable status | the 5xx, else 500 | `server_error` | `generation_failed` |

A 401 or 403 from Flow concerns the daemon's saved Google session, so it becomes a 502
whose message says to run `gflow auth renew`; passing it through would make an OpenAI
client treat its daemon token as invalid. A WAF or reCAPTCHA refusal is Flow rejecting
the daemon's request, not an expired session, so its 502 does not suggest a renewal. A
4xx from Flow answers the daemon's request, never the caller's, so only the route's own
parameter validation and gflow's `bad-parameter` produce a 400. A missing profile, an
ambiguous default profile or a `GFLOW_CLI_PROJECT` that belongs to another profile is a
fault in the daemon's configuration: a 500 whose message names it, which the caller cannot
fix by changing the request. The message is the problem's `detail`, else its `message`,
else its `title`, else `Generation failed.`. The refusals made before the tool runs use
the same object and carry `charged: "no"` (400s also `gflow_type` `bad-parameter`):
400 `invalid_value` with `param`, 401 `authentication_error`/`invalid_api_key` (a missing
or wrong daemon token), 403 `permission_error` (`no_spend`, `invalid_origin`), 405
`method_not_allowed`, 413 `request_too_large`, 415 `unsupported_media_type`, 421
`invalid_host` and 500 `server_misconfigured` (cloud storage). Two failures come after a
generation Flow reported as finished and carry `charged: "yes"`: 502 `no_output` (no file)
and 500 `output_unreadable` (the file could not be read; the path and the OS error are
logged on the server, not returned).

**Retries.** The OpenAI SDKs retry 429 and 5xx responses twice by default, and a retried
generation is a second generation. Every error response therefore carries
`x-should-retry: false`, which the SDKs obey, except the local rate-limit refusal
(`status: rate_limited`): it is answered before anything runs and the bucket refills on
its own. That refusal carries `retry-after: 20`, one refill of the bucket. Any other 429
carries `retry-after` only when the problem has a `retry_after` (a Flow quota names its
own wait); `insufficient_quota` and a Flow 429 without one carry none, and neither is
retried by the SDK. These requests are counted in telemetry under the client name
`openai-http`, apart from MCP clients' tool calls.

> **Note:** the background `FlowWorker` queue manager and the REST `/api/v1`
> surface are built as internal foundation but are **not yet wired into**
> `gflow serve` — it currently runs the MCP server (Streamable HTTP or SSE) and the
> OpenAI-compatible image route above. See the
> [CHANGELOG](https://github.com/ffroliva/gflow-cli/blob/develop/CHANGELOG.md) for the roadmap.

> **Settings reach the server through its environment, not your shell's `.env`.** An MCP
> client starts `gflow mcp run` in a directory of its own choosing, so a `.env` beside your
> shell is not read. Put settings such as
> [`GFLOW_CLI_BROWSER_PROXY`](CONFIGURATION.md#gflow_cli_browser_proxy) in
> `$GFLOW_CLI_HOME/.env` or in the client's `env` block, and restart the server after
> changing them.

> **However you register it, that server then gates your upgrades.** Every client
> above starts a long-lived `gflow mcp run` — one per session — and on Windows it
> holds the install open, so a package manager can abort part-way through
> `gflow update` and leave the environment broken. Stop the servers first:
> [USAGE § `gflow update`](USAGE.md#gflow-update).

---

## 5. Security & Anti-Bot Mitigations

Because the MCP server runs locally, inheriting the host user's permissions and access to their authenticated browser cookies, the following security constraints are enforced:

1. **Profile Pre-flight:** Before enqueuing work, each tool resolves and validates the target profile directory (`_resolve_and_validate_profile` — existence and home-boundary checks). There is **no session-validity probe before launching Chromium**: expired cookies surface as a typed `AuthExpiredError` from the generation run itself, with the remediation `Run 'gflow auth login' in your local terminal.`
2. **Channel Isolation:** All internal `structlog` configurations are forced to write to `sys.stderr`. The standard output stream (`sys.stdout`) is globally captured and redirected to `sys.stderr` for any unexpected prints, preserving the integrity of the stdio JSON-RPC pipe.
3. **Windows Stdio Encoding:** During startup, stdio streams are explicitly reconfigured:
   ```python
   sys.stdout.reconfigure(encoding='utf-8')
   sys.stdin.reconfigure(encoding='utf-8')
   ```
   This prevents crashes caused by non-ASCII prompt strings on Windows.
4. **Local Rate-Limiting:** Enforces a token-bucket rate limiter with a capacity of 8 tokens and a refill rate of 1 token every 20 seconds (allowing burst filmmaking tasks without timeouts). It covers every tool that can spend credits, including `gflow_movie_run` (one token per call, however many scenes) and the `4k`/`8k` upscales. Each server process has its own bucket. It limits call rate, not spend. Spend is bounded per call by `max_credits` on `gflow_generate_video` (or the server's `GFLOW_CLI_MAX_CREDITS` default), which refuses before submit when Flow's quote is unreadable or exceeds the cap (exit 45, #1355), and `--no-spend` (item 6) removes the credit-spending tools altogether. There is no per-session or daily cap (#495).
5. **CLI-MCP Parameter Symmetry:** Two CI layers guard the surfaces against drift: `tests/mcp/test_cli_parity.py` forces an explicit MCP decision (mapped tool or stated exemption) for every CLI leaf command, and `tests/mcp/test_server.py::TestCliMcpParameterSymmetry` compares CLI Click parameters against registered tool signatures for the two generate tools. Parameter-level comparison does not yet cover the other tools.
6. **No-Spend Mode (#496):** `gflow mcp run --no-spend` (or `GFLOW_MCP_NO_SPEND=1`, which also covers `gflow serve`) removes `gflow_generate_image`, `gflow_decompose_image_layers`, `gflow_generate_svg_layers`, `gflow_generate_video`, `gflow_upscale_video`, `gflow_extend_video`, `gflow_edit_video`, `gflow_movie_run` and `gflow_generate_audio` from `tools/list`. The server keeps `gflow_upscale_image` available for `2k` and refuses `4k` and `8k` before profile lookup.

---

## 6. Troubleshooting a failed tool call

A failing MCP tool call gives an agent much less to go on than a CLI run gives a human:
there is no `--help` to re-read, no stderr to scroll, and the envelope is deliberately
narrow (no local paths, no raw exception text — see [§ Error envelope](#error-envelope)).
This section is the decoder.

**Read the envelope in this order:** `retryable` → `status` → `title` → `detail`. Never
re-derive `retryable` from the class name; a raise site can override its class, and one
does today.

### 6.1 First question: what state is this account's Flow in?

Google has moved Flow from `labs.google/fx/tools/flow` onto `flow.google.com`, and **the
move is not one step**. Measured 2026-09-14 (3 accounts x 2 entry points x 2 runs): the old
labs URL answers **HTTP 308 Permanent Redirect** on every account tested, yet those same
accounts differ in which capabilities work. So the host you are served does **not** tell
you what works — several capability states coexist behind one frontend, they change without
notice, and most confusing failures here are really "this account is in a different state
than the one the message assumes". Establish the state before diagnosing anything else — it
is a $0, read-only check:

```bash
gflow auth status          # which host minted the session, and for whom
gflow credits user         # reads the balance from flow.google.com (#795)
```

> **History.** The `credits user` column describes builds before the #795 fix, when the balance
> came from a labs.google token. Since that fix, `credits user` reads the balance from
> flow.google.com ([#795](https://github.com/ffroliva/gflow-cli/issues/795)), so it no longer
> tells these rows apart. The table is kept for the `auth status` column.

| `auth status` | `credits user` | What you are on | Consequence |
|---|---|---|---|
| verified | a balance | labs session alive | Everything documented works |
| verified | fails, `"the labs.google session returned no access token"` | migrated; labs authenticates but never mints the `ya29` Bearer | `credits` cannot work. Since v0.73.2 the remediation says so ([#795](https://github.com/ffroliva/gflow-cli/issues/795)) |
| verified | fails, `"credits endpoint returned 401"` | a token exists but aisandbox-pa rejects it — most often labs' token has lapsed (`ACCESS_TOKEN_REFRESH_NEEDED`) | **Until 2026-10-22, usually fixable** (labs' session URL is gone now, see the note above): `gflow_get_credits(refresh=true)` (CLI: `--refresh` or `gflow auth renew`) renews it headlessly and reads again. Measured 2026-10-14: 7 of 10 such profiles, all served `flow.google.com`, recovered. The rest were held at Flow's public `/about` page, which renewal reports and cannot clear ([#795](https://github.com/ffroliva/gflow-cli/issues/795)) |
| "Signed in to Google, but not to the Flow app" **forever** | — | migrated; labs no longer mints a Flow session at all | Login cannot complete on the released build. Tracked in [#791](https://github.com/ffroliva/gflow-cli/issues/791) |
| "Signed in to Google, but not to the Flow app" | — | **or** the account has no Flow access at all | Same sentence, second cause. The session endpoint answers 200 with an empty `user` for an abandoned sign-in *and* for an account Flow does not serve at all, so `auth status` cannot tell them apart. Open `https://flow.google.com` in a browser on that account: a landing on `/unavailable` means this row. A generation command says so directly — **exit 39**, `FlowAccessUnavailableError` |

In every migrated row above except the no-Flow-access one, **generation over the migrated composer still works** — only
the aisandbox REST reads fail (`credits` no longer is one, #795). On the agent-only composer described below that holds for
text-to-image and text-to-video only.

> **A `credits` failure names its cause.** Since #795 the balance is read from flow.google.com's
> own reply, not from a labs.google token. A sign-in landing is exit 3 (`AuthExpiredError`,
> renewable with `refresh=true` / `--refresh`). Flow's public `/about` page, or an app that loads
> without a readable balance reply, is exit 31 (`FlowAppError`). An account with no Flow access
> is exit 39. A balance reply in an unexpected shape is exit 7 (`WireFormatError`; a zero balance is not one: it reads as `credits: 0`, #1632), and a profile
> another gflow process holds is exit 11 (`ProfileLockedError`). **Only exit 3 is about your
> session.** The other codes do not mean "re-run `gflow auth login`". If the profile has no
> browser-strategy marker yet, a re-login can make things worse, because a failed *first* login
> rolls that marker back. *History:* before #795, two raise sites in the since-deleted
> `api/credits.py` (labs issuing no token, aisandbox-pa rejecting the token) produced every
> `credits` failure. Through v0.73.2 the second one carried the class-default SAPISID advice;
> see the CHANGELOG.

The migrated composer itself also comes in more than one shape. An account whose composer
is **agent-only** — no classic composer at all — is driven through its chat agent for
`gflow_generate_image` (text-to-image) and `gflow_generate_video` (text-to-video): aspect,
count and model are set in Agent settings for the run and restored afterwards, and
"Confirm before generating" follows the server's `GFLOW_CLI_AGENT_CONFIRM`. On Flow's 2026-11-20 build an account with no Agent switch is still reported as selector drift (exit 23) before submit: none has been observed there ([#1387](https://github.com/ffroliva/gflow-cli/issues/1387)). Other forms on
that composer (references, image-to-video, instructions, Omni 1.2 Flash, more than one video)
return an exit-36-equivalent envelope before anything is clicked
([#799](https://github.com/ffroliva/gflow-cli/issues/799)), after up to three free page reloads in
case Flow serves the classic composer on the next load ([#1142](https://github.com/ffroliva/gflow-cli/issues/1142)). Through v0.73.2 such an account got
a generic selector-drift envelope (exit 23); v0.74.0 and v0.75.0 named it with exit 25.

The distinction that matters, because the DOM is identical either way: a **pressed Agent
toggle** (a chip, or since Flow's 2026-11-20 build a switch) means the classic arm exists and
gflow turns it off itself ([#749](https://github.com/ffroliva/gflow-cli/issues/749)). An open
**agent panel** hides the toggle from the page; gflow closes the panel first and looks again
([#1374](https://github.com/ffroliva/gflow-cli/issues/1374),
[#1384](https://github.com/ffroliva/gflow-cli/issues/1384)). Only **no toggle at all, with the
panel closed,** means there is no classic arm to return to: aspect / model / count are
Agent-settings defaults rather than per-request controls, and no flag or profile change helps.
Generating from the Flow web UI still works.

### 6.2 Envelope → cause → what to do

| What you see | Almost always | Do this |
|---|---|---|
| `retryable: true`, WAF / rate-limit / timeout | Transient | Re-run once. If it repeats immediately, stop — it is not transient |
| selector drift, *"the frame picker stayed open … and stayed open after its confirm was clicked"* | Flow changed the Frames picker again | File it with the verbatim `detail`; the raise sites are textually distinct and the string identifies which one |
| selector drift, *"… and carries no confirm"* | A cohort whose picker neither commits nor offers a confirm | As above — this is a new shape, not [#792](https://github.com/ffroliva/gflow-cli/issues/792) |
| *"the Start chip did not bind"* | The search and the click both landed; the chip still did not take the thumbnail | **Not retryable** (`retryable: false`) — gflow refuses to submit rather than let it go out as text-to-video. File it with the verbatim detail. (Late server-side indexing is a *different* failure — "lists no asset named …" — and that path already retries internally) |
| exit-46-equivalent, `next_action: "consent"` | Flow's **one-time** upload-rights confirmation | gflow will not accept it for you: it affirms that *you* hold the rights. Ask the account owner. **Video** (the acceptance is per gflow profile): the owner runs `gflow auth accept-upload-terms --profile <name>` in a terminal; never run it yourself. **Image** (per Google account): the owner opens a project on flow.google.com, uploads any image by hand and accepts. The `remediation_hint` names which |
| exit-27-equivalent, `next_action: "none"`, upload rejected, another dialog opened and no request left the page | A Flow dialog other than the upload-rights confirmation (an error, a quota notice, a re-login) | Relay the `remediation`: a person reads the dialog in Flow and acts on it. `gflow auth accept-upload-terms` does not clear it; file the detail if it repeats |
| exit-39-equivalent, *"This Google account cannot reach Flow"* | The account has no Flow access — Flow needs an age-verified account (18 or older) in a supported country, and a Google AI or qualifying Workspace plan only for some features | **Stop. Do not retry, and do not call `gflow_auth_status` or suggest a re-login** — this is the one envelope where a retry is guaranteed futile, because the editor does not exist for this account. Relay the `remediation` and its link verbatim; only the human can fix it. Note `auth status` will separately claim the Flow sign-in was not completed, which is [the same sentence with a second cause](#61-first-question-what-state-is-this-accounts-flow-in) |
| exit-36-equivalent | The capability is not ported to the migrated host | See [CONFIGURATION § GFLOW_CLI_FLOW_HOST](CONFIGURATION.md#gflow_cli_flow_host) for exactly what is served there |
| *"Profile is missing its browser-strategy marker"* (409, `retryable: false`, from `gflow_auth_status`) | The profile's browser-strategy marker is gone — typically after a failed first login | `gflow auth login --browser chrome`. It is **not** a network problem, whatever an older build told you |
| `"Unexpected <Class> (<signature>); details were logged server-side. …"` (500) | A non-gflow exception; the text is masked on purpose | Read the server's structured log for `mcp.tool.unexpected_error` — the traceback is there, not in the envelope |

### 6.3 Getting evidence an agent can actually send

The envelope carries an `incident` object (`{id, capture_status}` only — never a path).
Resolve it on the machine running the server:

```
<GFLOW_CLI_HOME>/incidents/<YYYY-MM-DD>/<stamp>-<incident-id>-<rand>/
```

Layout and what triggers a capture are in
[DEBUGGING § Automatic incident bundles](DEBUGGING.md#automatic-incident-bundles).

**Judge the bundle before you trust it.** A bundle whose `ui.json` has all tag counts at
`0` and a blank white screenshot photographed an `about:blank` page, not your failure —
that was a real defect in gflow (fixed in v0.73.2), so a bundle with that signature from an
older build carries **no** information about what went wrong. It is not evidence that the
page was blank.

For a run you can reproduce, raise the log level on the server process
(`GFLOW_CLI_LOG_LEVEL=DEBUG`) and capture stderr — MCP writes every structured log line
there, never to the stdio pipe.

### 6.4 A job whose outcome is unknown

A `wait=false` job stopped after its submit may have finished in Flow and been charged. Call
`gflow_reconcile_task(task_id)` before generating again: it reads the job's Flow project once, for 0
credits and with no browser, and submits and downloads nothing. `outcome` is `completed`, `failed`,
`running` (call it again later), `unknown` (the listing proves nothing, and the job may still have been
charged) or `null` (nothing to settle); `charged`, `next_action` and `reason` explain it. A task that
`tasks/get` reports as `cancelled` stays `cancelled`, and its `statusMessage` then names the outcome.
The tool covers single image and video jobs, not movie, edit or extend jobs, and it is the twin of
[`gflow reconcile`](USAGE.md#gflow-reconcile).

#### Repeating a call safely: `idempotency_key`

A client that repeats a generation call after a lost reply starts a second, separately charged
generation. `gflow_generate_image` (both providers), `gflow_generate_video`,
`gflow_extend_video` and `gflow_edit_video` take an optional `idempotency_key` that prevents it
([#2238](https://github.com/ffroliva/gflow-cli/issues/2238)). Choose a new unique text, such as a
UUID, for each generation you intend, and send it again whenever you repeat that call.

| The earlier call with this key | What a repeat returns |
|---|---|
| finished | its recorded generation result plus `idempotent_replay: true`; nothing is submitted |
| failed, or its outcome is unknown | that recorded error, with its own `charged` and `next_action`, plus `idempotent_replay: true`. It is not retried: to try again, use a new key |
| still running | `wait=true` waits for it when this server runs it; otherwise `status: "pending"` with the same `task_id` |
| queued, and its server died before it started | the job runs now, once. Only repeating the call starts it: until then `tasks/get` answers `working`, however long you poll |
| had other arguments, another profile, or a local file with other content | `400` *Idempotency Key Reused*, `charged: no` |

- If the server that picked up such a queued job stops before the job starts, the job stays
  queued instead of being stored `failed`. Nothing was submitted: repeat the call with the same
  key, or clear the job with `tasks/cancel`.
- For images with `collection`, replay never repeats the move. The generation record does
  not store the move result. When `collection_move_error` says the outcome is unknown,
  check the collection before moving the image yourself.
- The guard reaches as far as the catalog: callers that share one `GFLOW_CLI_HOME`, in one server
  process or several. Flow itself has no such feature.
- A call refused before it was queued (a bad argument, a rate limit) records nothing, so its key
  stays usable.
- A gflow upgrade between the two calls can make the same arguments compare as different. The
  repeat is then refused, never submitted.
- The key is not stored; the `task_id` is derived from it. Anyone who knows the key can compute
  the task id, so do not use a guessable text on a shared server.
- `browser_visibility` and `wait` may differ between the calls.
- Without a key nothing changes. The CLI has no equivalent yet, and `gflow_movie_run` resumes by
  `run_id` instead.

### 6.5 Before filing

Include the verbatim `detail` string, the `retryable`/`status` pair, the two cohort
commands from §6.1, and `gflow --version`. **Redact** account identifiers, cookie and token
values, and signed media URLs before pasting anything into an issue. If you have an
incident bundle, `gflow_feedback` (or `gflow feedback`) drafts the issue from its
allow-listed manifest fields and returns `{status, title, body, url}`; it reads local files only,
sends no incident data and cannot file the issue, so hand the `url` to the user: it opens the
repository's Bug report form, prefilled, for review before submitting. Do not paste the bundle's other files:
its manifest and JSON journals hold no prompt or raw page text by design, but a screenshot
under `sensitive/` can show account and media data, so review it before attaching it.

Omni 1.2 uses `model="omni_1_2_flash"` (alias `omni-1.2-flash`), integer durations 3–15 (at most 10 with an `end_frame`: above that Flow drops the end frame and bills a start-only clip, so it is refused before queueing, [#1178](https://github.com/ffroliva/gflow-cli/issues/1178)) and optional 360p/720p. CLI, direct MCP and queued MCP preserve the explicit model and duration. Unavailable account durations fail before Send; no model fallback or rounding is performed.
