# AGENTS.md — gflow-cli

> Universal entry point for AI coding agents. Read this first; everything else routes from here.

Supported tools that auto-discover this file: Cursor, Codex, Aider, Antigravity (`agy`), Jules, Devin, Windsurf, Zed, Warp, opencode, RooCode, Amp, Junie, Phoenix, GitHub Copilot, VS Code, Factory, Augment, Semgrep, Kilo Code, UiPath. Claude Code reads [CLAUDE.md](CLAUDE.md), which cross-references this file.

## Skill Routing — the default workflow, not a menu

**The `/gflow:` skills ARE this project's development lifecycle.** They are not
optional tooling you may reach for; they are how work is done here. If a row below
matches your situation, load that skill **before acting** — before exploring the
codebase, before answering, before editing. A skill loaded after the work is a skill
that did not run.

| If you are about to… | Load first | Non-negotiable because |
|---|---|---|
| Claim a Flow surface is broken, missing, or impossible | `/gflow:spike <question>` | A selector that misses is evidence about the SELECTOR; "labs-only, ever" came from one 20 s timeout and cost a day |
| Are handed an issue number, a PR number, or a feature to build, end to end | `/gflow:workflow <N \| request>` | The entry point: it runs the validity gate, picks the lane and drives the phase skills in order up to a reviewed PR and its merge gate, so the sequence is never re-derived per task |
| Touch a GitHub issue | `/gflow:issue-assessment <N>` | Read-only triage precedes any fix; classification changes what "fixing" means |
| Explain a symptom, or fix a bug whose cause is not yet proven | The **Bug Lane** — [`skills/issue-resolve/SKILL.md`](skills/issue-resolve/SKILL.md) | The issue names a symptom; the cause is usually a caller above it. Skipping to the fix patches one path and leaves its siblings broken |
| Write the test for a scenario that can only happen in a browser | [`docs/E2E_TESTING.md`](docs/E2E_TESTING.md) § BDD-bound e2e | A mocked page asserts *our* code; the bug was that Flow did something else. The Gherkin tag is what makes it an e2e test |
| Propose a transport, auth, selector, or schema change | `/gflow:predict <proposal>` | Five adversarial personas return GO / CAUTION / STOP before code exists |
| Start a feature | `/gflow:scenario` → `/gflow:plan` | Edge cases before tasks; tasks before code |
| Resume work / ask "where are we?" | `/gflow:status` | The current plan's next unchecked task is the answer, not your guess |
| Commit **anything** | `/gflow:check` | It is the exact CI gate; skipping it is how a format failure shipped past an 8-agent council (PR #269) |
| Open or review a PR | `/gflow:pr-council-review <N>` (or `/gflow:branch-review`) | Standing-authorized. Run it — do not ask permission first |
| Claim a generation feature works | `/gflow:live-verify` | Offline-green is never done-done on a generation path |
| Cut a release | `/gflow:release` | It hard-gates on changelog → check → live-verify → doc-review; each is a STOP |
| Audit docs before shipping | `/gflow:doc-review` | Catches same-release errors a read-through cannot |
| See a red SonarCloud check | `/gflow:sonar <N>` | The gate measures *new* code; the fix is rarely where you would look |
| Find CI outside 3-5 min, a slow suite, or e2e run one test at a time | `/gflow:optimize [ci\|local\|e2e]` | Speed is quality here: e2e is the evidence layer, and a slow loop gets run less. Measure first; never weaken a test |
| Touch auth or reCAPTCHA | `/gflow:known-issues` | Known-broken surfaces have documented workarounds; rediscovering them costs days |

**Canonical bodies live in `skills/<name>/SKILL.md`** — plain Markdown, agent-agnostic
by construction, so Codex / Cursor / Aider / `agy` read exactly what Claude Code reads.
`.claude/commands/gflow/*.md` are thin Claude-Code wrappers that point at them.

> **This table exists because routing by memory failed.** On 2026-09-01 an agent worked
> a full session — recovering two interrupted sessions, merging five PRs — without ever
> loading this file, because `CLAUDE.md` only *asked* it to. It reached step 10 of a
> release before meeting the pipeline's own doc-review gate, and the required
> `LIVE_VERIFICATION_v0.63.0.md` had not been written despite the feature having been
> live-verified. `CLAUDE.md` now `@`-imports this file, so it is always in context. The
> table is the other half: being loaded is useless if the mapping from situation to skill
> is left to recall.

## Project at a glance

- Python CLI and MCP server for [Google Flow](https://labs.google/fx/tools/flow), built for automation: agents and harnesses generate on a user's own Flow account predictably and spend its credits along an accountable path, with the browser used only to mint the reCAPTCHA token (headless by default) where a request shape is measured — drives Veo (image-to-video, text-to-video) and Imagen (text-to-image) generations from the terminal by reverse-engineering Flow's private REST API at `aisandbox-pa.googleapis.com` — and, for accounts Google has moved to `flow.google.com`, that frontend's `batchexecute` wire (text-to-video, image-to-video from local `--initial-frame`/`--end-frame` files or image UUIDs catalogued in the same `--project` (#1542; caption optional since #2280), reference-to-video from local `--ref` files and/or a named character, and text-to-image/local-file or same-`--project` UUID image-to-image (UUIDs from another project go by id over direct HTTP, #933/#1906) with `@Character` mentions by name, and a single-segment `video extend`, and `character list` / `show`, and `character create --image` from local files, and `character rm` (to Flow's Trash, #1445), and `image upload --project` (#1200), today — an agent-only composer, #799, takes text-to-image and text-to-video only; `GFLOW_CLI_FLOW_HOST`).
- Python 3.11 to 3.14 · `uv`-managed · `hatchling` builds · headless-mint direct HTTP plus Playwright Chrome UI transport · `pyright` strict · `ruff` · `pytest`.
- Single-package modular monolith. Top-level modules under `src/gflow_cli/`: `_errors/` (the shared error classes; import them from `errors.py`), `api/`, `auth/`, `data/`, `mcp/`, `services/`, `tools/`, `ui/`, `worker/`, `browser_manager.py`, `canonical.py`, `cli.py`, `_cli_helpers.py`, `diagnostics.py`, `display_names.py`, `json_output.py`, `llm_headers.py`, `media.py`, `profile_lease.py`, `redaction.py`, `storage.py`, `winsec.py`, `_win_owner_only.py`, `_win_processes.py`, `cli_project.py`, `cli_auth_upload_terms.py`, `cli_cancel.py`, `cli_reconcile.py`, `cli_capabilities.py`, `cli_character.py`, `cli_collections.py`, `cli_logs.py`, `cli_credits.py`, `cli_data.py`, `cli_audio.py`, `cli_voice.py`, `cli_image.py`, `cli_image_gemini.py`, `cli_image_layers.py`, `cli_image_params.py`, `cli_image_pptx.py`, `cli_image_upload.py`, `cli_instructions.py`, `cli_media.py`, `cli_models.py`, `cli_movie.py`, `cli_request_key.py`, `cli_run.py`, `cli_scene.py`, `cli_setup.py`, `cli_telemetry.py`, `cli_config.py`, `dotenv_file.py`, `telemetry_upload.py`, `cli_tools.py`, `cli_video.py`, `cli_video_captions.py`, `cli_video_edit.py`, `cli_video_extend.py`, `cli_video_reporting.py`, `cli_video_seam.py`, `cli_video_upscale.py`, `chain.py`, `chain_manifest.py`, `cli_doctor.py`, `cli_docs.py`, `cli_feedback.py`, `cli_gen.py`, `docs_catalog.py`, `cli_update.py`, `composition.py`, `config.py`, `errors.py`, `engine_guard.py`, `error_docs.py`, `file_integrity.py`, `flow_selectors/`, `update_check.py`, `exceptions.py`, `image_batch.py`, `movie_manifest.py`, `observability.py`, `paths.py`, `profile_store.py`, `refresh_resolver.py`, `telemetry.py`.
- Command surface: `gflow auth` (login/open/status/renew/list/use/logout/accept-upload-terms — `open` opens an existing profile interactively without auto-closing, and exits 2 outside a terminal; `accept-upload-terms` lets the account owner record Flow's one-time video upload terms in a profile, from a terminal only, never from an agent; `renew` refreshes saved sessions headlessly, no sign-in), `gflow credits` (user/list — Veo balance; read from flow.google.com's own balance reply, #795 — directly, with no browser, when the direct read is on (`GFLOW_CLI_WIRE_READS`; off by default on macOS, skipped while any proxy is configured) and the profile's saved session is accepted, otherwise in the profile's browser, #1229; read-only unless `--refresh`, which renews signed-out sessions first), `gflow voice` (`tts TEXT --out-file PATH`; sends text to Edge or Gemini TTS, no Flow credits) and `gflow audio` (`generate PLAN` generates the sound effects of a TOML plan from ElevenLabs (`ELEVENLABS_API_KEY`), Google Flow Music (`source = "flow-music"`, after `gflow auth login --music`) or free Openverse clips (`source = "openverse"`), keeps existing files unless `--force`, `--dry-run` needs no key, `--max-credits` caps the summed ElevenLabs and Flow Music cost, writes `manifest.json` with each sound's provenance; MCP twin `gflow_generate_audio`, #1797; `narrate` is deprecated), `gflow image` (t2i/i2i/batch/upload/upscale, `layers` and `svg` (Nano Banana 3 layer decomposition and layered SVG on flow.google.com, paid Google AI plan, 0 Veo credits; MCP twins `gflow_decompose_image_layers` / `gflow_generate_svg_layers`; `pptx` converts SVG files into an editable .pptx locally, credit-free, `[pptx]` extra, MCP twin `gflow_svg_to_pptx`), and `generate` (alias `gen`), which resolves to t2i or i2i from the inputs; `t2i`/`i2i` take `--provider gemini` to generate over Google's Gemini API, billed to the user's own `GFLOW_CLI_GEMINI_MEDIA_API_KEY`, with no Flow profile or browser; MCP twin is the `provider` argument of `gflow_generate_image`), `gflow video` (t2v/i2v/r2v/chain/extend/edit/upscale/seam/assemble/transcribe/captions, and `generate` (alias `gen`), which resolves to t2v/i2v/r2v from the inputs and refuses a frame plus `--ref` with exit 2 — `extend` continues an existing clip past Flow's 8s ceiling, server-seeded from the source so the join is continuous; `edit` edits an existing clip or local video with a prompt on flow.google.com (MCP twin `gflow_edit_video`); `seam` reports matching cut times in overlapping local clips (MCP `gflow_video_seam`), `assemble` joins local or locally catalogued clips with optional music/voiceover, credit-free, normalizing to the first clip's size and frame rate; `transcribe` exports SRT through a configured OpenAI-compatible endpoint; `captions` burns subtitles locally, credit-free; `upscale` exports to 4K (Ultra, spends credits), 1080p, 720p, or 270p GIF; no `batch` subcommand; loop `gflow video t2v`/`i2v` from the shell for generated multi-clip runs), `gflow character` (create/list/show/rm/voices — reusable project-scoped Flow Character entities), `gflow scene` (create/show — Add Clip / Scenes, with `create --out-file` for credit-free server-side extended video), `gflow instructions` (persistent Agent-Mode brief cards — add/list/enable/disable/rm/apply/toggle-mode, credits-free, `--project` required), `gflow movie` (run/template — multi-scene manifest pipeline; MCP twin `gflow_movie_run`, resumable by `run_id`, cap required, #1459), `gflow tools` (list/show/run — prompt-rewriting tools, also `--tool` on generation commands), `gflow data` (catalog queries and stats; `data usage` counts the images gflow generated per Flow daily-limit pool with the estimated reset, from the catalog only, MCP twin `gflow_image_usage`, #2000; `data media ID --check` reads Flow's own generation state and the local copy state without downloading or spending credits, MCP twin `gflow_check_media`; without `--check` it prints the original prompt, the submitted prompt and each `--tool` step, MCP twin `gflow_show_media`, #2237; top-level aliases `gflow download` and `gflow generations list/show/purge`), `gflow media` (`trash ID --yes` / `restore ID` — move a generated or uploaded item to Flow's Trash and back, 0 credits), `gflow collection` (list/create/move/rename/delete — Flow project folders, 0 credits, local files follow; `--collection` on `image t2i`/`i2i`/`generate`/`upload` files images there; MCP twins), `gflow telemetry` (on/off/status/show; uploads weekly usage totals after the notice), `gflow config` (list/get/set/unset/path — reads and writes the `.env` files gflow loads, `<home>/.env` and, with `--local`, `./.env`; validates as start-up does, masks secrets, `--show-origin` names where each value comes from; secrets come from a hidden prompt or `--stdin`, never argv; `GFLOW_CLI_PROFILE` and `GFLOW_CLI_TELEMETRY` run `gflow auth use` and `gflow telemetry on|off`; still runs when a bad `.env` value stops every other command, so it can repair it; MCP twin is the read-only resource `gflow://config`, writes are CLI-only), `gflow docs` (browse the bundled documentation — bare lists every topic, `gflow docs <topic>` prints one as Markdown, `gflow docs --search TERM` searches all of them; there are **no** `list`/`print`/`search` subcommands — read-only, offline; MCP twin is the resources `gflow://docs`, `gflow://docs/{topic}`, and `gflow://docs/{topic}/{section}` for published docs, while `--search` stays CLI-only), `gflow feedback` (`[INCIDENT_ID] [--json]` — drafts a GitHub issue from the newest local incident bundle: allow-listed metadata only, flag names never values, prints the body and a URL to the prefilled Bug report form, sends nothing and cannot file; unsafe id exit 2, no bundle exit 11 naming `GFLOW_CLI_INCIDENT_CAPTURE`; MCP twin `gflow_feedback` returns `{status, title, body, url}`, #1803), `gflow logs` (`clean [--file PATH ...] [--dry-run | --yes]` — finds session cookies, tokens and signed links in saved logs, by default those Claude Desktop keeps of gflow, and removes them, keeping the logs, only with `--yes` (a dry run is the default); exit 33 while any remain; deliberately no MCP twin), `gflow doctor` (read-only pre-flight diagnostic, exit 33 = findings present; `--composer PROJECT_ID` opts in to a browser read of which composer Flow serves, clicking nothing on the project page, MCP twin `gflow_doctor_composer`, #1386), `gflow update` (self-update through the installer that put it here — uv tool / pipx / pip; `--check` only reports; source installs refused, exit 11; deliberately no MCP twin), `gflow project`, `gflow models` (list/show — bare is `list`; plain `gflow models` already reads live retirement dates from Flow's `HTrJv` catalog once a day through the default profile (its cookies, no browser), with a 24 h per-profile snapshot and the static table as fallback; `--profile` picks another profile and `--refresh` forces a read; `provenance` is recorded in `--json`; a family whose date slot is absent or unreadable keeps the static date, while a slot Flow sends as a literal null withdraws it (no warning), so a retirement date can differ from the static table; `show <id> --json` is one `gflow_list_models` entry), `gflow --help --json` (the whole command tree as JSON, #1203), `gflow capabilities` (no call to Flow; yes/no/partial/unknown per capability; MCP twin is the resource `capabilities://self`, docs/CAPABILITIES.md), `gflow request-key -- <generation command>` (canonical form and SHA-256 key of a request, so its spellings compare equal; different keys do not prove different requests; runs nothing; `canonical.py`; a new option on a covered verb must be classified in `tests/test_canonical_request.py`; no MCP twin), `gflow cancel <id>` (local abort of a queued job: queued or claimed-not-submitted -> `cancelled`, exit 0, nothing charged; already submitted by a gflow worker -> `abandoned`, exit 22, Flow cannot cancel it and may still charge it; MCP twin is the protocol method `tasks/cancel`), `gflow reconcile <id>` (settles an `indeterminate` or `abandoned` single image/video job from one browser-free read of its Flow project, matched by media id only; 0 credits, submits and downloads nothing; completed or failed is recorded, exit 0; running or unknown leaves the job as it is, exit 26; MCP twin `gflow_reconcile_task`, #1199), `gflow run` (JSON image-batch config; a row may generate from an earlier row with `"ref": "batch:N"`, referenced in place, no upload, or from a local image file, uploaded once per run), `gflow mcp` (run/setup — stdio MCP server), and `gflow serve` (Streamable HTTP at `/mcp`; `--transport sse` is deprecated; local input files only from the output directory and `GFLOW_CLI_MCP_INPUT_DIRS`, else `400`; also an OpenAI-compatible `POST /v1/images/generations` and `POST /v1/images/edits` (image-to-image) over `gflow_generate_image`, Flow image models only, plus a static `GET /v1/models` listing them (#1365, #1830), `b64_json` responses, OpenAI-shaped errors, #1365).
- Billed video commands accept `--max-credits` (default `GFLOW_CLI_MAX_CREDITS`) and MCP `max_credits`; they enforce Flow's own quote before submission and refuse unreadable quotes with exit 45.
- Works with any Google account that has Flow access. All generations bill against the user's own Google account.

## Browser use (architectural reality)

gflow-cli exists for automation, so the browser is used only where it is strictly necessary.
In v0.126.0:

- **Measured request shapes go over direct HTTP.** Chrome starts headless only to mint the
  reCAPTCHA token (text-to-image, image-to-image with a measured image-reference shape
  (#933/#1906) or one saved character, `gflow run` image rows without a reference, text-to-video at measured settings,
  image-to-video from a local start frame, a 1080p or 720p video upscale, a 2K image upscale, `image layers` and `image svg` (their success path measured on a paid-plan account by the contributor); `serve` and `mcp run` follow the same rules).
  An unbilled `PUBLIC_ERROR_UNUSUAL_ACTIVITY` refusal is retried once from a new headless process
  (an image upscale retries headed under `auto`).
- **Two project surfaces can skip the browser.** With `GFLOW_CLI_WIRE_WRITES=1` (off by
  default), a standalone `gflow project create` sends Flow's create RPC (`jHPbke`) with no
  browser when Flow accepts it, under the default `direct_http` transport unless
  `GFLOW_CLI_FLOW_HOST=labs.google` (#1798); a refusal falls back to a headed browser.
  `gflow data sync --names` on flow.google.com reads Flow's project list
  (`UpteDb`) with no browser (#1799).
- **`video extend` on flow.google.com drives Flow's UI in a headless browser** under `auto`
  (a billed headless run was measured, #1554); the kill switch keeps it headed.
- **`media trash` / `media restore`** send `pGCYOe` with no browser when the direct read is available;
  their page-side fallback clicks nothing and runs headless under `auto` (measured, #1554).
- **`image i2i` with one local `--ref` file** in an existing project, on a request that would go
  direct once the file is uploaded, launches headless under `auto`, including the UI fallback (measured, #1554).
- **`image upload --project`** uploads into an existing project with the same write and follows the
  `image i2i --ref` row: headless under `auto`, by decision (#1200).
- **`image upscale` goes over direct HTTP:** `SPrCad` with a token minted headless (2K measured on
  two accounts, 0 credits; 4K and 8K each measured once on one Ultra account, #1592). One account refuses a headless
  token for it, in the page and direct alike, so under `auto` a refusal is retried once headed; the
  download menu (headed) remains for the kill switch and a request that could not be sent.
- **`video upscale` of a clip with a workflow id and a 16:9 or 9:16 aspect** (from the project
  listing `Zzl0ze`, read first with no browser while the direct read is on, which wins over a local
  catalog row it does not confirm, #1900; else from the local catalog) goes over direct HTTP:
  1080p and 720p-of-360p through `p0UkFb` (token minted headless), the 720p original and the 270p
  GIF (`QZasKb`) read with no token (measured, 0 credits, spike 2026-12-07). With
  `GFLOW_CLI_WIRE_READS` on, the token-free reads (270p, the 720p original, an export Flow already
  holds) run with **no browser at all**, from the saved cookies (measured on two accounts,
  2026-12-08). 4K goes direct by decision, not measured (no Ultra account); a credit cap or a
  refusal before acceptance keeps it on the menu, and so does a clip whose catalogued workflow and
  aspect the listing did not confirm (resolved from it, the listing unread, or the direct read off). Other clips drive the download menu headless at
  720p / 270p / 4K (#1554).
- **A credit-capped `video t2v` of an explicit measured key** reads Flow's quote in a headless
  browser under `auto` (measured, #1554); other capped videos stay headed.
- **`video r2v` from one local image** drives Flow's composer in a headless browser under `auto`
  (measured, #1554); more references, a saved asset or a character stay headed.
- **A plain `movie run`** (no characters, no instruction cards) drives its scenes headless under
  `auto` (measured, #1554).
- **The remaining UI surfaces stay headed** (`ui_automation`: `image batch`, `movie run` with characters or instruction cards, other r2v, edit, end-frame i2v,
  1080p menu upscale, scene/character create, instructions,
  credit-capped video other than a text-to-video of an explicit measured key; on an account served flow.google.com, gflow cannot drive
  instructions or scenes yet in either mode, #639; `character create --face-prompt` runs there in Flow's
  character editor, headed, #1587). Each was measured in #1554;
  the agent-only composer, recognised only after the page loads, runs in the browser the command
  launched and is unmeasured headless (no account is served it, #799).
- **`auth login`** is interactive and needs a display once; `auth renew` and the credits read
  were already browserless or headless.
- **`auth accept-upload-terms`** opens Flow headed once per profile; the account owner runs it
  in a terminal (headless persistence of the value is unmeasured).
- **`auth open`** opens an existing profile headed without auto-closing, holding the profile lock
  until the window closes or `Ctrl-C` is pressed.
- `GFLOW_CLI_BROWSER_VISIBILITY=auto|headless|headed` (default `auto`) selects the mode;
  `GFLOW_CLI_HEADLESS` is a deprecated alias that `gflow doctor` flags. Per-command list:
  [docs/BROWSER_MODES.md](docs/BROWSER_MODES.md).
- **Unmeasured:** macOS, Linux, and accounts Flow serves on labs.google. The headless browser
  announces `HeadlessChrome`; it is not stealth.

Evidence: [the direct video and headless mint spike](docs/superpowers/spikes/2026-11-27-direct-video-and-headless-mint.md)
(#1371). How the product worked before v0.108.0, and why:
[ARCHITECTURE § Before v0.108.0](docs/ARCHITECTURE.md#before-v01080-a-headed-browser-for-generation).

## Dev environment tips

- `gflow setup` is the local, zero-credit onboarding wizard. `--non-interactive` runs
  diagnostics without prompting. Keep `install.sh`, `install.ps1`, the release commands
  in `scripts/ci/installer_release.py` and the installer smoke tests aligned.

- `uv sync` then `uv run playwright install chromium`. No global Python install needed.
- Copy `.env.template` to **`.env`** — either in the directory you run `gflow` from (project-local) or at `$GFLOW_CLI_HOME/.env` (machine-wide); on conflict the CWD one wins. It documents every env var. Both are gitignored; never commit either. `gflow config set KEY VALUE` writes one with validation (`--local` writes `./.env`; `GFLOW_CLI_PROFILE` and `GFLOW_CLI_TELEMETRY` refuse `--local`, because `gflow auth use` and `gflow telemetry` store them outside both files), and `gflow config list --show-origin` shows which file each value came from.
  **Not `.env.local` — nothing loads that file by default.** `config.py::_env_files()` returns `<home>/.env` and `./.env`, or `<home>/.env` and the file named by `--env-file PATH` / `GFLOW_CLI_ENV_FILE`, which replaces `./.env`, so `GFLOW_CLI_*` settings put in `.env.local` are silently ignored and `get_settings()` reports the default as though you had set nothing. Keeping a `.env.local` for credentials **you** read by hand (e.g. `SONAR_TOKEN`) is fine — it is only wrong as a home for gflow's own settings.
- Output goes to `./tmp/` for scripts/tests or `$GFLOW_CLI_OUTPUT_DIR` for CLI outputs (defaults to `gflow-cli` in your platform's Downloads folder, typically `~/Downloads/gflow-cli`).
- One-time auth: `gflow auth login --browser chrome` (recommended — a real-Chrome profile is what generation runs need; the default `--browser auto` can also pick the internal strategy, and generation later fails fast on profiles created with a non-chrome strategy).
- Use `/gflow:status` to see the current task before starting work; `/gflow:known-issues` before touching auth or reCAPTCHA code paths.

## Testing instructions — The Impeccable Routine

Run these gates in order before every commit:

```bash
export PYTHONUTF8=1          # Windows PowerShell: $env:PYTHONUTF8 = "1"
uv run python scripts/ci/check_repo_hygiene.py
uv run python scripts/ci/check_size.py
uv run python scripts/ci/check_doc_links.py
uv run python scripts/ci/check_website_docs_pii.py
uv run python scripts/ci/generate_website_docs.py --check
uv run python scripts/ci/check_council_memory.py
uv run python scripts/ci/generate_plugin_skills.py --check
uv run python scripts/ci/check_commit_trailers.py
uv run ruff check src tests
uv run ruff format --check src tests
uv run pyright src
uv run python -m pytest -q --cov=gflow_cli
```

Or invoke the wrapper: `/gflow:check` — **prefer it.** This list is the mechanical subset;
the skill additionally carries the **step 1b surface blast-radius sweep** (MCP↔CLI parity and
the five other mirror axes), which no command here can check and no CI gate can see.

> **Do not trim this list again.** It previously omitted
> `generate_website_docs.py --check`, so an agent following AGENTS.md instead of the skill
> shipped a stale `website/docs/` mirror to a green local run and a red CI (#626 session,
> 2026-09-02). Two lists that disagree means the shorter one is silently wrong. It
> happened again with `generate_plugin_skills.py --check`: an edit to
> `skills/gflow-cli/SKILL.md` passed every gate here and failed CI, because the plugin
> ships a byte copy of that file (#988, 2026-10-26). The CI workflow is the source; this
> list follows it.

- Use `pytest -m "not live and not e2e and not smoke"` locally; full suite OOMs on small dev machines. Scope to changed dirs; trust CI for the full sweep.
- **Parallel runs (`pytest-xdist`):** add `-n 8` (or `-n auto`) to cut the offline suite from ~390 s to ~200 s. Every worker is a full process, so cap `-n` on a small machine. CI runs `-n auto --dist worksteal` (the default `load` pinned one 85-test file to a single worker; add `--dist worksteal` locally too). A test that passes alone but fails under `-n` shares state with another test: **fix the shared state** (two measured cases: `tests/mcp/conftest.py` and `test_every_shipped_skill_is_byte_identical_to_its_source`). If two tests genuinely need the same exclusive resource (a fixed port, a file lock), mark both `@pytest.mark.xdist_group("<resource>")` — but a group is honoured only under `--dist loadgroup`, and CI's `worksteal` ignores it, so a mark alone does not serialize them in CI. Nothing uses one today; whoever adds the first must also switch CI to `loadgroup` (and re-measure) or guard the resource another way.
- TDD is non-negotiable. Coverage floor: 90% overall and on new code (target: 95%).
- Documentation is a first-class deliverable. Every behavior, workflow, config, or operator-facing change must update the relevant docs or state why no docs changed in the PR/checklist. `scripts/ci/check_doc_links.py` is a merge gate.
- **A PR is not done until its SonarCloud gate is green (≥ 90% coverage, target 95%, zero new issues).** The twelve gates above are local/pre-commit; SonarCloud is server-side and runs in CI (`sonar.qualitygate.wait=true` → a red gate turns the `SonarCloud analysis` check red). Before calling a PR merge-ready, verify it with `/gflow:sonar <N>` (it is skipped on fork PRs — maintainer-checked there).
- **E2E is the decisive layer, and it is required for every behavior change that touches a Flow surface.** Run the `tests/e2e/` test that covers the change, or write one — offline-green proves only that *our* code does what we think, never that Flow still behaves as captured. `/gflow:live-verify` does **not** satisfy this: it drives CLI commands by hand into a gitignored note and never runs `pytest -m e2e`. The two are complementary — an e2e test is a re-runnable regression, a live-verify ledger is a narrative record. A change touching no command behaviour, feature or Flow surface (docs, and internal refactors that change no exit code, output, help text or file a user sees) is out of scope — say so explicitly rather than leaving it blank. Anything else follows the **Iron Law** above: run it, or name the external blocker that stops you. "A maintainer will run it" is a handoff, not a verification, and is only available once the blocker is named.
- E2E tests require `GFLOW_CLI_E2E_PROFILE` and `-m e2e` (excluded from the default `addopts`, so they never run by accident). Cost sub-markers: `e2e_auth` (zero credits, browser only), `e2e_telemetry` (zero credits, installed wheel, no browser, no Flow account), `e2e_update` (zero credits, no browser, no Flow account), `e2e_media` (zero credits, installed wheel, local media, including video assemble and captions, no browser, no Flow account), `e2e_config` (zero credits, installed wheel, no browser, no Flow account), `e2e_image` (zero credits, daily cap), `e2e_scene`, `e2e_data`, `e2e_batch`, `e2e_character` (opt in with `GFLOW_CLI_E2E_RUN_CHARACTER=1`), the migrated refusal e2e (`e2e_image`, opt in with `GFLOW_CLI_E2E_RUN_REFUSAL=1` — it sends one corrupted reCAPTCHA token, so run it on a probe profile), the dropdown-ratio image e2e (`e2e_image`, opt in with `GFLOW_CLI_E2E_RUN_DROPDOWN=1` — requires an account served the dropdown), the slow-link project create (`e2e_auth`, opt in with `GFLOW_CLI_E2E_RUN_SLOW_LINK=1` — each test leaves an empty project), the upload consent e2e (`e2e_auth`, opt in with `GFLOW_CLI_E2E_RUN_CONSENT=1` and `GFLOW_CLI_E2E_PROJECT` — it changes the profile's video upload consent and restores it), `e2e_video` (spends Veo credits — opt in with `GFLOW_CLI_E2E_RUN_VIDEO=1`), `e2e_tts` (network TTS; zero Flow credits, no profile), `e2e_audio` (ElevenLabs, Flow Music or Openverse sounds; spends provider credits except Openverse, zero Flow credits — opt in with `GFLOW_CLI_E2E_RUN_AUDIO=1`, plus `ELEVENLABS_API_KEY` for ElevenLabs or `GFLOW_CLI_E2E_FLOW_MUSIC_PROFILE` for Flow Music), `e2e_gemini` (Gemini API images; bills the paid Gemini key, zero Flow credits, no profile, not in CI — opt in with `GFLOW_CLI_E2E_RUN_GEMINI=1` and `GFLOW_CLI_GEMINI_MEDIA_API_KEY`). Redact account identifiers and any token or cookie value before pasting output into a PR.
- Live tests (`@pytest.mark.live`) opt in via `GFLOW_LIVE=1`.
- `tests/e2e/test_direct_video_mcp_e2e.py::test_mcp_image_dropdown_aspect_returns_that_shape` additionally requires `GFLOW_CLI_E2E_RUN_DROPDOWN=1` and an account served Flow's aspect dropdown; accounts without it refuse the nine dropdown ratios.

## Code style

- Type hints everywhere; `pyright` strict on `src/gflow_cli`.
- Structured logging only (`structlog`) — **never** raw `print()` or `import logging` in `src/`.
- Errors as RFC 9457 Problem Details with stable per-class exit codes (3–47 by default; `GFLOW_CLI_EXIT_CODES=2` opts in to the stable core that moves 4–9 to 40–44 and 8 to 3, see `docs/ERRORS.md`; e.g. 11 is `ConfigurationError` — including `ProfileLockedError` for same-profile lease contention, 16 is the `DataStoreError` family, 19 `SceneConcatError`, 20 `FrameExtractionError`, 21 `ChainPartialError`, 22 `UpscaleUnavailableError`, 25 `FlowAgentUiError`, 28 `UiModeUnavailableError`, 29 `MentionIndexUnavailableError`, 30 `QueueSchemaError`, 37 `InsufficientCreditsError`, 39 `FlowAccessUnavailableError`, 45 `CreditCapExceededError`, 46 `UploadConsentRequiredError`, 47 `ModelQuotaReachedError`). `VideoAssemblyError` is a typed local-processing error with exit 1. See `src/gflow_cli/errors.py::EXIT_CODE_MAP` for the complete mapping. Exits 33 and 80 are reserved outside that map: 33 is `gflow doctor` findings-present — a successful diagnosis, not an error class — and 80 is a partial result: an `image t2i`/`i2i` run that saved some images (#1477), a `video edit --count` run that saved some clips (#1948) or a `movie run` that delivered some scenes (#1717), see `docs/ERRORS.md`.
- 100-char line length, `ruff` configured. Imports sorted by `ruff` (isort rules).
- **YAGNI / least-code**: prefer the smallest change that works. No speculative abstractions (interface/factory with one implementation), no config or flags nobody sets, no dead constants/helpers, no reinventing the stdlib. Review carries this as its own lens — the **D14 over-engineering** dimension of [`pr-council-review`](skills/pr-council-review/SKILL.md) (baseline, always runs). Its rubric is portable; the `ponytail` plugin (see CONTRIBUTING) is an optional accelerant, not a dependency.
- **MCP & CLI Schema Symmetry**: Any updates or additions to user-facing CLI command parameters (e.g., `gflow image t2i`, `gflow video`) must be mirrored in the corresponding MCP tool definitions. Never add option/argument fields to Click commands without updating the MCP server implementation. This symmetry is enforced programmatically in CI via `tests/mcp/test_cli_parity.py` (every CLI leaf command needs a mapped MCP tool or an explicit, reasoned exemption) plus the schema checks in `tests/mcp/test_server.py`.

  **That gate now covers leaves *and their options*** (`test_every_cli_leaf_has_an_mcp_decision`,
  `test_every_cli_option_reaches_its_mcp_tool`). It still cannot see a queued-payload key that
  goes unread, a tool docstring asserting a restriction the CLI no longer has, or a twin that
  was never *run*. So MCP stays a responsibility of **every phase**, not a post-hoc checklist
  item. Each skill owns its slice:

  | Phase | Skill | Its MCP duty |
  |---|---|---|
  | 1 Triage | `issue-assessment` | Name which surfaces reproduce it — CLI, MCP, or both |
  | 2 Pre-impl | `predict` | Persona 4 scopes the MCP blast radius before code exists |
  | 3 BDD | `scenario` | **D13** — enumerate the MCP twin of every edge case |
  | 4 Plan | `plan` | **Task 6 is not optional when task 5 exists** |
  | 5 Review | `pr-council-review` | **D15** — surface parity, incl. the payload-key round trip |
  | 7 Check | `check` | **Step 1b** — the canonical six mirror axes |
  | 8 Live-verify | `live-verify` | The MCP queued path is *different code*; decide if it needs its own run |
  | 10 Release | `doc-review` | Grade `docs/MCP.md` + tool docstrings; a **false** claim blocks |

  The six mirror axes are written out **once**, in [`skills/check/SKILL.md`](skills/check/SKILL.md)
  step 1b. Every other skill cites them. Do not copy the table around — a duplicated checklist
  drifts, which is the exact failure this row exists to prevent.
- **Locale-Invariance Discipline for UI Automation**: **Never** write text-label string selectors (`has-text(...)` or multi-locale text lists) for DOM elements, overlays, announcements, menus, tabs, or buttons. All DOM selectors in `src/gflow_cli/api/transports/` must be 100% language-agnostic, anchoring exclusively on structural properties: **Tier 1 Anchors** — e.g. hyperlinks (`a[href*='changelog']`), icon ligatures (`button:has(i.google-symbols:text('close'))`), ARIA roles (`[role='banner']`, `button[data-dismiss]`), and hierarchical DOM relationships (`[role='dialog']:has(a[href*='changelog']) button`). Relying on translated display labels or maintaining multi-locale text cascades is strictly forbidden as an anti-pattern hack.

  **First measured exception: a format token that is not a word.** Flow's upscale download
  menu gives its items no attribute or icon, and their order changes, but each label carries
  a resolution token (`2K`, `1080p`) that measured identical in English and Portuguese while
  the words around it were translated (#922, `scripts/dev/spike_upscale_menu_anchors.py`).
  `migrated_upscale.menu_token_pattern` matches that token as a whole token. That is the bar
  for any further exception: no structural anchor exists, the token is measured on 2+
  locales, and a miss raises exit 23 rather than clicking the wrong item. The one refinement
  (#1338): when the menu's other items carry scale tokens but not the requested one, Flow is
  not offering that scale for the item, and that is exit 22 naming the listed scales.

  **A second, on the same bar: the duration radio's number.** The settings pane's
  duration radios carry only Angular instance counters, and their unit is translated
  (`8s` in English and Portuguese, `8 giây` in Vietnamese) while the number is not (#963,
  [spike](docs/superpowers/spikes/2026-10-10-duration-locale-and-notice-only-cookie-bar.md)).
  `migrated_composer._duration` matches the number and refuses a `4K`/`480p` sibling; a
  miss raises exit 11.

  **A third measured exception is the image aspect dropdown's ratio (#1772, #1967).**
  Use the ligature radios when `.aspect-ratio-menu-trigger` is absent. When present,
  keep that trigger separate from the model picker. Match only the whole ratio token in
  each `[role='menuitemradio']` with `_mc_settings_pane.aspect_token_pattern`. A missing
  ratio raises exit 23 before any option is clicked.

  On 2026-12-29 one account served the same 14 distinct ratios alongside additional text
  in English (`en`) and Simplified Chinese (`zh-CN`). On both pages the driver selected
  `1:1` from `9:16`, read the new ratio from the trigger and restored `9:16`. This check
  exercised the settings only. The hermetic browser regression is
  `tests/e2e/test_image_aspect_dropdown_bdd.py`.

  **A fourth, provisional on the same terms: the image resolution radio's token.** Nano
  Banana 3's settings pane renders a group of exactly two icon-free radios whose only content
  is a bare token (`1k` / `2k`, #1985; the group's aria-label is translated, so it is never
  read). Measured here on one account in one locale (the pane rendered Turkish text, 2026-12-12)
  and pinned by a hermetic browser test (`tests/e2e/test_image_resolution_bdd.py`).
  `_mc_settings_pane.RESOLUTION_TOKEN` matches the whole `<n>k` token inside the unique such
  group; no such group, a second one, or a requested token the group does not offer raises
  before any click (exit 11 or 23, `charged: no`). It stays provisional until a second locale
  measures the token.

- **Host-Membership Discipline**: say which host Flow **served**; never use host
  membership to assert a **capability**. "This account is migrated, therefore X is
  unavailable" is an inference the evidence does not support, and **"X is labs-only" is
  not merely unproven — it is unfalsifiable here.** A 2026-09-14 survey (3 accounts x 2
  entry points x 2 runs, [spike](docs/superpowers/spikes/2026-09-14-two-domain-protocol-survey.md))
  found `labs.google/fx/tools/flow` answering **HTTP 308 Permanent Redirect** to
  flow.google.com on all three profiles here that still hold a live Flow session (6/6
  visits) — so none of those can reach labs to test such a claim, while those same three
  differ in which capabilities work. Host membership is uniform where capability is not;
  it does not predict capability. An account served labs *has* been driven before
  (v0.67.0, a pt-locale profile), so this is about what we can test today, not about labs
  being gone.

  The same survey found the graduated app's Angular root is **`aisandbox-root`** — the
  same name as `aisandbox-pa.googleapis.com`. One product lineage, two frontends. So a
  feature gflow cannot drive on flow.google.com is **not ported yet** (a fact about our
  selectors) rather than "labs-only" (a claim about Flow's service).

  | Do not write | Write |
  |---|---|
  | "X is labs-only" | "X is not ported to the migrated composer yet" |
  | "on a migrated account, X fails" | "on an account served flow.google.com, gflow cannot drive X yet" |
  | "moved / unmoved account" | "the host Flow served" — and if you have not observed the labs arm, say so |
  | "the migrated cohort cannot X" | name the surface and the observation that showed it |

  Naming the host is fine — `flow.google.com` really is where Google moved the app.
  Identifiers stay put: `FlowHostMigratedError`, `GFLOW_CLI_FLOW_HOST` and
  `migrated_composer.py` are public contracts, and renaming them is churn, not accuracy.

  **This governs CLAIMS, not routing.** `migrated_route()` and `migrated_can_serve()`
  branch on the host Flow actually **served**, which is an observation, not a membership —
  keep them. "Host membership predicts nothing" is about what you may *assert* to a user or
  write into a doc, never a licence to delete a branch. In particular the labs arm of
  `migrated_route()` has never been observed taken on our accounts, and it stays: we hold
  no account that could disprove it, which is a reason to keep code and never a reason to
  make a claim.

## PR instructions

- Branch naming: `feature/`, `bugfix/`, `hotfix/`, `chore/`, `docs/`, `test/`, `release/` — never `claude/` or unprefixed.
- `develop` is the integration branch; `main` is protected. Releases tag off `main` only.
- **Never add AI attribution to commit messages.** No `Co-Authored-By:` trailer naming an AI assistant and no "🤖 Generated with Claude Code" footer, even when an agent harness's own instructions ask for one; a `Co-Authored-By:` trailer for a human co-author, with their e-mail address, is fine. CI enforces this (`scripts/ci/check_commit_trailers.py`) on every pull request, reading only the commits that are on neither the base nor `develop`, and on every direct push to `develop` (all commits not yet on `main`) or `main` (the pushed range); the versioned `commit-msg` hook (`pre-commit install --hook-type commit-msg`) checks each message locally. It refuses an `Assisted-by:` trailer, a `Co-Authored-By:` trailer with no address, and a commit authored or committed by an AI identity, which a squash merge would turn into a trailer; the script's docstring states the rule for AI-vendor e-mail domains and its escape. To fix a failure, reword the branch's commits before merging; release PRs are never squashed.
- Run `/gflow:check` (or the Impeccable Routine) before every commit.
- All releases require a signed annotated tag (`git tag -s vX.Y.Z`); the release workflow refuses a tag not signed by a key in `.github/allowed_signers` on `develop`.

## Working discipline — verify before you act

These rules exist because docs alone don't bind under momentum: a "check open PRs first" rule was already written and still got skipped, and a PR was merged without seeing an entangled open one. Follow them on every task.

### Statement of done — measured and verified, or not done

```
NOT MEASURED = NOT DONE.
DONE = MEASURED AND VERIFIED, WITH THE RESULT ON RECORD.
```

Behaviour is not decided by reasoning about it. It is measured: the command runs, its
result is read, and the command and result are recorded where a reviewer can read them.
Whoever claims a behaviour owns the measurement of it. The rules that follow:

- **No guessing words about behaviour.** "Should work", "likely", "probably", "I think",
  "expected to" and "low risk" are not findings. Write `measured: <command> → <result>` or
  `not measured`. There is no third form.
- **Done is a state with a precondition.** Closing an issue, `Closes #N`, and the words
  "fixed", "works" or "shipped" in a PR title, changelog entry, release note or hand-off
  require the measurement. Without it the work stays open: `Refs #N`, a draft PR, or a hold.
- **A blocker makes the work blocked, never done.** A named external blocker (see the Iron
  Law) explains why a measurement is missing; it does not stand in for it. A change that
  touches a Flow surface and has no measurement merges only on a maintainer's recorded
  decision, and is listed as `not measured` in the PR and the changelog with what would
  settle it.
- **Measure the claim, not a proxy.** A mock, a loopback server or an offline fixture
  measures our code against our assumption; record it as exactly that. A negative result
  (`nothing happened`, `no refusal`) counts only beside a positive control that uses the
  same method and does show the effect.
- **A measurement belongs to the tree it ran on.** Record the command, the date, the commit
  and the result, without account identifiers or tokens. A later commit that changes the
  measured path voids it.

### The Iron Law — done means verified by a run

```
IF YOU TOUCHED A COMMAND, A FEATURE, OR A FLOW SURFACE,
YOU RUN ITS E2E TEST. NO RUN = NOT DONE.
```

Not "tests pass". Not "the gates are green". Not "it's a thin wrapper over code that
is already covered". **A run, against the real thing, that you watched.** Offline green
proves our code does what we think it does; it cannot prove Flow still behaves as
captured, and it cannot prove the surface an agent or a user actually calls is wired to
the code under test. Everything not exercised is unknown, and unknown ships as a bug.

If no e2e test covers the change, **write one** — that is part of the change, not
follow-up work. For a bug, the lane that gets you there — spike → debug → BDD → TDD →
fix → e2e, and which steps a given bug may skip — is
[`skills/issue-resolve/SKILL.md`](skills/issue-resolve/SKILL.md) § The Bug Lane. It is
written once, there; this section states the law, that one states the route.

**The only permitted reason not to run it is a named external blocker** you cannot remove: an
exhausted API quota, hardware you do not have, an account you do not control, a cohort
Google has not put you in. Write the blocker down. It leaves the work blocked, not done
(see the statement of done above). Then these are **not** blockers, and
naming one is a rule violation, not a caveat:

- "I didn't get to it" · "it's covered by unit tests" · "it's a thin adapter"
- "the CLI path is verified and it shares the service"
- "recorded, not omitted"

That last one is the dangerous one, because it is a **good** convention being misused.
Recording an unverified item beats silently dropping it — but it is a record of a
blocker, never a substitute for a run. **Listing something as unverified that you could
have verified is the same failure as omitting it, plus a false paper trail.**

> **This law is written from the failure it prevents.** v0.69.0 shipped with two items
> under "Not verified": the MCP twin of the credits path, and 5 of 19 skill-benchmark
> tasks. Asked why we were going blind, both were verified **within the hour**. The MCP
> twin was a $0 read-only test — 3 assertions, 58 seconds, and it is now
> `tests/e2e/test_credits_mcp_e2e.py`. The 5 tasks ran on a model whose quota was still
> open, against a control run to separate model weakness from skill weakness, and
> exposed **four real defects** that the words "recorded, not omitted" had made invisible.
> Neither was ever blocked. Both were labelled instead of run.

### The second law — MCP parity is not a chore, it is the contract

```
EVERY USER-FACING CLI CAPABILITY HAS AN MCP TWIN,
OR A RECORDED REASON IT DOES NOT.
```

The CLI and the MCP server are two doors onto one product. A capability behind only one
of them is not "mostly shipped" — for whoever is standing at the other door it does not
exist, and nothing tells them so. Agents cannot read a `--help` they were never given;
they discover a missing option by getting the wrong result.

Parity is **not** satisfied by a command existing. It has to hold at every level the two
surfaces can drift apart: the leaf, **its options**, the queued-payload keys the worker
reads back, and the tool docstring's claims about what the CLI does. The canonical list
is the **six mirror axes**, written out once in
[`skills/check/SKILL.md`](skills/check/SKILL.md) step 1b and cited from everywhere else —
never copied, because a duplicated checklist drifts, which is the failure it exists to
catch.

**A twin is a separate surface, so the Iron Law applies to it separately.** Verifying the
CLI path does not verify the MCP path. They share a service, and the service was never
the risk — the adapter is. Run both.

Where a capability is deliberately CLI-only — an interactive login, a destructive local
operation, a long-running billed job with no way to take consent — that is a legitimate
answer. **Record it with its reason** in `tests/mcp/test_cli_parity.py`, and revisit the
reason when whatever justified it changes.

> **Written from a live gap.** `--reference-entity` exists on four leaf commands and no
> MCP tool exposes the concept at all, while the whole `gflow character` group sits
> exempt as "not yet ported". The product's entire **identity axis** — create a
> character, attach a character — is therefore unreachable over MCP, and the parity gate
> reported full compliance throughout, because it only ever checked that leaves were
> *mapped*. Found by an option-level sweep, filed as #689, and the gate now checks
> options too.

- **Check what's already in flight before coding a fix, opening a PR, or merging.** Run `gh pr list` and `git ls-remote` first — another open PR may already touch the same issue or files. Reconcile against it; don't re-derive "the only thing left" from a stale handoff. (A `PreToolUse` hook also surfaces same-issue open PRs at `gh pr create`/`merge` time, but treat that as a backstop, not a substitute for looking.)
- **Truth is the CLI and running the code — not IDE/LSP "reminder" diagnostics.** Editor / `pyright`-in-worktree warnings go stale for an entire session and throw false positives (especially across multiple worktrees). Confirm with `ruff` / `pyright` / `pytest` from the terminal — or trust the worktree's own venv — never an IDE squiggle.
- **Verify third-party runtime behavior empirically before wiring it in.** Don't assume how an external library, API, or browser actually behaves — exercise it once and observe, then build on the observed contract.
- **A claim you have not run is not a finding — it is a guess with formatting. We measure; we do not guess** (see the statement of done). Confidence labels are not evidence: do not grade an unrun claim as "likely", "probably correct" or "low risk" and move on. Where a genuine external blocker stops the run (see the Iron Law), keep the issue open, reference it with `Refs #N` (not `Closes #N`), ship diagnostics rather than a blind fix, and hand it to whoever can reproduce it — naming what would settle it.
- **This project reverse-engineers a blackbox.** gflow-cli doesn't own Google Flow — it drives real Flow through inspected HAR/DOM/browser-log behavior. Offline checks (types, lint, unit/BDD tests) verify *our* code does what we think it does; they cannot verify Flow still behaves the way we captured it. Every feature that touches a generation path is **live-verified**, not just offline-tested, before it's called done — see `/gflow:live-verify`.

## Standard Workflow Sequence

All AI agents and harnesses working on `gflow-cli` follow this standard 10-phase pipeline from issue discovery to public release:

> **Plans, scenarios, specs and spike records stay out of the repository.** They are written
> to `.local/plans/<date>-<slug>/` (`PLAN.md`, `SCENARIO.md`, `SPIKE.md`, specs) in the main
> checkout. `.local/` is untracked and every worktree of the clone shares it. They are working
> material, written for the session that produced them, not project documentation for an
> outside reader. A finding that users or contributors need goes into the project document
> it concerns (`docs/ARCHITECTURE.md`, `KNOWN_ISSUES.md`, a docstring), in formal prose.
> Spike *scripts* (`scripts/dev/spike_*.py`) stay committed tooling. Committed files never
> link into `.local/`. The files already tracked under `docs/superpowers/{plans,specs,spikes}/`
> stay; adding one fails `scripts/ci/check_repo_hygiene.py` in CI and the local pre-commit
> hook. This holds for every harness. Each skill below cites this paragraph instead of
> restating it.

| Phase | Skill / Command | Purpose | Output Artifact |
|---|---|---|---|
| 0. Spike | `/gflow:spike <question>` | Evidence from the live surface (DOM / network / HAR) whenever a claim of absence is in play | `scripts/dev/spike_*.py` + `.local/plans/<date>-<slug>/SPIKE.md` (untracked) |
| 1. Triage | `/gflow:issue-assessment <N>` | Read-only issue analysis & root cause hypothesis | `issue_assessment_<N>.md` |
| 1b. Root cause | `superpowers:systematic-debugging` (the **Bug Lane**, [`skills/issue-resolve`](skills/issue-resolve/SKILL.md)) | Turn the triage *hypothesis* into a proven cause at `<file>:<line>`, then grep every caller so the fix lands at the root | Root cause + the callers it covers |
| 2. Pre-Implementation | `/gflow:predict <proposal>` | Adversarial audit (D14 YAGNI, security, risks) | GO / CAUTION / STOP verdict |
| 3. BDD Scaffolding | `/gflow:scenario <feature>` | Edge-case explorer & BDD Gherkin spec | `Scenario:` blocks + the binding its **surface** dictates: a browser-only scenario is tagged `@e2e @e2e_<tier>` and bound from `tests/e2e/`, everything else stays offline in `tests/features/` |
| 4. Implementation Plan | `/gflow:plan <feature>` | Task-by-task atomic implementation plan | `.local/plans/<date>-<slug>/PLAN.md` (untracked) |
| 5. Council Review | `/gflow:pr-council-review` / `llm-council` | Multi-dimensional audit across 6 core dimensions | Consensus verdict report |
| 6. Task Execution | `/gflow:status` | Track unchecked tasks during TDD execution | Next unchecked task |
| 7. Pre-Commit Quality | `/gflow:check` | The Impeccable Routine (hygiene, ruff, pyright, pytest) | All green local checks |
| 8. E2E + Live Verification | `pytest -m e2e` → `/gflow:live-verify` | The e2e suite against a live profile, then the 5-layer proof against real Flow transport | Pasted e2e result + `docs/LIVE_VERIFICATION_vX.Y.Z.md` |
| 9. PR & Issue Close | `/gflow:issue-resolve <N>` | PR, SonarCloud 0-issue gate, merge to develop | Closed GitHub issue |
| 10. Release Pipeline | `/gflow:release` | Version bump, signed tag (`git tag -s`), PyPI publish. **Internally gates on `/gflow:changelog` → `/gflow:check` → `/gflow:live-verify` → `/gflow:doc-review`; a failure at any of them is a STOP, not a warning.** | Shipped release & back-merge |

### Pipeline Continuation Mandate

Every AI agent executing any phase of this pipeline MUST proactively state the completed phase result and explicitly recommend/announce the exact next sequential phase to the user. Never stop passively after a phase completes without identifying the next step.

| Current Phase | Completed Artifact / Gate | Next Sequential Phase & Command |
|---|---|---|
| Phase 1: Triage | `issue_assessment_<N>.md` | ➔ Phase 1b: Root cause (`superpowers:systematic-debugging`) — skip only when the cause is already proven, and say so |
| Phase 1b: Root cause | Proven cause at `<file>:<line>` + its callers | ➔ Phase 2 (`/gflow:predict`) **if the fix touches a transport, auth, selectors or a schema** — a proven cause does not make the remedy safe; otherwise straight to Phase 3: BDD Scaffolding (`/gflow:scenario`), written at the **root**, not the symptom |
| Phase 2: Pre-Implementation | Verdict `GO` or `CAUTION` | ➔ Phase 3: BDD Scaffolding (`/gflow:scenario <feature>`) |
| Phase 3: BDD Scaffolding | `Scenario:` blocks & test scaffold | ➔ Phase 4: Implementation Plan (`/gflow:plan <feature>`) |
| Phase 4: Implementation Plan | `PLAN.md` created & approved | ➔ Phase 6: Task Execution (`/gflow:status`) |
| Phase 6: Task Execution | All plan tasks checked | ➔ Phase 7: Pre-Commit Quality (`/gflow:check`) |
| Phase 7: Pre-Commit Quality | All quality gates green | ➔ Phase 5: Council Review (`/gflow:branch-review` or `/gflow:pr-council-review`) |
| Phase 5: Council Review | Consensus 🟢 GREEN | ➔ Phase 8: E2E + Live Verification (`pytest -m e2e`, then `/gflow:live-verify`) or Phase 9 (`/gflow:issue-resolve <N>`) |
| Phase 8: E2E + Live Verification | e2e result + `LIVE_VERIFICATION_vX.Y.Z.md` | ➔ Phase 9: Issue Resolve & PR (`/gflow:issue-resolve <N>`) |
| Phase 9: Issue Resolve & PR | PR open & SonarCloud 0-issue gate green | ➔ Phase 10: Release Pipeline (`/gflow:release`) |
| Phase 10: Release Pipeline | Signed tag & PyPI published | ➔ Done (Release shipped & back-merged) |

## Skills reference (cross-tool)

The `skills/` directory ships installable agent skill docs in plain Markdown with YAML frontmatter. Any agent can consume them directly:

| Skill | Path | When to load |
|---|---|---|
| `gflow-cli` | [`skills/gflow-cli/SKILL.md`](skills/gflow-cli/SKILL.md) | User wants to run any `gflow` command — auth, T2V, I2V, T2I, I2I, batch |
| `spike` | [`skills/spike/SKILL.md`](skills/spike/SKILL.md) | Before asserting any absence on a live Flow surface — the first layer of investigation |
| `predict` | [`skills/predict/SKILL.md`](skills/predict/SKILL.md) | Pre-implementation adversarial analysis before any high-stakes change |
| `scenario` | [`skills/scenario/SKILL.md`](skills/scenario/SKILL.md) | Edge-case explorer after a predict GO/CAUTION |
| `plan` | [`skills/plan/SKILL.md`](skills/plan/SKILL.md) | Create a structured task-by-task implementation plan for a feature |
| `status` | [`skills/status/SKILL.md`](skills/status/SKILL.md) | Show current plan state, progress, and next unchecked task |
| `pr-council-review` | [`skills/pr-council-review/SKILL.md`](skills/pr-council-review/SKILL.md) | Multi-dimensional PR council review |
| `llm-council` | [`skills/llm-council/SKILL.md`](skills/llm-council/SKILL.md) | Wraps `pr-council-review` with external CLI reviewers (`codex` + Antigravity `agy`) for high-stakes reviews |
| `issue-assessment` | [`skills/issue-assessment/SKILL.md`](skills/issue-assessment/SKILL.md) | Triage a GitHub issue (read-only) before any fix work |
| `issue-resolve` | [`skills/issue-resolve/SKILL.md`](skills/issue-resolve/SKILL.md) | Drive an assessed issue to a test-first fix + draft PR |
| `workflow` | [`skills/workflow/SKILL.md`](skills/workflow/SKILL.md) | Handed an issue, a PR or a feature request — the entry point that orders every other skill, spec first and test first |
| `check` | [`skills/check/SKILL.md`](skills/check/SKILL.md) | Quality gates (lint/format/types/tests) before every commit |
| `changelog` | [`skills/changelog/SKILL.md`](skills/changelog/SKILL.md) | Unreleased changes + last tagged version |
| `known-issues` | [`skills/known-issues/SKILL.md`](skills/known-issues/SKILL.md) | Open/mitigated known issues — before auth/reCAPTCHA work |
| `video-production` | [`skills/video-production/SKILL.md`](skills/video-production/SKILL.md) | User wants a finished multi-shot or dialogue video (consistent actors, room, several angles, spoken lines), or clips came back with a film border, a drifting room, rushed dialogue, a person-policy refusal or exit 36 |
| `sonar` | [`skills/sonar/SKILL.md`](skills/sonar/SKILL.md) | Drive the SonarCloud quality gate to zero for a PR/branch |
| `optimize` | [`skills/optimize/SKILL.md`](skills/optimize/SKILL.md) | Make tests and CI fast without weakening them: CI 3-5 min, local suite 3 min, live e2e run in parallel |
| `live-verify` | [`skills/live-verify/SKILL.md`](skills/live-verify/SKILL.md) | Pre-flight state check at start of work; live-verification against real Flow before claiming done |
| `doc-review` | [`skills/doc-review/SKILL.md`](skills/doc-review/SKILL.md) | Council-driven documentation audit before a release |
| `release` | [`skills/release/SKILL.md`](skills/release/SKILL.md) | Cut a release — bump, CHANGELOG, tag, push, back-merge |

**RULE — agent-agnostic by construction.** Core skills live in `skills/<name>/SKILL.md`
and must be resolvable by ANY agent via this file. Vendor directories hold thin wrappers
only (`.claude/commands/gflow/*.md` are pointers into `skills/`); never put protocol
content in a vendor directory.

**Codex CLI / desktop app:** install the repo's skills-only plugin from the repository root,
then start a new session:

```bash
codex plugin marketplace add .
codex plugin add gflow@gflow-cli
```

Invoke skills with Codex's `$` syntax, for example `$gflow:status`, `$gflow:check`, or
`$gflow:pr-council-review`. Codex reserves slash commands for its own command surface; the
Claude Code spelling `/gflow:*` is therefore intentionally not reproduced. The Codex IDE
extension does not currently load plugins, so IDE-only users should include the relevant
`skills/<name>/SKILL.md` directly.

**Cursor / Aider / Antigravity (`agy`):** paste or include the relevant `SKILL.md` in your system context. Note: in the `agy` TUI prompt, custom slash commands (e.g. `/gflow:pr-council-review`) are blocked by the TUI's command parser. Type them as plain text without the leading slash (e.g. `gflow:pr-council-review`, `gflow:branch-review`, or `gflow:check`) to trigger the corresponding agent skill workflow.
**Claude Code:** the `/gflow:` slash commands in `.claude/commands/gflow/` are auto-discovered when the project is open — no extra setup needed. To register a skill globally, copy the command file to `~/.claude/commands/`.
**Custom agents:** fetch `skills/gflow-cli/SKILL.md` into your knowledge base before answering gflow questions.

The SkillOpt harness at `scripts/dev/skillopt/` measures how accurately each skill guides an agent. It drives any OpenAI-compatible endpoint — OpenAI, a gateway (OpenRouter, LiteLLM, freellmapi), a local model, or Google's compat endpoint — through the project's own `GFLOW_CLI_LLM_*` settings, the same ones the prompt tools use; there is no separate provider configuration. See [`scripts/dev/skillopt/README.md`](scripts/dev/skillopt/README.md).

## Spiking a blackbox surface — the two modes

This project reverse-engineers Google Flow, so "go and look at the real thing" is a
first-class development activity, not a last resort. Two harnesses exist. **Use one of
them before writing a capture script from scratch.**

| Mode | Where | Driver | Who clicks | Use when |
|---|---|---|---|---|
| **In-process** | `scripts/dev/spike_*.py` | Playwright, via gflow's own transport | the script | you can already drive the surface, or you want to see exactly what gflow sees |
| **HAR + DOM** | [`scripts/dev/har-spike/`](scripts/dev/har-spike/README.md) | CDP-attached **real Chrome** through a pinned `agent-browser` | **a human, by hand** | the driver cannot reach the surface yet, or a capture is ambiguous and you need ground truth |

Start in-process; escalate to the HAR harness when the driver cannot get far enough to
observe anything. A hand-driven HAR is the tiebreaker. **The protocol is
[`skills/spike/SKILL.md`](skills/spike/SKILL.md) — load it before asserting any absence.**

Both write to **gitignored** output — `scripts/dev/_spike_out/` and
`scripts/dev/har-spike/artifacts/`. Captures carry Bearer tokens, cookies and prompts:
`*.har` is gitignored repo-wide, and a capture must never be committed or pasted into an
issue unredacted. Use `scripts/dev/har-spike/extract_har_summary.py` for the redacted
summary that is meant to be shared, and read it before you post it. Findings go to `.local/plans/<date>-<slug>/SPIKE.md` (see
§ Standard Workflow Sequence); the evidence that produced them stays local too.

> **The harness is vendored in for discoverability, and that is the whole point.** It
> lived in a sibling directory outside git until 2026-09-06. Being outside the repo, no
> agent could find it, nothing pinned its `agent-browser` version, and its one test ran
> nowhere. A session that day wrote three capture scripts from scratch and only learned
> the harness existed because the user said so — after concluding, wrongly, that a
> working Flow feature was impossible. Keep it in-tree, keep its data disposable.

## Where to look next

- **Architecture & target shape** → [docs/ARCHITECTURE.md](docs/ARCHITECTURE.md)
- **Mandates & routing rules** → [docs/AGENT_GUIDE.md](docs/AGENT_GUIDE.md)
- **Referencing assets** (`@Name` mention vs `--reference-entity` vs `--ref`) → [docs/REFERENCE_STRATEGIES.md](docs/REFERENCE_STRATEGIES.md)
- **Full docs index** → [docs/INDEX.md](docs/INDEX.md)
- **Known issues** (read before touching auth / reCAPTCHA) → [KNOWN_ISSUES.md](KNOWN_ISSUES.md)
- **Current task** → `/gflow:status` · **Create a feature plan** → `/gflow:plan <feature>` · **Full roadmap** → [PLAN.md](PLAN.md)
- **Release protocol** → [RELEASE.md](RELEASE.md)
- **Spiking a live Flow surface** (HAR + DOM capture) → [scripts/dev/har-spike/README.md](scripts/dev/har-spike/README.md)

## Claude Code-specific notes

[CLAUDE.md](CLAUDE.md) carries the auto-load instructions Claude Code reads natively. It cross-references this file for the universal rules; Claude-Code-specific session protocol (skills, slash commands, memory) stays in CLAUDE.md.
