# Live verification — v0.118.1

Evidence for v0.118.1. The change rows were gathered on the pull-request head of #2092 and restate the
evidence recorded there. The release rows were run on the release branch cut from `develop` at
`f28870919`; `develop` then received #2017 (`b1499d372`), which the release branch merged on 2026-12-15.

## Environment

| | |
|---|---|
| Profile | A profile served `flow.google.com`; the home page opens on the tab Flow last showed |
| Entrypoint | CLI (`.venv` of the tree under test, never the installed release), the MCP tool functions where an e2e test calls them, and the e2e suite |
| OS | Windows 11 (NTFS), system Google Chrome (`channel=chrome`) |
| Tree | Change rows: the pull-request head, and `develop` for the control. Release rows: `develop` at `b1499d372` plus the version bump and release documents |

## Summary

| Change | Surface | Verified live? | Cost |
|---|---|---|---|
| Creating a project selects the projects tab on Flow's redesigned home (#2092, #2085) | `gflow project create`, every generation without `--project`, the sign-in workspace check (`gflow auth status`) | Yes. Control: on unfixed `develop` with the profile on the quick-flows tab, `test_cli_project_create_and_rename_land_on_flow` fails after 40 s with exit 23 (`UiSelectorDriftError`). On the fix, with the profile on the quick-flows tab: `test_cli_project_create_from_the_quick_flows_tab` and `test_workspace_is_attested_from_the_quick_flows_tab` pass, as do the other project-create, rename, title-warning and workspace-check tests (below). Both tests first reopen the profile in a second session and assert it shows the quick-flows tab with no New project button | 0 credits |
| A tab click that times out is reported as the button's selector drift | `gflow project create` | **Not live-verified:** Flow does not time out on the pill here. Covered by an offline test proven red without the change | - |
| The documentation loader serves LF line endings from a CRLF checkout (#1983, PR #2017) | CLI `gflow docs`, MCP `gflow://docs` | See the release rows: `gflow docs` run on a CRLF copy of a page on the release tree. No Flow surface | $0 |
| Documentation flowcharts have larger text (#2083) | Documentation site | **Not live-verified:** no Flow surface; this release did not re-check the rendered page | - |
| Cookbook catalog and recipe pages (#2089) | Website | **Not live-verified:** no command behaviour changes | - |

## Release rows (release branch)

Run on 2026-12-15, CLI from the release tree's `.venv`.

| Run | Result | Evidence |
|---|---|---|
| Plain `gflow video t2v --aspect 16:9 --max-credits 16`, nothing injected (`live-verify` step 0), on a second funded profile with the account owner's approval to spend | ✅ exit 0, `route: ui`, quoted 5 credits, `MEDIA_GENERATION_STATUS_SUCCESSFUL` (balance 52 → 47) | 1 MP4 (`ftyp`), 640x360 h264 with AAC audio, 5.0 s, 1 718 405 bytes; a frame was opened and shows the prompt (a red kite over a grey sea) |
| `gflow image t2i --aspect 16:9`, no `--project` (creates its project through the changed path) | ✅ exit 0, `NARWHAL`, 1376x768 | JPEG, 30.9 KB, opened |
| e2e (`-m e2e`, quick-flows tab selected beforehand): `test_project_create_e2e.py` (6), `test_workspace_oracle_e2e.py` (3), `test_project_title_warnings_e2e.py::test_cli_project_create_and_rename_report_the_title_flow_saved` (1), video tests deselected | ✅ 9 passed, 1 failed in the first run. The failure was `test_cli_project_create_from_the_quick_flows_tab`, in the test helper's second browser session, which raised `net::ERR_ABORTED` on its own navigation to `flow.google.com` before the command under test started. The same test alone, re-run: 1 passed (38 s). The helper navigation abort recurred in no other run (the test passed three times on the pull-request head) | 0 credits |
| e2e on the pull-request head: video tests `test_mcp_video_without_a_project_reaches_the_submit` and `test_cli_video_t2v_project_name_creates_the_project_before_the_aborted_submit` | **Not passing there:** the profile had too few Flow credits; both were refused with exit 37 (`charged: no`) before any submit. Three further video tests skipped. The release-tree plain `video t2v` above covers a generation with no `--project` on a funded profile | blocker: credits |

## Pre-tag gates

| Gate | Result |
|---|---|
| `/gflow:changelog` | `[Unreleased]` migrated to `[0.118.1] — 2026-12-15`; link footer `v0.118.0...v0.118.1` |
| `/gflow:check` | Hygiene, size, doc links, website PII, website mirror, council memory, plugin skills, release artifacts; `ruff check`, `ruff format --check`; `pytest -m "not live and not e2e and not smoke" -n 4 --cov`: 14727 passed, 57 skipped, 1 failed, coverage 95%. The failure was the version smoke test reading package metadata stale from before the bump; after `uv sync --frozen` it passed (2 passed) |
| `/gflow:doc-review` | By hand (a sweep of tracked files for `0.118.0`), not by the three-auditor council. Version labels moved from `v0.118.0` to `v0.118.1` in the README family, `AGENTS.md`, `docs/BROWSER_MODES.md` and its website mirror (the browser modes are unchanged); `docs/INDEX.md` points at this ledger; `docs/PROJECT_STATUS.md` and the CHANGELOG describe the change |

## Post-tag evidence

Recorded after the tag is pushed.
