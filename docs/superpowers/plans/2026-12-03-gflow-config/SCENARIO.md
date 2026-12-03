# Scenario: `gflow config` command group (#1726)

Evidence: [spike](../../spikes/2026-12-03-config-dotenv-read-paths.md). The feature touches no
Flow surface, no browser and no credits.

## Coverage map

| Dimension | Active | Why |
|---|---|---|
| D1 Auth & session lifecycle | yes | `GFLOW_CLI_PROFILE` is delegated to `gflow auth use`'s store (`config.toml`) |
| D2 WAF / reCAPTCHA | no | no Flow request |
| D3 Selector drift | no | no DOM |
| D4 Batch manifest & resume | no | no batch |
| D5 Concurrency | yes | two concurrent `set` calls on one file; atomic replace |
| D6 Data layer | yes | the telemetry state files (`telemetry.off`, `telemetry.consent`) are a delegated store |
| D7 Error propagation & exit codes | yes | exit 2 (unknown key, invalid value, refused write), exit 11 (unreadable or unwritable file), RFC 9457 under `--json` |
| D8 Cross-platform paths | yes | `GFLOW_CLI_HOME` resolution, CRLF, POSIX `0600`, Windows owner-only ACL, symlinks |
| D9 Transport | no | no transport |
| D10 Headless vs headed | partly | hidden prompt needs a terminal; `--stdin` for scripts and agents |
| D11 Input validation | yes | every key validated through the same `Settings` validators, one field at a time |
| D12 Observability | yes | no value of a sensitive key in any log event, output or error |
| D13 MCP parity | yes | read resource `gflow://config`; writes exempt |

## Scenario table

| # | Dimension | Scenario | Severity | Expected behaviour | Test category |
|---|---|---|---|---|---|
| 1 | D12 | `set GFLOW_CLI_LLM_API_KEY sk-…` with the value as an argument | Critical | Refused, exit 2; message says the value is now in shell history and should be rotated; the value is never printed | Unit (CliRunner) |
| 2 | D10 | `set GFLOW_CLI_LLM_API_KEY` on a terminal | High | Hidden prompt; value written; nothing echoed | Unit (prompt patched) + manual |
| 3 | D10 | `set GFLOW_CLI_LLM_API_KEY` with stdin not a terminal and no `--stdin` | High | Refused, exit 2, "use --stdin"; never hangs | Unit |
| 4 | D10 | `--stdin` with a BOM and a trailing `\r\n` (PowerShell pipe) | High | BOM and one trailing newline stripped; value written | Unit |
| 5 | D11 | `--stdin` value containing an inner CR, LF or NUL | Medium | Refused, exit 2; file unchanged | Unit |
| 6 | D7 | `set KEY VALUE --stdin` | Low | Refused, exit 2 (usage) | Unit |
| 7 | D12 | `list` / `get` of a sensitive key, text and JSON | Critical | `••••` + last 4 when the value has 12+ characters, `••••` otherwise; `GFLOW_CLI_BROWSER_PROXY` always `••••` | Unit |
| 8 | D12 | An unknown key holding a secret (`GFLOW_CLI_LLM_API_KY=sk-…`) | Critical | Reported by name only in `list`, `doctor` and `gflow://config`; the value appears nowhere | Unit |
| 9 | D11 | Invalid value for any writable key | High | Refused, exit 2; file byte-identical; error names the key typed; a sensitive value is not echoed | Unit, parametrized over every writable key |
| 10 | D11 | Invalid value while an unrelated key in the environment is also invalid | High | The candidate is validated alone: a valid candidate is accepted, an invalid one refused for its own reason | Unit |
| 11 | D8 | `set` on a CRLF file with comments, blank lines, `export` and quoted lines | High | Only the key's line changes; every other byte identical; line endings kept | Unit |
| 12 | D8 | `set` of a new key in a file without a trailing newline | Medium | The last line gains the file's line ending; the new line uses it too | Unit |
| 13 | D11 | Values with spaces, `#`, quotes, `$`, backslashes | High | `dotenv_values` reads back exactly the value typed | Unit, parametrized |
| 14 | D5 | Crash between writing the temporary file and the replace | High | The original file is intact; no partial file; the temporary file is removed | Unit (replace patched to raise) |
| 15 | D5 | Two `set` calls on one file | Medium | Random temporary names; each replace is atomic; the last writer wins; no corrupt file | Unit |
| 16 | D8 | Written file on POSIX | High | Mode `0600` | Unit (POSIX only) |
| 17 | D8 | Written file on Windows | High | DACL grants only the current user | Unit (Windows only) |
| 18 | D8 | Owner-only cannot be applied | High | Refused, exit 11; original file intact (fail closed) | Unit |
| 19 | D8 | The target `.env` is a symlink | Medium | Refused, exit 11, naming the path | Unit |
| 20 | D8 | POSIX: the target file is owned by another user | Medium | Refused, exit 11 | Unit (POSIX only) |
| 21 | D7 | Target file unreadable, not UTF-8, or its directory unwritable | High | Exit 11 RFC 9457 with the path in the detail; `--json` emits the Problem Details payload | Unit |
| 22 | D11 | `set` writes a key that is also in the process environment | High | Written; warning on stderr naming the environment as the winning source | Unit |
| 23 | D11 | `set` writes `<home>/.env` while `./.env` defines the key | High | Written; warning on stderr naming `./.env` | Unit |
| 24 | D11 | `set GFLOW_DAEMON_TOKEN` while the file holds `GFLOW_CLI_DAEMON_TOKEN` | Medium | Every spelling of the field is removed from the target file; the name typed is written; no shadowed duplicate | Unit |
| 25 | D11 | `--show-origin` for every source | High | `env`, `./.env`, `<home>/.env`, `default`, `config.toml`, telemetry state, each reported correctly, with absolute file paths in JSON | Unit, parametrized |
| 26 | D8 | `set GFLOW_CLI_HOME DIR` without `--local` | High | Refused, exit 2, explaining that `GFLOW_CLI_HOME` locates `<home>/.env`; `--local` is accepted | Unit |
| 27 | D11 | `set GFLOW_CLI_HEADLESS true` (and the other deprecated keys) | Medium | Refused, exit 2, naming the replacement key; `get` still reads it | Unit |
| 28 | D11 | `set` of an environment-only key (`GFLOW_CLI_PROJECT_NAME`, `GFLOW_CLI_AUTH_BROWSER`, `GFLOW_CLI_LOG_REQUEST_HEADERS`, `GFLOW_CLI_EXPERIMENTAL_TRANSPORTS`) | High | Refused, exit 2: a file value would have no effect; set it in the shell | Unit |
| 29 | D11 | `GFLOW_CLI_LOCALE` set in `./.env` only | High | The UI transport reads it (moved into `Settings`) | Unit |
| 30 | D11 | Every writable key set in a temporary `.env` | Critical | The effective value read back through `Settings` equals the value written (Rule 3) | Unit, parametrized over the registry |
| 31 | D1 | `set GFLOW_CLI_PROFILE NAME` | High | Same store (`config.toml`), same output and same exit codes as `gflow auth use NAME`; identical state | Unit (both paths compared) |
| 32 | D1 | `set GFLOW_CLI_PROFILE` for a profile that does not exist | Medium | Same refusal as `gflow auth use` (exit 2) | Unit |
| 33 | D1 | `unset GFLOW_CLI_PROFILE` | Medium | Refused with exit 2, naming `gflow auth use`; `config.toml` untouched. Issue #1726 Decision 1 has `unset` call the dedicated command's own function, and neither `gflow auth use` nor `gflow telemetry on\|off` has one | Unit |
| 34 | D6 | `set GFLOW_CLI_TELEMETRY off` / `on` | High | Same store, same messages as `gflow telemetry off` / `on`; identical state files | Unit (both paths compared) |
| 35 | D6 | `set GFLOW_CLI_TELEMETRY on` while a `.env` line switches it off | Medium | Same "still off because …" message as `gflow telemetry on`; `get --show-origin` names the file holding the switch | Unit |
| 36 | D6 | `unset GFLOW_CLI_TELEMETRY` | Medium | Refused, exit 2, pointing to `set GFLOW_CLI_TELEMETRY on|off` (consent stays an explicit act) | Unit |
| 37 | D6 | `--local` with `GFLOW_CLI_PROFILE` or `GFLOW_CLI_TELEMETRY` | Medium | Refused, exit 2: the store is machine-wide | Unit |
| 38 | D6 | `gflow config …` on a machine that has not seen the telemetry notice | Medium | The notice is not shown and no upload is attempted, as for `gflow telemetry` | Unit |
| 39 | D7 | Unknown key `GFLOW_CLI_MAX_CREDIT` | High | Refused, exit 2, "did you mean GFLOW_CLI_MAX_CREDITS?" | Unit |
| 40 | D7 | `list` with unknown `GFLOW_*` keys in either file | High | Listed separately as unknown, by name and file | Unit |
| 41 | D7 | `gflow doctor` with an unknown key in either file | High | Finding `env.unknown_keys` (warn), naming key and file, never the value | Unit |
| 42 | D7 | An invalid value in `./.env` | Critical | Every other command still exits 11; `gflow config list`, `get` and `unset` run and can repair the file | Integration (subprocess) |
| 43 | D7 | `get` of an unset key with no default | Low | Empty stdout, exit 0 | Unit |
| 44 | D7 | Warnings never on stdout | Medium | `get KEY` stdout is the value alone | Unit |
| 45 | D7 | `unset` of an absent key or an absent file | Low | No-op, exit 0, file not created | Unit |
| 46 | D13 | `gflow://config` resource | High | Same JSON as `list --json --show-origin`; secrets masked; unknown keys by name; both file paths; read fresh on every call | Unit (resource vs CLI) |
| 47 | D13 | Parity gate | High | `config list`/`get`/`path` map to the resource; `config set`/`unset` exempt with the issue's reason | Unit (`test_cli_parity.py`) |
| 48 | D7 | `gflow --help --json` | Medium | Lists the five leaves, `spends_credits: false` | Unit (`test_help_json.py`) |
| 49 | D7 | `ConfigurationError` default remediation | Low | No longer names the nonexistent `gflow config list-transports` | Unit |
| 50 | D7 | Installed wheel, temporary `GFLOW_CLI_HOME` | Critical | `set` → `get` → `list --show-origin` → `unset` round trip, no browser, no Flow account, zero credits | E2E (`e2e_config`, hermetic CI job) |

## Must-cover before merge (Critical + High)

Scenarios 1–4, 7–11, 13, 14, 16–18, 21–23, 25, 26, 28–31, 34, 39–42, 46, 47, 50.

## Deferred (logged as follow-ups, not blockers)

- A `gflow doctor` finding for a value placed in a file for an environment-only key.
- A warning when `set --local` writes a secret into a `./.env` that git does not ignore.
- `resolve_profile` reading `GFLOW_CLI_PROFILE` from a file (changes which account a run bills).
- A hint in the start-up exit-11 message pointing at `gflow config get KEY --show-origin`.

## Suggested BDD scenarios

The feature runs entirely in local code, so its scenarios carry no `@e2e` tag and are bound
offline from `tests/features/`. The installed-wheel round trip (scenario 50) is a plain e2e test
under `tests/e2e/`, marked `e2e_config`.

```gherkin
Feature: gflow config

  Scenario: A secret passed as an argument is refused
    Given an empty gflow home
    When I run "gflow config set GFLOW_CLI_LLM_API_KEY sk-test-1234567890"
    Then the exit code is 2
    And the output does not contain "sk-test-1234567890"
    And no .env file exists in the gflow home

  Scenario: An invalid value leaves the file byte-identical
    Given the home .env contains "GFLOW_CLI_MAX_CREDITS=5" with CRLF line endings and a comment
    When I run "gflow config set GFLOW_CLI_MAX_CREDITS -1"
    Then the exit code is 2
    And the home .env is byte-identical to before

  Scenario: The configuration command repairs a broken file
    Given the current directory .env contains "GFLOW_CLI_MAX_CREDITS=-1"
    When I run "gflow config unset GFLOW_CLI_MAX_CREDITS --local"
    Then the exit code is 0
    And "gflow docs" no longer exits 11
```

## Known-issues cross-reference

No `KNOWN_ISSUES.md` entry covers configuration files.
