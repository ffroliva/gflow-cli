# `gflow voice tts` Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Add `gflow voice tts` and the MCP tool `gflow_voice_tts`, keep `gflow audio narrate` and `gflow_narrate` working as deprecated names, and expose deprecation in `gflow --help --json`.

**Architecture:** A `voice` group holds speech; `audio` keeps music, effects and mastering. The shared CLI body stays in `cli_audio.py` and the shared MCP body stays in `mcp/audio_tools.py`, so existing test patches of `gflow_cli.cli_audio.narrate` and `gflow_cli.mcp.audio_tools.narrate` cover both names, and the new tool is registered by the module the server already imports (`mcp/server.py:294`).

**Tech Stack:** Python, click ≥ 8.2 (8.5.1 installed), FastMCP, pytest.

**Spec:** the Context section below (self-contained).

## Context

gflow groups commands as `<group> <verb>`. Speech and other sound are separate jobs in film sound
(dialogue vs music and effects), so speech gets a `voice` group beside `audio`, and the
text-to-speech verb follows the industry term `tts`, in the style of `t2i` / `t2v`. `audio narrate`
becomes `voice tts`. The old command and MCP tool keep working: the command prints a one-line
deprecation notice on stderr and is removed no sooner than 90 days after the release that ships
`voice tts`; the MCP tool `gflow_narrate` stays until 1.0 because MCP clients pin tool names.
`gflow --help --json` gains two additive per-command keys, `deprecated` and `replaced_by`, so
scripts and agents can see deprecations without parsing help text; the schema number stays 1.
`gflow character voices` (Flow Character voice presets) is unchanged.

## Global Constraints

- This file is committed as `docs/superpowers/plans/2026-12-06-voice-tts/PLAN.md`.
- Branch `feature/voice-tts` from `origin/develop` in a gflow-cli worktree; PR into `develop`. Follow the e2e rule at `AGENTS.md:149`. Public repo: formal, neutral commit messages, docs and PR body. No AI attribution in commits or the PR (gflow CI enforces it).
- Setup once: `uv sync --extra tts` (narrate's Edge provider lives in that extra).
- Gate before every commit: `/gflow:check`, or AGENTS.md's list in order (repo hygiene, size, doc links, website PII, `generate_website_docs.py --check`, council memory, `generate_plugin_skills.py --check`, commit trailers, ruff check, ruff format --check, pyright src, `pytest -q --cov=gflow_cli`). The full suite takes about 4 minutes: run it in the background.
- `voice tts` parameters are exactly `audio narrate`'s; `@spends_credits(False)`.
- Decorator order on both commands, outermost first: `@spends_credits(False)`, `@deprecated(...)` (narrate only), `@<group>.command(...)`, `@tts_options`.
- Notice, exact, printed on stderr exactly once, before the command's own output, inside the narrate callback only (never at group or import time, so `--help` and `--help --json` stay clean). The root callback may print its own stderr notices (update check, key warnings, `cli.py:219-236`) before it: `Warning: 'gflow audio narrate' is deprecated; use 'gflow voice tts'.` stdout, `--json` output and exit codes unchanged. Not implemented with click's `deprecated=` flag.
- The marker is stored as the attribute `_gflow_replaced_by`, never `deprecated`: click 8.5 has its own `Command.deprecated`, and setting it would print click's warning in `--help`.
- Help text: `voice tts` uses narrate's current docstring verbatim; narrate's docstring becomes `Deprecated: use 'gflow voice tts'. ` + that same text.
- The two commands pass distinct `cli_command` labels to `run_with_handlers`: `"voice tts"` and `"audio narrate"`.
- Help-JSON (schema stays 1): every command gains `deprecated: bool` and `replaced_by: list[str] | null`. The only other change to existing records is the `audio narrate` summary.
- MCP descriptions, exact: `gflow_voice_tts` uses the current `gflow_narrate` description verbatim (it keeps "inside the configured output directory", "text is sent to the selected provider" and "Flow credits"). `gflow_narrate` becomes `"Deprecated: use gflow_voice_tts. "` + that same text. `lhm.plugin.json` gets the same two descriptions.
- `gflow_narrate` keeps its name and input schema.
- Generated trees (`website/docs/`, `plugins/gflow/skills/`) are regenerated with their scripts, never edited by hand.
- `docs/USAGE.md` keeps the `#gflow-audio-narrate` anchor (linked from `docs/INDEX.md:115` and `docs/MCP.md:97`).

## Review Focus

1. `gflow audio narrate ... --json | jq`: valid JSON on stdout, notice on stderr only. → Task 1 test `test_narrate_json_stdout_stays_parseable`.
2. Bare `gflow voice` behaves exactly like bare `gflow audio` (same exit code, help shown) on the installed click. → Task 1 test `test_bare_voice_matches_bare_audio`.
3. A fresh MCP server process lists both `gflow_voice_tts` and `gflow_narrate`. → Task 2 test `test_fresh_server_lists_both_tools` (in `tests/mcp`, no e2e marker, so it runs by default).
4. Existing clients reading help-JSON: every pre-existing key and value is unchanged except the narrate summary; only the two keys are added. → Task 1 test `test_new_keys_are_additive`.
5. `gflow audio narrate --help` and `gflow --help --json` print no notice. → Task 1 test `test_help_paths_print_no_notice`.

---

### Task 1: `voice tts`, `audio narrate` deprecated, deprecation in help-JSON

**Files:**
- Create: `src/gflow_cli/cli_voice.py`, `tests/cli/test_cli_voice.py`
- Modify:
  - `src/gflow_cli/cli_audio.py`: extract `tts_options` and `run_tts`; notice in the narrate callback; `audio` group description; narrate summary.
  - `src/gflow_cli/cli.py`: register `voice` beside `_audio_group`.
  - `src/gflow_cli/_cli_helpers.py`: `deprecated(replaced_by)` decorator, read by `command_tree` like `spends_credits`; `command_tree` emits `deprecated` and `replaced_by`.
  - `tests/cli/test_help_json.py`: `EXPECTED_TREE` + `voice tts`.
  - `tests/cli/test_out_file_deprecation.py`: add the string `"voice tts"` to `_OUT_FILE_ONLY`.
  - `tests/cli/test_cli_audio.py`: assertions on command output read `result.stdout`; the notice is asserted on `result.stderr`.
  - `tests/mcp/test_cli_parity.py`: `CLI_TO_MCP["voice tts"] = "gflow_voice_tts"`, `_OPTION_EXEMPT` gets the `voice tts` twin of narrate's `text_file` entry.
  - `tests/mcp/test_capabilities.py`: `COMMAND_CAPABILITY["voice tts"]` = narrate's capability.
  - `docs/USAGE.md`: group overview block (lines 39–40) lists `voice`; new `## gflow voice tts` section; the narrate section keeps its anchor and states the deprecation.
  - `docs/BROWSER_MODES.md`, `README.md`, `README.zh-CN.md`: browser-modes rows and the `[tts]` extra line name `voice tts`.
  - `AGENTS.md`: command-surface line.

**Interfaces:**
- Produces: `cli_audio.tts_options(fn)`; `cli_audio.run_tts(*, text, text_file, out_file, provider, voice, rate, pitch, as_json, output_format, cli_command: str) -> None` (calls the module-level `narrate`, so patches of `gflow_cli.cli_audio.narrate` apply to both commands); `cli_voice.voice` group; `cli_voice.tts_command`; `_cli_helpers.deprecated(replaced_by: tuple[str, ...])`.

- [ ] **Step 1: Write the failing tests**

```python
NOTICE = "Warning: 'gflow audio narrate' is deprecated; use 'gflow voice tts'."
def test_tts_writes_the_file(...): ...                      # patch gflow_cli.cli_audio.narrate; exit 0; called with text="hi"
def test_tts_and_narrate_print_the_same_success_line(...): ...   # compare result.stdout
def test_usage_errors_match_between_names(...): ...           # parametrized: both names x (TEXT with --text-file, neither); same exit code and same "Error:" line
def test_bare_voice_matches_bare_audio(): ...                 # exit codes equal; "tts" in voice output
def test_narrate_prints_the_notice_on_stderr_only(...): ...   # result.stderr.count(NOTICE) == 1; NOTICE not in result.stdout
def test_narrate_json_stdout_stays_parseable(...): ...        # json.loads(result.stdout)
def test_tts_prints_no_notice(...): ...
def test_help_paths_print_no_notice(): ...                    # ["audio","narrate","--help"] and ["--help","--json"]: NOTICE in neither stream
def test_help_json_marks_narrate_deprecated(): ...            # narrate: deprecated True, replaced_by ["voice","tts"]; voice tts: False, None
def test_new_keys_are_additive(): ...                         # every record's keys == the schema-1 key set | {"deprecated","replaced_by"}; only ["audio","narrate"] has deprecated True; every other record has False and None
def test_click_deprecated_flag_unused(): ...                  # no command in the tree has click's .deprecated set; "DeprecationWarning"/"(Deprecated)" absent from `audio narrate --help`
def test_tts_params_equal_narrate_params(): ...
```

- [ ] **Step 2: Run to verify they fail** — `uv run pytest tests/cli/test_cli_voice.py tests/cli/test_help_json.py -q` → FAIL (`cli_voice` missing).
- [ ] **Step 3: Implement** to the interfaces and Global Constraints.
- [ ] **Step 4: Run** — `uv run pytest tests/cli tests/mcp/test_capabilities.py tests/features -q` → PASS. (`tests/mcp/test_cli_parity.py` fails only on the missing `gflow_voice_tts` until Task 2; Tasks 1 and 2 are committed together.)
- [ ] **Step 5: Regenerate** — `uv run python scripts/ci/generate_website_docs.py` and `uv run python scripts/ci/generate_plugin_skills.py`; then both with `--check` → clean.

---

### Task 2: MCP `gflow_voice_tts`

**Files:**
- Modify: `src/gflow_cli/mcp/audio_tools.py` (`_synthesize(...)` shared body; `gflow_voice_tts` added; `gflow_narrate` description), `lhm.plugin.json` (`gflow_voice_tts` added; `gflow_narrate` description), `src/gflow_cli/mcp/instructions.py`, `docs/MCP.md`, tool counts 33 → 34 in `README.md:114,257`, `README.zh-CN.md`, `index.html:264`, `llms.txt:7`, `tests/mcp/test_no_spend.py:75` (assert `gflow_voice_tts` beside `gflow_narrate`)
- Test: `tests/mcp/test_audio_narrate.py` (extend)

**Interfaces:**
- Consumes: nothing from Task 1.
- Produces: `async def gflow_voice_tts(text: str, *, out_file: str, provider: Literal["edge", "gemini"] = "edge", voice: str | None = None, rate: str = "+0%", pitch: str = "+0Hz") -> dict[str, Any]`, same decorators as `gflow_narrate` (`@server.tool(name="gflow_voice_tts", ...)`, `@common._guarded`); both call `_synthesize`, which calls the module-level `narrate`.

- [ ] **Step 1: Write the failing tests**

```python
def test_voice_tts_matches_narrate_output(...): ...      # same dict for the same inputs; patch gflow_cli.mcp.audio_tools.narrate
def test_schemas_match_on_substance(mcp_server): ...      # both tools: property names, types, defaults, required equal (titles ignored)
def test_narrate_tool_keeps_its_schema(mcp_server): ...   # equal to the schema recorded before the change
def test_descriptions(mcp_server): ...                    # voice_tts == OLD_DESCRIPTION; narrate == "Deprecated: use gflow_voice_tts. " + OLD_DESCRIPTION
def test_fresh_server_lists_both_tools(): ...             # subprocess: start the stdio server, tools/list, both names present
def test_manifest_matches_live_tools(mcp_server): ...     # lhm.plugin.json entries for both tools: input schema and description equal the live tool's (pattern: tests/mcp/test_video_captions_mcp.py:275)
```

- [ ] **Step 2: Run to verify they fail** — `uv run pytest tests/mcp/test_audio_narrate.py -q` → FAIL.
- [ ] **Step 3: Implement** to the interface.
- [ ] **Step 4: Run** — `uv run pytest tests/mcp tests/cli -q` → PASS (parity, capabilities, manifest, README counts).
- [ ] **Step 5:** Regenerate again (Task 2 edits `docs/MCP.md`, mirrored to `website/docs/MCP.md`): both generators, then both `--check` → clean.
- [ ] **Step 6:** Full gate (Global Constraints, suite in the background) → green.
- [ ] **Step 7: Commit Tasks 1–2** — `feat(voice): add gflow voice tts and gflow_voice_tts; deprecate audio narrate and gflow_narrate`

---

### Task 3: Changelog and remaining docs

**Files:**
- Modify: `CHANGELOG.md` `## [Unreleased]`: Added (`gflow voice tts`, `gflow_voice_tts`, help-JSON `deprecated`/`replaced_by`), Deprecated (`gflow audio narrate`, `gflow_narrate`), and an `### Upcoming breaking change` subsection (heading precedent: search `### Upcoming breaking change`, about line 1150): `audio narrate` is removed no sooner than 90 days after the release that ships `voice tts`; `gflow_narrate` stays until 1.0. Also `docs/OVERVIEW.md`, `docs/CONFIGURATION.md`, `docs/INDEX.md`, `.env.template:96`, `src/gflow_cli/api/model_catalog.py:98` (comment/help text only), `skills/gflow-cli/SKILL.md`, `skills/video-production/*.md`.

- [ ] **Step 1:** `git ls-files | grep -vE "^(CHANGELOG.md|docs/superpowers/|website/docs/|plugins/gflow/)|LIVE_VERIFICATION" | xargs grep -n "audio narrate\|gflow_narrate"` — each hit names `voice tts` / `gflow_voice_tts` or states the deprecation (tests that exercise the old name are expected hits).
- [ ] **Step 2:** Regenerate website docs and plugin skills; `--check` both → clean.
- [ ] **Step 3:** Full gate (background) → green.
- [ ] **Step 4: Commit** — `docs: gflow voice tts replaces gflow audio narrate`

---

### Task 4: Live check and PR

- [ ] **Step 1:** `uv run gflow voice tts "Voice check." --out-file <tmp>/a.mp3 --provider edge` and the same with `gflow audio narrate` to `b.mp3`. Expected: both exit 0 and play; narrate prints the notice on stderr. Edge needs no key and spends no Flow credits.
- [ ] **Step 2:** `uv run gflow --help --json` shows `voice tts` (`deprecated: false`) and `audio narrate` (`deprecated: true`, `replaced_by: ["voice", "tts"]`).
- [ ] **Step 3:** Record the live run as `/gflow:live-verify` (`skills/live-verify/SKILL.md`) prescribes, and run the Sonar gate (`AGENTS.md:148`).
- [ ] **Step 4:** Open the PR into `develop` with the gate output and the live result.
