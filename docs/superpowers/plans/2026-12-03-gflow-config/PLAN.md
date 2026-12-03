# `gflow config` Implementation Plan (#1726)

> **For agentic workers:** Run `/gflow:status --feature gflow-config` to find the next
> unchecked task. Implement one task at a time, test first. Run `/gflow:check` before every commit.

**Goal:** `gflow config list|get|set|unset|path` reads, validates and changes gflow's settings in
the dotenv files gflow already loads, without hand-editing, with secrets masked and refused on
the command line.

**Architecture:** A pure key registry (`services/config_keys.py`), a dotenv file adapter that
edits one key's lines atomically and owner-only (`dotenv_file.py`, beside `winsec.py`), and a
service that resolves origins, masks, validates one field in isolation and orchestrates writes
(`services/config_store.py`). `cli_config.py` is the Click inbound adapter; `gflow://config` is the
MCP read adapter. `config.py` keeps owning `Settings`. Delegated keys (`GFLOW_CLI_PROFILE`,
`GFLOW_CLI_TELEMETRY`) are written through `gflow auth use`'s and `gflow telemetry on|off`'s code.

**Predict verdict:** CAUTION, 7/10 on every lens. Mitigations below are folded into the tasks.

**Evidence:** [spike](../../spikes/2026-12-03-config-dotenv-read-paths.md) ·
[scenarios](SCENARIO.md) (numbers `S1`–`S50` below refer to its table).

**Risk register:**

| Severity | Risk | Mitigation |
|---|---|---|
| High | A config command constructs `Settings` while a file value is invalid, so `gflow config` cannot repair the file | The service never calls `get_settings()`; it reads raw sources. The root group skips the start-up exit 11 only when the subcommand is `config` (S42) |
| High | Moving `GFLOW_CLI_PROJECT_NAME` into `Settings` would reverse the #1039 pin (`_cli_helpers.default_project` checks for an environment source) | `GFLOW_CLI_PROJECT_NAME` stays environment-only; `set` refuses it (S28) |
| High | A secret leaks: argv, error messages, unknown-key values, short-secret suffixes, proxy URLs | Argv refusal; validation errors print the pydantic message, never `input`; unknown keys by name only; last 4 shown only for 12+ characters; proxy fully masked (S1, S7, S8, S9) |
| High | `GFLOW_CLI_TELEMETRY` is also a kill switch read from both `.env` files | Its origin resolution includes the env and both files before the state file (S35) |
| High | Validation of one value is disturbed by other values | `Settings.__pydantic_validator__.validate_assignment(Settings.model_construct(), field, raw)` (measured: one field, environment ignored) (S10) |
| Medium | python-dotenv's `set_key` normalises every line ending (measured) and creates its temp file with default permissions | Own editor on `dotenv.parser.parse_stream`, random temp name, owner-only from creation, fail closed (S11–S20) |
| Medium | Alias spellings shadow each other (`AliasChoices` order wins, not file order) | `set`/`unset` remove every spelling of the field in the target file (S24) |
| Medium | Import cycle: `auth use` lives in `cli.py`, which imports `cli_config` | Extract `auth use`'s body into a helper both commands call |
| Low | `gflow doctor` exits 33 for a stray key it used to ignore | Intended (the stray key is the defect); CHANGELOG entry |

---

## File structure

### New files
```
src/gflow_cli/services/config_keys.py   key registry (KeySpec), lookup, suggestion, spellings
src/gflow_cli/dotenv_file.py            read a dotenv file; replace/remove one key's lines, atomic, owner-only
src/gflow_cli/services/config_store.py  origins, masking, isolated validation, unknown keys, set/unset of file keys
src/gflow_cli/cli_config.py             Click group `gflow config` (inbound adapter)
tests/services/test_config_keys.py
tests/test_dotenv_file.py
tests/services/test_config_store.py
tests/cli/test_cli_config.py
tests/features/config.feature + tests/features/test_config_steps.py
tests/e2e/test_config_e2e.py            installed wheel, marker e2e_config
```

### Modified files
```
src/gflow_cli/config.py                  + `locale` field (GFLOW_CLI_LOCALE)
src/gflow_cli/api/transports/ui_automation.py   read locale from Settings
src/gflow_cli/cli.py                     register group; skip start-up exit 11 + telemetry notice for `config`; auth use helper
src/gflow_cli/_errors/config.py          remediation no longer names `gflow config list-transports`
src/gflow_cli/docs_catalog.py            comment that quotes the old remediation
src/gflow_cli/mcp/resources.py           + gflow://config
src/gflow_cli/services/doctor.py         + env.unknown_keys finding, CHECK_IDS
tests/fixtures/doctor_env.py, tests/cli/test_help_json.py, tests/mcp/test_cli_parity.py, tests/cli/test_cli_docs.py
tests/e2e/conftest.py                    installed_gflow fixture moved here from test_telemetry_local_e2e.py
pyproject.toml                           + e2e_config marker
.github/workflows/ci.yml                 + tests/e2e/test_config_e2e.py in the hermetic e2e list
.env.template, docs/CONFIGURATION.md, docs/USAGE.md, docs/MCP.md, skills/gflow-cli/SKILL.md (+ plugin copy), website/docs mirror, CHANGELOG.md
```

---

## Interfaces (fixed here so parallel tasks agree)

```python
# services/config_keys.py — pure, no I/O, imports only config.Settings for the pin test's benefit
Delegation = Literal["profile", "telemetry"]

@dataclass(frozen=True)
class KeySpec:
    name: str                       # canonical env name, e.g. "GFLOW_CLI_MAX_CREDITS"
    field: str | None               # Settings field, None for keys outside Settings
    sensitive: bool = False         # masked everywhere; refused as an argument
    mask_tail: bool = True          # False: never show a suffix (GFLOW_CLI_BROWSER_PROXY)
    file_effective: bool = True     # False: environment-only, `set` refuses
    deprecated_by: str | None = None  # `set` refuses, naming this key
    delegation: Delegation | None = None
    aliases: tuple[str, ...] = ()   # other spellings of the same field (AliasChoices order)
    summary: str = ""               # one line for `list --all` / help

REGISTRY: Mapping[str, KeySpec]     # keyed by every spelling (canonical and aliases), upper-case
def lookup(name: str) -> KeySpec | None          # case-insensitive
def suggest(name: str) -> str | None             # difflib closest canonical name, cutoff 0.75
def spellings(spec: KeySpec) -> tuple[str, ...]  # (name, *aliases) in AliasChoices order
def is_gflow_key(name: str) -> bool              # name.upper().startswith(("GFLOW_", "FLOW_CLI_"))
```

```python
# dotenv_file.py
def read(path: Path) -> dict[str, str | None]
    # Values as Settings reads them (dotenv_values with its default ${NAME} expansion).
    # {} for a missing file. ConfigurationError (exit 11, path in detail) for unreadable or non-UTF-8.
def write(path: Path, names: Collection[str], key: str, value: str | None) -> bool
    # Removes every line whose key matches one of `names` (case-insensitive); when value is not
    # None, the first such line is replaced by `key=<quoted value>` (keeping that line's ending)
    # or, if none, a line is appended using the file's dominant ending. Every other byte is kept.
    # value None and nothing to remove -> no write, returns False (file not created).
    # Refuses (ConfigurationError, exit 11): symlink target; POSIX file owned by another uid;
    # owner-only cannot be applied (fail closed). Temp file: same directory, random name,
    # created owner-only (winsec.create_owner_only_file on Windows; os.open O_CREAT|O_EXCL 0o600),
    # then os.replace. Creates the parent directory if absent.
def quote(value: str) -> str
    # bare when it matches [A-Za-z0-9_./:@,+=%-]*, else single-quoted with \\ and \' escaped;
    # dotenv_values must read back exactly `value`. ValueError for CR, LF or NUL, and for a
    # ${NAME} reference (python-dotenv expands it even inside single quotes); write() raises it too.
```

```python
# services/config_store.py — never calls get_settings()
Origin = Literal["env", "./.env", "<home>/.env", "config.toml", "telemetry", "default"]

@dataclass(frozen=True)
class Entry:
    key: str             # spelling found (canonical when from default)
    value: str | None    # display value: masked when sensitive; None = unset, no default
    origin: Origin
    path: str | None     # absolute file path for file/config.toml/telemetry origins
    sensitive: bool
    note: str | None = None   # e.g. "a value in ./.env has no effect: environment-only key"

class ConfigUsageError(Exception): ...   # the CLI maps it to click.UsageError (exit 2)

def env_paths() -> tuple[Path, Path]     # (<home>/.env, ./.env) absolute, via config._resolve_home
def mask(spec: KeySpec, value: str) -> str  # "••••"+last4 if mask_tail and len>=12 else "••••"
def get(name: str) -> Entry              # ConfigUsageError (with suggestion) for an unknown key
def entries(*, include_unset: bool) -> list[Entry]   # one per canonical key
def unknown_keys() -> list[tuple[str, str]]          # (key, absolute path), names only
def validate(spec: KeySpec, raw: str) -> None        # ConfigUsageError(msg) — msg never contains raw for sensitive keys
def set_value(name: str, raw: str, *, local: bool) -> list[str]   # returns shadowing warnings
def unset_value(name: str, *, local: bool) -> list[str]
def as_json(*, show_origin: bool, include_unset: bool) -> dict[str, object]
    # {"schema": 1, "paths": {"home": "...", "local": "..."},
    #  "settings": [{"key","value","sensitive", + "origin","path","note" when show_origin}],
    #  "unknown": [{"key","path"}]}
```

Refusals raised by `set_value` / `unset_value` as `ConfigUsageError` (exit 2): unknown key;
delegated key (the CLI handles those before calling the service); `deprecated_by`;
`file_effective=False`; `GFLOW_CLI_HOME` without `local`; invalid value. File errors are
`ConfigurationError` (exit 11).

---

## Task 1 — Key registry and its pin

**What:** `services/config_keys.py` with one explicit `KeySpec` per key gflow reads.

**Files:** `src/gflow_cli/services/config_keys.py`, `tests/services/test_config_keys.py`

**Steps:**
- [ ] Red tests first (below), then the registry.
- [ ] One entry per `Settings` field (40); aliases `GFLOW_DAEMON_TOKEN`, `GFLOW_DAEMON_PORT` on their fields; `GFLOW_MCP_NO_SPEND` canonical.
- [ ] Keys outside `Settings`: `GFLOW_CLI_LOCALE` (field `locale`, added by task 3 — reference it as a field), `GFLOW_CLI_PROJECT_NAME`, `GFLOW_CLI_AUTH_BROWSER`, `GFLOW_CLI_LOG_REQUEST_HEADERS`, `GFLOW_CLI_EXPERIMENTAL_TRANSPORTS` (`file_effective=False`), `GFLOW_CLI_TELEMETRY` (`delegation="telemetry"`, field None).
- [ ] `GFLOW_CLI_PROFILE`: `delegation="profile"`. `GFLOW_CLI_HEADLESS` → `deprecated_by="GFLOW_CLI_BROWSER_VISIBILITY"`; `GFLOW_CLI_PREFER_CLASSIC`, `GFLOW_CLI_FORCE_AGENT_UI` → `deprecated_by="GFLOW_CLI_UI_MODE"`.
- [ ] `sensitive=True`: `GFLOW_CLI_LLM_API_KEY`, `GFLOW_CLI_GEMINI_TTS_API_KEY`, `GFLOW_CLI_DAEMON_TOKEN` (+ alias), `GFLOW_CLI_BROWSER_PROXY` (`mask_tail=False`).

**Tests (red first):**
- [ ] every `Settings.model_fields` name has exactly one entry; every alias in a field's `AliasChoices` is in `aliases` in the same order
- [ ] every `SecretStr` field is `sensitive`
- [ ] every `GFLOW_*` key in `.env.template` is in the registry; exclusions (`DO_NOT_TRACK`, `AWS_*`, `STORAGE_EMULATOR_HOST`) are listed with a reason
- [ ] every key read in `src/` through `os.getenv(`, `os.environ.get(`, `os.environ[` or Click `envvar=` with a `GFLOW_` literal is in the registry (a regex over the source; non-key literals excluded by name with a reason)
- [ ] `lookup` is case-insensitive and resolves aliases; `suggest("GFLOW_CLI_MAX_CREDIT") == "GFLOW_CLI_MAX_CREDITS"`; `suggest("NOPE") is None`

---

## Task 2 — Dotenv file adapter

**What:** `dotenv_file.py` (`read`, `write`, `quote`) built on `dotenv.parser.parse_stream`.

**Files:** `src/gflow_cli/dotenv_file.py`, `tests/test_dotenv_file.py`

**Steps:**
- [ ] Read text with `encoding="utf-8", newline=""`; `UnicodeDecodeError` / `OSError` → `ConfigurationError(detail=<path + reason>, remediation_hint=...)` with its own remediation (not the class default).
- [ ] Locate bindings with `parse_stream`; rebuild the text from `binding.original.string` for every other line.
- [ ] Atomic owner-only write as in the interface; `os.replace` retried once on Windows `PermissionError` (as `diagnostics.finalize` does); the temp file is removed on any failure.

**Tests (red first):** S11, S12, S13 (parametrized round trip through `dotenv_values`), S5 (`quote` raises), S14 (replace raises → original intact, no temp left), S15 (random temp names), S16 (POSIX mode, `skipif` Windows), S17 (Windows DACL, `skipif` POSIX — reuse the assertion helper the profile hardening tests use), S18 (owner-only fails → exit 11, file intact), S19 (symlink → exit 11, `skipif` symlinks unavailable), S20 (POSIX uid mismatch via patched `os.stat`), S21 (non-UTF-8 and unreadable → exit 11 with the path), S45 (unset absent key / absent file → no file created).

---

## Task 3 — `GFLOW_CLI_LOCALE` reads `.env`

**What:** add `locale: str = "en-US"` to `Settings`; `ui_automation.py:241` reads `get_settings().locale`.

**Files:** `src/gflow_cli/config.py`, `src/gflow_cli/api/transports/ui_automation.py`, `tests/test_config.py` (or the transport's test)

**Tests (red first):** S29 — the value in a `.env` reaches the transport's locale; the default stays `en-US`; an environment value still wins over the file.

---

## Task 4 — Remove the dead `gflow config list-transports` hint

**What:** `ConfigurationError._default_remediation` names a real recovery step; the `docs_catalog.py` comment and `tests/cli/test_cli_docs.py` stop quoting the old text.

**Tests:** S49 — the default remediation does not mention `list-transports`.

---

## Task 5 — Config service

**Depends on:** Tasks 1 and 2

**What:** `services/config_store.py` per the interface.

**Steps:**
- [ ] Origin resolution per canonical key, alias-aware and case-insensitive: process environment > `./.env` > `<home>/.env` > default (field default or `default_factory()`, rendered as dotenv text: `true`/`false`, enum `.value`, native path, `None` → unset).
- [ ] `GFLOW_CLI_PROFILE`: environment, else `profile_store.get_default_profile()` with origin `config.toml` and `profile_store.config_path()`; a value of this key found in either `.env` adds `note` "no effect: profile resolution reads the environment and config.toml".
- [ ] `GFLOW_CLI_TELEMETRY`: value `off`/`on`. Origin: the first source among environment, `./.env`, `<home>/.env` whose value switches telemetry off (same rule as `telemetry.killed`); else `telemetry` (path of `telemetry.off`) when `telemetry.opted_out()`; else `default` `on`. `DO_NOT_TRACK` is reported in `note` when it is what switches it off.
- [ ] A `file_effective=False` key found in a file gets `note` "no effect from a file: environment-only".
- [ ] `validate`: `validate_assignment` on `Settings.model_construct()`; message from `exc.errors()[0]["msg"]` minus `"Value error, "`; for `sensitive` keys, if the message contains the raw value, replace it with "invalid value".
- [ ] `set_value` / `unset_value`: refusals as listed in Interfaces; target = `./.env` if `local` else `<home>/.env`; `dotenv_file.write(target, spellings(spec), name_as_typed_upper, raw)`; then warnings: the key is in the environment (it wins); writing `<home>/.env` while `./.env` defines it (`./.env` wins).
- [ ] `unknown_keys`: `GFLOW_*` / `FLOW_CLI_*` names in either file that `lookup` does not know.

**Tests (red first):** S7, S8, S9 (parametrized over every writable key with an invalid value: exit-2 error, file byte-identical, sensitive value absent from the message), S10, S22, S23, S24, S25 (each origin), S26, S27, S28, S30 (every writable key: value written to a temp `.env` reads back through `Settings(_env_file=...)` equal to the value), S35 (origin names the file), S39, S40.

---

## Task 6 — `gflow config` Click group

**Depends on:** Task 5

**What:** `cli_config.py` with `list`, `get`, `set`, `unset`, `path`; registered in `cli.py`.

**Steps:**
- [ ] `@spends_credits(False)` on the group and each leaf; `output_format_option(allow_id=False)` on `list` and `get` (`-o json|table`, `--json`); `--show-origin`, `--all` (list), `--local`, `--stdin`.
- [ ] `ConfigUsageError` → `click.UsageError` inside `json_usage_errors(as_json)` (exit 2, preflight payload under `--json`); `ConfigurationError` under `--json` → `json_output.emit(error_payload(exc))` and its exit code (as `cli_cancel.py`), else the house text handler.
- [ ] Text output: `list` prints `KEY=value` per line (`--show-origin`: `origin<TAB>KEY=value`, file origins as their absolute path); unknown keys after a blank line under `unknown:` by name and file. `get` prints the value alone (`--show-origin`: `origin<TAB>value`); unset with no default → empty stdout, exit 0. Warnings and notes on stderr.
- [ ] `set KEY [VALUE]`: sensitive key with VALUE → refused (exit 2) "a secret on the command line is now in your shell history: rotate it, then use `gflow config set KEY` or `--stdin`" — never repeat the value. No VALUE: `--stdin` → `sys.stdin.buffer.read().decode("utf-8-sig")`, strip one trailing `\r\n` or `\n`; else, when `sys.stdin.isatty()`, `click.prompt(hide_input=True)`; else exit 2 "use --stdin". VALUE together with `--stdin` → exit 2.
- [ ] Delegated keys: `--local` refused (exit 2). `GFLOW_CLI_PROFILE`: `set` calls the same helper as `auth use` (extract `auth use`'s body into `_set_default_profile(name)` in `cli.py`'s auth section or a small `cli_auth_helpers`, imported lazily to avoid the cycle); `unset` refused (exit 2), naming `gflow auth use` (see the Decision log). `GFLOW_CLI_TELEMETRY`: `on|1|true|yes` → invoke `cli_telemetry.on_cmd`, `off|0|false|no` → `off_cmd` (same output by construction); other values exit 2; `unset` refused, pointing to `set GFLOW_CLI_TELEMETRY on|off`.
- [ ] `path [--local]` prints the absolute file `set` would write.
- [ ] `cli.py`: when `get_settings()` raises `PydanticValidationError` and `ctx.invoked_subcommand == "config"`, configure logging with defaults and continue; add `config` to the subcommands that skip `telemetry.maybe_show_notice()` / `maybe_upload()`.
- [ ] `tests/cli/test_help_json.py` `EXPECTED_TREE`: five rows, `spends_credits: false`. `tests/mcp/test_cli_parity.py` `_MCP_EXEMPT`: `config list` / `config get` / `config path` → "twin is the MCP resource gflow://config"; `config set` / `config unset` → the write reason from #1726 (an agent must not change the operator's spending caps, credentials or browser visibility; the operator runs `gflow config set`).

**Tests (red first):** S1, S2 (prompt patched), S3, S4, S6, S31 + S32 (state and output compared with `gflow auth use`), S33, S34 (state files and output compared with `gflow telemetry on|off`), S36, S37, S38, S43, S44, S48, S42 (subprocess through this checkout's `gflow`: a bad `./.env` value; `config list`/`get`/`unset --local` exit 0; then `gflow docs` no longer exits 11).

---

## Task 7 — MCP resource `gflow://config`

**Depends on:** Tasks 5 and 6

**What:** `@server.resource(uri="gflow://config", mime_type="application/json")` returning `json_output.dumps(config_store.as_json(show_origin=True, include_unset=False))`, read fresh on every call. Its description says: read-only; secrets masked; `./.env` is the server process's working directory; changes made with `gflow config set` reach a running server only after it restarts; writing is CLI-only by design.

**Tests:** S46 — resource JSON equals `gflow config list --json --show-origin`; a sensitive value is masked; an unknown key appears by name only; `paths` present.

---

## Task 8 — `gflow doctor` finding for unknown keys

**Depends on:** Task 5

**What:** `env.unknown_keys` (severity `warn`) listing each unknown key and its file, never the value; added to `CHECK_IDS` and `tests/fixtures/doctor_env.py`.

**Tests:** S41.

---

## Task 9 — BDD scenarios

**Depends on:** Task 6

**What:** `tests/features/config.feature` (the three scenarios in SCENARIO.md, untagged) bound once from `tests/features/test_config_steps.py`.

---

## Task 10 — Installed-wheel e2e and CI wiring

**Depends on:** Task 6

**What:** move the `installed_gflow` fixture from `tests/e2e/test_telemetry_local_e2e.py` into `tests/e2e/conftest.py` (unchanged); `tests/e2e/test_config_e2e.py` with `pytestmark = [pytest.mark.e2e, pytest.mark.e2e_config]` running the installed `gflow` with a temporary `GFLOW_CLI_HOME`, an empty working directory and a scrubbed environment: `set` (plain key and a secret through `--stdin`) → `get` → `list --show-origin --json` (secret masked, origin `<home>/.env`) → `unset` → `get` empty; plus the delegated telemetry round trip. Marker `e2e_config` in `pyproject.toml`; the file added to the hermetic e2e step in `.github/workflows/ci.yml`, with `check_test_count.py`'s minimum raised by the new test count.

**Tests:** S50.

---

## Task 11 — Documentation

**Depends on:** Tasks 6, 7 and 8

**Files:** `docs/CONFIGURATION.md` (new first section "Changing settings with `gflow config`"; environment-only keys marked; `GFLOW_CLI_LOCALE` now read from files), `docs/USAGE.md`, `docs/MCP.md` (the resource and the write exemption, stating that the exemption is not a boundary for an agent with a shell), `skills/gflow-cli/SKILL.md` + `uv run python scripts/ci/generate_plugin_skills.py`, `.env.template` (environment-only notes on `GFLOW_CLI_PROJECT_NAME`), `website/docs` via `generate_website_docs.py`, `CHANGELOG.md` `[Unreleased]` (new command; `GFLOW_CLI_LOCALE` now honoured in files; doctor's new finding; owner-only files written by `gflow config`).

---

## Definition of done

- [ ] All tasks checked off; every Critical and High scenario covered by a test
- [ ] `/gflow:check` green (all gates, including `generate_website_docs --check` and `generate_plugin_skills --check`)
- [ ] Coverage on new code ≥ 90 %; the offline suite stays within its time budget
- [ ] `pytest -m e2e_config` passes locally against the installed wheel and runs in CI's hermetic step
- [ ] The MCP resource read from a running `gflow mcp run`, secrets masked
- [ ] Manual battle test in a temporary `GFLOW_CLI_HOME` recorded in the PR
- [ ] SonarCloud gate green; no `# TODO` without an issue link

## Decision log

| Date | Decision | Why | Rejected |
|---|---|---|---|
| 2026-12-03 | Own dotenv editor on `parse_stream` | `set_key` rewrites every line ending (measured) and creates its temp file with default permissions | python-dotenv `set_key` / `unset_key` |
| 2026-12-03 | `GFLOW_CLI_LOCALE` moves into `Settings` | one reader; listed in `.env.template` | refuse it |
| 2026-12-03 | `GFLOW_CLI_PROJECT_NAME`, `GFLOW_CLI_AUTH_BROWSER`, `GFLOW_CLI_LOG_REQUEST_HEADERS`, `GFLOW_CLI_EXPERIMENTAL_TRANSPORTS` stay environment-only; `set` refuses them | `PROJECT_NAME` from a `Settings` default would reverse the #1039 pin; a file switch for header logging could be planted by a cloned repository's `./.env`; the others are one-shot or experimental | routing all through `Settings` |
| 2026-12-03 | `resolve_profile` unchanged | reading `GFLOW_CLI_PROFILE` from a file would change which account a run bills for anyone with a stale line | honouring the file |
| 2026-12-03 | `unset GFLOW_CLI_PROFILE` refused (exit 2), naming `gflow auth use` | issue #1726 Decision 1 has `unset` call the dedicated command's own function; neither `gflow auth use` nor `gflow telemetry on\|off` has an unset function, so `unset` of either delegated key is refused and names the dedicated command | `profile_store.clear_default_profile()`, a function no dedicated command calls |
| 2026-12-03 | `unset GFLOW_CLI_TELEMETRY` refused | removing the opt-out means "on", and consent must be an explicit act | treating it as `telemetry on` |
| 2026-12-03 | Every file `gflow config` writes is owner-only | one path, safe from creation; a "secret present" test misses misspelt secrets and other tools' secrets | owner-only only when a sensitive key is present |
| 2026-12-03 | Masking shows the last 4 characters only for values of 12+ characters; the proxy never shows a suffix | 4 of 8 characters reveals half a short token; a proxy suffix is its port | last 4 always |
| 2026-12-03 | `set`/`unset` remove every alias spelling of the field from the target file | `AliasChoices` order decides the winner, so a second spelling can silently shadow the written one | writing beside it |
| 2026-12-03 | The written value is the string typed, after validation | normalising would change meaning (`~` in paths) | pydantic's normalised form |
| 2026-12-03 | Deprecated `GFLOW_CLI_PREFER_CLASSIC` / `GFLOW_CLI_FORCE_AGENT_UI` refused by `set` like `GFLOW_CLI_HEADLESS` | same registry flag; writing a deprecated key is never the right advice | accepting them |
