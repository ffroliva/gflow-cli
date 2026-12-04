# Live verification — v0.113.0

Evidence for v0.113.0. Rows from the 2026-12-03 issue wave were gathered on each pull-request head
before merge; the release rows below were run on `develop` at `1c2f6a04`, the commit
`chore/release-v0.113.0` is cut from (the release branch adds only the version bump and release
documents), on 2026-12-04.

## Environment

| | |
|---|---|
| Profiles | One profile served `flow.google.com` with a funded balance (22 Veo credits at the start of the release rows) |
| Entrypoint | CLI (`.venv` of the tree under test, never the installed release), the MCP tool in process, the installed wheel for the hermetic e2e, and the e2e suite |
| OS | Windows 11 (NTFS), system Google Chrome (`channel=chrome`) |
| Tree | Wave rows: each change on its pull-request head before merge. Release rows: `develop` at `1c2f6a04` |
| Veo credits spent | Wave rows: 28 credits (the billed accepted-video e2e for #1701 across its CLI, MCP and composer scenarios and pull-request heads: 24; one extend for #1352: 4). Release rows: 4 credits (22 → 18), one text-to-video clip |

## Summary

| Change | Surface | Verified live? | Cost |
|---|---|---|---|
| Accepted direct video named on failure (#1701, PRs #1763, #1765) | `tests/e2e/test_direct_video_accepted_ids_bdd.py` (`e2e_video`) | ✅ CLI and MCP direct scenarios 2 passed (120 s) and the composer scenario 1 passed (69 s): each error named the one accepted media id with `maybe` / `reconcile`, and `gflow data download <media_id>` saved that clip with no further submit | 24 credits |
| Extended clip saved from its current version (#1352, PR #1770) | `gflow data download` on a clip extended twice; one `gflow video extend` with Flow's finished reply stripped of its URL | ✅ download saved the current version (7,257,567 B) where it had saved the older one (5,672,682 B). The extend fallback, with Flow not yet listing the new version, ended in `MediaDownloadError` (exit 6, `charged: yes`) naming the clip rather than saving the previous version; `gflow data download` a minute later saved the extension (2,249,937 B). Follow-up: #1769 | 4 credits |
| Missing image `@mention` refused on the direct route (#1682, PR #1768) | `tests/e2e/test_migrated_image_character_mention_bdd.py`, `test_migrated_missing_character_mention_bdd.py` (`e2e_image`) | ✅ 6 passed (186 s): CLI and MCP bind, bind next to an uploaded reference, entity-id-only refusal, CLI and MCP refusal of a missing character (exit 32) | $0 |
| `data media --check` and `gflow_check_media` (#897, PR #1759) | `gflow data media <id> --check --json`; `tests/e2e/test_data_media_check_bdd.py` (`e2e_data`) | ✅ a clip recorded locally as failed reported `state: generated`, `local_state: failed`; after recovery, `local_state: stored` with the file listed | $0 |
| Model retirement dates from Flow's catalog (#1375, PR #1762) | `gflow models list --refresh`, MCP `gflow_list_models` | ✅ `source: live` with Flow's dates; the second call read the snapshot; MCP returned the same | $0 |
| Served host per profile (#1212, PR #1760) | `gflow credits user`, then `gflow capabilities --profile` | ✅ `host_observed` went from `null` to `flow.google.com` after a direct read | $0 |
| Browser close before Create or during `project rename` (#1706, PR #1708) | two browser-close e2e tests | ✅ 2 passed: a retryable error, `charged: no` | $0 |
| `gflow config` (#1726, #1735, #1746; PRs #1729, #1745, #1766) | `tests/e2e/test_config_e2e.py` (installed wheel, no browser) | ✅ 17 passed on the #1745 head; the locale read from `.env` reached a real Chrome launched by `setup()` | $0 |
| Prompt tools (#1720, #1721, #1757; PRs #1752, #1753, #1758) | `gflow tools run storyboard` / `creative-director` against Google's OpenAI-compatible endpoint | ✅ every shot names camera position and movement; a refused key is exit 6 with `charged: no`; output keeps its paragraphs | $0 |
| `download` / `generations` aliases (#1195, PR #1727) | `tests/e2e/test_catalog_aliases_e2e.py` (installed CLI) | ✅ hermetic e2e | $0 |
| Canary image probe and broken-checkout report (#1749, #1747; PRs #1750, #1748) | nightly canary runner and task registration | Covered offline; the probe's three tests are the existing $0 image e2e tests, and the release-row text-to-image above exercises the same headless mint | $0 |
| Redacted failure text hashed (#1680, PR #1692); `click>=8.2.0` (#1731, PR #1732) | persistence and packaging | Not a Flow surface; covered offline | — |
| UI driver architecture doc (#531, PR #1756), agent docs (PR #1733), test and CI changes (PRs #1734, #1739, #1741, #1751, #1764) | documentation, tests, CI | Not a Flow surface | — |

### Release tree (`develop` at `1c2f6a04`, 2026-12-04)

| Change | Surface | Verified live? | Cost |
|---|---|---|---|
| Plain text-to-image (release gate) | `gflow image t2i "<prompt>" --profile <funded profile> --json` | ✅ exit 0, `route: direct`, `visibility: headless`, `retried: false`; one JPEG (`ffd8ffe0`), 768 x 1376, 856,967 B | $0 |
| Plain text-to-video at cap 0 (`live-verify` step 0) | `gflow video t2v "<prompt>" --max-credits 0 --json` | ✅ exit 45 before any send: `CreditCapExceededError`, `charged: no`, `next_action: fix_input` | $0 |
| Plain text-to-video to a file | the same prompt with `--max-credits 4` | ✅ exit 0, `quoted_credits: 4`, `route: ui`, `visibility: headed`; one MP4 (`ftypmp42`), 1,493,606 B | 4 credits |
| `gflow capabilities --profile` | read-only | ✅ exit 0, `host_observed` present | $0 |
| `gflow models list --profile` | read-only | ✅ exit 0, retirement dates with `retires_on_observed_at` | $0 |
| `gflow config list --show-origin`, `gflow doctor` | read-only | ✅ exit 0; doctor exit 33 (findings present) with the `env.unknown_keys` check reported | $0 |

## Not verified live, with the reason

- The rewritten final step of `tests/e2e/test_extend_download_current_version_bdd.py` (#1352) was
  written from the one billed extend above and was not re-run, so that the release spends no
  second billed extend on the same check. Its offline tests fail without the fix.
- macOS, Linux and accounts served labs.google: blocked on hardware and on an account we do not
  control.

## Pre-tag gates

- `/gflow:check` on `develop` at `1c2f6a04`: hygiene, size, doc links, website mirror and PII,
  council memory, plugin skills, commit trailers, `ruff check`, `ruff format --check` and
  `pyright src` (0 errors) pass. Offline suite (`-n 8 --dist worksteal`,
  `-o faulthandler_timeout=120`): 11,489 passed, 54 skipped, 0 failed, coverage 94 %, 508.63 s; no test reached the faulthandler timeout, and `tests/scripts/` (#1738) passed under full-suite load.
- `/gflow:doc-review`: completeness YELLOW, cross-reference GREEN, drift GREEN, no RED. Fixed in
  the release-prep commit: the `e2e_config` sub-marker and `data media --check` /
  `gflow_check_media` in `AGENTS.md`. Deferred: a mention of `gflow config` and
  `gflow_check_media` in the `README.md` command-group overview.
