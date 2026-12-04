# Live verification — v0.114.0

Evidence for v0.114.0. Rows from the 2026-12-04 bug wave were gathered on each pull-request head
before merge; the release rows below were run on `develop` at `e9e693ca`, the commit
`chore/release-v0.114.0` is cut from (the release branch adds only the version bump and release
documents), on 2026-12-04.

## Environment

| | |
|---|---|
| Profiles | Two profiles served `flow.google.com`: one with Extend enabled (18 Veo credits at the start of the wave), one with Extend disabled at account level (50 Veo credits) |
| Entrypoint | CLI (`.venv` of the tree under test, never the installed release), the MCP tool in process, and the e2e suite |
| OS | Windows 11 (NTFS), system Google Chrome (`channel=chrome`) |
| Tree | Wave rows: each change on its pull-request head before merge. Release rows: `develop` at `e9e693ca` |
| Veo credits spent | Wave rows: 16 credits on the Extend profile (four billed extends: three for #1769, one for #1761). Release rows: 10 credits (50 → 40), one text-to-video clip |

## Summary

| Change | Surface | Verified live? | Cost |
|---|---|---|---|
| Image model picker excludes the aspect dropdown; aspect bound from it (#1772, #1773, PR #1777) | `tests/e2e/test_migrated_image_model_switch_bdd.py`; hermetic `tests/e2e/test_image_aspect_dropdown_bdd.py` (real Chromium, local page) | ✅ live model switch 1 passed (154 s): Nano Banana Pro, then Nano Banana 2.1, on the radio variant. The dropdown variant is served to no account available here; the hermetic e2e reproduces the reported `TimeoutError` on the old code and passes 3/3 on the fix (in CI) | $0 |
| Static retirement date 2026-12-07 (#1775, PR #1778) | `tests/e2e/test_model_catalog_drift_e2e.py` (`e2e_auth`) | ✅ RED on the old date, 1 passed on the fix: `gflow doctor` reports no retirement-date move against Flow's live catalog | $0 |
| Credit price changes in the drift check (#1555, PR #1774) | `tests/e2e/test_credit_price_drift_bdd.py`, `tests/e2e/test_model_catalog_drift_e2e.py` | ✅ 2 passed (8 s) on the merged head: Flow's live costs agree with gflow's table, and the drift check reads | $0 |
| Accepted media named after an unexpected error (#1761 routes 1–3, PR #1779) | `tests/e2e/test_extend_accepted_ids_bdd.py` (`e2e_video`): a real accepted extend, then an injected failure in `clip_bytes` | ✅ exit 1 with `completed_media_ids` = the extension's id, `charged: maybe`, `next_action: reconcile`, detail "Flow accepted the video submission…" (90.8 s). The run's last assertion read `retryable` from the `error_raised` log line instead of the `--json` envelope; the test now reads the envelope, and the envelope's `retryable` is covered offline (`tests/test_json_output.py`). Agent-only and labs routes: offline only (see below) | 4 credits |
| A page closed after the submit click is not retryable (#1761 route 4, PR #1782) | hermetic `tests/e2e/test_closed_page_after_click_bdd.py` (real Chromium, a page that closes itself on the click) | ✅ 3 passed (3 s): video and image each clicked once and ended `maybe` / `reconcile`; a page closed before the click stays retryable. On the old code the same test failed after 242 s with `next_action: retry` | $0 |
| Retired-model refusal names the running profile's date (#1767, PR #1781) | `tests/e2e/test_refusal_profile_date_e2e.py` (CLI and MCP, capped at 1 credit, submits aborted) | ⛔ not observable yet: on the profile that is not the default, Flow's menu offers every mapped model, so all 10 cases (5 CLI, 5 MCP) reached the settings-pane quote and stopped at the cap with `charged: no`. Offline, the refusal names the running profile's date through `run_video` and `run_video_edit`. The three retiring models leave Flow on 2026-12-07; the same e2e then sees the refusal with no code change | $0 |

### Release tree (`develop` at `e9e693ca`, 2026-12-04)

| Change | Surface | Verified live? | Cost |
|---|---|---|---|
| Plain text-to-image (release gate) | `gflow image t2i "<prompt>" --profile <funded profile> --json` | ✅ exit 0, `route: direct`, `visibility: headless`, `retried: false`; one JPEG (`ffd8ffe0`), 768 x 1376, 614,613 B. The first attempt, which created a new project, ended exit 7 (`RpcResponseUnavailableError`, `charged: maybe`, `next_action: reconcile`): Flow's reply to the project rename (`o8DA4`) was not read within 120 s. The project existed; a text-to-image into it with `--project`, and a second plain run, both exited 0 | $0 |
| Plain text-to-video at cap 0 (`live-verify` step 0) | `gflow video t2v "<prompt>" --max-credits 0 --json` | ✅ exit 45 before any send: `CreditCapExceededError`, Flow quoted 30 credits for the profile's default model, `charged: no`, `next_action: fix_input`. With `--max-credits 10` the same default was refused the same way | $0 |
| Plain text-to-video to a file | the same prompt with `--model veo-lite --max-credits 10` | ✅ exit 0, `quoted_credits: 10`, `route: ui`, `visibility: headed`; one MP4 (`ftypisom`), 2,077,542 B | 10 credits |
| `gflow capabilities --profile` | read-only | ✅ exit 0, `host_observed` present | $0 |
| `gflow models list --profile` | read-only | ✅ exit 0, `provenance.source: live` | $0 |
| `gflow config list --show-origin`, `gflow doctor` | read-only | ✅ exit 0; doctor exit 33 (findings present), `models.catalog_drift`: 15 families, all mapped; `env.unknown_keys` passes | $0 |

## Not verified live, with the reason

- **#1761, agent-only and labs routes:** no account available here is served the agent-only
  composer, and `labs.google/fx/tools/flow` redirects to flow.google.com on every profile tested.
  Covered by offline tests.
- **#1761, a re-run of the extend e2e after its test fix:** the profile with Extend enabled has
  2 credits left and an extend costs 4; the other profile has Extend disabled at account level.
- **#1761 route 4 against live Flow:** closing a live page after a video submit spends credits on
  a generation nobody keeps; the hermetic browser test exercises Playwright's real closed-page
  error instead.
- **#1767:** see the summary row; the refusal fires only once Flow's menu leaves a model out.

## Not in this release

- **#1769** (extend fallback waits for the extension's version): three billed runs showed that
  Flow lists a new version between about 50 s and more than three minutes after the extend's
  reply, so a wait inside the run covers only the fast case
  (the spike `docs/superpowers/spikes/2026-12-04-extend-version-listing-lag.md` is on draft
  PR #1780). The issue stays open.

## Pre-tag gates

- `/gflow:check` on `release/v0.114.0` (develop at `e9e693ca` plus the version bump and release
  documents): hygiene, size, doc links, website mirror and PII, council memory, plugin skills,
  commit trailers, release artifacts, `ruff check`, `ruff format --check` and `pyright src`
  (0 errors) pass. Offline suite (`-n 8 --dist worksteal`, `-o faulthandler_timeout=120`):
  11,567 passed, 54 skipped, 0 failed, coverage 94 %, 303.59 s.
- `/gflow:doc-review`: mechanical sections pass (345 files, 0 broken links; mirror in sync, nav
  complete; no private identifiers). Council: cross-reference RED, completeness YELLOW, drift
  YELLOW, every blocking finding traced to PR #1782 not yet being on the release branch; it was
  merged (`e9e693ca`) and merged into the release branch, which resolves them. Also fixed in the
  release commit: the #1773 entry no longer implies a changed `charged` value (exit 23 keeps the
  class default `maybe`), and the wave plan's completed tasks are checked.
