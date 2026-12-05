# `gflow auth open` Implementation Plan (#1788)

**Goal:** Provide `gflow auth open [--profile NAME] [--browser auto|chrome|internal] [--url URL]`
to safely open an existing managed profile browser in the foreground without auto-closing,
holding `ProfileLease` and using `login_launch_kwargs` so manual steps (such as accepting
Flow's one-time video upload rights dialog, #1540) do not corrupt profile locks or macOS
cookies (#1787).

**Architecture:**
- `src/gflow_cli/auth/open_profile.py`: profile boundary/existence validation, HTTPS URL
  validation, strategy-safe channel resolution + engine compatibility guard, `ProfileLease`
  + `async_playwright()` lifecycle, wait-for-window-close loop, and bounded teardown.
- `src/gflow_cli/auth/__init__.py`: `open_browser(name, browser, url)` helper.
- `src/gflow_cli/cli.py`: `@auth.command("open")` Click command with clean `GFlowError`
  and `KeyboardInterrupt` (exit 130) handling.
- `src/gflow_cli/api/transports/_mc_upload_consent.py`: simplify `VIDEO_CONSENT_REMEDIATION`
  to point at `gflow auth open --profile <name>` first, retaining the manual Chrome flags
  fallback.

## Tasks

- [x] Add `src/gflow_cli/auth/open_profile.py` and export `open_browser` in `src/gflow_cli/auth/__init__.py`.
- [x] Add `@auth.command("open")` in `src/gflow_cli/cli.py`.
- [x] Update `VIDEO_CONSENT_REMEDIATION` in `src/gflow_cli/api/transports/_mc_upload_consent.py`.
- [x] Add offline unit tests in `tests/auth/test_open_profile.py` and `tests/cli/test_auth_open.py`; update `tests/api/transports/test_migrated_extend.py`.
- [x] Update parity/snapshot gates (`tests/cli/test_help_json.py`, `tests/mcp/test_cli_parity.py`) and canonical docs (`AGENTS.md`, `docs/AUTHENTICATION.md`, `docs/USAGE.md`, `docs/BROWSER_MODES.md`, `KNOWN_ISSUES.md`, `skills/gflow-cli/SKILL.md`, `CHANGELOG.md`).
- [x] Regenerate `website/docs/` and `plugins/gflow/skills/` and run all CI gates + pytest.
