# Scenario: `gflow config` follow-ups (#1735 items 1, 3 and 4)

Three changes to the `gflow config` output contract and to the start-up configuration error:

- **Item 1:** `get` reports what applies, not only what is stored. A deprecated alias, a value
  whose emptiness means "use the default", and a canonical key driven by an alias each carry a note.
- **Item 4:** "is it set?" is answerable without the documentation. `get --json` carries `state`
  and `effective`, text `get` exits 1 only when nothing applies, `list` ends with a count line, and
  `unset` removes an unknown `GFLOW_*` key that is present in the target file.
- **Item 3:** the start-up exit-11 error names the key, the masked value, its file or the
  environment, the exact repair command for that origin and the `Docs:` pointer; `--json` prints
  a Problem Details object.

## Coverage map

| Dimension | Active | Why |
|---|---|---|
| D7 Error propagation | yes | Exit 11 keeps `ConfigurationError` and `/errors/configuration`; exit 1 and exit 2 gain new meanings in `get` and `unset` |
| D8 Cross-platform paths | yes | The error and `unset` print absolute paths; Windows backslashes inside JSON |
| D11 Input validation | yes | Empty values, case variants, aliased spellings, unknown keys, invalid values |
| D12 Observability | yes | The start-up error now emits `error_raised`; its `problem` must hold only masked values |
| D13 MCP parity | yes | `gflow://config` carries the new fields; `gflow mcp run` and `gflow serve` fail start-up the same way |
| D1-D6, D9, D10 | no | No Flow surface, browser, transport, batch or data-layer path is touched |

## State matrix (the contract the tests pin)

`K` is a non-sensitive key unless the row says otherwise. "Counted" is the count line's bucket.

| # | Row | text `get` stdout | exit | `state` | `value` | `effective` | `origin` | note (stderr) | `list` | counted |
|---|---|---|---|---|---|---|---|---|---|---|
| 1 | `K=v` in the environment | `v` | 0 | set | `v` | `v` | `env` | — | `K=v` | set |
| 2 | `K=v` in `./.env` | `v` | 0 | set | `v` | `v` | `./.env` | — | `K=v` | set |
| 3 | `K=v` in `<home>/.env` | `v` | 0 | set | `v` | `v` | `<home>/.env` | — | `K=v` | set |
| 4 | default only (`BROWSER_VISIBILITY`) | `auto` | 0 | unset | null | `auto` | `default` | — | `--all` only | defaults |
| 5 | nothing applies (`BROWSER_PROXY`) | empty | 1 | unset | null | null | `default` | — | `--all` only | defaults |
| 6 | canonical driven by an alias (`HEADLESS=true` in `./.env`, read `BROWSER_VISIBILITY`) | `headless` | 0 | set | null | `headless` | `./.env` | `set by the deprecated GFLOW_CLI_HEADLESS=true` | `GFLOW_CLI_BROWSER_VISIBILITY=headless   (from GFLOW_CLI_HEADLESS)` | set |
| 6a | the alias itself (`get GFLOW_CLI_HEADLESS`) | `true` | 0 | set | `true` | `true` | `./.env` | `deprecated; applies as GFLOW_CLI_BROWSER_VISIBILITY=headless` | `GFLOW_CLI_HEADLESS=true` | set |
| 6c | `HEADLESS=false` | `auto` | 0 | set | null | `auto` | the alias's | `set by the deprecated GFLOW_CLI_HEADLESS=false` | `...=auto   (from GFLOW_CLI_HEADLESS)` | set |
| 6d | `PREFER_CLASSIC=false` (drives nothing) | `auto` | 0 | unset | null | `auto` | `default` | alias: `deprecated; no effect while false` | `--all` only | defaults |
| 6e | `PREFER_CLASSIC=true` and `FORCE_AGENT_UI=true` | `classic` | 0 | set | null | `classic` | `PREFER_CLASSIC`'s | `set by the deprecated GFLOW_CLI_PREFER_CLASSIC=true` | yes | set |
| 6f | alias in the environment, canonical key in a file | canonical value | 0 | set | canonical | canonical | the file | alias: `no effect` note | both | set (2) |
| 6b | alias and canonical both set | canonical value | 0 | set | canonical | canonical | canonical's | alias: `deprecated; no effect: GFLOW_CLI_BROWSER_VISIBILITY is set` | both | set (2) |
| 7 | empty value whose empty means unset (`LLM_BASE_URL=`) | the default URL | 0 | set | `""` | the default | `./.env` | `empty; the default applies` | `GFLOW_CLI_LLM_BASE_URL=` | set |
| 7a | same, no default (`BROWSER_PROXY=`) | empty | 1 | set | `""` | null | `./.env` | `empty; no value applies` | `GFLOW_CLI_BROWSER_PROXY=` | set |
| 7b | empty value of a field that keeps it (`LLM_MODEL=`) | empty line | 0 | set | `""` | `""` | `./.env` | — | `GFLOW_CLI_LLM_MODEL=` | set |
| 8 | `PROFILE` in the environment / `config.toml` default | the name | 0 | set | name | name | `env` / `config.toml` | — | yes | set |
| 8a | `PROFILE`, one profile picked automatically | the name | 0 | unset | null | name | `default` | — | `--all` only | defaults |
| 8b | `PROFILE`, no profile | empty | 1 | unset | null | null | `default` | — | `--all` only | defaults |
| 9 | `TELEMETRY` on by default | `on` | 0 | unset | null | `on` | `default` | — | `--all` only | defaults |
| 9a | `TELEMETRY` switched off (any source) | `off` | 0 | set | `off` | `off` | that source | as today | yes | set |
| 10 | unknown `GFLOW_CLI_OLD_THING` in `./.env` | exit 2 `unknown key` | 2 | — | — | — | — | — | under `unknown:` | unknown |
| 11 | environment-only key in a file (`PROJECT_NAME`) | empty | 1 | unset | null | null | `default` | `no effect from a file: environment-only` | `--all` only | defaults |
| 12 | sensitive key in a file (`LLM_API_KEY`) | masked | 0 | set | masked | masked | the file | — | masked | set |

Decisions taken where the issue and the approved previews are silent:

- **`state` follows what supplies the key.** `set` means an effective source holds the key itself
  or through a deprecated alias (row 6). An empty value is present, so it is
  `set` (rows 7, 7a); a key in a file that cannot set it is `unset` (row 11).
- **`get --show-origin` with nothing applying prints nothing and exits 1**, the same exit as plain
  `get`; the exit status never depends on a display flag.
- **A deprecated key's `effective` is its stored value.** What applies is named on the canonical
  key and in the note.
- **`TELEMETRY` reports the resolved state** (`on`/`off`) in `value` and `effective`: its sources
  store different spellings (`GFLOW_CLI_TELEMETRY`, `DO_NOT_TRACK`, the state file).
- **`GFLOW_CLI_UI_MODE`'s default is `auto`**, the mode `resolve_ui_mode` applies when no source
  sets it, so row 4 holds for it rather than row 5.
- **`list` prints the stored value**, except a row driven by an alias, which prints what applies and
  names the alias; notes go to stderr.
- **Which empty values mean unset is per field** (`home`, `storage_uri`, `llm_base_url`, `project`,
  `browser_proxy`, `jitter_range`); the key registry records it, and a parity test over every key
  compares `effective` with `Settings` for the unset, empty and alias-driven cases.
- **The count line counts `state`**: an empty value is `set`. Its last bucket is every other
  canonical key, so `set + defaults` always equals the number of canonical keys.
- **`unset` of an unknown key** removes a `GFLOW_*` or `FLOW_CLI_*` key present in the target file and
  prints `removed KEY from PATH`. An absent key exits 2, suggesting the closest known key or unknown
  key in that file. A key without either prefix exits 2 and leaves the file byte-identical.
- **The count line** is printed by text `list` with and without `--show-origin`; with `--all` it
  omits the `(gflow config list --all)` hint. A list with no rows prints only the count line.

## Start-up error (item 3)

| # | Scenario | Expected |
|---|---|---|
| S1 | `GFLOW_CLI_MAX_CREDITS=-1` in `./.env`, any command | stderr: `Configuration error: GFLOW_CLI_MAX_CREDITS=-1 in ./.env (<path>):`, the reason (the field validator's message, which `config_store.validate` scrubs for a sensitive key), `-> Fix it: gflow config set GFLOW_CLI_MAX_CREDITS <value> --local`, `or use the default: gflow config unset GFLOW_CLI_MAX_CREDITS --local`, `Docs: gflow docs configuration`; exit 11 |
| S2 | same in `<home>/.env` | the commands without `--local` |
| S3 | same in the environment | `-> Fix it: unset GFLOW_CLI_MAX_CREDITS in your shell environment` |
| S4 | aliased spelling `GFLOW_DAEMON_PORT=abc` | names `GFLOW_DAEMON_PORT` as written, once |
| S5 | sensitive key, `GFLOW_CLI_BROWSER_PROXY=http://user:secret@host:1` | the value shows as `••••`; the raw value is on no stream, in text, `--json` and `error_raised` |
| S6 | deprecated key with an invalid value (`PREFER_CLASSIC=maybe`) | one fix: `gflow config unset` (`set` refuses a deprecated key) |
| S7 | an error with no field location | the reason and `gflow config list --show-origin`, no unset command |
| S8 | `--json`, `-o json`, `--output=json` after the subcommand | one JSON error on stdout (`status: fail`, `error.type/.title/.detail/.key/.origin/.remediation_hint/.docs/.exit_code`), nothing else on stdout; exit 11 |
| S9 | `gflow mcp run`, `gflow serve` | the same text on stderr, exit 11; stdout stays empty |
| S10 | `gflow config ...` | unchanged: it still runs, so it can repair the file |

The start-up path configures logging with its defaults before it emits `error_raised`, so the
event goes to stderr. Lines are printed without wrapping, so a long path or command stays whole.
The text goes to stderr: stdout is reserved for command output, and under `gflow mcp run` it is
the protocol channel. The `--json` object uses the envelope every other `--json` error uses (`json_output.error_payload`),
with `key` and `origin` (the absolute path, or `env`) added; `remediation_hint` is the one command
that restores the default. Click's own parser decides whether `--json` or `-o json` was given.

## Must-cover before merge

1. The state matrix rows 1-12, as one parametrized test, text and `--json`.
2. Masking on every new path: notes, `effective`, the count line, `unset` of an unknown key, the
   start-up error in text, `--json` and `error_raised` (S5).
3. `effective` computed from the files and the key registry, never by building `Settings`; one
   parity test compares it with `Settings` under an invalid file value.
4. `gflow://config` carries `state` and `effective`.
5. The e2e (`tests/e2e/test_config_e2e.py`) runs against the installed wheel: `get` after `unset`
   exits 1, the count line, `unset` of an unknown key, the start-up error text and `--json`.

## Deferred

None.

## Suggested BDD scenarios

```gherkin
Feature: gflow config
  Scenario: A broken value names its repair
    Given the current directory .env contains "GFLOW_CLI_MAX_CREDITS=-1"
    When I run "gflow docs"
    Then the exit code is 11
    And the output contains "gflow config unset GFLOW_CLI_MAX_CREDITS --local"

  Scenario: An unknown key can be removed
    Given the current directory .env contains "GFLOW_CLI_OLD_THING=1"
    When I run "gflow config unset GFLOW_CLI_OLD_THING --local"
    Then the exit code is 0
    And "gflow config list" does not report an unknown key
```

## Known-issues cross-reference

None: no `KNOWN_ISSUES.md` entry covers `gflow config`.
