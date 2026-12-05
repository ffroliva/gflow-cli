# Scenario: `gflow auth open` (#1788)

Profile-scoped human steps (for example accepting `<flow-upload-consent-dialog>`, #1540)
cannot use `gflow auth login`, which auto-closes Chrome on an already-authenticated
profile. Hand-launching Chrome outside gflow bypasses `ProfileLease` and on macOS wipes
Playwright-sealed cookies when `--use-mock-keychain` is omitted (#1787).

## Coverage map

| Dimension | Active | Why |
|---|---|---|
| D1 Auth & session lifecycle | yes | Reuses managed profiles under `GFLOW_CLI_HOME` without rewriting strategy markers |
| D2 WAF / reCAPTCHA | no | Manual human session; no automated Flow submit |
| D3 Selector drift | no | No DOM automation after navigation |
| D4 Batch manifest & resume | no | Single interactive window |
| D5 Concurrency | yes | Acquires `ProfileLease` for the full browser lifetime; fails fast (exit 11) when held |
| D6 Data layer | no | No catalog reads or writes |
| D7 Error propagation & exit codes | yes | `AuthMissingError` (8), `ConfigurationError` / `ProfileLockedError` / `ProfileEngineDowngradeError` (11), `SecurityError` (13), `KeyboardInterrupt` (130) |
| D8 Cross-platform paths | yes | Path boundary check inside `GFLOW_CLI_HOME`; shared `login_launch_kwargs` sets `--password-store=basic` and Playwright mock-keychain flags |
| D9 Transport | no | Browser launch only |
| D10 Headless vs headed | yes | Always headed (`headless=False`) for human interaction |
| D11 Input validation | yes | `--url` requires `https://` with non-empty host; `--browser` restricted to `auto\|chrome\|internal` |
| D12 Observability | yes | `auth_open_started` / `auth_open_closed` structured events; no cookies or secrets logged |
| D13 MCP parity | yes | CLI-only interactive desktop command; explicit exemption in `tests/mcp/test_cli_parity.py` |

## Scenario table

| # | Dimension | Scenario | Severity | Expected behaviour | Test category |
|---|---|---|---|---|---|
| 1 | D1 | `gflow auth open` on an existing `chrome` profile (`auto` mode) | Critical | Resolves `channel="chrome"`, launches headed with `login_launch_kwargs`, navigates to Flow, stays open until user closes window, releases `ProfileLease` | Unit (`test_open_profile.py`) |
| 2 | D1 | `gflow auth open` on an existing `internal` profile (`auto` mode) | High | Resolves `channel=None`, runs `ensure_profile_engine_compatible`, launches bundled Chromium headed | Unit (`test_open_profile.py`) |
| 3 | D11 | `gflow auth open --url https://flow.google.com/project/abc` | High | Navigates to the given `https://` URL instead of default Flow URL | Unit (`test_open_profile.py`, `test_auth_open.py`) |
| 4 | D11 | `gflow auth open --url http://example.com` or `javascript:alert(1)` | High | Refused before launch with `ConfigurationError` (exit 11) | Unit (`test_open_profile.py`, `test_auth_open.py`) |
| 5 | D8 | `profile_dir` outside `GFLOW_CLI_HOME` (path traversal) | Critical | Refused before launch with `SecurityError` (exit 13) | Unit (`test_open_profile.py`) |
| 6 | D1 | Target profile directory does not exist | High | Refused with `AuthMissingError` (exit 8) pointing to `gflow auth login` | Unit (`test_open_profile.py`, `test_auth_open.py`) |
| 7 | D5 | Profile already locked by `gflow serve`, `mcp run`, or another `gflow` process | Critical | `ProfileLease` fails fast with `ProfileLockedError` (exit 11); Chrome is not launched | Unit (`test_open_profile.py`, `test_auth_open.py`) |
| 8 | D1 | `chrome` marker present or `--browser chrome`, but Chrome binary absent | High | Refused with `ConfigurationError` (exit 11); never silently downgrades to bundled Chromium | Unit (`test_open_profile.py`) |
| 9 | D5 | User presses `Ctrl-C` (`CancelledError` / `KeyboardInterrupt`) while open | Critical | Bounded teardown (`close_context_bounded`) closes Chrome, releases `ProfileLease`, exits 130 cleanly | Unit (`test_open_profile.py`, `test_auth_open.py`) |
| 10 | D7 | Profile name contains brackets (`p[chain]`) | Medium | Output and error messages escape Rich markup so `[chain]` is preserved | Unit (`test_auth_open.py`) |
| 11 | D13 | Parity & `--help --json` snapshot gates | High | `"auth open": False` in `test_help_json.py`; `"auth open"` exempt in `test_cli_parity.py` | Unit (`test_help_json.py`, `test_cli_parity.py`) |
| 12 | D7 | Video upload consent remediation (`VIDEO_CONSENT_REMEDIATION`) | High | Directs user to `gflow auth open --profile <name>` first, with manual Chrome fallback | Unit (`test_migrated_extend.py`) |
