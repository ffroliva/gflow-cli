---
description: "How gflow-cli is organised: a modular monolith with CLI and MCP interfaces, transports for Google Flow, a local catalog, and the rules between modules."
---

# Architecture

This document is the steady-state reference for how `gflow-cli` is organised. The intent and sequencing live in [PLAN.md](https://github.com/ffroliva/gflow-cli/blob/develop/PLAN.md) — this file describes the **shape** that PLAN converges on.

## Layers

```
┌──────────────────────────────────────────────────────────────┐
│  interfaces/   ← CLI (Click)                                 │
│                  one entry point per user-facing command     │
└──────────────────────┬───────────────────────────────────────┘
                       │ dispatches Command/Query objects
┌──────────────────────▼───────────────────────────────────────┐
│  application/  ← Use cases                                   │
│                  Commands (writes) + Queries (reads),        │
│                  one Handler per Command/Query.              │
│                  Handlers depend on PORTS only.              │
└──────────────────────┬───────────────────────────────────────┘
                       │ depends on Protocol (port)
┌──────────────────────▼───────────────────────────────────────┐
│  domain/       ← Pure business logic                         │
│                  Entities, value objects, domain events,     │
│                  domain errors. No I/O, no frameworks.       │
└──────────────────────▲───────────────────────────────────────┘
                       │ implements
┌──────────────────────┴───────────────────────────────────────┐
│  infrastructure/  ← Adapters (driven side)                   │
│                     FlowProvider (REST), AuthSession         │
│                     (Playwright), AssetStorage (local/cloud).│
└──────────────────────────────────────────────────────────────┘
```

**Dependency rule (hexagonal):** `interfaces → application → domain ← infrastructure`. Domain depends on nothing. Application depends on domain + ports (Protocols). Infrastructure implements the ports. Compile this rule into the import graph: `domain/*` must not import from `application/`, `infrastructure/`, or `interfaces/`.

## Modular monolith (current shape)

The hexagonal target above is the steady state. The **current** package — and the shape Phase 4+ work converges to before any DDD restructure — is a flat-namespace **modular monolith**: one deployable artifact, organized as a flat namespace of clearly-bounded modules.

**Per-module rules:**

- Each top-level package or file under `src/gflow_cli/` is a module with one clear domain (`auth`, `api`, `cli`, `errors`, `observability`, `manifest`, `paths`, `storage`, `config`, `profile_store`, `data`).
- Each module exposes a public interface via `__init__.py` and (where applicable) explicit `__all__`.
- Internals are prefixed with `_` (single leading underscore) and never imported across modules.
- Cross-module communication goes through public interfaces, never private internals.
- Modules don't share global mutable state. Configuration is read-only at the boundary (`Settings`).
- When a module file grows past 400 lines, prefer extraction to a sub-package over inline growth.
- **Enforced (#1249):** `scripts/ci/check_size.py` fails a file over 2,000 lines, a class over 1,000 lines, and any ruff `C901` (complexity over 10), `PLR0915` (over 50 statements) or `PLR0904` (over 20 public methods) hit, with the thresholds set once in `pyproject.toml`. The line limits are loose on purpose (a tight one forces wrappers and extra hops) and are tightened one step at a time. Existing offenders sit in `scripts/ci/size_baseline.json`, a ratchet that can only shrink (`--update-baseline` lowers, drops or moves entries, never adds or raises them; `# noqa` exempts nothing). A function moved to another file keeps its entry when its value did not grow. CI also runs `--base-ref`, which fails a hand edit that adds or raises an entry. It runs in `/gflow:check`, as a pre-commit hook, and as a CI step.

**`FlowApiClient` composition (#1249 wave 1).** `api/client.py` keeps the session lifecycle (launch, page pool, transport setup, close) and composes the rest from single-responsibility classes, one module each: `_flow_session.FlowSession` (page checkout, recorder hooks, incidents, access token, the JSON verbs), `_flow_bootstrap.AccountBootstrap` (account chooser, locale), `_flow_workspace.WorkspaceSurface` (projects, agent info, uploads, workflows, scenes), `_flow_generation.GenerationSurface` (image and video generation, the reCAPTCHA mint, polling, downloads, credits), `_flow_media_edit.MediaEditSurface` (upscale, extend) and `_flow_characters.CharacterSurface` (character entities and images). Four of them form one chain on `FlowSession`, each inheriting everything before it: `WorkspaceSurface` → `GenerationSurface` → `MediaEditSurface` → `CharacterSurface`. Generation needs the workspace (`generate_*` create a project), character images need generation (they download), and media edits sit between those two. So none of the four can be reused alone without the ones before it. `AccountBootstrap` is a second branch on `FlowSession`, and `FlowApiClient(CharacterSurface, AccountBootstrap)` joins the two. Every method kept its body and its name on `FlowApiClient`, so callers and tests that patch `client._post_json` or `client._mint_recaptcha_token` are unchanged. `client.py` re-exports every name other code imports from it; a test that patches a module global (`patch("gflow_cli.api.client.storage_path")`) has to follow the code to its new module, and each such edit is listed in the PR. A re-exported constant or helper (`MAX_IMAGE_BYTES`, `MAX_CONCAT_B64_LEN`, `_is_target_closed`) still imports from `client`, but patching it there no longer reaches the code that moved; patch the module that defines it. A narrow provider port is later work: it needs a second implementation to justify it.

**`VideoGenerationMixin` composition (#1249 wave 2).** `VideoGenerationMixin` keeps the orchestration (`generate_video`, `_submit_and_poll`, `_generate_video_locked`) in `api/transports/ui_automation_video.py`. Its other methods are a linear chain of mixins, one module each, every link inheriting the one before: `_video_network.FlowNetworkMixin` (entity interception, status polling, clip download) → `_video_editor_mode.EditorModeMixin` (selector cascade, agent mode, Flow-crash detection) → `_video_settings.VideoSettingsMixin` (model, duration, sub-mode, count, aspect) → `_video_picker_project.PickerProjectMixin` (the asset picker's project sync and grid scrolling) → `_video_references.ReferenceAttachMixin` (uploads, existing assets, image UUIDs, characters, audio) → `_video_frames.FrameAttachMixin` (start and end frames) → `VideoGenerationMixin`. The order puts every callee before its callers, so pyright sees each call. The shared selectors and helpers moved verbatim to `_video_common`, and `ui_automation_video` re-exports every name other code reads from it. Moved bodies still call siblings as `VideoGenerationMixin._x(...)`, because tests patch them on that class; `ui_automation_video` binds that name into each part's module once the class exists, and `tests/api/transports/test_video_mixin_contract.py` fails if a method reads a name its module cannot resolve. A test that patches a module global follows the method that reads it: `_PROBE_TIMEOUT_MS` is patched on `_video_editor_mode`, `write_asset_async` on `_video_network`.

**`UiAutomationTransport` composition (#1249 wave 2).** `UiAutomationTransport(VideoGenerationMixin, ImageGenerationMixin)` in `api/transports/ui_automation.py` keeps only `setup` (the persistent-context launch and stealth init script, which tests patch through `ui_automation.async_playwright`) and the re-exports. The rest is a second linear chain, callee first: `_ui_session.UiSessionMixin` (init, login check, onboarding, park, refresh, teardown) → `_ui_navigation.PageNavigationMixin` (overlays, redirect settle, entering the editor) → `_ui_prompt.PromptInputMixin` (image mode, prompt box, character prompts) → `_ui_settings.GenerationSettingsMixin` (model, aspect, count) → `_ui_capture.BatchCaptureMixin` (response listeners, captured batches, downloads) → `_ui_character.CharacterGenerationMixin` → `_ui_image.ImageGenerationMixin`. `VideoGenerationMixin` stays first after the transport in the MRO, so `setattr(VideoGenerationMixin, ...)` patches still reach it; it calls up into `_enter_editor` and the park methods through `self`. Shared selectors and helpers moved verbatim to `_ui_common`. `tests/api/transports/test_ui_transport_contract.py` pins every method's source and signature, the names other code reads from `ui_automation`, and which module each patched global is read from. `tests/api/transports/test_navigation_settled.py` scans every part that holds a `goto`.

**`MigratedComposer` composition (#1249 wave 2).** `MigratedComposer` (the flow.google.com composer driver, no instance state) is a linear chain of stage mixins, callee first: `_mc_media.MediaMixin` (clip bytes, downloads) → `_mc_agent_mode.AgentModeMixin` (Agent toggle, agent panel, agent-only check; #1384/#1374) → `_mc_editor_gate.EditorGateMixin` (entering the editor, click diagnosis, dialogs, cookie bar) → `_mc_settings_pane.SettingsPaneMixin` → `_mc_upload_frame.UploadFrameMixin` (uploads, frame pickers) → `_mc_mention.MentionMixin` (`@` mentions, existing references) → `_mc_submit_observe.SubmitObserveMixin` (submit and observe) → `MigratedComposer`. Selectors, constants, error translators and the project RPC helpers moved verbatim to `_mc_common`. `run_video`, `run_images`, `create_project`, `rename_project` and the other functions that construct `MigratedComposer()` stay in `api/transports/migrated_composer.py`, which re-exports every name other code reads from it (the selector registry reads several). `migrated_composer.py` binds `MigratedComposer` into `_mc_media` once the class exists. `tests/api/transports/test_migrated_composer_contract.py` pins every method's and public function's source and signature, all 206 importable names, and the module each patched global is read from. A test that patches a constant (`FRAME_*`, `SUBMIT_REPLY_BUDGET_S`, `AGENT_ONLY_RELOAD_WAIT_S`) patches the part that reads it.

**Phase 4 module additions (in v0.4.0a1):**

- `gflow_cli.errors` — exception taxonomy aligned with [RFC 9457 Problem Details](https://datatracker.ietf.org/doc/html/rfc9457). Each `GFlowError` subclass carries `type` (URI), `title`, `status`, `detail`, `instance`, `remediation` (`remediation_hint` is its deprecated alias). The `to_problem_details()` method serializes to the RFC 9457 JSON shape and is the stable contract for telemetry consumers.
- `gflow_cli.observability` — structlog configuration + the `error_raised` event emitter. This is the future home for metrics + tracing (Phase 5+) too.

**Data layer module (shipped in v0.9.0):**

- `gflow_cli/data/` — local SQLite persistence layer (`DataStore` + `DataRepository` + `OperationRecorder` + redaction + read-only `queries` for `gflow data list`). Since #1249 wave 2, `DataRepository` is five table-group classes over one store (`_repo_projects`, `_repo_assets`, `_repo_operations`, `_repo_scenes`, `_repo_local_files`, sharing `_repo_base.RepositoryBase`). `OperationRecorder` is `_recorder_core.RecorderCore` plus image, video and character recording parts (`_recording_*`). Both keep their public API and import path; `open` stays a classmethod on `OperationRecorder`. Records all new image/video operations, asset provenance, and final asset locations (local paths or cloud URIs). Default DB path is resolved from `$GFLOW_CLI_DB_PATH` (default: `~/.local/share/gflow-cli/data.db` on POSIX, the equivalent platformdirs user-data dir on Windows). Migrations versioned via SHA-256 checksums; safe forward-only semantics with newer-schema detection. T2V now flows through `FlowApiClient.generate_video`, sharing the client boundary with image commands.

**External storage module (shipped after v0.9.1):**

- `gflow_cli/storage.py` — target resolver and writer for generated assets. With `GFLOW_CLI_STORAGE_URI` unset it returns normal local `Path` targets under `GFLOW_CLI_OUTPUT_DIR`; with `gs://` or `s3://` it returns a cloud-backed `UPath` and writes through the matching fsspec backend. The module owns key sanitisation, cloud URI metadata extraction, and event-loop-safe writes. User-facing setup lives in [EXTERNAL_STORAGE.md](EXTERNAL_STORAGE.md).

**Why RFC 9457 for errors:** Problem Details is the IETF-standard shape for machine-readable HTTP error responses. Even though gflow-cli is a CLI (not an HTTP server), adopting the same vocabulary means: (a) the error log shape is greppable by stable `type` URI, (b) future cloud-edge integrations (e.g., a `gflow serve` HTTP front-end) can return our errors directly without translation, (c) downstream telemetry tools recognize the shape immediately.

**Phase 4 does NOT:**

- Restructure existing modules beyond minimal dedup (shared CLI helpers were promoted to `gflow_cli._cli_helpers` at the package top level — kept flat to avoid a `cli.py` file / `cli/` package collision).
- Introduce dependency-injection containers, command/query buses, or any DDD/CQRS scaffolding (deferred per [PLAN ADR #2](https://github.com/ffroliva/gflow-cli/blob/develop/PLAN.md#5-decision-log-adrs-in-miniature)).

**v0.6.0a2 module additions — auth strategy package:**

`auth.py` was promoted to a sub-package `gflow_cli.auth/` with the strategy pattern to support multiple browser backends for the `gflow auth login` command:

```text
src/gflow_cli/auth/
├── __init__.py          # public: login(), AuthStatus, get_status(), list_profiles()
├── base.py              # AuthStrategy Protocol — the shared contract
├── factory.py           # AuthStrategyFactory — routes auto/chrome/internal modes
├── internal_chromium.py # InternalChromiumStrategy — Playwright bundled Chromium (legacy)
├── real_chrome.py       # RealChromeStrategy — system Google Chrome with stealth flags
└── strategies.py        # (internal) shared Playwright helpers
```

**Why two strategies:** Google's "G12 block" keys on a browser that *advertises* automation (`navigator.webdriver`), not on which binary runs. Both strategies therefore build their launch options from the same `login_launch_kwargs()` helper — `--disable-blink-features=AutomationControlled` plus `ignore_default_args=["--enable-automation"]` — and differ only by `channel="chrome"`. They stay separate classes for what those options do not carry: `name` supplies the `source=` label on the session probe (a caller-supplied `"chrome"`/`"internal"` log value, never read back from a response), only the `chrome` strategy writes the `.gflow_browser_strategy` marker that `channel_for_profile()` reads later, and `factory.py` is a name→type registry that `--browser auto|chrome|internal` routes through.

**AuthStrategy Protocol** (`base.py`):
```python
class AuthStrategy(Protocol):
    name: str
    async def login(self, profile_dir: Path, headless: bool) -> None: ...
```

**AuthStrategyFactory** (`factory.py`):
- `mode="auto"` — probes `is_chrome_available()` → `RealChromeStrategy` if found, else `InternalChromiumStrategy` with a warning.
- `mode="chrome"` — explicit `RealChromeStrategy`; raises `ConfigurationError` if Chrome binary missing.
- `mode="internal"` — explicit `InternalChromiumStrategy`.

**RealChromeStrategy stealth design** (`real_chrome.py`):
- **Default — Playwright-owned Chrome.** Launches the system's real Google Chrome via Playwright's `channel="chrome"` with `chromium_sandbox=True`, `no_viewport=True`, `--disable-blink-features=AutomationControlled`, and `ignore_default_args=["--enable-automation"]`. What Google's G12 block keys on is a browser that *advertises* automation (`navigator.webdriver`), not the Playwright connection itself; with these flags the property is `false` and sign-in proceeds normally. See the G12 entry in [KNOWN_ISSUES.md](KNOWN_ISSUES.md) for the 2026-09-08 measurement and its N=1 caveat.
- Because gflow owns that context, it polls the Flow session endpoint from it until the outcome is `AUTHENTICATED` and then **closes the browser itself** — the user is not asked to close anything. A user who closes the window anyway is routed to the same `verify_flow_profile` check, never to an error.
- **Automatic fallback — Passive Capture.** `login()` falls back on four conditions — a `headless=True` caller (the CLI exposes no such flag; this guards library callers), Playwright cannot resolve a Chrome channel (`browser_manager.is_playwright_chrome_channel_available()`), `launch_persistent_context` raises, or Google rejects the owned browser (`AuthBrowserRejectedError`, swallowed here rather than surfaced as exit 14) — and then silently falls back to the older shape: system Chrome via `subprocess.Popen` with no automation flags and no remote-debugging port, the CLI blocking on `proc.wait()` until the user closes the window. There is **no user-facing flag and no choice to make** — a Chromium-only host is never locked out of onboarding.
- Verification: both paths end in the same `verify_flow_profile` call after the browser is gone. That probe is **httpx-first** — it reads the profile's cookie store directly via `browser_cookie3` and falls back to a headless `launch_persistent_context` when cookie decryption fails (DPAPI on Windows, libsecret on Linux). On macOS it skips `browser_cookie3`, which would prompt for the Keychain and still fail to decrypt, and reads through the headless context directly, after checking that the store is a readable SQLite database (#796). On flow.google.com a headless probe then asks My Account and, only if that request cannot complete, reads Flow's rendered workspace. The default path additionally polls the same session contract *from the browser it owns*, which is what tells it when to close. Both write the `.gflow_browser_strategy = "chrome"` marker that `channel_for_profile()` later reads.
- Privacy guard: raises `SecurityError` if the resolved `profile_dir` is outside `GFLOW_CLI_HOME` — protects the user's primary system Chrome profile from being used as a session store.

**UiAutomationTransport (UI Mimicry)**:
- Drives the Flow editor via real DOM interactions (clicks, keyboard events).
- **Project Setup Evolution:** Due to REST 401 blockers, this transport is moving toward "UI-First" setup, where it handles its own project creation by clicking the "+ New Project" CTA in the browser instead of relying on the `FlowApiClient.create_project` REST call.

**CLI surface:** `gflow auth login [--browser auto|chrome|internal]` (env: `GFLOW_CLI_AUTH_BROWSER`).

When the project converges on the hexagonal target above, modules graduate to layers: e.g., today's `gflow_cli.api` becomes `gflow_cli.infrastructure.flow_api`, `gflow_cli.cli` becomes `gflow_cli.interfaces.cli`, and so on. The modular-monolith shape is the staging area, not the destination.

## Folder layout

> **Note: this document describes the TARGET architecture, not the current
> package layout.** The current shape (per [PLAN.md § 2](https://github.com/ffroliva/gflow-cli/blob/develop/PLAN.md#2-architecture-steady-state)
> and [ADR #2](https://github.com/ffroliva/gflow-cli/blob/develop/PLAN.md#5-decision-log-adrs-in-miniature)) is the simpler
> `src/gflow_cli/{_errors/, api/, auth/, data/, flow_selectors/, mcp/, services/, tools/,
> ui/, worker/}` packages plus flat modules — the `cli*.py` adapters, `_cli_helpers.py`,
> `_win_owner_only.py`, `browser_manager.py`, `chain*.py`, `composition.py`, `config.py`,
> `diagnostics.py`, `docs_catalog.py`, `dotenv_file.py`, `error_docs.py`,
> `errors.py` (the public import path of the shared error classes, which live in the private
> `_errors/` package since #1715, plus `EXIT_CODE_MAP` and the exit-code helpers), `exceptions.py`,
> `file_integrity.py`, `image_batch.py`, `json_output.py`,
> `media.py`, `movie_manifest.py`, `observability.py`, `paths.py`, `profile_lease.py`,
> `profile_store.py`, `redaction.py`, `refresh_resolver.py`, `storage.py`, `telemetry.py`,
> `telemetry_upload.py`, `update_check.py` (the once-a-day
> notice and `gflow update`'s `run_update`; its Click surface is `cli_update.py`), and
> `winsec.py` (refreshed against `src/gflow_cli/`; `AGENTS.md` carries the same list and is the one to diff against).
> The `cli*.py` adapters include `cli_audio.py` (`gflow audio`), `cli_voice.py` (`gflow voice`), `cli_video.py` (`video assemble`), `cli_media.py`
> (`gflow media trash` / `restore`) and `cli_video_captions.py` (`video transcribe` / `video captions`);
> their MCP twins are `mcp/audio_tools.py`, `mcp/media_trash_tools.py`, `mcp/video_assembly.py` and
> `mcp/video_captions_tools.py`. The exit-45 credit quote gate on the flow.google.com composer
> lives in `api/transports/_mc_settings_pane.py` (`_read_credit_quote`, using
> `api/credit_cap.py`).
> The DDD layout below was deferred indefinitely; converge toward it incrementally
> if/when a second `Provider` justifies the split (`gflow serve` shipped as a
> thin adapter over the same core rather than forcing it).

```text
src/gflow_cli/
├── domain/
│   ├── models.py            # Asset, GenerationJob, GenerationProject
│   ├── value_objects.py     # AspectRatio, Prompt, OutputCount, etc.
│   ├── events.py            # AssetUploaded, JobStarted, …
│   └── errors.py            # AuthExpiredError, RateLimitExceededError, …
├── application/
│   ├── ports/
│   │   ├── image_provider.py    # Protocol
│   │   ├── video_provider.py    # Protocol
│   │   ├── asset_storage.py     # Protocol
│   │   └── auth_session.py      # Protocol
│   ├── commands/
│   │   ├── upload_image.py
│   │   ├── generate_image.py
│   │   ├── generate_image_batch.py
│   │   ├── generate_video.py
│   │   ├── generate_video_batch.py
│   │   └── download_asset.py
│   ├── queries/
│   │   ├── get_job_status.py
│   │   └── list_generations.py
│   ├── handlers/            # one file per command/query handler
│   └── bus.py               # CommandBus + QueryBus
├── infrastructure/
│   ├── flow/                # adapter for aisandbox-pa
│   │   ├── client.py
│   │   ├── image_provider.py
│   │   ├── video_provider.py
│   │   └── routes.py        # captured route shapes
│   ├── auth/
│   │   └── playwright_session.py
│   ├── storage/
│   │   └── asset_storage.py
│   └── observability/
│       └── logging.py
├── interfaces/
│   └── cli/
│       ├── main.py          # Click entry
│       ├── image.py         # `gflow image …`
│       ├── video.py         # `gflow video …`
│       └── auth.py          # `gflow auth …`
└── shared/
    ├── config.py            # pydantic-settings, .env loader
    └── paths.py             # platformdirs default dirs
```

## DDD pieces

**Aggregates**

- `GenerationProject` — owns a Flow project lifecycle, the assets uploaded into it, and the jobs spawned from it.
- `GenerationJob` — async work (Veo/Imagen) with status, progress, and outputs.

**Entities**

- `Asset` — uploaded image OR generated image OR generated video. Has stable UUID, media URL, kind, source-job (if generated).

**Value objects** (frozen dataclasses)

- `AspectRatio` (`9:16` | `16:9` | `1:1` | `4:3` | `3:4` | `8:1` | `4:1` | `21:9` | `3:2` | `5:4` | `1:8` | `1:4` | `2:3` | `4:5`) — validated at construction.
- `Prompt`, `MotionPrompt` — non-empty, length-bounded strings.
- `OutputCount` — integer 1–4.
- `JobId`, `AssetId`, `ProjectId` — `NewType` over `str` (UUID4 format).
- `OutputPath` — `Path` with directory-vs-file role tagged.

**Domain events** (in-process for now, eventable later)

- `AssetUploaded`, `JobStarted`, `JobProgressed`, `JobCompleted`, `JobFailed`, `AssetDownloaded`.

**Domain errors** (typed exceptions; no stringly-typed HTTP codes leaking out)

- **Target DDD names** (not yet implemented): `RateLimitExceededError`, `QuotaExhaustedError`, `InvalidPromptError`, `ProjectNotFoundError`, `JobNotFoundError`, `ProviderUnavailableError`.
- **Current Phase 4 classes** (shipped in v0.4.0a2, see `gflow_cli.errors`): `AuthExpiredError`, `RateLimitError`, `ContentPolicyError`, `NetworkError`, `WireFormatError`. All inherit from `FlowApiError → GFlowError`; `EXIT_CODE_MAP` walks them in subclass-first order so `except FlowApiError` still catches every typed leaf. Per-class exit codes: 3 (auth), 4 (rate-limit), 5 (content-policy), 6 (network), 7 (wire-format).
- **Module alias:** `gflow_cli.exceptions` is a complete re-export of `gflow_cli.errors`. Both module paths resolve to identical class objects. The alias exists so downstream integrators can use the conventional `exceptions` name without a special import path.

## CQRS

Every state-changing intent is a **Command**. Every read is a **Query**. Both are immutable dataclasses; their handlers are async.

```python
# application/commands/generate_image.py
@dataclass(frozen=True)
class GenerateImageCommand:
    prompt: Prompt
    aspect: AspectRatio
    count: OutputCount
    output_path: Optional[OutputPath] = None
    profile: ProfileName = ProfileName("default")

# application/handlers/generate_image_handler.py
class GenerateImageHandler:
    def __init__(self, image_provider: ImageProvider, storage: AssetStorage): ...
    async def handle(self, cmd: GenerateImageCommand) -> list[Asset]: ...
```

A tiny in-process **CommandBus** dispatches `cmd → handler.handle(cmd)`. No middleware, no event sourcing — that would be theatre for a CLI.

```python
# application/bus.py
class CommandBus:
    def __init__(self): self._handlers = {}
    def register(self, cmd_type, handler): self._handlers[cmd_type] = handler
    async def dispatch(self, cmd): return await self._handlers[type(cmd)].handle(cmd)
```

**Why CQRS in a CLI?** Two real wins:

1. **Testability** — handlers are easy to test in isolation; CLI is just thin Click glue.
2. **Future-proof** — when a `gflow serve` HTTP front-end ships, the command/query layer is reused as-is.

## Ports & adapters

A **port** is a `Protocol` (PEP 544) in `application/ports/`. An **adapter** is a concrete class in `infrastructure/` that implements one. Handlers depend only on ports.

```python
# application/ports/image_provider.py
class ImageProvider(Protocol):
    async def start_generation(self, prompt: Prompt, aspect: AspectRatio, count: OutputCount) -> GenerationJob: ...
    async def poll(self, job_id: JobId) -> GenerationJob: ...
    async def list_outputs(self, job_id: JobId) -> list[Asset]: ...

# infrastructure/flow/image_provider.py
class FlowImageProvider:                                        # implements ImageProvider
    async def start_generation(self, prompt, aspect, count): ...   # POST /v1/imagen:generate
    async def poll(self, job_id): ...                              # POST /v1/imagen:checkStatus
    async def list_outputs(self, job_id): ...
```

Tests substitute fakes/mocks for the same Protocol. The handler doesn't change.

## Composition root

### Decision for the current codebase

**Keep assembly local to the feature that owns the resource lifetime.** Introduce a
shared builder for new code when two entry points would otherwise repeat a policy
decision. Keep the existing transport factory. A process-wide builder would have to
represent both short-lived CLI sessions and long-lived workers, as well as requests
that finish without opening a browser. The audit for [#2106](https://github.com/ffroliva/gflow-cli/issues/2106)
found no reason to migrate all callers.

The following counts describe revision `7b880d403`. Count one Python syntax-tree
`Call` per source location under `src/gflow_cli`, matching the callee name or
attribute, including imports inside functions. For stores, match the two named
class methods separately. These are source locations. A loop can call one location
many times, and a repository can wrap a store opened at the same location.

| Construction or launch | Calls | Modules | Responsibility |
| --- | ---: | ---: | --- |
| `FlowApiClient(...)` | 48 | 22 | 29 CLI, 6 MCP, 8 service, 4 worker and 1 upload-consent call |
| `make_transport(...)` | 1 | 1 | The client resolves the configured strategy through the lazy registry |
| `launch_persistent_context(...)` | 13 | 12 | Client, standalone transports and authentication flows |
| `DataStore.open(...)` | 42 | 22 | Writable catalog connections |
| `DataStore.open_readonly(...)` | 6 | 5 | Read-only catalog connections |
| `DataRepository(...)` | 39 | 19 | Catalog access |
| `QueueRepository(...)` | 13 | 7 | Task access |

Two additional sites in `image_batch.py` call an injected `factory` that defaults
to `FlowApiClient`. Neither counts as a direct constructor. The five concrete
transport types have no direct calls by class name. The registry in
`api/transports/__init__.py` constructs the selected class via `klass()`.
`browser_manager.py` and `profile_store.py` expose functions rather than manager
instances. `composition.py` assembles movie prompts.

**Where sharing helps.** The two CLI operations in `cli_image_layers.py` and
`mcp/image_layer_tools.py::_run_on_flow` make the same decision. An existing
project permits direct-route visibility, while a missing project requires a
session that can create it. All three also choose between reusing and creating
the project. Keep this decision together when extending these operations.
The MCP lock, rate limit and project pin remain adapter responsibilities.
By contrast, the six instruction commands each pass the same two arguments
to the client. A wrapper around that call would remove no decision.

**Where ownership matters.** Keep the saved-session checks in
`services/credits.py`, `services/video_upscale.py` and `cli_project.py` ahead
of client creation. An eager client can start Chrome and lock the cookie store
before the browserless path runs. The client owns setup and teardown for a
strategy it builds, and preserves caller ownership for an injected strategy.
Moving that work to a global builder would also move responsibility for
failed startup, profile leases and relaunch. Keep database opens with their
transaction and thread owners. For example, `cli_data.py` opens the catalog
inside the worker thread, and 33 of 39 catalog repository calls simply wrap
an existing `store`.

**Testing cost.** Under `tests/`, 345 calls across 67 files pass a literal
target ending in `FlowApiClient` to `patch`, `patch.object` or `setattr`.
For example, `tests/test_cli_routing.py` and `tests/mcp/test_image_layers_mcp.py`
replace the client where each adapter imports it. Moving imports would change
those patch targets. Tests of new orchestration can instead supply a factory,
as the batch functions already allow. Keep profile precedence in
`profile_store.resolve_profile`, route selection in `api/generation_route.py`
and visibility planning in the existing helpers. Tests setting
`GFLOW_CLI_TRANSPORT` or `GFLOW_CLI_BROWSER_VISIBILITY` exercise configuration
as well as assembly, so their presence alone does not justify injection.

### Illustrative application-wide alternative

The following sketch shows how a command bus could be assembled if the application
adopted one. The paths and classes in the sketch are illustrative.

```python
def build_bus(settings: Settings) -> CommandBus:
    auth_session = PlaywrightSession(profile_dir=settings.profile_subdir(profile_name))
    image_provider = FlowImageProvider(auth_session)
    video_provider = FlowVideoProvider(auth_session)
    storage = AssetStorage.from_settings(settings)

    bus = CommandBus()
    bus.register(GenerateImageCommand, GenerateImageHandler(image_provider, storage))
    bus.register(GenerateVideoCommand, GenerateVideoHandler(video_provider, storage))
    # ... etc
    return bus
```

Click commands then become tiny:

```python
@click.command()
@click.argument("prompt")
def generate(prompt: str) -> None:
    bus = build_bus(load_settings())
    cmd = GenerateImageCommand(prompt=Prompt(prompt), aspect=AspectRatio("1:1"), count=OutputCount(1))
    asyncio.run(bus.dispatch(cmd))
```

### Composition root in a module: SVG to PowerPoint

`services/svg_pptx/` applies the same shape to one feature. Its domain modules (`parse`, `style`, `defs`, `geometry`, `drawingml`, `text`, `builder`) turn an untrusted SVG into the neutral slide `model` and import neither python-pptx nor the adapters. `ports.py` declares the only two boundaries: `ImageSource` (resolves an `<image>` href to bytes; the folder confinement and the refusal of UNC, rooted, drive and `file:` references live behind it) and `DeckWriter` (writes the model as a deck; its adapter is the only module that imports python-pptx, lazily, because the dependency is an optional extra). `convert.py` is the use case and takes both as arguments. `wiring.build_converter()` constructs the adapters and returns the use case; the CLI command and the MCP tool call it, and only `wiring` and the tests import `adapters/`. `tests/test_svg_pptx_architecture.py` enforces these import boundaries.

## Concurrency model (shipped, Phase 4 / v0.4.0a2)

- **Single-process, single-event-loop** (`asyncio`). No multiprocessing, no application-level threads (only what Playwright uses internally).
- **Page pool:** `FlowApiClient.__aenter__` opens `Settings.concurrency` Playwright Pages inside **one shared persistent `BrowserContext`**. Operations check out a Page via an `asyncio.Queue` (FIFO, bounded by `maxsize=N`); a double-checkin raises `QueueFull` loudly rather than corrupting the pool. See `gflow_cli.api.client.FlowApiClient._checkout_page` / `_checkin_page`. **No current CLI command drives more than one generation concurrently through this pool** — the one caller that used to fan out manifest entries via `asyncio.gather` (a manifest-driven video batch runner) never worked end-to-end and was removed as a nonfunctional stub; `gflow image batch` processes its manifest sequentially.
- **Across profiles:** parallelism by spawning one shell per profile. Chromium refuses two persistent contexts on the same `user-data-dir`, so cross-profile parallelism is a process-level concern, not a coroutine one. See [KNOWN_ISSUES § Same profile can't be used in parallel](KNOWN_ISSUES.md#same-profile-cant-be-used-in-parallel).
- **Why a Page pool and not a `Semaphore`?** A semaphore over a single shared Page would serialize at `page.request.post` anyway (Playwright doesn't make a Page thread-safe). N Pages inside one Context let Chromium pipeline the requests while still sharing the auth cookies. T0 of the Phase 4 spike measured ~45 ms per Page creation at N=16 — well under the 200 ms/Page threshold.
- **What's backlog (post-v0.5):** a concurrent caller that actually exercises the Page pool above `N=1`, account-pool aware scheduling across multiple signed-in profiles (round-robin), and a separate-process driver so two concurrent invocations against the same profile can serialize properly via OS file lock.

## Observability (shipped, Phase 4 / v0.4.0a2)

`structlog` is configured at startup via `gflow_cli.observability.configure(...)`, called by `_cli_helpers.run_with_handlers(...)` at the CLI boundary.

Stable event names emitted at the boundary:

- **`error_raised`** — caught `GFlowError` (and subclasses). Carries `error_class`, `problem` (the full RFC 9457 Problem Details dict including `type`, `title`, `status`, `detail`, `instance`, `remediation_hint`, `route`), and `cli_command`.
- **`error_unhandled`** — any non-`GFlowError` reaching the boundary. Privacy-safe: hashes the exception message + stack trace with SHA-256; never logs raw payload. Carries `error_class`, `message_hash`, `stack_hash`, `cli_command`.

Process-boundary contextvars bind once: `correlation_id` (UUID4 per CLI invocation) and `cli_version`. Both ride along on every event line.

Format defaults to **human-readable on TTY**, **JSON when piped or `GFLOW_CLI_LOG_FORMAT=json`**. JSON exceptions use `structlog.tracebacks.ExceptionDictTransformer(show_locals=False)` so frame locals (which may contain auth cookies and signed URLs) are never serialized. TEXT exceptions are formatted by `ConsoleRenderer` with `structlog.dev.plain_traceback`, which omits frame locals; its default Rich formatter would print them.

Pipes cleanly into `jq` / Loki / Datadog without configuration. See [`docs/USER_GUIDE.md` § Journey 6](USER_GUIDE.md#journey-6-reading-structured-logs-jq-recipes) for `jq` recipes.

## Incident diagnostics (shipped, v0.43.0)

`FlowApiClient` owns one session-scoped `IncidentRecorder`
(`gflow_cli.diagnostics`) because it already owns the persistent
`BrowserContext`, the Page pool, teardown ordering, settings, and the
profile lease. Lifecycle, in order:

1. **Construct before lease acquisition** (plus best-effort retention
   pruning), so `ProfileLockedError` contention can produce a metadata-only
   bundle without ever launching Chrome.
2. **Attach listeners after context launch, before the bootstrap
   navigation:** context-level `request`/`response`/`requestfailed` plus a
   `page` hook, and `console`/`pageerror` on every pooled page. Callbacks do
   synchronous primitive extraction into bounded ring journals only — they
   never retain Playwright objects, read bodies, touch the DOM, or perform
   I/O.
3. **Capture at the generation boundaries** (`generate_image` /
   `generate_images_batch` / `generate_video`) while the page is still
   alive: structural DOM + sensitive screenshot + journal snapshots are
   *staged*; the manifest is not yet written. Capture is observation-only
   and serialized by a recorder-local lock; repeats of one failure
   fingerprint only bump a suppression counter (max 3 bundles/command).
4. **Teardown order (load-bearing):** detach + freeze journals → bounded
   context close → resolve HAR state honestly from a pre-launch file
   snapshot → atomically finalize staged manifests (`manifest.json` last)
   → driver stop → lease release. Finalization runs through the same
   bounded/shielded teardown-step helper as everything else and can never
   mask a close/driver/lease failure or swallow a cancellation.

The legacy `capture_ui_diagnostics` debug dump consumes the same structural
DOM engine (`STRUCTURAL_DOM_JS` + `validate_structural_dom`) — there is one
DOM/screenshot engine, not two artifact formats. See
[DEBUGGING § Automatic incident bundles](DEBUGGING.md#automatic-incident-bundles)
and [SECURITY § Automatic incident bundles](SECURITY.md#automatic-incident-bundles-gflow_cli_incident_capture-default-on).

## UI driver and mode-control layer (shipped)

Flow serves two composer layouts on `labs.google` via a server-side cohort that can change per page load — the **classic** media editor (inline `crop_*` settings, network-captured `batchGenerateImages` / `batchAsyncGenerateVideo*` responses) and the **agentic** chat composer (Slate input, `tune` settings panel, Web-Worker-delegated requests observed only by DOM scraping). Rather than mixing selector blocks in `UiAutomationTransport`, layout-specific interactions sit behind a strategy package (`src/gflow_cli/api/transports/drivers/`) and a leaf mode-control module (`src/gflow_cli/api/transports/mode_control.py`).

**Driver strategy and factory (`src/gflow_cli/api/transports/drivers/`):**

- `drivers/base.py` defines the runtime-checkable `FlowUiDriver` protocol (`switch_to_image_mode`, `switch_to_video_mode`, `configure_image_settings`, `configure_video_settings`, `send_prompt`) and the narrow `SupportsSendPrompt` protocol injected into the classic driver so `drivers/` never imports `ui_automation` at module load time. Image awaiting is intentionally off `FlowUiDriver`: classic image capture is transport-owned (`page.on("response")` listeners in `api/transports/_ui_capture.py` `BatchCaptureMixin`, used by `_ui_image.py`), while the agentic driver owns its own `submit_images` / `await_images` DOM-scraping path, and `_ui_image.py` branches on `isinstance(ui_driver, AgenticFlowUiDriver)`.
- `drivers/classic.py` (`ClassicFlowUiDriver`) delegates mode switching and settings configuration to `UiAutomationTransport` / `VideoGenerationMixin` static helpers via function-level late imports and delegates `send_prompt` to the injected `SupportsSendPrompt` transport.
- `drivers/agentic.py` (`AgenticFlowUiDriver`) holds no per-request state so one instance can run across batch prompts. It encodes image count and aspect ratio into a conversational Slate directive (`keyboard.insert_text`), reconciles project-brief instruction cards via `PATCH /v1/projects/{projectId}/agentInfo`, best-effort enforces image count in the `tune` settings panel, and polls `<img>` nodes by distinct `name=<uuid>` (two-pass baseline settle, two-poll stability confirmation, and `MediaAttributionError` if more new UUIDs appear than requested). Video generation on the agentic arm is unvalidated and raises `FlowAgentUiError`.
- `drivers/factory.py` is the universal bind path for both media types: `api/transports/_ui_image.py` (single and batch) and `api/transports/ui_automation_video.py` both call `get_ui_driver(page, ui_mode=..., transport=self)` once per run (a single generation, or once before an image batch's prompt loop, so every prompt of a batch shares that driver; never cached across runs or navigations). `detect_ui_mode()` polls the live DOM — classic wins on `CROP_SELECTORS`, agentic wins on `AGENTIC_INDICATOR_SELECTORS` (`tune`, `apps_spark_2`, `article_spark`, `edit_square`), defaulting to classic on timeout — and re-checks `raise_if_migrated()` on every tick.

**Mode control and `UiMode` policy (`src/gflow_cli/api/transports/mode_control.py`, `src/gflow_cli/config.py`):**

- `config.py` defines `UiMode` (`auto` | `classic` | `agentic`), `resolve_ui_mode()` (precedence: `--ui-mode` > `GFLOW_CLI_UI_MODE` > deprecated `GFLOW_CLI_PREFER_CLASSIC` / `GFLOW_CLI_FORCE_AGENT_UI` > `auto`), and `infer_required_ui_mode()`. Ephemeral agent instructions (`-i`) require `agentic` and raise `ConfigurationError` when combined with explicit `classic`; without instructions, `auto` resolves to `classic` so a media request never silently binds an incompatible arm. Video has only a classic driver: `cli_video.py` rejects explicit `--ui-mode agentic` at the CLI edge (exit 2), while an env-sourced `agentic` clamps to `UiMode.CLASSIC` with a warning in `ui_automation_video.py`.
- `mode_control.py` is a leaf module (no imports from `drivers/`) and the single source of truth for the six ratio-invariant `CROP_SELECTORS` (imported by `drivers/factory.py`; symmetry across `mode_control`, `drivers/factory.py`, `ui_automation.py`, and `ui_automation_video.py` is pinned by `tests/api/transports/test_selector_symmetry.py`). It reads and toggles Flow's `button[aria-pressed]:has(span.content)` Agent pill without relying on translated labels:
  - `read_mode()` returns `"media"`, `"agent"`, or `"unknown"`.
  - `ensure_media_mode(page, *, allow_reload=False)` closes any open chat sidebar, performs a real (actionability-checked) click to toggle the Agent pill off when `aria-pressed="true"` (falling back to a forced click only after re-reading `aria-pressed`), and optionally performs one bounded `page.reload()` when `allow_reload=True` and a real click did not mount `crop_*`. Only pre-bind `get_ui_driver` (via `VideoGenerationMixin._exit_agent_mode`) passes `allow_reload=True` because a reload can re-roll the cohort and must be followed by re-detection.
  - `ensure_agent_mode(page)` toggles the Agent pill on with the same real-click-first guard and verifies via `aria-pressed="true"` or open sidebar (no reload).
  - Every polling wait re-checks `raise_if_migrated()`. If the required arm still does not render after the switch attempt, `get_ui_driver` raises `UiModeUnavailableError` (exit 28) before submission, spending zero credits.

**Interaction with `direct_http` and `flow.google.com`:**

- Request routing runs before any labs UI driver binds. `src/gflow_cli/api/generation_route.py` (`choose_image_route`, `choose_video_route`, `choose_upscale_route`) sends measured shapes over `src/gflow_cli/api/transports/direct_http/` with a headless reCAPTCHA mint (skipping direct when `ui_mode` is `agentic`).
- On accounts served `flow.google.com`, `migrated_route()` sends UI-driven runs to `src/gflow_cli/api/transports/migrated_composer.py` instead of the labs `drivers/` layer. Its `_mc_agent_mode.py` mixin handles Flow's migrated Agent toggle, open agent panel, and `#799` agent-only composer classification and the `#2109` agent-centric `direct_command` composer (`classify_composer`, shared with `gflow doctor --composer`), while `migrated_composer.py` and `_mc_common.py` hand agent-only text-to-image and text-to-video runs to `src/gflow_cli/api/transports/agent_only_composer.py`. If a labs driver path ever lands on `flow.google.com`, `raise_if_migrated()` fails fast with `FlowHostMigratedError` (exit 36) from `get_ui_driver`, `detect_ui_mode`, and `mode_control`.

**MCP server safety and auth boundaries (`src/gflow_cli/mcp/`):**

- **No-spend policy (`mcp/server.py`, `cli.py`):** `gflow mcp run --no-spend` and `gflow serve --no-spend` set `GFLOW_MCP_NO_SPEND=1` (also read from the environment or `.env` by `no_spend_active()`). At server boot, `_register_surfaces()` calls `_apply_no_spend_policy()`, which updates MCP initialization `instructions` and removes `_SPEND_TOOLS` (`gflow_generate_image`, `gflow_generate_video`, `gflow_upscale_video`, `gflow_extend_video`, `gflow_edit_video`, `gflow_movie_run`, `gflow_generate_audio`) from the tool registry so they never appear in `tools/list`. `gflow_upscale_image` stays registered and enforces its 2K-only no-spend check per call in `src/gflow_cli/mcp/tools.py`.
- **Auth status contract (`cli.py::auth_status`, `mcp/tools.py::gflow_auth_status`, `mcp/auth_status_errors.py`):** `gflow_auth_status` runs the same `auth.verification` probe as `gflow auth status` and maps non-expired failures (`PROFILE_MARKER_MISSING`, `COOKIE_STORE_UNREADABLE`, `PROFILE_UNAVAILABLE`, `VERIFICATION_ERROR`) through `auth_status_error()` to typed RFC 9457 envelopes (`409` or `503` with `next_action` and `charged="no"`), reserving the `401` `AuthExpiredError` envelope for dead sessions.

## Testing topology

| Area | Test type | Where | Network? |
|---|---|---|---|
| `api/` (client, transports, wire parsers) | Unit and contract (replayed wire fixtures) | `tests/api/` | no |
| `services/`, `data/`, `auth/`, `worker/`, `tools/`, `ui/` | Unit | `tests/services/`, `tests/data/`, `tests/auth/`, `tests/worker/`, `tests/tools/`, `tests/ui/` | no |
| `cli*.py` | Unit (Click `CliRunner`) | `tests/cli/` | no |
| `mcp/` | Unit, schema and CLI parity | `tests/mcp/` | no |
| Cross-module | Integration (`containers` marker for the storage container tests) | `tests/integration/` | no |
| Behaviour scenarios | BDD (`pytest-bdd` Gherkin) | `tests/features/` | no |
| Real Flow | E2E (`-m e2e` with `GFLOW_CLI_E2E_PROFILE`, cost sub-markers) | `tests/e2e/` | yes |
| Real Flow, minimal | Smoke (`-m smoke`) | `tests/smoke/` | yes |

The default selection (`pyproject.toml` `addopts`) excludes `e2e`, `live`, `smoke`, `containers` and
`engine_contract`; CI runs that offline suite, plus the `containers` and `engine_contract` jobs. The
`tests/e2e/` suite runs against real Flow on the maintainer's machine (see
[E2E_TESTING](E2E_TESTING.md)), and its zero-credit tiers run nightly as the canary (#559).

## When to break the rules

The dependency direction is inviolate. Everything else is preference, not religion:

- A 5-line helper that doesn't quite belong in `domain/` is fine in a `shared/` module.
- A pragmatic synchronous shortcut in `interfaces/` that calls `asyncio.run(...)` once is fine — handlers stay async, CLI stays simple.
- If a Provider implementation needs to call into another Provider for some compound operation, do it from a *handler* (orchestration belongs in `application/`), not from the adapter itself.

## See also

- [PLAN.md](https://github.com/ffroliva/gflow-cli/blob/develop/PLAN.md) — phasing, exit criteria, ADRs
- [CONTRIBUTING.md](https://github.com/ffroliva/gflow-cli/blob/develop/CONTRIBUTING.md) — TDD discipline, test categories
- [AUTHENTICATION.md](AUTHENTICATION.md) — full auth flow lifecycle

---

## System overview

```text
┌─────────────────┐
│  gflow CLI      │ ← Click + Rich
└────────┬────────┘
         │
┌────────▼────────┐
│  Provider       │ ← protocol (planned abstraction; not yet a `providers/` package)
│  abstraction    │
└────────┬────────┘
         │
   ┌─────┴─────┐
   │           │
┌──▼──┐    ┌───────┐
│Flow │    │ Mock  │
│(now)│    │(tests)│
└──┬──┘    └───────┘
   │
   │   POST /v1/flow/uploadImage
   │   POST /v1/video:batchAsyncGenerateVideoText
   │   POST /v1/video:batchCheckAsyncVideoGenerationStatus
   │   PATCH /v1/flowWorkflows/{id}
   ▼
aisandbox-pa.googleapis.com  (Google's private Flow API)
```

The `Provider` interface keeps backends interchangeable. v0.1 shipped `FlowProvider`. Image generation can also go through Google's separately billed Gemini API (`--provider gemini`): `services/api_image_generation.py` calls the `ImageProvider` port in `services/image_ports.py`, implemented by `services/image_generators/gemini.py`, without a Flow client, browser or profile lease. Flow generation does not go through that port. Vertex AI is out of scope ([ROADMAP](https://github.com/ffroliva/gflow-cli/blob/develop/ROADMAP.md#out-of-scope)).

## Auth strategy

`gflow-cli` does **not** reverse-engineer Google's OAuth flow. Instead it piggybacks on Playwright's persistent context: `gflow auth login --browser chrome` opens a real Chrome window, the user signs in normally, and the resulting cookie jar is saved to a per-OS user-data dir via [`platformdirs`](https://github.com/platformdirs/platformdirs):

- Windows: `%LOCALAPPDATA%\ffroliva\gflow-cli\profile_default\`
- macOS: `~/Library/Application Support/gflow-cli/profile_default/`
- Linux: `~/.local/share/gflow-cli/profile_default/`

Subsequent commands launch a Playwright context using that profile and call REST endpoints via Playwright's HTTP client — which auto-attaches the cookies. No tokens to refresh manually, no SSO scraping. Auth is the only browser interaction users see, and it is a one-time event. A few reads and two writes (media trash and restore, `pGCYOe`, on wherever the direct read is; and, opt-in, `project create`) skip the browser when they can (see [Reads without a browser](#reads-without-a-browser)).

See [docs/AUTHENTICATION.md](AUTHENTICATION.md) for the full lifecycle, multi-account workflows, and recovery paths. Flow Music has its own sign-in and session: see [Flow Music: a separate service](#flow-music-a-separate-service).

## Reads without a browser

Since [#1229](https://github.com/ffroliva/gflow-cli/issues/1229), the credit balance is first read without starting Chrome. The same wire now also carries the model catalog (`HTrJv`), media trash and restore (`pGCYOe`), the flow.google.com project list for `data sync --names` (`UpteDb`, #1799) and, with `GFLOW_CLI_WIRE_WRITES=1`, a standalone `project create` (`jHPbke`, #1798). Everything else still goes through the browser: generation submits, uploads, reCAPTCHA, and every other read.

**Where it sits.** `services/credits.py::_fetch_once` calls `api/flow_wire.py::read_credits` **before** it builds a `FlowApiClient`, because building one launches Chrome. Putting the choice lower, inside the client, would launch the browser anyway. The kill switch (`GFLOW_CLI_WIRE_READS`) is checked at the same spot.

**What it sends.** The profile's saved cookies, read from its own cookie file (`auth/cookies.py::read_cookies_for`: the profile's own cookie file, and on Windows its own key file, named explicitly so the user's personal Chrome jar is never read; only cookies a browser would send to `https://flow.google.com/`, kept in memory, never written back). With them: one GET of the app shell, for the page's `at` token, session id and build label, then one batchexecute POST of `nzlxg`, whose reply `CreditsInfo.from_nzlxg` already decodes for the browser path. The rules in code:

- an rpcid allow-list that holds only the reads `nzlxg` (credits), `HTrJv` (model catalog) and `UpteDb` (project list), and the writes `pGCYOe` (media trash/restore) and `jHPbke` (project create)
- no redirect is followed and no 4xx is retried (one retry only for a connect error, when nothing reached Flow)
- one deadline for the cookie read and both requests together (3 s to connect): 5 s for a read, so a read that hangs gives way to the browser after about 5 s; 15 s for the project list page (`UpteDb`) and for `jHPbke`, whose outcome is unknown once sent
- a reject-all cookie jar, so every cookie Flow sets in a reply is dropped
- the User-Agent of the profile's own Chrome version

**Fallback.** Any failure raises `WireReadUnavailable` carrying one `WireFallbackReason` value and nothing else (no body, no exception text: replies on this wire can carry signed URLs). The service logs `credits.wire_fallback reason=<value>` and reads in the browser as before. The reasons are `signed_out_shell`, `http_401`, `http_400`, `http_error`, `unparseable`, `store_unreadable` (Chrome runs on the profile and holds the cookie file, the profile has no saved session, or the cookie read did not finish within 5 s), `no_chrome_version`, `proxy_configured`, `network`, `redirect`, `disabled`, and `unexpected` (a bug in the direct read, logged with its class name). The model catalog (`HTrJv`) and project listing (`UpteDb`) reads add `rpc_error`: Flow answered with an in-band status code instead of a frame; an in-band status 8 (resource exhausted) raises `RateLimitError` there instead. Which path answered is logged as `credits.read source=wire|page`; the JSON result has no such field.

**Not a fallback.** A profile outside `GFLOW_CLI_HOME` raises `SecurityError` before anything is read. HTTP 429 and 503 are back-pressure: they raise the browser path's own `RateLimitError` / `NetworkError` and open a throttle window for that profile (`Retry-After`, capped at 60 s; 60 s when Flow names none), because a browser read would send the same requests to a throttled account. The other knobs: [CONFIGURATION § `GFLOW_CLI_WIRE_READS`](CONFIGURATION.md#gflow_cli_wire_reads).

**Per-profile state, per process.** The shell's tokens are cached, so a second read in the same process sends only the POST; any non-200 or unparseable reply drops them. A profile Flow answered signed out (no `at` in the shell, or a 401) is suppressed for 5 minutes (300 s) in that process rather than failing permanently until server restart, or lifted earlier by a Flow-authenticated `--refresh` renewal (`flow_wire.session_recovered`, including `labs_unverified` and `labs_stale` when the account is not at `/about`) or a `gflow_auth_status` / `flow_wire.health` probe that Flow accepts (`gflow doctor` runs in its own process, so it cannot affect another process); if `health()` cannot reach Flow's verdict (`store_unreadable`, `network`, proxy, throttle, unexpected), the prior signed-out mark is preserved. A browser read that succeeds does not lift it immediately, because the cookies the direct read sends are unchanged. One lock per profile keeps concurrent reads to one shell GET. One profile's state never affects another's.

**Where it is off.** On macOS by default, where reading Chrome's cookies can raise a Keychain prompt; while any proxy is configured (`GFLOW_CLI_BROWSER_PROXY`, or an environment/system proxy found by `urllib.request.getproxies()`), so the cookies never leave from a different address than the browser's; and wherever `GFLOW_CLI_WIRE_READS=0`. The direct project create is switched by `GFLOW_CLI_WIRE_WRITES` alone, so `GFLOW_CLI_WIRE_READS=0` does not stop it. The account risk of using the saved session outside Chrome is written up in [KNOWN_ISSUES](KNOWN_ISSUES.md#the-direct-credits-read-uses-the-profiles-saved-google-session-outside-chrome).

**Plain-function module.** `flow_wire` exposes direct-RPC functions consumed by `services/credits.py` (`nzlxg`), `services/doctor.py` and `services/model_catalog.py` (`HTrJv`, #1550 / #1375 — cached per profile for 24 h as parsed family fields under `GFLOW_CLI_HOME` with owner-only permissions; generation paths read at most that local snapshot and never hit the network or launch a browser for catalog reads), `services/media_trash.py` (`pGCYOe`, #1363), `services/project_title_sync.py` (`UpteDb`, #1799; it has no browser fallback: an unavailable read exits with `charged: no`), and `cli_project.py::_direct_create` (`jHPbke`, #1798, only with `GFLOW_CLI_WIRE_WRITES=1`). Keeping `flow_wire` as plain functions avoids a speculative `FlowReader` protocol until a second transport implementation exists.

**Writes.** `jHPbke`, which is not safe to send twice, falls back to the browser only when nothing was created: a stop before the request is sent, or a definite refusal (an HTTP 4xx other than 429, an RPC error whose codes are all 3, 7 or 16). Once the request may have reached Flow it is never retried through the browser: it answers a lost, timed-out or unreadable reply with `RpcResponseUnavailableError` (exit 7, `charged: no`, `next_action: reconcile`), and a throttle (HTTP 429, RPC code 8) is a `RateLimitError` with no fallback. `pGCYOe` is idempotent (it sets an archived flag), so its fallback after a lost reply is safe; an RPC error from it is a `FlowApiError` with no fallback. A new direct write that is not safe to send twice follows the `jHPbke` rule.

## Flow Music: a separate service

`gflow audio generate` with `source = "flow-music"` calls [Google Flow Music](https://www.flowmusic.app) ([#1539](https://github.com/ffroliva/gflow-cli/issues/1539)). Flow Music shares neither the sign-in nor the API of flow.google.com: it has no `batchexecute` call, no reCAPTCHA token was seen on its generation requests, and it bills its own credits. It is therefore an adapter behind the sound-generator port, not a Flow transport.

| Part | Module |
|---|---|
| Command and MCP twin | `cli_audio.py`, `mcp/audio_tools.py` (`gflow_generate_audio`) |
| Plan, limits and provenance types | `services/sound_plan.py` |
| Run loop, cost cap, `manifest.json`, recovery of paid files | `services/sound_generation.py` |
| Flow Music adapter (siblings: `elevenlabs.py`, `openverse.py`) | `services/sound_generators/flow_music.py` |
| Trim or loop, MP3 encoding | `services/sound_generators/_audio_fit.py` |
| Sign-in, stored session, renewal | `auth/flow_music.py` |

**Session.** `gflow auth login --music` opens the profile's browser once for Google sign-in. The Supabase session (access token, refresh token, expiry) and the site's public client key are saved in the profile directory with owner-only permissions, separately from the Flow cookies. gflow leaves Google's own provider tokens out of that file, but the browser profile in the same directory keeps Flow Music's cookies, which contain them, so the whole profile directory is a secret. Later runs renew the session over HTTP under a lock, by sending the refresh token to `sb.flowmusic.app`, and save the rotated one.

**One song.** All steps are plain HTTP; no browser starts.

1. Read the balance (`GET /__api/billing/credits`).
2. Write a song plan: submit `lyria__write_song_plan` (`POST /__api/producer/tool-call`) with the prompt, the length plus 5 % and "instrumental, no vocals", and read its `song_plan_id` from the job's event stream. This step is free, and a failure here costs nothing. Flow Music rewrites the prompt into the plan.
3. Submit `lyria__generate_song` with that id in the same conversation, which returns a `job_id`.
4. Follow the job's event stream (`GET /__api/messages/{job_id}/stream`) for the operation id and the `clip_id`.
5. Poll `GET /__api/audio-create-song-status/{operation_id}`, then `POST /__api/clips` until the clip has an `audio_url`.
6. Download the audio from its public address, trim or loop it to the plan's `seconds`, and save it.
7. Re-read the balance until the song's debit shows (measured on six songs: 6 to 17 seconds after step 4 returns the song's ids; gflow stops after about 30 and then states no cost, which happened for two of 37 songs that Flow Music delivered and had not debited minutes later; a balance change other than one song's price is also an unknown cost). The file is already saved, so a run stopped during this wait keeps the song.

**Decisions.**

- **Lyria 4 is chosen by the tools, not by a model name.** The site makes Lyria 4 songs with the two `lyria__` calls above. The older `audio__create_song` call accepted a model name that does not exist and still made and charged a song, so its `selected_model` field is no evidence of the model used (measured 2026-12-31, `scripts/dev/spike_flow_music_lyria4.py` for the new path).
- **The bearer token goes only to www.flowmusic.app**, and the refresh token only to `sb.flowmusic.app`. The audio comes from another host, so a separate client without the `Authorization` header downloads it. Neither client follows redirects.
- **Clips are public by URL**, and the measured clip records also had `allow_public_use: true`, which gflow does not change. For the public URL, a run is refused before any request without `--allow-public-clips` (MCP `allow_public_clips`).
- **A submit is never repeated automatically.** Once a job may have been accepted, every failure says that a second run can be charged again. It names the job when the reply carried a `job_id`; a submit whose reply was lost has none to name.
- **Length is fitted locally.** The service treats the requested length as a hint: with Lyria 4 a 1-second request returned 15 seconds, and a 3-minute request 174 seconds. Songs of one minute or more usually came back 2 to 3 % short, but one 5:15 request returned 208 seconds; gflow asks for 5 % more, and loops a song that is still too short. No song was longer than about 307 seconds, also when 10 minutes were requested. Only the fitted MP3 is saved. The complete song stays at the `public_url` in `manifest.json`; how long Flow Music keeps it there has not been measured. `--force` replaces the sound's record, including that URL.

Measurements, made with the older `audio__create_song` call (its request body no longer applies; sign-in, balance and polling do): [generation wire](https://github.com/ffroliva/gflow-cli/blob/develop/docs/superpowers/spikes/2026-12-06-flow-music-generation-wire.md), [direct call and cost](https://github.com/ffroliva/gflow-cli/blob/develop/docs/superpowers/spikes/2026-12-06-flow-music-open-questions.md), [sign-in](https://github.com/ffroliva/gflow-cli/blob/develop/docs/superpowers/spikes/2026-12-06-flow-music-signin-and-direct-reads.md). Command reference: [USAGE § `gflow audio generate`](USAGE.md#gflow-audio-generate).

## Flow reads per command, and the read caches

[#1801](https://github.com/ffroliva/gflow-cli/issues/1801) asked whether repeated Flow reads justify one cache port (`get`/`put` with a TTL, keyed by profile and RPC). The answer comes from a count, not a design preference.

**How the count is taken.** `scripts/dev/measure_flow_reads.py --profile NAME` runs each command in a fresh process (module caches start empty, as for a user) and counts every request to a Flow endpoint (batchexecute by RPC id, `aisandbox-pa` by method and path, the tRPC API, any other Flow path by method and path; project and other ids in a path are replaced by `<project>` / `<id>`; a page's static assets are not counted) at three places: `httpx.AsyncClient.send` (route `direct`, gflow's own requests), every method of Playwright's `APIRequestContext` (`fetch`, `get`, `post`, `patch`, `put`, `delete`, `head`; route `api`: `page.request` and `context.request` calls, which a context's `request` event does not see), and a `request` listener on every context `BrowserType.launch_persistent_context` opens (route `browser`). The `browser` route cannot tell Flow's page code from gflow's own in-page calls (`page.evaluate` fetches, the page-side project create), so its counts are attributed to the page as a whole. The script blocks and alters no request; the commands it runs still do what they do (`image t2i` creates a project, `--refresh` and `doctor` rewrite the catalog snapshot). A request it cannot read is counted as `uncounted` and reported, never raised into the command, and it refuses to run under `GFLOW_CLI_BROWSER_ENGINE=patchright`, whose classes it does not wrap. `tests/scripts/test_measure_flow_reads.py` fails if any of the three places stops seeing requests.

**The counts** (one run each, an account served flow.google.com, 2026-12-08, Windows; `--skip-image` leaves out the only row that spends daily image quota). The labs.google route is not measured: no account here is served it.

| Command | Exit | Direct | API | Browser | Requests |
|---|---|---|---|---|---|
| `credits user` | 0 | 2 | 0 | 0 | shell GET, `nzlxg` |
| `models list`, no snapshot (earlier run) | 0 | 2 | 0 | 0 | shell GET, `HTrJv` |
| `models list`, snapshot younger than 24 h | 0 | 0 | 0 | 0 | none |
| `models list --refresh` | 0 | 2 | 0 | 0 | shell GET, `HTrJv` |
| `project list` | 0 | 0 | 0 | 0 | none (local catalog) |
| `data sync --names`, one nameless project (earlier run) | 0 | 3 | 0 | 0 | shell GET, `UpteDb`, `Zzl0ze` |
| `data sync --names` (no nameless project) | 0 | 2 | 0 | 0 | shell GET, `UpteDb` |
| `data sync --names`, a second account (13 project pages, 50 nameless projects) | 0 | 64 | 0 | 0 | shell GET, `UpteDb` x13, `Zzl0ze` x50 |
| `doctor` (findings present) | 33 | 3 | 0 | 0 | one shell GET, `nzlxg`, `HTrJv` |
| `image t2i`, nano2, one image, new project (measured before #1931; recorded before uncounted existed) | 0 | 3 | 1 | 48 | direct: shell GET, `ngNC2`, `ogiZ0b` (the submit); API: the tRPC `project.createProject` write; browser: four page loads, `jHPbke`, and 43 further calls attributed to Flow's page code (gflow's own `page.evaluate` calls are in the same count; `NfrxTb` x9, `nzlxg` x3, `UpteDb` x2, `HTrJv` x1 among them) |
| `image t2i`, nano2, one image, new project (after #1931) | 0 | 2 | 1 | 48 | direct: shell GET, `ogiZ0b`; the created project is not read back. API and browser as above (the browser count's one `ngNC2` comes from Flow's page code on the project page) |

The rows marked "earlier run" come from a run of the same day, before the snapshot existed and before the first sync named the project. That run predates the API counting point (which reads 0 for a command that opens no browser) and the exit-code fix, so its exit codes were recorded as 0 whatever the command returned. Neither run recorded uncounted requests. A later run on a second account, after the counter reported uncounted requests, repeated every row but `image t2i` with 0 uncounted requests and the same counts, except `data sync --names`: `UpteDb` is sent once per 100 projects and `Zzl0ze` once per nameless project, at most 50 per run (`--max-projects`), so that row scales with the account. Each of those reads is a distinct page or project, not a repeat. The `image t2i` row sends two project-create writes on two routes (the tRPC call and `jHPbke`); the count does not show whether both reach Flow, and it is a write, outside this read decision. `video upscale --scale 270p` is not in the table: the measuring profile has no catalogued clip, and the row is added when one is available.

**What the counts show.** No direct read is sent twice within any measured command; each sends at most one shell GET, and its tokens serve the one or two POSTs that follow (a longer-running process, such as a multi-image batch or the MCP server, was not measured). Across commands, two values are read again. The credit balance is the value a billed decision depends on. The model catalog (`HTrJv`) is read from its 24 h snapshot by `models list`, and live on purpose by `models list --refresh` (the user asks to bypass the snapshot) and by `doctor` (its drift check compares what Flow serves now, then rewrites the snapshot). A shared cache port would serve neither: the balance must not be cached, and the two live catalog reads exist to skip the cache the catalog already has. The repeats that do exist sit in the browser route, mostly from the page Flow loads for the reCAPTCHA mint; a gflow cache cannot remove the page's own calls, only a route that opens no page can.

**Decision: keep the per-read caches and align their rules; no shared cache port.** A port would have nothing to serve that is not already served once: the balance is excluded by the constraint below, and the catalog's live reads are deliberate bypasses of the snapshot it already has. The rules every read cache follows:

| Cache | Scope and lifetime | Dropped when |
|---|---|---|
| Shell tokens (`at`, `f.sid`, `bl`) in `flow_wire` | per profile, per process | any non-200 or unparseable reply; a direct-route fetch before a mint; a Flow-accepted renewal (`flow_wire.session_recovered`) |
| Signed-out mark in `flow_wire` | per profile, per process, 300 s | a Flow-accepted renewal or health probe |
| Model catalog snapshot (`services/model_catalog.py`) | per profile, on disk, 24 h | `--refresh`; a `gflow doctor` catalog read rewrites it |
| Found projects in the direct route (`ngNC2`) | per profile and project, per process (seeded on create too, [#1931](https://github.com/ffroliva/gflow-cli/issues/1931)) | never within the process |
| Extend listing (`_extend_listing_cache`) | per project, per client session | the client closes |

1. Session material and anything a write can change lives for one process at most. Only values Flow publishes for every account alike and no billed decision reads (the model catalog's families and retirement dates) are kept on disk, with a TTL and a refresh flag.
2. The credit balance is never cached between reads. `--max-credits` caps by the quote Flow gives for the request itself, never by a stored balance or a stored price.
3. Writes are never cached. A write that changes a cached value drops it, or, where the write creates the value, may seed it.

A new read cache states its row in this table. Projects created by the same command seed `_found_projects` (`record_found_project`) so the direct route skips the redundant `ngNC2` check ([#1931](https://github.com/ffroliva/gflow-cli/issues/1931)).

## Browser use — current architecture

gflow-cli exists for automation: agents and harnesses generate on a user's own Flow account,
predictably, and spend the user's credits along an accountable path. The browser is therefore
used only where it is strictly necessary.

- **Direct HTTP with a headless mint (v0.108.0, #1371).** For the measured request shapes
  (text-to-image, image-to-image with one in-project reference or one saved character, the image
  rows of `gflow run` that carry no reference, text-to-video at measured settings, image-to-video
  from a local start frame, the 1080p and 720p video upscale), Chrome starts headless on the profile only to mint the
  reCAPTCHA Enterprise token, and the request goes to Flow over direct HTTP. A refusal Flow
  reports as `PUBLIC_ERROR_UNUSUAL_ACTIVITY`, which is not billed, is retried once from a new
  headless browser process ([KNOWN_ISSUES](KNOWN_ISSUES.md)). The evidence is
  [the direct video and headless mint spike](https://github.com/ffroliva/gflow-cli/blob/develop/docs/superpowers/spikes/2026-11-27-direct-video-and-headless-mint.md):
  15/15 headless cold mints accepted on two accounts (30/30 counting both visibilities), and headless and headed video submits
  accepted 6/6 each on fresh browsers.
- **Video extend on flow.google.com drives Flow's page headless.** It is a UI surface, but a
  billed headless run was measured, so `auto` launches it headless
  ([#1554](https://github.com/ffroliva/gflow-cli/issues/1554)).
- **Media trash and restore never need a headed browser.** `pGCYOe` goes direct when the
  direct read is on and available; the fallback sends it from a flow.google.com page without a click, and
  that page is measured headless. The set of measured headless UI surfaces is
  `HEADLESS_UI_SURFACES` in `_cli_helpers.py`, read by `ui_surface_visibility`.
- **Image-to-image from one local reference file runs headless** with `nano2` when the file is
  the only reason for the UI (an existing project, no other reference, and the request would
  otherwise go direct); several files keep the headed composer: `image_visibility` in
  `_cli_helpers.py`.
- **Image upscale goes direct** (`choose_image_upscale_route`, `direct_http/_image_upscale.py`,
  #1592): `SPrCad` with a token minted headless; 2K measured; 4K and 8K measured once on one Ultra account. The account that
  refused a headless 2K in the page refuses the headless token over direct HTTP too and accepts
  a headed one, so `_flow_media_edit` runs the refusal retry and the menu fallback headed under
  `auto`. The download menu stays headed (no image upscale scale is in `HEADLESS_UI_SURFACES`);
  `upscale_visibility` decides the launch for the CLI and the MCP tool.
- **Image layers and layered SVG go direct** (`direct_http/_image_layers.py`): `b7qELb` and
  `NY6MHc` with an `IMAGE_GENERATION` token minted headless, and an in-page headless fallback
  (`migrated_image_layers.py`) under a configured proxy or `ui_automation`. The success path was
  measured on a paid-plan account by the contributor; an account without the plan is refused
  with `PUBLIC_ERROR_MODEL_ACCESS_DENIED` (exit 11, `charged: no`).
- **Video upscale of a catalogued clip goes direct** (`choose_upscale_route`,
  `direct_http/_upscale.py`; [spike](https://github.com/ffroliva/gflow-cli/blob/develop/docs/superpowers/spikes/2026-12-07-direct-video-upscale-scales.md)):
  1080p and 720p-of-360p through `p0UkFb` with a per-scale upsampler key, the 720p original
  through `as29s` and a GET, the 270p GIF through `QZasKb`, the last two with no token. The
  derived record is read before the submit and an existing one is polled, not resubmitted. 4K
  goes direct by decision, unmeasured, unless a credit cap needs the menu's quote.
- **The video download-menu upscales run headless.** For a clip the direct route does not
  cover, 720p and 270p were measured headless (0 credits) and are in `HEADLESS_UI_SURFACES`;
  4K video (Ultra only) follows them by decision, unmeasured. 1080p through the menu stays
  headed.
- **The UI transport (`ui_automation`) for the other surfaces.** `image batch`, `movie run` with characters or instruction cards (a plain movie runs headless, #1554),
  reference-to-video beyond one local image (one local image runs headless, #1554),
  edit, end-frame image-to-video, the 1080p menu upscale, scene and character create,
  instructions and credit-capped video other than a text-to-video of an explicit measured key still drive Flow's page in a headed browser. Headless operation of these
  surfaces is tracked in [#1554](https://github.com/ffroliva/gflow-cli/issues/1554).
- **`auth login`** is interactive and needs a display once.
- **Selecting the mode.** `GFLOW_CLI_BROWSER_VISIBILITY=auto|headless|headed` (default `auto`);
  `GFLOW_CLI_HEADLESS` is a deprecated alias that `gflow doctor` flags. The per-command list is
  [BROWSER_MODES](BROWSER_MODES.md).
- **Limits.** The headless browser announces itself as `HeadlessChrome`; it is not a stealth
  technique. macOS, Linux and accounts Flow serves on labs.google are unmeasured. At most 4
  direct submits are in flight per command or job (each MCP tool call and worker job opens its
  own browser session).

**The migrated `flow.google.com` host (#639, v0.67.0).** Google is moving accounts off `labs.google` onto `flow.google.com`, a rewritten frontend with a different widget toolkit and a `batchexecute` wire instead of `aisandbox-pa` REST. `src/gflow_cli/api/transports/migrated_composer.py` drives that editor for text-to-video, local-file image-to-video/reference-to-video, text-to-image, and local-file image-to-image — still through the same real-Chrome Playwright session — by operating the composer UI and then *observing* the app's own replies. Video uses `YhhmEf`/`eb1hJf`/`MZZa6b` submit plus `jwpduf`/`as29s` status/result; image uses synchronous `ogiZ0b` replies carrying signed JPEG URLs. **Both mechanisms are measured, and neither is a push channel**: `ogiZ0b` is one response held open ~19.7 s, while `jwpduf` is a fixed 5.00 s timer owned by *Flow's page* — gflow observes it and adds no traffic, so the interval is a floor we read rather than a latency knob we hold, and "subscribe instead of polling" is refuted on both paths (`docs/superpowers/spikes/2026-09-14-generation-wire-no-push-channel.md`, `docs/superpowers/spikes/2026-09-14-video-poll-is-a-fixed-client-timer.md`). Local files go through the editor's own `maseQ` upload and the resulting media ids are asserted in the outgoing submit body before the run is trusted (`WireFormatError` otherwise). The migrated page owns image reCAPTCHA minting; the client skips the labs token path so moved accounts no longer fail with `RecaptchaError` on the root grid. `GFLOW_CLI_FLOW_HOST` routes between the two (`auto` keeps migrated images on moved accounts and uses labs for them on unmoved accounts; `--project` is required on the migrated path); unsupported UUID/entity/instruction/Imagen-4 image forms still fail before submit. Recon: `docs/superpowers/spikes/2026-09-08-migrated-image-submit-wire.md`.

**Observing without a page (measured 2026-11-09, #1192).** Submitting needs a reCAPTCHA
Enterprise token, which is minted on a page. Reading need not, but not over the old `aisandbox-pa` Bearer route:
on the host Flow served, `labs.google/fx/api/auth/session` answers 410 and the
`flow.google.com` app sends no Bearer anywhere, so there is no token to replay. The read side
of `flow.google.com` itself works from plain `httpx` with the profile's Google cookies plus
the `at` token scraped from the app shell: `as29s` (status + signed URL, keyed by workflow
id), `Zzl0ze` (listing), `nzlxg` (balance); the signed `flow-content.google` URL answered a
ranged read with no cookie or header (a full download was not measured). That URL is itself
a credential until it expires, so it is never logged. The intended split for the lifecycle commands (#1191) is therefore
**browser to submit, `batchexecute` over HTTP to observe**, falling back to the page when the
shell carries no `at`. Caveats and controls:
`docs/superpowers/spikes/2026-11-09-page-free-reads.md`.

**Standalone-only transports.** `bearer` and `sapisidhash` discard any caller-supplied Playwright page and launch their own browser under a fresh `ProfileLease`, so they are **standalone-only** — they cannot run inside a `FlowApiClient` that already holds the profile lease (the second acquire would self-lock with `ProfileLockedError`). Selecting either via `GFLOW_CLI_TRANSPORT` (or the Python API) while the client owns the profile now fails fast with a clear `ConfigurationError` naming the transport, rather than the opaque lock error. `evaluate_fetch` is exempt: it reuses the client's shared page and takes no second lease. The standalone-only set lives in `STANDALONE_ONLY_TRANSPORTS` (`api/transports/__init__.py`); to drive `bearer`/`sapisidhash`, run them outside an owning client.

<!-- history -->
## Before v0.108.0: a headed browser for generation

Until v0.108.0 every generation drove Flow's page in a headed Chrome window: reCAPTCHA
Enterprise rejected the earlier headless approaches, and the UI transport was the only path that
produced a video. v0.108.0 measured a headless mint as accepted and moved the measured request
shapes to direct HTTP ([spike](https://github.com/ffroliva/gflow-cli/blob/develop/docs/superpowers/spikes/2026-11-27-direct-video-and-headless-mint.md),
[#1371](https://github.com/ffroliva/gflow-cli/issues/1371)). This section records the earlier
design and why it was chosen; it does not describe the current product.

### Why generation was headed

Google's auth + reCAPTCHA stack on `aisandbox-pa.googleapis.com` rejects:

1. **Browsers that advertise automation** — `navigator.webdriver = true` is what Google's bot detection flags, not the bundled binary itself; every launch path passes `--disable-blink-features=AutomationControlled` to keep it `false`. A sign-in that still lands on Google's rejection page raises `AuthBrowserRejectedError` (exit code 14) from the `internal` strategy; the `chrome` strategy retries on its no-automation subprocess path instead.
2. **Headless browsers** — same fingerprinting trips during the OAuth-consent flow.
3. **Bare HTTP clients** without the cookies + tokens minted by a real Chrome session — most endpoints return HTTP 401 or a reCAPTCHA challenge that can only be solved interactively.

We attempted three pure-HTTP transport strategies before settling on `ui_automation`:

- **`evaluate_fetch`** — call `fetch()` from inside the Page context to inherit cookies. Worked for some endpoints, failed on video upload (HTTP 401 with no actionable message).
- **`bearer`** — extract bearer tokens from the live page and replay them via `httpx`. Tokens rotate too aggressively; rate-limited within minutes.
- **`sapisidhash`** — compute Google's SAPISIDHASH header from session cookies and replay. Works for read endpoints; rejected for any mutation endpoint (including all generation calls).

All three now live as standalone modules under `src/gflow_cli/api/transports/experimental/` (`evaluate_fetch.py` / `bearer.py` / `sapisidhash.py`), preserved for reference and future iteration. None survived Google's anti-bot stack for mutation/generation endpoints, so the production path became `ui_automation`.

### What it cost users

- A **persistent Chrome profile** on disk (~150 MB after `playwright install chromium`).
- A **display server** for the one-time `gflow auth login --browser chrome` (Linux/WSL need X or Wayland; profile transplants freely between machines after).
- **Per-account horizontal concurrency** is capped by what one warm Page pool can drive — `GFLOW_CLI_CONCURRENCY=N` fans out N Playwright Pages on the same profile, but cannot scale infinitely.
- **No native serverless deployment.** Running on Lambda / Cloud Run / Fly requires a transplanted profile + a desktop-like environment.

<!-- /history -->
