# `gflow config` follow-ups Implementation Plan (#1735 items 1, 3, 4)

> **For agentic workers:** Run `/gflow:status --feature gflow-config-follow-ups` to find the next
> unchecked task. Implement one task at a time, test first. Run `/gflow:check` before every commit.

**Goal:** `gflow config get` and `list` report what applies as well as what is stored, with an
explicit `state`; `unset` can remove an unknown `GFLOW_*` key; and the start-up exit-11 error names
the key, its source and the exact repair command, in text and `--json`.

**Architecture:** `services/config_store.py` stays the only place that resolves values. It gains
`state` and `effective` on `Entry`, resolves a canonical key driven by a deprecated alias, and
describes the invalid value behind a start-up `ValidationError` (`describe_invalid`), all from the
files and the key registry, never by building `Settings`: `effective` is the stored value read by
that key's own field validators in isolation, the check `gflow config set` already runs.
`cli_config.py` renders `get`, `list`, `unset` and the start-up
error; `cli.py` only hands the error over. `gflow://config` reuses `config_store.as_json`.

**Evidence:** [scenarios](SCENARIO.md) (state matrix rows `1`-`12`, start-up cases `S1`-`S10`).

**Risk register:**

| Severity | Risk | Mitigation |
|---|---|---|
| High | `effective` computed by building `Settings` would fail on any invalid file value, the defect #1735 item 2 fixed | Resolution reads the sources only; a parity test compares with `Settings` over every key |
| High | A new output path prints a secret | Every value passes through `config_store.mask`; an adversarial test greps every stream for a credentialed proxy URL |
| High | The start-up `error_raised` event or text lands on stdout and breaks `--json` or the MCP stdio channel | Logging is configured before the event; tests parse stdout alone as JSON and assert it is empty for `mcp run` and `serve` |
| Medium | `get` exit 1 for an unset key breaks a script or the e2e that relied on exit 0 | Exit 1 only when nothing applies; documented in USAGE and CHANGELOG; e2e updated |
| Medium | `effective` drifts from what `Settings` applies | `effective` runs the field's own validators; the parity test writes `KEY=` for every key and compares with `Settings` |

## File structure

### Modified files

- `src/gflow_cli/services/config_keys.py`: `suggest` also offers unknown keys present in a file.
- `src/gflow_cli/services/config_store.py`: `Entry.state` / `Entry.effective`, alias-driven resolution,
  deprecated notes, `counts`, `unset` of unknown keys, `describe_invalid`.
- `src/gflow_cli/cli_config.py`: `get` exit status and note, `list` count line and alias row,
  `unset` output, the start-up error renderer.
- `src/gflow_cli/_cli_helpers.py`: `wants_json_output`, sharing Click's parse walk with `help_json_path`.
- `src/gflow_cli/cli.py`: the root group keeps its arguments; `_exit_on_invalid_settings` delegates.
- Tests: `tests/services/test_config_store.py`, `tests/cli/test_cli_config.py`,
  `tests/cli/test_config_state_matrix.py` (new), `tests/cli/test_startup_config_error.py` (new),
  `tests/mcp/test_config_resource.py`, `tests/e2e/test_config_e2e.py`.
- Docs: `docs/CONFIGURATION.md` (Troubleshooting), `docs/USAGE.md` (§ gflow config), `docs/MCP.md`,
  `services/doctor.py` remediation, `skills/gflow-cli/SKILL.md` (+ plugin copy), `llms.txt`,
  `CHANGELOG.md`, `website/docs/`.

## Task 1 — State matrix test (red)

- [ ] One parametrized test drives the CLI for rows 1-12 of the state matrix and asserts text stdout,
      exit, `--json` `state`/`value`/`effective`/`origin`/`note`, presence in `list`, and the count line.

## Task 2 — `config_store` resolution

- [ ] `Entry.state` and `Entry.effective` (the field's validators on the stored value).
- [ ] A canonical key driven by `HEADLESS`, `PREFER_CLASSIC` or `FORCE_AGENT_UI` (`config._truthy`).
- [ ] Deprecated-key notes; empty-value notes; `GFLOW_CLI_UI_MODE` default `auto`.
- [ ] Parity test against `Settings` over every key (unset, empty, alias-driven), under an invalid
      unrelated file value with `reset_settings()`.

## Task 3 — `get` and `list`

- [ ] `get`: prints `effective`; exit 1 only when nothing applies; `note:` on stderr.
- [ ] `list`: alias-driven row, count line; `--json` rows carry `state` and `effective`.

## Task 4 — `unset` of an unknown key

- [ ] Removes a present `GFLOW_*` / `FLOW_CLI_*` key and prints `removed KEY from PATH`; an absent key
      exits 2 with the closest known or present unknown key; another tool's key exits 2, file unchanged.

## Task 5 — Start-up error

- [ ] `config_store.describe_invalid(exc)`: key as written, masked value, origin, path, scrubbed reason.
- [ ] Text renderer (stderr, no wrapping), `--json` Problem Details, `error_raised` after
      `configure_logging()`; `wants_json_output` through Click's parser.
- [ ] Adversarial masking test (credentialed proxy) over stdout, stderr and the log line.
- [ ] `gflow mcp run` and `gflow serve` print the text on stderr and exit 11.

## Task 6 — MCP

- [ ] `gflow://config` read through the resource carries `state` and `effective`.

## Task 7 — e2e

- [ ] `tests/e2e/test_config_e2e.py`: `get` after `unset` exits 1; count line; unknown-key `unset`;
      start-up error text and `--json` from the installed wheel. Each fix ablated once.

## Task 8 — Documentation

- [ ] CONFIGURATION Troubleshooting, USAGE § gflow config, MCP.md, doctor remediation, skill +
      plugin copy, `llms.txt`, CHANGELOG Unreleased, `website/docs`.

## Definition of done

- `/gflow:check` green, new-code coverage at least 90 %, CRAP under 10.
- `/code-review xhigh` and `/ponytail-review xhigh` findings fixed.
- e2e passed, and each fix shown red by ablation.
- PR CI and SonarCloud green.

## Decision log

The decisions the issue and its previews leave open are listed in [SCENARIO.md](SCENARIO.md)
§ State matrix and § Start-up error.
