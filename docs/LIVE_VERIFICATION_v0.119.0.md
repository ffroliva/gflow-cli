# Live verification — v0.119.0

Evidence for v0.119.0, gathered on 2026-12-15 on `develop` at `669cbfdbf`, and for PR #2090 on the release tree at
`10ee1ee28`. Every run used the CLI or the e2e suite from the `.venv` of that tree, never the installed
release.

## Environment

| | |
|---|---|
| Profile | The test account, one profile served `flow.google.com` |
| Entrypoint | CLI (`uv run gflow` from the tree under test), the e2e suite (`pytest -m e2e`), and short scripts against the package where no command reaches the changed code |
| OS | Windows 11 (NTFS), system Google Chrome; Playwright 1.66.0 |
| Tree | `develop` at `669cbfdbf` (package metadata still reads 0.118.1); PR #2090 on `10ee1ee28` |

## Summary

| Change | Surface | Verified live? | Cost |
|---|---|---|---|
| A direct `gflow image t2i` saves the full-size image, not a 512 px preview (#2086, PR #2104) | CLI `image t2i`, direct route | Yes: two direct runs at 16:9 each saved a 1376x768 JPEG, matching the reply's `dimensions`; the saved image's URL ends in `=s0`. `test_direct_image_worker_e2e.py` (queued direct text-to-image and image-to-image): 2 passed | 0 credits (image quota) |
| `CHROME_BINARY` selects the browser for sign-in and generation (PR #2105) | CLI `auth open`, `auth login`, generation; `gflow doctor` | Yes: `image t2i` with `CHROME_BINARY` set to the installed Chrome exits 0; `client.persistent_context_launch` logs `channel: null` and `executable_path` set to that file, and the Chrome process holding the profile ran that executable. `gflow doctor --json` reports `env.browser_binary` as `info` naming the file, and as `warn` (`Configuration error: CHROME_BINARY names ... which is not an executable file`) for a missing path. `test_auth_open_e2e.py`: 2 passed. Not run: `auth login` with the variable set (interactive sign-in), Linux and macOS, and browsers other than Chrome | 0 credits (image quota) |
| The `playwright` pin moves to `>=1.66.0,<1.67.0` (#2087, PR #2107) | Every browser path | Yes, indirectly: every run in this ledger used Playwright 1.66.0 | - |
| Opening the database on Windows no longer starts `icacls` for files gflow created (#2011, PR #2093) | Data catalog, Windows | Yes, outside the CLI: a script created a catalog with `DataStore.open` on NTFS and reopened it twice, counting `icacls` launches: 0, 0, 0. Control: a database file created beforehand by `sqlite3` is hardened on open (1 launch) | $0 |
| New projects on flow.google.com are no longer stopped by Flow's first-run notice (#2030, PR #2108) | Project creation on flow.google.com | Partial: `test_consent_dialog_new_project_bdd.py` (real Chromium, Flow served by route interception): 4 passed. Both `image t2i` runs above created their project through the changed path (`migrated.project_created`). **Not live-verified against the notice itself:** the test account's profile does not show the first-run notice, so the dismissal did not run on Flow | 0 credits |
| A job another process is running is not settled by startup recovery (#2050, PR #2094) | UI application startup (`ui/app.py`), queued jobs | Yes for the recovery code; see the finding below. Two processes on a scratch catalog: with another process holding `t-live`'s task lease, starting the UI application settled only the abandoned row (`failed=1`, `t-live` stayed `processing`); after the holder exited, a second start settled `t-live`. `test_direct_image_worker_e2e.py`: 2 passed (the worker holds the task lease). `test_crash_recovery_e2e.py` (a real text-to-video through the worker under `hold_task`, then recovery of its checkpoint): 1 passed | 10 Veo (crash-recovery e2e) |
| The headed generation window no longer comes to the front on macOS (PR #2095) | Headed browser, macOS | **Not live-verified:** macOS only; no macOS machine was available. `test_macos_hidden_window_e2e.py`: 2 skipped on Windows | - |
| `character create --face-prompt` / `--body-prompt` reports `charged: "maybe"` after a post-portrait failure (#2042, PR #2091) | CLI and MCP `character create` on flow.google.com | **Not live-verified:** the changed rows need Flow to refuse a step after the portrait request (for example an unusual-activity refusal), which cannot be induced on demand | - |
| Two more browser-engine timeouts are typed (#2014, PR #2099) | `create_project`, `video chain`, image-to-video remote frame | Partial: `test_engine_timeout_typing_bdd.py` (real Chromium, route interception): 4 passed, including the missing remote frame with an uncreatable screenshot directory. Timeouts were not induced on Flow. The `video chain` partial path was not run | 0 credits |

### Finding: `gflow serve` does not run startup recovery on this tree

**Resolved in the release prep:** the changelog entry for #2050 now names the worker application's
startup (`gflow_cli.ui.app`) and states that `gflow serve` and `gflow mcp run` run no startup
recovery. The finding as recorded on `develop` follows.

The draft changelog entry for #2050 said "Starting `gflow serve` no longer settles a job another
process is still running". On this tree `gflow serve` starts the MCP HTTP server (`mcp.server.main_http`); the
startup recovery (`recover_processing`) is called only from the lifespan of `ui/app.py`, which no
CLI command launches (`ui.server.run_server` has no caller). Observed: `gflow serve --port 8799` was
started and stopped twice against a scratch catalog holding two abandoned `processing` rows, once
with one row's lease held by another process and once with both leases free; both rows stayed
`processing` both times, and the log has no `Recovered hung processing tasks on startup` line. The
fix itself works where recovery runs (the UI application row above). The changelog entry's wording
should name the UI application's startup, or `gflow serve` should be shown to reach it, before the
release.

## Release rows

Run on 2026-12-15, CLI from the tree's `.venv`. Balance before the video runs: 42 credits; after them: 22 credits (20 spent: 10 on the crash-recovery e2e, 10 on the plain text-to-video).

| Run | Result | Evidence |
|---|---|---|
| Plain `gflow video t2v --aspect 16:9 --max-credits 16`, nothing injected (`live-verify` step 0) | First attempt (18:02): exit 10, `WafRejectionError`, `PUBLIC_ERROR_UNUSUAL_ACTIVITY` on `YhhmEf`, `charged: no` (balance unchanged at 32), after a quote of 10 credits. Retried once after a 35-minute cooldown on the unchanged tree (18:38): ✅ exit 0, `route: ui` (`direct.fallback_to_ui`, `unsupported_shape`), `visibility: headed`, quoted 10 credits, `MEDIA_GENERATION_STATUS_SUCCESSFUL` (balance 32 → 22). Recorded as an external refusal | 1 MP4 (`ftyp`), 1280x720 h264 with AAC audio, 8.0 s, 4 186 756 bytes; a frame was opened and shows the prompt (a red kite over a grey sea) |
| `gflow image t2i --aspect 16:9`, no `--project` | ✅ exit 0, `route: direct`, `visibility: headless`, `NARWHAL`, reply `dimensions` 1376x768 | 1 JPEG (`ff d8 ff e0`), 1376x768, 220 101 bytes |
| `gflow image t2i --aspect 16:9` with `CHROME_BINARY` set to the installed Chrome | ✅ exit 0, `route: direct`, `visibility: headless`, 1376x768; `client.persistent_context_launch` with `channel: null` and the configured `executable_path` | 1 JPEG (`ff d8 ff e0`), 1376x768, 186 152 bytes |
| `gflow auth status` | First run: exit 1, `Signed in to Google, but not to the Flow app` (`auth_migrated_fallback_not_signed_in`, landed on `www.google.com`). Re-run once on the unchanged tree, a minute later: exit 0, `Flow session verified as` the test account. Recorded as an external flake; the image runs that followed used the session normally | - |
| e2e: `test_auth_open_e2e.py`, `test_consent_dialog_new_project_bdd.py`, `test_engine_timeout_typing_bdd.py`, `test_macos_hidden_window_e2e.py` | ✅ 10 passed, 2 skipped (macOS only), 59.6 s | 0 credits |
| e2e: `test_direct_image_worker_e2e.py` (`GFLOW_CLI_E2E_PROFILE` set) | ✅ 2 passed, 86.6 s | 0 credits (image quota) |
| e2e: `test_crash_recovery_e2e.py` (`GFLOW_CLI_E2E_RUN_VIDEO=1`) | ✅ 1 passed, 103.5 s; the recovered row reads `indeterminate`, no resubmit. Its clip: 1 MP4 (`ftyp`), 720x1280 h264 with AAC audio, 8.0 s, 11 536 384 bytes | 10 credits (balance 42 → 32). The test's docstring says it spends one credit; Flow charged 10 for this `veo-lite` 9:16 clip at the default duration, so the docstring's cost is out of date |
| `gflow serve --port 8799` start and stop, twice, on a scratch catalog | Started and stopped cleanly; no startup recovery ran (see the finding) | $0 |
| UI application (`ui.server.run_server`) start and stop, twice, on a scratch catalog | First start, `t-live` lease held by another process: `Recovered hung processing tasks on startup failed=1 indeterminate=0`; `t-live` `processing`, `t-dead` `failed` (`daemon-recovery`). Second start, lease free: `t-live` `failed` | $0 |

## Character image models in `data usage` (PR #2090)

Verified live on the release tree, against the test account (served flow.google.com).

- `gflow data usage --json` before: one window, `Nano Banana 2.1 & 2 Lite`, 6 images.
- `gflow character create --project <id> --name "LV0119 Presenter" --face-prompt "..." --json`: exit 0, `status: ok`, one workflow id and one primary media id, `image_paths: []`. The image was not downloaded, so this exercised the no-local-file slot path. A `migrated.character_reply_missing` warning (`ogiZ0b`) was logged; the character was created.
- `gflow data usage --json` after: a new window, `Nano Banana 3`, 1 image, first use at the creation time. The model was read off Flow's outgoing generate request, not taken from a default. Before #2090 the image was not counted at all.
- Credits: none (image quota only).

## Pre-tag gates

Recorded on the release branch.

- `/gflow:doc-review`: mechanical sections 1-7 pass after fixes. Council verdict: YELLOW across all 3
  auditors, no Tier 1 finding. Fixed in the release prep: a duplicated `[0.119.0]` cookbook entry
  (shipped in 0.118.1) and its row here, the #2050 entry's scope (the worker application's startup
  only), the `CHROME_BINARY` entry's environment-only note, the browser-mode version stamps in
  `AGENTS.md`, the READMEs and `docs/BROWSER_MODES.md`, and this ledger's tree and wording. Deferred:
  an operator note on the per-task lease (`worker/task_lease.py`). Council reports are local-only.

## Post-tag evidence

Recorded after the tag is pushed.
