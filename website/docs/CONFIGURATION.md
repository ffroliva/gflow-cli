---
description: "Every gflow-cli setting: CLI flags, GFLOW_CLI_ environment variables and .env files, their precedence and defaults, and how gflow config reads and writes them."
---

# Configuration

`gflow-cli` is configured via three layers, with a strict precedence order:

```text
CLI flag (highest)  >  environment variable  >  .env file  >  built-in default (lowest)
```

Every setting validates at startup via [`pydantic-settings`](https://docs.pydantic.dev/latest/concepts/pydantic_settings/). Bad values fail loudly with the offending key + the rule it violated, never silently.

## Changing settings with `gflow config`

`gflow config` edits the two [`.env` files](#env-loading); see [USAGE § `gflow config`](USAGE.md#gflow-config-list-get-set-unset-path).

```bash
gflow config set GFLOW_CLI_MAX_CREDITS 50        # --local writes ./.env
gflow config set GFLOW_CLI_LLM_API_KEY           # secret: hidden prompt or --stdin
```

- Precedence is unchanged; `set` validates and warns when a higher source overrides the value. Each `.env` it writes is owner-only. `GFLOW_CLI_PROFILE` and `GFLOW_CLI_TELEMETRY` go through `gflow auth use` and `gflow telemetry`.
- `set` refuses *environment-only* keys: `GFLOW_CLI_PROJECT_NAME`, `GFLOW_CLI_AUTH_BROWSER`, `GFLOW_CLI_LOG_REQUEST_HEADERS`, `GFLOW_CLI_EXPERIMENTAL_TRANSPORTS`, and deprecated keys.
- `gflow doctor` flags an unknown `GFLOW_*` or `FLOW_CLI_*` key in a `.env` and a `GFLOW_CLI_HOME` line in `<home>/.env` (`env.unknown_keys`, exit `33`).

## Reference

Each variable in `.env.template` documented here.

### `GFLOW_CLI_HOME`

**What:** Root directory for Playwright persistent contexts (signed-in Google sessions).
**Default:** Per-OS user-data-dir via [`platformdirs`](https://github.com/platformdirs/platformdirs):
- Windows: `%LOCALAPPDATA%\ffroliva\gflow-cli` (e.g. `C:\Users\<you>\AppData\Local\ffroliva\gflow-cli`)
- macOS: `~/Library/Application Support/gflow-cli`
- Linux (XDG): `$XDG_DATA_HOME/gflow-cli` (typically `~/.local/share/gflow-cli`)

**Override examples:**
```bash
export GFLOW_CLI_HOME=/secure-volume/gflow-cli                       # POSIX
$env:GFLOW_CLI_HOME = "D:\gflow-cli"                                # PowerShell
```

See [AUTHENTICATION § Session storage](AUTHENTICATION.md#session-storage) for the full layout.
`$GFLOW_CLI_HOME` also holds `config.toml`, the SQLite catalog (`gflow.db`), and — if you
create it — a `tools/` directory of user-authored "My Tools" TOMLs
(`<GFLOW_CLI_HOME>/tools/*.toml`, auto-loaded; see [TOOLS.md § My Tools](TOOLS.md)).

#### Profile-directory permissions at browser launch

On Windows, when a generation run's browser launch fails with a Chrome
`ProcessSingleton` error carrying access-denied code 5, gflow reports
`ProfileAccessError`, a configuration error (exit code 11), rather than suggesting
contention. Ensure the process can write the complete persistent profile directory,
or use a profile inside a writable `GFLOW_CLI_HOME`. Relocating application-level
lease locks alone does not relocate Chrome's `ProcessSingleton`, cookies, or crash
reports.

This classification covers the generation client's launch only. `gflow auth login`,
auth verification, and the standalone and experimental transports still
surface Chrome's raw error for the same cause; look for `ProcessSingleton` plus
`(0x5)` in it. Launch failures without the access-denied code keep their existing
classification; this is not general cross-platform permission-error detection.

### `GFLOW_CLI_PROFILE`

**What:** Default profile name used when `--profile` isn't passed on the CLI.
**Default:** Resolved from `$GFLOW_CLI_HOME/config.toml` → auto-pick if exactly one profile → otherwise prompts the user to choose.
**CLI override:** `--profile <name>`

A profile maps to a directory `$GFLOW_CLI_HOME/profile_<name>/`. Profiles are isolated — different Google accounts, different cookies, different Flow project histories. See [AUTHENTICATION § Multiple accounts](AUTHENTICATION.md#multiple-accounts).

#### Default-profile resolution chain

1. CLI flag `--profile <name>` (highest)
2. Env var `GFLOW_CLI_PROFILE`
3. `$GFLOW_CLI_HOME/config.toml` → `default_profile = "..."` (set by `gflow auth use <name>`)
4. Auto: if exactly one `profile_*` dir exists, it's the de-facto default
5. Fail with the list of available profiles (lowest)

### `GFLOW_CLI_CDP_URL`

**What:** Loopback Chrome DevTools Protocol endpoint (`http`/`https`/`ws`/`wss` on `localhost`, `127.0.0.1`, or `::1`) used to attach to an already-running Chrome instance via Playwright `connect_over_cdp` instead of launching a new Chrome process.
**Default:** unset (gflow launches and manages its own persistent browser context under `$GFLOW_CLI_HOME/profile_<name>/`).
**CLI override:** `--cdp-url <url>`

Process-environment or `--cdp-url` only — values in `.env` files are ignored so an untrusted project directory cannot redirect `gflow` to a local debugging port, and non-loopback hosts or embedded URL credentials fail fast with `ConfigurationError`. While attached, `gflow` opens dedicated tabs via `context.new_page()`, skips on-disk `ProfileLease` acquisition and profile mutations, and closes only the tabs it created when finished (leaving the external Chrome process and sibling tabs running).

### `GFLOW_CLI_PROJECT`

**What:** Default Flow project id for generation runs that name no project
([#1039](https://github.com/ffroliva/gflow-cli/issues/1039)).
**Values:** a Flow project id (1-128 letters, digits or hyphens); anything else fails at startup (exit 11).
**Default:** unset, so every generation run without `--project` creates a new project.
**CLI override:** `--project <id>`, or `--project-name <title>` for a new project.

Set, `image t2i`/`i2i`, `video t2v`/`i2v`/`r2v`, `gflow run` and the MCP
`gflow_generate_image`/`gflow_generate_video` tools generate into it, and say so on stderr.

- `--project` (or a `gflow run` config's `"project"`) wins, and so does a `--project-name`
  typed on the command line (MCP `project_name`), which asks for a new named project.
  `GFLOW_CLI_PROJECT_NAME` does not: it names the pinned project.
- It is ignored where `--project` names the project that owns existing media
  (`video extend`, `upscale`) or is required (`scene`, `character`, `instructions`).
  `image batch` has no `--project` and still creates its own project; `image upload`
  takes `--project` and the pin like a generation command (#1200).
- A project belongs to one Google account. When the local catalog records the id only
  under other profiles, the run is refused before a browser starts (exit 2; MCP: a 400
  envelope). An id the catalog has never seen is used as given.

### `GFLOW_CLI_OUTPUT_DIR`

**What:** Root directory where downloaded assets land. Subfolders are created per kind/date.
**Default:** Per-OS Downloads dir + `/gflow-cli`:
- Windows: `%USERPROFILE%\Downloads\gflow-cli`
- macOS: `~/Downloads/gflow-cli`
- Linux (XDG): `$XDG_DOWNLOAD_DIR/gflow-cli` (falls back to `~/Downloads/gflow-cli`)

**CLI override:** command-specific output flags such as `--out` for image
commands and `--out-dir` for video commands.

**MCP boundary:** an MCP tool cannot direct a write outside this directory. A tool's
`output` / `out_dir` is resolved against it and refused when it resolves outside
([MCP.md](MCP.md), GHSA-hqfj-4jww-76f2), so set it to wherever an agent's files
should land.

If [`GFLOW_CLI_STORAGE_URI`](#gflow_cli_storage_uri) is set, generated asset
bytes are uploaded to the configured cloud bucket instead of this local output
root. `GFLOW_CLI_OUTPUT_DIR` still matters for local mode and for deriving the
default image/video key layout. See [EXTERNAL_STORAGE.md](EXTERNAL_STORAGE.md).

### `GFLOW_CLI_STORAGE_URI`

**What:** Optional cloud storage URI prefix for generated assets.
**Values:** `gs://bucket/prefix/` for Google Cloud Storage or
`s3://bucket/prefix/` for S3-compatible storage, including MinIO.
**Default:** unset, which means local filesystem output.
**Requires:** install the matching optional extra:

```bash
uv tool install "gflow-cli[gcs]"
uv tool install "gflow-cli[s3]"
```

When set, `gflow-cli` uploads generated assets to the cloud prefix instead of
saving local asset copies. It does not dual-write local + cloud copies. The
local SQLite catalog still records the operation and stores `storage_provider`
plus `cloud_uri` for each uploaded asset.

Examples:

```bash
# Choose one:
export GFLOW_CLI_STORAGE_URI=gs://my-gcs-bucket/gflow/
export GFLOW_CLI_STORAGE_URI=s3://my-s3-bucket/gflow/
export GFLOW_CLI_STORAGE_URI=s3://gflow-test/dev/   # local docker-compose stack (RustFS)
```

S3 and S3-compatible stores use the standard AWS SDK environment variables:

```bash
export AWS_ACCESS_KEY_ID=rustfsadmin
export AWS_SECRET_ACCESS_KEY=rustfsadmin
export AWS_ENDPOINT_URL=http://localhost:9000   # omit for real AWS
export AWS_DEFAULT_REGION=us-east-1
```

GCS uses Application Default Credentials, a service-account file through
`GOOGLE_APPLICATION_CREDENTIALS`, or `STORAGE_EMULATOR_HOST` for local emulator
runs.

Deep setup, verification, and security notes live in
[EXTERNAL_STORAGE.md](EXTERNAL_STORAGE.md).

### `GFLOW_CLI_EXIT_CODES`

Default: unset (the legacy exit codes). Set it to `2` to opt in to the stable exit-code core
([#1202](https://github.com/ffroliva/gflow-cli/issues/1202)): `4→40`, `5→41`, `6→42`, `7→43`,
`8→3`, `9→44`. Any other value keeps the legacy codes. It works from the environment or from
`.env`. The full table and the coming default switch are in [ERRORS.md](ERRORS.md).

### `GFLOW_CLI_MAX_CREDITS`

**What:** Default hard per-command credit cap for billed video generation.
**Default:** unset (no cap)
**CLI override:** `--max-credits N` on video generation, chain, extend, and `movie run`.
Use `--no-max-credits` on one CLI command to ignore this default.

When set, gflow compares the cap with Flow's own pre-submit credit quote. A missing or
over-limit quote refuses before submit with exit 45. Chain, extend, and movie commands
deduct earlier quoted spend from the same command budget. Images do not use this setting.
The MCP tool `gflow_movie_run` requires a cap: it uses this value when the call passes no
`max_credits`, and refuses the call when neither is set.

### `GFLOW_CLI_PROVIDER`

**What:** Backend to use for generations.
**Values:** `flow` (default — reverse-engineered, works with any Google account that has Flow access) | `official` (planned v0.5+ — Phase 5 official Veo SDK swap, will require a Gemini API key).
**Default:** `flow`
**CLI override:** none yet — set the env var to switch backends once `official` is wired.

### Prompt-tools LLM: `GFLOW_CLI_LLM_*`

The prompt tools (`--tool creative-director` / `reverse-engineer` / `storyboard`, see
[TOOLS.md](TOOLS.md) and [PROMPT_EXPANSION.md](PROMPT_EXPANSION.md)) talk to any endpoint
speaking the **OpenAI Chat Completions API** — OpenAI, OpenRouter, a corporate gateway, a
self-hosted proxy, a local Ollama/LM Studio, or Google's own compatibility endpoint.

> **Removed in v0.46.0:** `GFLOW_CLI_GEMINI_API_KEY` and `GFLOW_CLI_GEMINI_MODEL` are no
> longer read and are **not** forwarded. Set `GFLOW_CLI_LLM_API_KEY` instead — an existing
> Google `AIza…` key keeps working unchanged, because the default endpoint is Google's
> OpenAI-compatible surface. gflow prints a one-time warning if it sees the old variable.

#### `GFLOW_CLI_LLM_BASE_URL`

**What:** Base URL of an OpenAI-compatible endpoint. This is the on/off switch for the
prompt tools.
**Default:** `https://generativelanguage.googleapis.com/v1beta/openai` (Google)
**Validated:** `https` only — plus plain `http` for loopback (`127.0.0.1`, `localhost`,
`::1`), since a local gateway never puts your key on the wire. Credentials embedded in the
URL (`https://user:pass@host`) are rejected; pass the credential via
`GFLOW_CLI_LLM_API_KEY`. Redirects are never followed, because `urllib` would re-send your
`Authorization` header to whatever host a redirect names.

`gflow video transcribe` and `gflow video captions` also use this base URL, but require its
`/audio/transcriptions` route to return timed segments. The built-in Google Gemini endpoint
does not provide that route, so gflow refuses before extracting or sending audio while it is
the configured default. Set this value to OpenAI, Groq, or a local Whisper-compatible server;
the audio is sent only to that configured endpoint.

#### `GFLOW_CLI_LLM_API_KEY`

**What:** The credential gflow presents to that endpoint, as `Authorization: Bearer`.
**Default:** unset — and **optional**. When unset the header is omitted entirely, which is
what a keyless local gateway expects.
**Note:** this key is for the prompt-tools gateway; narration uses the separate
`GFLOW_CLI_GEMINI_TTS_API_KEY` when Gemini is selected.

#### `GFLOW_CLI_GEMINI_TTS_API_KEY`

**What:** Dedicated Google Gemini credential for `gflow voice tts --provider gemini`.
**Default:** unset. Gemini narration fails before sending a request when this key is absent.
**Security:** this key is separate from `GFLOW_CLI_LLM_API_KEY`; neither setting is used as a
fallback for the other. Narration text is sent to Google's Gemini TTS endpoint.

The default Edge provider is keyless and requires the optional `gflow-cli[tts]` extra. It uses
Microsoft's unofficial consumer Read Aloud endpoint, which has no SLA and may change. The
`edge-tts` optional dependency carries LGPL/GPL license terms; use Gemini if those terms or the
endpoint's availability are unsuitable.

#### `GFLOW_CLI_LLM_MODEL`

**What:** Model to request for prompt tools. Because gateways route on the model string, this
doubles as the provider selector (e.g. `openai/gpt-4o-mini`, `google/gemini-2.5-flash`).
**Default:** unset.
**Precedence:** a tool's TOML `config.model` pin > `GFLOW_CLI_LLM_MODEL` > the default
endpoint's own default > omitted, letting the gateway choose. The builtin tools pin
nothing on purpose: a hardcoded vendor model name is rejected by any gateway that does not
serve it. Note Google's compat endpoint has **no** server-side default and answers
`400 "model is not specified"`, so the default endpoint ships a matching default model.

#### `GFLOW_CLI_LLM_TIMEOUT` and `GFLOW_CLI_LLM_MAX_TOTAL_SECONDS`

**What:** Per-request timeout and total retry budget for prompt-tool LLM calls, in seconds.
**Defaults:** `20` and `60` seconds respectively. Both must be greater than zero.
**Per-tool override:** a tool definition may set `config.timeout` in seconds; this overrides
`GFLOW_CLI_LLM_TIMEOUT` for that tool. The total retry budget remains global.
Set either value with `gflow config set` or in a loaded `.env` file.

#### `GFLOW_CLI_TRANSCRIBE_MODEL`

**What:** Audio transcription model requested by `gflow video transcribe` and
`gflow video captions` (when `--srt` is omitted) on `{base_url}/audio/transcriptions`.
**Default:** `whisper-1`.
**Scope:** Used only by transcription; `GFLOW_CLI_LLM_MODEL` is never read for it.

#### When is the tool active?

Set **either** a key or a base URL and the tools run. Set neither and they are a
no-op: gflow logs an `INFO` notice, makes no network call, and generates from your original
prompt. Generation commands using `--tool` fall back with a stderr warning so the render can
continue, and its warning distinguishes an unconfigured LLM from a failed request.
`gflow tools run` returns `ConfigurationError` (exit 11) when no key or non-default endpoint is
configured, and `NetworkError` (exit 6) for network, HTTP or timeout failures because expansion
is its only job. The configuration error names `GFLOW_CLI_LLM_API_KEY` and
`GFLOW_CLI_LLM_BASE_URL` and can be resolved with `gflow config set`.
API errors (rate limit, network, a model the gateway does not serve) fall back after retries
bounded by `GFLOW_CLI_LLM_MAX_TOTAL_SECONDS`.

#### Examples

```bash
# Google (default endpoint) — an existing AIza… key, nothing else to set
export GFLOW_CLI_LLM_API_KEY="AIza..."

# OpenRouter, or any hosted OpenAI-compatible gateway
export GFLOW_CLI_LLM_BASE_URL="https://openrouter.ai/api/v1"
export GFLOW_CLI_LLM_API_KEY="sk-or-..."
export GFLOW_CLI_LLM_MODEL="google/gemini-2.5-flash"

# A local proxy in Docker — one entrypoint across many providers, keys held by
# the gateway. freellmapi (https://github.com/tashfeenahmed/freellmapi) is one
# such proxy; anything OpenAI-compatible works.
export GFLOW_CLI_LLM_BASE_URL="http://127.0.0.1:3001/v1"
export GFLOW_CLI_LLM_API_KEY="<the gateway's own unified key>"

# A keyless local runtime (Ollama) — no credential at all
export GFLOW_CLI_LLM_BASE_URL="http://127.0.0.1:11434/v1"
export GFLOW_CLI_LLM_MODEL="llama3"
```

Verify without spending generation credits:

```bash
gflow tools run creative-director "cat in space" --json   # check "was_expanded": true
```

#### Gotchas

- **Use `127.0.0.1`, not `localhost`.** Gateways commonly bind IPv4 only, and Windows'
  dual-stack resolver tries `::1` first, which stalls until it times out.
- **Include the version path.** Most gateways serve `/v1`; gflow appends
  `/chat/completions` to whatever you give it.
- **`HTTP_PROXY` / `HTTPS_PROXY` / `NO_PROXY` apply implicitly.** Python's `urllib` honours
  them, and on Windows it also picks up the system proxy configured in Settings even with
  no env var set. If a corporate proxy is configured, add your local gateway to `NO_PROXY`
  or its traffic will be routed through the proxy and fail non-obviously.

### `GFLOW_CLI_DAEMON_TOKEN` (alias: `GFLOW_DAEMON_TOKEN`)

**What:** API token for `gflow serve`. When set, **every** HTTP request to the daemon must carry `Authorization: Bearer <token>` — missing, wrong, or non-`Bearer` credentials are answered `401` with a `WWW-Authenticate: Bearer` header, on both `--transport http` (`/mcp`) and the deprecated `--transport sse` (`/sse` and `/messages/`). It is also required *before* `gflow serve` will bind to a non-localhost address (`--host` other than `127.0.0.1`); without it, non-local binds abort with exit 11.
**Default:** unset — a loopback bind then serves unauthenticated requests (the local single-user posture), and startup logs `mcp.server.auth_disabled` saying so.
**Security:** stored as a Pydantic `SecretStr` (since v0.55.0), so a `repr()`/`str()`/`model_dump_json()` of the settings object masks it by construction — on top of the existing logging-boundary redaction. Treat it like any credential: set it via `.env`/environment, never commit it.

### `GFLOW_MCP_NO_SPEND`

**What:** Registration-time gating of the credit-spending MCP tools (#496). When set, `gflow mcp run` and `gflow serve` never register `gflow_generate_image`, `gflow_generate_video`, `gflow_upscale_video`, `gflow_extend_video`, `gflow_edit_video`, `gflow_movie_run` and `gflow_generate_audio`, so a connected agent cannot even see them in `tools/list`. `gflow_upscale_image` remains available for `2k`. Requesting `4k` returns a configuration error before profile lookup (`charged: no`, `next_action: fix_input`).
**Default:** unset (every credit-spending tool registered).
**Accepted:** the value is lower-cased and stripped before comparison, so the falsy set `0`/`false`/`off`/`no`/`n`/`f`/empty is matched **case-insensitively** — `FALSE`, `Off` and `NO` all leave no-spend **disabled**, exactly like their lowercase forms. Any other value enables it. The falsy vocabulary deliberately matches Click's, so a value cannot mean "off" to the `--no-spend` flag and "on" to the server-side policy.
**⚠️ Fails toward spending:** an unrecognised *falsy-looking* value is not a safety net — if you want the guarantee, set `GFLOW_MCP_NO_SPEND=1` (or pass `--no-spend`) and confirm the seven credit-spending tools are absent from `tools/list`.
**Equivalent flag:** `gflow mcp run --no-spend` (and `gflow serve --no-spend`), which sets this variable for you. The variable is the route that covers a server you did not start yourself — e.g. one launched from an MCP client config.
**Where:** the process environment or a `.env` file, like every setting (#1700). A variable set in the environment wins over `.env`, even when it is empty. An MCP client starts the server from a working directory it chooses, so for such a server put the line in `$GFLOW_CLI_HOME/.env`, which is read from any directory. A `.env` in the working directory still wins over it: one that sets `GFLOW_MCP_NO_SPEND=0` (or empty) turns no-spend off. The server prints `[gflow] no-spend mode: generate tools not registered` to stderr at startup whenever the mode is on, so its absence is the signal. See [MCP § Option A2](MCP.md#option-a2-read-only-server).
**Note:** this is the one variable that does not carry the `GFLOW_CLI_` prefix — it is scoped to the MCP server, not the CLI.

Every credit-spending tool listed above is gated, not just video: image generation is only *empirically* free ("~0 credits observed"), and no-spend is meant to be a hard guarantee.

### `GFLOW_CLI_AUTH_LOGIN_TIMEOUT`

**What:** Maximum time (seconds) that `gflow auth login` waits for the user to complete the Google sign-in flow in the browser.
**Default:** `600` (10 minutes)
**Range:** 1–86400
**Exit code on expiry:** 12 (`AuthLoginTimeoutError`)
**Note:** Useful for CI/CD or agent pipelines where a hung login should surface as a definite failure rather than blocking indefinitely. Set to a large value (e.g. `3600`) for interactive sessions over slow connections.

```bash
GFLOW_CLI_AUTH_LOGIN_TIMEOUT=120 gflow auth login   # abort after 2 minutes
```

### `GFLOW_CLI_JITTER_RANGE`

**What:** Anti-bot pause between prompt submissions in multi-prompt image runs (`gflow image batch`, `gflow image t2i --prompts-file` / `--stdin` / multiple positional prompts, and `gflow run` image batches). Spaces out the *submission clicks* only — generations still run in parallel inside Flow.
**Values:** `MIN-MAX` seconds (e.g. `10-30`), a single number `N` (uniform `0`–`N`, mirrors `video chain --jitter`), or `0` to disable.
**Default:** `0.5-1.5` — deliberately small so runs don't waste wall-clock. **Widen (e.g. `10-30`) when runs start hitting WAF 403s**, then dial back once the score decays.
**CLI override:** `--jitter` on `image t2i` and `image batch` (flag beats env).
**Why:** Flow's WAF reacts to cumulative submission cadence — see [DEBUGGING § WAF cadence](DEBUGGING.md#waf-cadence).
**Not the only pacing:** this is the pause *between prompt submissions*. Separately, every individual interaction (clicks, panel waits, typing) is randomised by ±25% around its base delay to break deterministic automation timing — that one is always on and not configurable. Both, plus everything else that affects account risk, are explained in [ACCOUNT_SAFETY.md](ACCOUNT_SAFETY.md).

### `GFLOW_CLI_LOG_LEVEL`

**What:** Logging verbosity. Logs go to stderr; stdout carries only the command's output.
**Values:** `DEBUG` | `INFO` | `WARNING` | `ERROR`
**Default:** `WARNING` — a command prints its result plus any warnings and errors. Set `INFO`
to see progress events (engine, cookies, locale, page setup), for example on a long-running
`gflow mcp run` / `gflow serve`.
**CLI override:** `-v` / `--verbose` flag flips to `DEBUG`.
Until the #1041 fix this setting was ignored and every command logged at `INFO` ([#1041](https://github.com/ffroliva/gflow-cli/issues/1041)).

### `GFLOW_CLI_LOG_FORMAT`

**What:** Output format for log lines.
**Values:**
- `auto` (default) — text when stderr is a terminal, JSON when stderr is piped/redirected
- `text` — always pretty (Rich-styled, colours)
- `json` — always machine-readable (one JSON object per line)

### `GFLOW_CLI_CONCURRENCY`

**What:** Per-worker Playwright Page-pool size. `FlowApiClient.__aenter__` opens N Pages inside one shared persistent BrowserContext; operations check out a Page via an `asyncio.Queue` (FIFO, bounded by `maxsize=N`). No current CLI command fans out multiple generations concurrently through this pool — `gflow image batch` processes prompts sequentially, and the manifest-driven video runner that used to fan out via `asyncio.gather` was removed as nonfunctional — so raising this above `1` has no effect until a concurrent caller exists.
**Values:** `1`–`16`
**Default:** `1` (no fan-out)
**Recommended starting point:** `1` until a concurrent caller lands. Each additional Page would cost ~30–60 MiB of memory on Chromium headless; don't exceed `8` without measuring resident-set size. Cookies and storage state are shared at Context level, so every Page would inherit the signed-in profile for free.
**Shipped in:** v0.4.0a2.

### `GFLOW_CLI_UPDATE_CHECK`

**What:** Once-a-day best-effort PyPI check that shows an update banner on stderr when a newer gflow-cli exists — a bordered panel with the new version, `gflow update`, and the release-notes link when stderr is a terminal; one plain yellow line when piped. The notice is always served from a local cache (`<GFLOW_CLI_HOME>/update_check.json`); a stale cache refreshes on a background daemon thread whose result feeds the *next* invocation — the check never blocks or fails a command, and a failed poll still counts toward the once-a-day cap. `gflow update` / `gflow update --check` refresh the same cache synchronously, and suppress the banner so it never contradicts the live install result.
**Values:** `1` (default) | `0` to disable
**Skipped automatically:** in CI (`CI` set to anything but `0` / `false`) and for editable/local-source installs (PEP 610 `direct_url.json` detection) — "upgrade" advice is wrong there.
**Upgrading:** [`gflow update`](USAGE.md#gflow-update) runs the installer that put gflow-cli here (`uv tool` / `pipx` / the venv's own `pip`).
**Shipped in:** #479 (notice); `gflow update` + banner in #668.

### `GFLOW_CLI_TELEMETRY` and `DO_NOT_TRACK`

**What:** Kill switches for local weekly usage counters and their uploads (#1164). Counters include command and flag names, exit codes and coarse duration buckets in `<GFLOW_CLI_HOME>/telemetry.db`; reports are uploaded weekly only after the interactive notice. No prompts, paths, account data or install identifiers are recorded.
**Values:** `GFLOW_CLI_TELEMETRY` counts only when unset or one of `1` / `true` / `on` (case-insensitive); any other value, including a typo, turns it off. `DO_NOT_TRACK` turns it off when set to anything except empty, `0` or `false`.
**Where honoured:** the process environment, `<GFLOW_CLI_HOME>/.env` and the working-directory `.env`. Any one of them stops counting and uploads; none can turn telemetry back on. See [the usage data notice](TELEMETRY.md).
**Never fails a command:** an invalid value is not a configuration error (it does not exit 11).

### `GFLOW_CLI_LEASE_WAIT_SECONDS`

**What:** How long a command waits for another gflow process to release the profile lease before giving up with `ProfileLockedError` (exit 11). The default `0` keeps the historical fail-fast behavior. With a positive value, the waiter polls the kernel lock (0.5 s cadence) and simply takes over when the current holder — a CLI command or a `gflow serve` daemon task, both of which release at their natural end — finishes. Holders are never interrupted or asked to release early.
**Values:** `0`–`3600` seconds (fractions allowed)
**Default:** `0` (fail fast) for CLI commands; `180` under `gflow mcp run` / `gflow serve`, where no human is there to retry — unless you set it yourself, in the environment or a `.env` file.
**Note:** Same-process contention always fails fast regardless of this setting — the holder is the same process, so waiting would deadlock. See [KNOWN_ISSUES § Same profile can't be used in parallel](KNOWN_ISSUES.md#same-profile-cant-be-used-in-parallel).
**Shipped in:** #478; MCP default #864.

### `GFLOW_CLI_DB_PATH`

**What:** Override the path to the local SQLite operations database.
**Default:** `<GFLOW_CLI_HOME>/gflow.db` (an empty value, `GFLOW_CLI_DB_PATH=`, means unset and uses this default, never the working directory; the same rule applies to `GFLOW_CLI_HOME`, `GFLOW_CLI_OUTPUT_DIR`, and `GFLOW_CLI_HAR_PATH`).
**Override examples:**
```bash
export GFLOW_CLI_DB_PATH=/secure-volume/gflow.db       # POSIX
$env:GFLOW_CLI_DB_PATH = "D:\gflow-data\gflow.db"     # PowerShell
```

Use this when you want the DB on a different volume, outside `GFLOW_CLI_HOME`, or when running multiple isolated environments that share the same home dir.

gflow restricts the database file to your user, so do not share one database between accounts; an existing directory keeps its permissions. FAT/exFAT volumes and some network shares cannot store file permissions. See [SECURITY.md](SECURITY.md#database-file-permissions).

### `GFLOW_CLI_HISTORY_PROMPTS`

**What:** Controls how prompt text and failure details are persisted in the local database.
**Values:**
- `store` (default) — the full prompt text is saved to the database alongside the operation record.
- `redacted` — stores SHA-256 hashes of prompts and persisted free-text failure details in operation history (Flow `PUBLIC_ERROR_*` codes stay readable). See [DATA_LAYER.md](DATA_LAYER.md).

**Default:** `store`

**Tool provenance:** when a prompt tool (e.g. `creative-director`) rewrites a prompt, `store`
mode also records the submitted `expanded_prompt` and a full `metadata_json.tool` descriptor;
`redacted` withholds the expanded prompt and reduces the descriptor to
`{name, version, params_hash, config_hash}`. See [PROMPT_EXPANSION.md](PROMPT_EXPANSION.md).

**Reference-resolution trade-off (v0.58.0, #529):** `redacted` also withholds the
catalog `display_name` Flow assigns to generated images (the caption can closely
paraphrase the prompt). Since UUID `--ref`/frame references resolve through that
name in the media picker, redacted-mode catalog rows skip the picker-selection
path and fall back to the integrity-verified local-file upload — or a typed
failure when no verified file exists. This is deliberate: the privacy boundary
outranks picker convenience.

**Character names (#1661):** `redacted` keeps the `entity_ids` of the characters a
generation attached and drops their `entity_names`, since a name can come straight from
the prompt (`@Name`). If the catalog is unavailable, an image mention falls back to its name alone.
Flow receives that name for the picker, but redacted history has neither a name nor an id for that character.

```bash
GFLOW_CLI_HISTORY_PROMPTS=redacted gflow image t2i "confidential brief"
```

### `GFLOW_CLI_BROWSER_VISIBILITY`

**What:** Whether the browser gflow launches for a Flow command is headless or headed (visible).
`auth login` is always headed.
**Values:** `auto` | `headless` | `headed`
**Default:** `auto`. A request the direct transport can send (a measured shape) launches Chrome
**headless**, and that browser only mints the reCAPTCHA token; a surface that still needs Flow's
UI launches **headed**, except the surfaces that launch headless (`video extend` on flow.google.com,
the page fallback of `media trash` / `media restore`, the video download-menu upscales of a clip the direct route does not cover (720p, 270p, and 4K, whose headless run is unmeasured), and image-to-image from one local `--ref`
file in an existing project on an otherwise direct request, a credit-capped text-to-video of an
explicit measured key, reference-to-video from one local image, and a `movie run` with no
characters and no instruction cards), which launch headless. A run that holds any UI item launches headed for the whole run. A
refusal Flow did not charge is retried once from a new headless browser process. The
per-command list is [BROWSER_MODES](BROWSER_MODES.md).
**Per command:** `--browser-visibility auto|headless|headed` on the generation commands, and
`browser_visibility` on the MCP generation tools, override this setting for one run.

| Value | Measured shapes (direct HTTP) | Flow UI surfaces |
|---|---|---|
| `auto` | headless | headed, except the surfaces that launch headless ([BROWSER_MODES](BROWSER_MODES.md)) |
| `headed` | headed | headed |
| `headless` | headless | headless: unsupported in v0.108.0, see [#1554](https://github.com/ffroliva/gflow-cli/issues/1554) |

**Kill switch:** `GFLOW_CLI_TRANSPORT=ui_automation` (environment or `.env`) sends every request
through Flow's UI, headed under `auto`, as before v0.108.0.

```bash
GFLOW_CLI_BROWSER_VISIBILITY=headed gflow image t2i "watch it run"
```

### `GFLOW_CLI_HEADLESS`

**Deprecated:** an alias for [`GFLOW_CLI_BROWSER_VISIBILITY`](#gflow_cli_browser_visibility),
read only when that setting is unset; `gflow doctor` flags it.
**Values:** `true` | `false`
**Default:** unset, which leaves `GFLOW_CLI_BROWSER_VISIBILITY` at `auto`.
**Mapping:** `GFLOW_CLI_HEADLESS=true` is `headless`; `GFLOW_CLI_HEADLESS=false` is **`auto`**
(the default), because `false` was the value earlier `.env.template` files shipped. To show a
window for every Flow command, set `GFLOW_CLI_BROWSER_VISIBILITY=headed`.

### `GFLOW_CLI_BROWSER_WINDOW_POSITION`

**What:** Where on screen the headed generation browser opens, as `X,Y` in pixels.
**Values:** `X,Y` (integers, may be negative) | empty
**Default:** `-30000,-30000`: off-screen. A command that drives Flow's UI opens a **headed**
Chrome (see [`GFLOW_CLI_BROWSER_VISIBILITY`](#gflow_cli_browser_visibility)), and without this
setting that window opens over whatever you are working on during the run. Off-screen it is
still fully headed, so Flow and reCAPTCHA see exactly the same browser. A headless launch has no
window, so this setting does not apply to it.

| Set it to | Result |
|---|---|
| unset | off-screen (default) |
| `0,0`, `1920,0`, … | the window opens there: watch a run, or park it on a second monitor |
| empty (`GFLOW_CLI_BROWSER_WINDOW_POSITION=`) | Chrome's own placement, the behaviour before this setting existed |

**Login is not affected.** `gflow auth login` always opens at `0,0`, whatever this is set
to and whatever position the profile saved from an earlier off-screen run.

**Chrome's offer to translate is turned off in the generation profile.** That offer is
a separate bubble window, and with the main window off-screen Windows draws it at `0,0`
over the desktop, on any machine whose Chrome language differs from the page (for
example a Chinese Windows reading Flow in English, #1695). Before each generation launch
gflow sets the profile's `translate.enabled` preference to `false`; the
`--disable-features=Translate` switch does not stop the bubble on Chrome 158. The setting
stays in the profile, so `gflow auth login` on that profile does not offer translation
either. Measurement script: `scripts/dev/spike_translate_bubble.py`.

**When to bring it back on-screen:** to watch a run, debug a step, or record a demo.

**Not for a screen that needs a person.** If a run stops on an account chooser, a Google
consent or verification screen, the error tells you to run
`gflow auth login --profile <name>`. Do that: the login window always opens where you
can see it, and it waits for you. A generation run does not: after clicking the
chooser row it gives up within 30 seconds, so clearing a screen in a visible
generation window is a race. (Flow's one-time *rights to use this image* confirmation
has its own remedy: see [KNOWN_ISSUES](KNOWN_ISSUES.md).)

**What it does not do:** it does not stop Chrome **taking keyboard focus** when it
launches: the `--no-focus-on-init` switch we tried made no measurable difference. If you are typing when a run starts, the
first keystrokes can land in the (invisible) browser. Login (`gflow auth login`) is
unaffected and always opens where you can see it.

**Measured (Windows 11, 2026-09-30):** off-screen and visible runs behaved the same.

| | off-screen | visible |
|---|---|---|
| `gflow image t2i` | image saved, 34 s | image saved, 33 s |
| `gflow video t2v` (`veo-lite`) | video saved, 53 s, no poll stalls | video saved, 65 s, no poll stalls |
| page `visibilityState` | `visible` | `visible` |
| animation frames / 100 ms timer ticks in 5 s | 300 / 50 | 295 / 50 |

Chrome does not throttle an off-screen window: the page still counts as visible.
On Windows, `-30000,-30000` landed at `-21845,-21845` (a clamp) on every launch measured
in September 2026, and at `-30000,-30000` unclamped from 2026-10-25. Either way it is past
any monitor. A visible position such as `100,100` opened
exactly there on 8 of 10 launches. In the other two the window was found elsewhere, and
once it was seen moving mid-run: a visible window can be moved like any other once it
is open. Not yet measured on macOS or
Linux, or for runs whose polling lasts longer than about five minutes.
Measurement script: `scripts/dev/spike_offscreen_window.py`.

**Malformed values** (`100`, `1,2,3`, `a,b`) fail at startup with a validation error.

### `GFLOW_CLI_BROWSER_PROXY`

**What:** A proxy for every browser gflow launches: generation (CLI and MCP),
`gflow auth login`, `auth renew` and the session check behind `auth status`
([#1036](https://github.com/ffroliva/gflow-cli/issues/1036)).
**Values:** `http://host:port` | `https://host:port` | `socks5://host:port`; the port is
required, and credentials (`user:pass@`) are refused, see below
**Default:** unset. The browser then connects as it always has: on Windows that means
through the system proxy (Settings → Network → Proxy), if one is on.

Use it when Google is reachable only through a proxy, for example a local Clash or
v2ray client on `http://127.0.0.1:7897` with its *System Proxy* switch off.

**Two proxies, one exit.** gflow's own HTTP calls (httpx, the LLM client) follow
`HTTPS_PROXY` (the direct credits read is skipped instead while any proxy is set, see
[`GFLOW_CLI_WIRE_READS`](#gflow_cli_wire_reads)); the browser follows this setting and ignores `HTTPS_PROXY` (Chromium reads
proxy env vars only on Linux). gflow never copies one into the other. Point both at the
same proxy so Google sees one IP per session, and sign in through it. See
[ACCOUNT_SAFETY](ACCOUNT_SAFETY.md#what-it-deliberately-does-not-do).

| Situation | What happens |
|---|---|
| unset | no change from earlier versions |
| set | every browser launch routes through it; `gflow doctor` shows it |
| credentials (`user:pass@`), a missing host or port, a path or an unknown scheme | refused at startup, exit 11, naming the setting and never repeating the value |
| the proxy is down or refuses the tunnel | a generation run stops at its first page load, exit 11, with a hint naming this setting. `auth status` and `auth renew` report an unverified session instead (the usual "check your connection" wording), so check the proxy first |

**Why no credentials.** Through a proxy that asks for a password, the Flow page never
finishes loading: measured 2026-10-22 on Playwright 1.61 with bundled Chromium and
Chrome alike, the labs → flow.google.com navigation timed out at 45 s, while the same
proxy without a password loaded it in about a second (and plain sites loaded either way).
Run your proxy client locally and let it hold the upstream credentials; that is how
Clash and v2ray work by default. `tests/e2e/test_browser_proxy_e2e.py` re-measures this,
so the restriction can be lifted once Playwright handles it.

**Long-running servers** (`gflow mcp run`, `gflow serve`) read it once at start; restart
them after changing it. For MCP, set it in `$GFLOW_CLI_HOME/.env` or the client's `env`
block, since a client does not load a `.env` from your shell's directory
([MCP setup](MCP.md#4-setup-instructions)).

**Not supported:** a bypass list (Chromium already sends loopback addresses direct),
per-command `--proxy` flags (the setting covers one-off runs:
`GFLOW_CLI_BROWSER_PROXY=... gflow ...`), and the opt-in experimental transports.

### `GFLOW_CLI_BROWSER_ENGINE`

**What:** Selects the browser-automation engine backing the Playwright API.
**Values:** `playwright` | `patchright`
**Default:** `playwright`
**What `patchright` is:** an opt-in, drop-in patched Playwright (Chromium) that runs page evaluations in an isolated execution context to avoid the `Runtime.enable` CDP leak, for stronger reCAPTCHA-Enterprise evasion on the headed UI path. It is not needed for the headless mint of the direct shapes, which the default `playwright` engine serves ([BROWSER_MODES](BROWSER_MODES.md)).
**Install:** `pip install 'gflow-cli[patchright]'` (or `pip install patchright==1.64.4`). Selecting `patchright` without it installed fails fast with exit code 24 and a pip remediation hint. When using system Chrome (the gflow default, `channel=chrome`) you do **not** need `patchright install chromium`.
**Version:** use patchright `1.64.4` (the extra's pin). patchright `1.61.2` resolves `locator.last` to nothing, which makes every flow.google.com generation fail with exit 23 "0 option groups rendered" (#1319). Use gflow 0.101.2 or later with it: on 0.101.1, patchright 1.64.4 waits out the 30 s close timeout on every run and then force-closes the profile (#1324). From the release after 0.101.2, `gflow update` keeps installed extras and moves their pins (#1322). The update runs the installed version's code, so leaving 0.101.2 or earlier still needs one manual re-install: `pip install -U 'gflow-cli[patchright]'`, then check `pip show patchright`.
**Reverting:** unset the variable (or set `playwright`) — the default path is byte-identical to a build without this feature, with no profile migration.
**Security note:** the `patchright` extra ships a *patched Chromium driver* that handles your live Google session cookies; it is exact-pinned and treated as a security-review-required dependency. See [SECURITY.md § Dependencies](SECURITY.md).

### `GFLOW_CLI_UI_MODE`

**What:** Which Flow UI arm to use for generation. Flow serves a **classic** composer (hard crop/aspect controls) or an **agentic** chat cohort, server-assigned and flapping per page load ([#299](https://github.com/ffroliva/gflow-cli/issues/299)).
**Values:**
- `auto` (default) — no arm was asked for, so gflow **requires `classic`** ([#595](https://github.com/ffroliva/gflow-cli/issues/595)): classic is the arm that can satisfy a generation request, and it is recovered first, so this only aborts when the arm is genuinely pinned. Before v0.62.0 `auto` bound whatever rendered, which put an account in Flow's agentic cohort on a driver that cannot produce an image — failing mid-run as `image_mode_tab` selector drift or a `WireFormatError` about video bytes. Agentic is still reachable, but only by name (`--ui-mode agentic`) or by need (`-i`).
- `classic` — require the classic composer (hard aspect controls). gflow switches to it, re-probes to verify, and if the arm is still agentic **aborts before submitting** with `UiModeUnavailableError` (**exit 28**) — no credits spent.
- `agentic` — require the agentic chat surface (needed for `-i` agent instructions). gflow switches to it, verifies, and aborts (exit 28) if it can't be reached.
**Default:** `auto`
**How it works:** before each generation, gflow determines the required arm, clicks the classic↔agentic toggle as a **prerequisite**, **verifies** with a DOM re-probe, then binds — or fails fast. The required arm is also **inferred**: `-i` instructions are agentic-only, so they force `agentic` automatically (and `--ui-mode classic` + `-i` is a hard conflict, not a silent drop).
**Why `classic`:** the agentic cohort treats aspect ratio as a soft prompt hint (portrait 9:16 can come back landscape). `classic` enforces it or fails fast instead of silently degrading.
**Retry note:** the cohort flaps per load, so an exit-28 abort is **retryable** — a re-run often lands the wanted arm. A server experiment can pin the arm, in which case it's unreachable from the client (the abort still saves the credits).
**Video commands:** `gflow video t2v`/`i2v` joined the policy in [#299](https://github.com/ffroliva/gflow-cli/issues/299) PR-A. The video pipeline only has a classic driver, so `auto` ≡ `classic` there: both verify the classic editor pre-submit and abort with exit 28 if it is unreachable. An env-sourced `agentic` **degrades to classic with a logged warning** (so a value set for image workflows can't hard-fail your video runs); only an explicit agentic *request* errors — the `--ui-mode agentic` flag immediately at the CLI edge (exit 2), or the MCP `ui_mode="agentic"` param with a 400 envelope — because no agentic video driver exists yet. `video r2v` and `video chain` have no flag and follow the env-only path. This policy is the labs and classic-migrated one: an account whose `flow.google.com` project is served an **agent-only** composer ([#799](https://github.com/ffroliva/gflow-cli/issues/799)) is routed to its driver before it, so supported `image t2i` / `video t2v` requests run there whatever this is set to.
**Supersedes:** `GFLOW_CLI_PREFER_CLASSIC` and `GFLOW_CLI_FORCE_AGENT_UI` (below).

### `GFLOW_CLI_FLOW_HOST`

**What:** Which Flow frontend gflow drives. Google has moved Flow from `labs.google/fx/tools/flow` onto `flow.google.com` ([#639](https://github.com/ffroliva/gflow-cli/issues/639)) — measured 2026-09-14, the old labs URL answers **HTTP 308 Permanent Redirect** on every account we tested. The two are the same product (the new frontend's own root element is `aisandbox-root`) on different widget toolkits and different wire protocols, so each has its own driver. Which host you are served does **not** tell you which capabilities work — see [the survey](https://github.com/ffroliva/gflow-cli/blob/develop/docs/superpowers/spikes/2026-09-14-two-domain-protocol-survey.md).
**Values:**
- `auto` (default) — **`flow.google.com` is the default host for every video request it can serve today** (`video t2v`, `video i2v` from local files or same-`--project` catalogued image UUIDs (#1542), and local-file `video r2v`; with no `--project` and no `GFLOW_CLI_PROJECT`, one is created first, #864). Image requests use the migrated composer for `image t2i` and local-file `image i2i` where `flow.google.com` is what Flow serves, and stay on labs where labs is. A request the new host cannot serve keeps the labs driver where labs is what Flow serves; where flow.google.com is, there is no labs fallback and unsupported forms exit 36/11 before submit.
- `flow.google.com` — force the migrated composer for everything, including what it cannot serve yet (those requests then exit 36/11 instead of falling back).
- `labs.google` — never use the migrated composer; where Flow serves `flow.google.com`, requests fail with exit 36 (kill switch).
**Default:** `auto`
**Scope today:** the migrated composer covers `gflow video t2v`, `video i2v` (local start/end frames and captioned image UUIDs the catalog records in the same `--project`, #1542), local-file `video r2v`, `gflow image t2i`, and `gflow image i2i` (local files or same-`--project` catalogued UUIDs, #995). Images support Nano Banana 2.1 (`nano2`, #958) / 2 Lite / Pro / 3 (`nano3`, #1922), all five aspect ratios (16:9, 4:3, 1:1, 3:4, 9:16 — `3:4` was added to that host's radiogroup by 2026-09-17, #864) and count 1–4; the page owns the `ogiZ0b` reCAPTCHA + submit and the response already contains completed signed image URLs. Start+end frames (`--initial-frame` + `--end-frame`) are ported for local files, in-project image UUIDs, and mixed pairs (#639, #1542). Image prompts may tag a character with `@Name` (or `--reference-entity` paired with `--reference-entity-name`; an id alone exits 36), attached through the composer's `@` picker (#723). `video extend` is ported for a single segment from a clip (one PROMPT; `-n` > 1, `--scene`/`--resume-from`, `--seed` and an `--aspect` other than the source's exit 36, and `--out-file` saves the clip Flow returns, #882; with the Omni key, measured 2026-11-08, Flow grows the source clip in place by ~4s, so that is the whole extended clip, #1184). Cross-project or un-captioned UUID frames/references (except image references sent by id: [DIRECT_TRANSPORT](https://github.com/ffroliva/gflow-cli/blob/develop/docs/DIRECT_TRANSPORT.md)), `@Name` video frames, r2v media UUIDs or media mentions, character entities on text-to-video and image-to-video, Agent instructions, Imagen 4, scenes, instructions and tools are not ported yet and fail before submit where Flow serves flow.google.com. MCP uses the same image service and queue payload, and inherits this setting from the server/daemon environment rather than per call. Local-file `video r2v` takes a character with `--reference-entity` paired with `--reference-entity-name` (#723); an id alone exits 36. `gflow character create --image` (and MCP `gflow_character_create`) builds a character from local files on this host (#639); `--face-prompt` generation is not ported to it. See [USAGE § `gflow character create`](USAGE.md#gflow-character-create).

### `GFLOW_CLI_WIRE_READS`

**What:** Whether `gflow credits user`, `gflow credits list` and the MCP `gflow_get_credits` tool first read the balance **directly** from flow.google.com, with no browser ([#1229](https://github.com/ffroliva/gflow-cli/issues/1229)). `gflow media trash` and `gflow media restore` (and the MCP `gflow_media_trash` / `gflow_media_restore` tools) honour the same setting: with it off they send the request from a flow.google.com page in the browser instead. `gflow data sync --names` reads titles and captions only this way on its flow.google.com route (an explicit or observed flow.google.com host): with the setting off it refuses (exit 11) and changes nothing (#1799, #1815). The direct read takes the profile's saved cookies from its own cookie file, loads the app page once and asks for the balance once. If it fails (Flow does not accept the cookies, Chrome is open on the profile and holds the cookie file, a network error, an unexpected reply), gflow reads the balance in the profile's browser instead, as before. One exception: when Flow throttles the account (HTTP 429 or 503), the command reports that error (exit code as for any rate limit or network failure) rather than loading the page, because the page would send the same requests to the throttled account; further reads of that profile report it again, sending nothing, until the `Retry-After` window has passed (capped at 60 s; 60 s when Flow names none).
**Values:** `1` / `true` — try the direct read first. `0` / `false` — use the browser (the title sync refuses instead).
**Default:** `true` on Windows and Linux; `false` on macOS, where reading Chrome's cookies can raise a Keychain prompt.
**Safety:** the direct read never writes to the profile's cookies, ignores any cookie Flow sends back, and follows no redirect. A profile Flow answers "signed out" (or HTTP 401) is suppressed for 5 minutes (300 s) in that process (a browser read succeeding does not change the saved cookies), or lifted earlier by a Flow-authenticated `--refresh` renewal (including `labs_stale` / `labs_unverified` for non-`/about` accounts) or, in a running MCP server, when `gflow_auth_status` reaches Flow and is accepted (`gflow doctor` runs in its own process, so it cannot lift the mark); other profiles are unaffected.
**Risk:** the direct read sends the profile's saved Google session from gflow's own HTTP client, outside Chrome; see [KNOWN_ISSUES](KNOWN_ISSUES.md#the-direct-credits-read-uses-the-profiles-saved-google-session-outside-chrome).
**Proxy:** while any proxy is configured — `GFLOW_CLI_BROWSER_PROXY`, an `HTTPS_PROXY`/`ALL_PROXY`-style environment variable, or the operating system's proxy setting — the direct read is skipped (reason `proxy_configured`) and the browser reads the balance, so the profile's cookies never leave by a different route than its browser's. The direct read never takes a proxy from the environment.
**Health:** `gflow doctor` (check `auth.wire_read`, the default profile) and the MCP `gflow_auth_status` tool (its `wire` field) report whether the direct read works: `status=accepted` with Flow's build label, or the reason it falls back (`signed_out_shell`, `store_unreadable`, `disabled`, `proxy_configured`, `throttled`, …). Each sends one GET and one POST to flow.google.com, under every rule above, asking afresh even for a profile already marked signed out while preserving any prior signed-out mark if the probe fails before Flow answers (`store_unreadable`, `network`, proxy, throttle, or unexpected); with the setting off, any proxy configured, or inside a throttle window, neither sends anything. `gflow doctor` also reads Flow's model catalog (`HTrJv`) the same way, under the same rules (at most one more GET and one more POST: the GET only when the credits read left no cached tokens), for its `models.catalog_drift` check ([#1550](https://github.com/ffroliva/gflow-cli/issues/1550)).

### `GFLOW_CLI_WIRE_WRITES`

`1`: `project create` skips the browser; [fallbacks](USAGE.md#sharing-one-project-across-calls) (#1798). **Default:** `0`; macOS may prompt for Keychain. **MCP:** no effect; MCP keeps the browser path.

### `GFLOW_CLI_AGENT_CONFIRM`

**What:** On an account Flow serves the agent-only composer ([#799](https://github.com/ffroliva/gflow-cli/issues/799)), Agent settings carries a **Confirm before generating** choice. This sets it before a run.
**Values:**
- `account` (default) — leave the account's setting as it is. If Flow asks for confirmation, gflow handles it as under `always`.
- `always` — set **Always**. Before approving, gflow reads the count the confirmation names: one confirmation can cover several generations, so one that quotes more than requested is **rejected** (nothing approved, exit 25), and a video confirmation whose count cannot be read is not approved either (exit 25; it stays open in Flow for you to reject) ([#988](https://github.com/ffroliva/gflow-cli/issues/988)). A **second** confirmation in the same run is never approved. Anything the agent makes beyond the request without asking is still caught only after the fact (more clips pending, or more images, than requested).
- `never` — set **Never**. No approval step; a result count that differs from the request is detected only after the credits are spent.
**Default:** `account`
**Persistence:** unlike model / aspect / count (applied per run and restored afterwards), this value is saved to the Flow account and **not** restored — it is your standing choice, and it also applies when you use Flow in the browser.
**MCP:** inherited from the server/daemon environment, not per call.

### `GFLOW_CLI_PREFER_CLASSIC` *(deprecated — use `GFLOW_CLI_UI_MODE=classic`)*

**Deprecated** in favor of [`GFLOW_CLI_UI_MODE`](#gflow_cli_ui_mode). `true` now maps to `ui_mode=classic` (emits a `DeprecationWarning`). **Behavior change:** the old silent fallback to agentic when the toggle was unavailable is gone — a classic-required run now **aborts with exit 28** instead of producing an agentic-cohort result. `GFLOW_CLI_UI_MODE` (and `--ui-mode`) take precedence when both are set.

### `GFLOW_CLI_FORCE_AGENT_UI` *(deprecated — use `GFLOW_CLI_UI_MODE=agentic`)*

**Deprecated** in favor of [`GFLOW_CLI_UI_MODE`](#gflow_cli_ui_mode). `true` maps to `ui_mode=agentic` (emits a `DeprecationWarning`). `-i` instructions already force agentic automatically, so this is rarely needed explicitly.

### `GFLOW_CLI_LOCALE`

**What:** BCP-47 locale tag passed to Playwright's `launch_persistent_context(locale=...)` — controls the `Accept-Language` HTTP header only.
**Values:** any BCP-47 tag (e.g. `en-US`, `pt-BR`, `es-ES`, `ja-JP`)
**Default:** `en-US`
**Read from:** environment and `.env` files.
**When to set it:** capturing locale-invariant DOM via `scripts/dev/capture_locale_invariants.py`, or live-verifying a generation under a non-EN account language.
**Important:** Chrome's *UI* language is independently forced to `en-US` via the `--lang=en-US` launch arg (so Flow keeps serving `/fx/tools/flow/` and the editor's localized text selectors keep working). This env var only affects request headers — not the editor UI you see. See [KNOWN_ISSUES § issue #24](KNOWN_ISSUES.md) for the path to dropping `--lang=en-US`.

### `GFLOW_CLI_INCIDENT_CAPTURE`

**What:** Automatically writes a **private incident bundle** on relevant operational failures (Flow app crash, agentic-cohort/UI-mode errors, selector drift, transport timeouts, a rejected upload (#770), WAF/network/wire-format errors, profile-lock contention, unexpected exceptions while a page is alive) under `<GFLOW_CLI_HOME>/incidents/<YYYY-MM-DD>/<UTC-stamp>-<incident-id>-<rand>/`. See [DEBUGGING § Automatic incident bundles](DEBUGGING.md#automatic-incident-bundles) for the bundle layout and triggers.
**Values:** `true` | `false`
**Default:** `true`
**When to disable:** shared machines where even structural failure metadata should not persist, or scripted runs that must write nothing outside the output dir. Disabling it also stops the `debug_*.png` failure screenshots gflow writes next to your output (#1062), so `false` means no page captures at all.

**Privacy:** the automatic artifacts (`manifest.json`, `ui.json`, `network.json`, `browser.json`, and the pre-filled `report.md` bug-report template) are built from an explicit allowlist — no prompts, tokens, cookies, headers, request/response bodies, signed URLs, raw page titles, raw error/console text, or unknown hosts/routes ever enter them. The manifest includes a crash fingerprint made from exception and gflow function names only. The screenshot is inherently sensitive (it can show your account identity, prompts, and media) and therefore lives under the bundle's `sensitive/` subdirectory — **review it before sharing**. Nothing is ever uploaded; retention is bounded (at most 50 complete bundles / 250 MiB, pruned oldest-first at startup). Raw HAR capture stays separate and strictly opt-in via `GFLOW_CLI_HAR_PATH`.

### `GFLOW_CLI_HAR_PATH`

**What:** Captures full Playwright network traffic (requests, responses, headers, cookies) to a HAR file for the session — useful for diagnosing wire-format surprises or WAF rejections.
**Default:** unset (no capture).
**Override examples:**
```bash
export GFLOW_CLI_HAR_PATH=/tmp/gflow-debug/session.har       # POSIX
$env:GFLOW_CLI_HAR_PATH = "C:\gflow-debug\session.har"      # PowerShell
```

**SECURITY:** a HAR file contains live auth cookies and bearer tokens — never share one publicly. The file is chmod'd `0o600` on POSIX after Playwright writes it (best-effort; no-op on Windows). Two concurrent `gflow` processes pointed at the same path will overwrite each other's HAR (last-writer-wins, no error) — use a distinct path per run if running more than one profile/command at once.

### `GFLOW_CLI_DEBUG_TRACEBACK`

**What:** Prints the real exception message + full traceback for unhandled (non-typed) errors — to the console, and under `--json`, into the payload's `error.detail` / `error.traceback` fields — instead of the default generic "Unexpected error" placeholder. This CLI's structured telemetry event is always SHA-256-hashed regardless of this setting; this flag only changes what you see, not what's logged.
**Values:** `true` | `false`
**Default:** `false`
**Override examples:**
```bash
GFLOW_CLI_DEBUG_TRACEBACK=1 gflow image t2i "a cat" --profile dev   # POSIX
$env:GFLOW_CLI_DEBUG_TRACEBACK = "1"                                # PowerShell
```

**SECURITY:** the real error text may contain tokens/cookies present in exception state — for local debugging only. `--json` output under this flag is a materially higher-risk surface than the interactive console: a human watches the console live and can react to the yellow warning, but `--json` output is designed to be piped into CI logs, log aggregators, and webhooks that persist or forward it unreviewed. **Never pipe `--json` output under this flag to a shared or persistent system without redacting it first.**

## Output paths

The default output scheme keeps generated assets sortable, dated, and grouped by job:

```text
$GFLOW_CLI_OUTPUT_DIR/
├── images/<YYYY-MM-DD>/<media_name>_<index>.png
└── videos/<YYYY-MM-DD>/<media_name>.mp4
```

`<media_name>` is the per-asset UUID Flow assigns; `<index>` is the 1-based shot number for multi-image runs (`-n 2..4`).

With `GFLOW_CLI_STORAGE_URI` set, the same default layout is used under the
configured bucket prefix, and `gflow data media <media_id>` reports `cloud_uri_N`
rows instead of local paths.

### Per-call override

```bash
# Image: --out is a directory; files written flat (no date subdir)
gflow image t2i "..." --out ./shots/

# Video: --out-dir is a directory for the generated mp4
gflow video t2v "..." --out-dir ./out/

# Image batch: --out overrides the images/<date>/ root
gflow image batch ./manifest.tsv --out ./batch-out/

# Video chain: --out-dir holds the per-link mp4s + seed frames
gflow video chain ./story.jsonl --out-dir ./chain-out/ --yes
```

For images, `--out DIR` writes flat as `<DIR>/<media_name>_<n>.png` — file paths are not accepted (rename after the fact if needed). For videos, `--out-dir DIR` controls the local output directory.

## `gflow video chain` flags

`gflow video chain` adds **no environment variables**: it is configured by its flags ([USAGE § gflow video chain](USAGE.md#gflow-video-chain)). It reuses `GFLOW_CLI_OUTPUT_DIR` (default output root), `GFLOW_CLI_PROFILE`, `GFLOW_CLI_MAX_CREDITS` (the `--max-credits` default) and `GFLOW_CLI_DB_PATH` (chain links are recorded for `--resume-from`).

## .env loading

`gflow-cli` (via [`pydantic-settings`](https://docs.pydantic.dev/latest/concepts/pydantic_settings/)) loads **two** `.env` files at startup: `$GFLOW_CLI_HOME/.env` (machine-wide defaults — useful for processes whose working directory is arbitrary, like the MCP server or a worker service) and a `.env` in the **current working directory** (project-local overrides). On conflicting keys the CWD file wins, for the same spelling of a key; where a key has an alias, the canonical spelling wins over the alias in either file.

The home used for the first file is resolved from the `GFLOW_CLI_HOME` env var, else a `GFLOW_CLI_HOME` entry in the CWD `.env`, else the platform default — the same home `Settings.home` reports for profiles, `config.toml`, the database, locks, incidents, and telemetry. A `GFLOW_CLI_HOME` line inside `<home>/.env` is ignored by every component and reported as having no effect by `gflow config get GFLOW_CLI_HOME` and `gflow doctor` (`env.unknown_keys`, exit 33); set the env var or the CWD `.env` (`--local`) instead. `gflow config list` (with or without `--all`) and the MCP resource `gflow://config` show the note. When upgrading an installation whose `<home>/.env` set `GFLOW_CLI_HOME=B` and whose profiles were logged in under `B`, move that setting to the environment or `./.env`, or move the contents of `B` (profiles, `config.toml`, `gflow.db`) into the home.

An empty or blank path setting (`GFLOW_CLI_HOME=`, `GFLOW_CLI_OUTPUT_DIR=`, `GFLOW_CLI_DB_PATH=`, `GFLOW_CLI_HAR_PATH=`) means unset (its built-in default, or none for `GFLOW_CLI_HAR_PATH`), never the current working directory.

Variables already set in the actual environment always beat both `.env` files. Anything explicitly passed on the CLI beats everything else.

An invalid value stops every command except `gflow config` with exit 11 (`ConfigurationError`), on stderr, naming the key as written, its value (masked for a secret), the file or the environment that holds it, and the command that repairs it; `--json` prints one Problem Details object with `key` and `origin`. `gflow config` still runs so the value can be repaired. See [Troubleshooting](#troubleshooting).

Use [`.env.template`](https://github.com/ffroliva/gflow-cli/blob/develop/.env.template) as your starting point:

```bash
cp .env.template .env
$EDITOR .env
```

## Worked examples

Recipes for common setups (another output drive, cloud storage, JSON logs in CI, a sandbox profile) are in [USER_GUIDE § Configuration recipes](USER_GUIDE.md#configuration-recipes).

## Troubleshooting

| Symptom | Likely cause | Fix |
|---|---|---|
| `Configuration error: KEY=VALUE in ./.env (PATH):` (exit 11) on every command but `gflow config` | A value in a `.env` file or the environment fails validation | Run the `-> Fix it:` line: `gflow config set KEY <value>` (`--local` for `./.env`), `gflow config unset KEY` for the default, or `unset KEY` in the shell for the environment |
| `gflow config get KEY` prints nothing and exits 1 | No value applies: the key is unset and has no default, or a stored value is refused (the key's own, or a deprecated key's that sets it, such as `GFLOW_CLI_FORCE_AGENT_UI` for `GFLOW_CLI_UI_MODE`), which also stops other commands with exit 11 | `gflow config get KEY --show-origin` prints the note that names the case; `--json` reports `state`, `value`, `effective`, `origin` and `note` |
| `FileNotFoundError: $GFLOW_CLI_HOME/profile_default not found` | First run, no auth yet | `gflow auth login` |
| `AuthExpiredError` | Cookies expired or revoked | `gflow auth login --profile <name>` |
| A run stops on an account chooser, consent or verification screen (`FlowAccountChooserError`, exit 38) | Google wants a person to answer that screen | `gflow auth login --profile <name> --account <email>` as the intended account, and clear it there; the login window is always visible. Making the generation window visible does not help: the run gives up within 30 s. See [`GFLOW_CLI_BROWSER_WINDOW_POSITION`](#gflow_cli_browser_window_position) |
| Every browser step times out, while `curl` and `HTTPS_PROXY` work | Google is reachable only through a proxy, and the browser ignores `HTTPS_PROXY` | Set [`GFLOW_CLI_BROWSER_PROXY`](#gflow_cli_browser_proxy) to the same proxy, then `gflow auth renew` |
| `ProfileAccessError` (exit code 11) | Chrome cannot write the profile directory (Windows access denied) | Grant write access to the whole profile directory, or use a writable profile. See [Profile-directory permissions](#profile-directory-permissions-at-browser-launch) |
| Output files don't appear where I expect | Flag > env > .env > default — check actual resolved path | `gflow image t2i ... --verbose` shows the resolved output path |
| `ProfileLockedError` (exit code 11) | A Chrome window you opened yourself holds the profile (close it, #984), or two concurrent calls against the same profile — the cross-process `ProfileLease` fails fast (never waits) on same-profile contention, whether the second holder is another `gflow` process, the `gflow serve` daemon, or an MCP call | Wait for the first call to finish, or use `--profile other` — different profiles run fully in parallel, each with its own lease |
