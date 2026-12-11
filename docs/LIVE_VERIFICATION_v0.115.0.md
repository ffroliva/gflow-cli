# Live verification — v0.115.0

Evidence for v0.115.0. Rows for each change were gathered on its pull-request head before merge;
the release rows below were run on `develop` at `3d2d2850`, the commit `chore/release-v0.115.0` is
cut from (the release branch adds the version bump, the release documents and, merged after the cut,
#1830, verified on the release branch at `b1c3b96c` in its own row), on 2026-12-06.

## Environment

| | |
|---|---|
| Profiles | Two profiles served `flow.google.com` |
| Entrypoint | CLI (`.venv` of the tree under test, never the installed release), the installed wheel where an e2e test says so, and the e2e suite |
| OS | Windows 11 (NTFS), system Google Chrome (`channel=chrome`) |
| Tree | Change rows: each change on its pull-request head before merge. Release rows: `develop` at `3d2d2850`, except the #1830 row, run on the release branch at `b1c3b96c` (after the merge of `develop` at `752d3bf8`). Pre-tag gates: the release branch at `b1c3b96c` |
| Veo credits spent | Change rows: 0. Release rows: 10 credits (50 → 40), one text-to-video clip |

## Summary

| Change | Surface | Verified live? | Cost |
|---|---|---|---|
| Project titles and character names validated before anything reaches Flow (#1808, PR #1826) | `tests/e2e/test_name_rule_e2e.py` (installed wheel) | ✅ 4 passed: a refused title exits 2 and the gflow home is unchanged byte for byte | $0 |
| A title Flow did not keep is reported on every command that creates or renames a project (#1804, PR #1816) | `tests/e2e/test_project_title_warnings_e2e.py`, two accounts | ✅ `project create` / `rename` on both accounts; `video t2v --project-name` on one, `video edit` on the other (submits aborted). `video extend`: see below | $0 |
| `gflow data sync --names` syncs titles from Flow's paged project list (#1799, PR #1821) | `tests/e2e/test_data_sync_titles_e2e.py` | ✅ 22 pages, 2,198 projects listed, 1 title written, a re-run writes 0; the refusal arm exits 11 with direct reads off | $0 |
| `gflow feedback` drafts an issue from the newest incident bundle (#1803, PR #1819) | `tests/e2e/test_feedback_e2e.py` (installed wheel, CLI and MCP) | ✅ 3 passed | $0 |
| Direct project creation, off by default (#1798, PR #1827) | `tests/e2e/test_project_create_direct_e2e.py` | ✅ passed twice on a probe profile (before and after the classification fixes): created through `flow_wire`'s own request, listed, deleted. Header names carried: `accept-language, content-length, content-type, cookie, host, origin, referer, sec-fetch-dest, sec-fetch-mode, sec-fetch-site, user-agent, x-same-domain` | $0 |
| A verified new project is kept when its rename reply is lost (#1784, PR #1805) | `tests/e2e/test_unconfirmed_project_title_bdd.py` (hermetic), `tests/e2e/test_migrated_rpc_readback_bdd.py` (live) | ✅ 2 passed hermetic; 1 passed live in 35 s with the `jHPbke`, `o8DA4` and `maseQ` replies made unreadable, each write recovered by readback | $0 |
| Extend reloads the clip route for a version not listed yet (#1769, PR #1780) | extend e2e with a 240 s budget | ✅ the extension was saved, 106.5 s end to end. The slow case (a version listed after more than three minutes) was not re-measured | (billed during the PR) |
| Storyboard panels option reaches the model instruction (#1754, PR #1791) | offline only | No Flow surface: the prompt tool runs before any Flow request | $0 |
| OpenAI-compatible `GET /v1/models` and `POST /v1/images/edits` on `gflow serve` (#1830, merged into the release branch after the cut) | `tests/e2e/test_openai_images_api_e2e.py` on the release branch at `b1c3b96c`; a real `gflow serve` on a local port for `/v1/models` | ✅ 3 passed in 118.8 s (generations, the OpenAI SDK with `n=2`, the SDK's `images.edit` with one reference); `GET /v1/models` answered 200 with `object: list` and the four image models `nano2`, `nano-pro`, `nano2-lite`, `image4` | $0 |
| `flow-changelog` job opens one issue per new changelog entry (#1800, PR #1807) | `scripts/ci/flow_changelog_watch.py --dry-run` against the public bundle | ✅ `entries: 46; new: 0` | $0 |

## Release rows (on `develop` at `3d2d2850`; the #1830 row on the release branch at `b1c3b96c`)

| Check | Command | Result | Cost |
|---|---|---|---|
| Plain text-to-image (release gate) | `gflow image t2i "<prompt>" --profile <funded profile> --json` | ✅ exit 0, `route: direct`, `visibility: headless`, `retried: false`; one JPEG (`ffd8ffe0`), 768 x 1376, 955,059 B | $0 |
| Plain text-to-video at cap 0 (`live-verify` step 0) | `gflow video t2v "<prompt>" --max-credits 0 --json` | ✅ exit 45 before any send: `CreditCapExceededError`, Flow quoted 30 credits for the profile's default model, `charged: no`, `next_action: fix_input` | $0 |
| Plain text-to-video to a file | the same prompt with `--model veo-lite --max-credits 10` | ✅ exit 0, `quoted_credits: 10`, `route: ui`, `visibility: headed`; one MP4 (`ftypisom`), H.264 720 x 1280 with AAC audio, 7.9 s, 7,903,131 B | 10 credits |
| Direct project create at the cut (`3d2d2850`) | `tests/e2e/test_project_create_direct_e2e.py` (funded profile) | ✅ 1 passed in 8.7 s: created with `route: direct`, read back from the project list, deleted | $0 |
| Name rule at the cut (`3d2d2850`) | `tests/e2e/test_name_rule_e2e.py` (installed wheel) | ✅ 4 passed in 24.7 s | $0 |
| Name rule over MCP (#1808) | `gflow mcp run` over stdio: `gflow_generate_video` with a refused `project_name`, `gflow_character_create` with a refused `name` | ✅ both `bad-parameter`, `charged: no`, `next_action: fix_input`, `errors` naming the field and `forbidden_character`; the refused value is not echoed; no browser process started | $0 |
| Name rule on the CLI (#1808) | `gflow project create --name <refused> --json` | ✅ exit 2, `bad-parameter`, `charged: no`, no browser process started | $0 |
| Unknown prompt tool (#1754) | `gflow image t2i "<prompt>" --tool no-such-tool --json`; MCP `gflow_generate_image` with `tools: [{"name": "no-such-tool"}]` | CLI ✅ exit 2, `bad-parameter`, `charged: no`. MCP ❌ fails as an unexpected error (`unknown`, `charged: maybe`, `next_action: none`); no browser starts. The wrapping predates this release; filed as [#1831](https://github.com/ffroliva/gflow-cli/issues/1831) | $0 |

## Not verified live, with the reason

- **#1804 over MCP, the `project_title_unconfirmed` warning:** it needs Flow to save a title other
  than the one requested, which no account here produces on request (#1808 now refuses the inputs
  that caused it). Covered by offline MCP tests; the CLI arm ran live in PR #1816.
- **#1804, `video extend`:** on one account the source upload stops at Flow's one-time
  upload-rights consent, which only the account holder can accept; on the other, Flow shows the
  Extend item disabled behind a plan upgrade. Covered by offline tests.
- **#1798, a lost reply after the send, the throttle and the refusal arms:** these cannot be
  produced against live Flow without faults Flow does not expose; they are pinned by offline
  tests against recorded reply shapes.
- **#1798 under `GFLOW_CLI_FLOW_HOST=labs.google`:** the setting skips the direct tier; the
  skip follows that setting, not the host Flow served, and no account here is served
  labs.google.

## Pre-tag gates

- `/gflow:check` on `chore/release-v0.115.0` (develop at `3d2d2850`): hygiene, size, doc links,
  website mirror and PII, council memory, plugin skills, commit trailers, `ruff check`,
  `ruff format --check` and `pyright src` (0 errors against the tree's own environment) pass.
  Offline suite (`-n 8 --dist worksteal`, `-o faulthandler_timeout=120`): 12,518 passed,
  54 skipped, 0 failed, coverage 95 %, 735.10 s.
- Re-run on the release branch at `b1c3b96c`, after `develop` (#1830) was merged into it: every
  `/gflow:check` gate above passes; offline suite (`-n 4 --dist worksteal`): 12,544 passed,
  54 skipped, 0 failed, coverage 95 %, 971.81 s. The commits after it change documentation,
  the LobeHub manifest's `gflow_feedback` description, and (#1833, merged from `develop`) help
  text, comments and tests only; the gates and the tests that read those files were re-run on the
  tagged commit.
- `/gflow:doc-review`: mechanical sections pass (352 files, 0 broken links; mirror in sync, nav
  complete; no private identifiers; release artifacts complete). Council: completeness YELLOW,
  cross-reference YELLOW, drift YELLOW, no RED. Fixed before the tag: the direct project create
  rule stated the same way everywhere (an HTTP 4xx other than 429 or RPC codes all 3, 7 or 16
  fall back; a throttle does not; the `direct_http` transport and host conditions), the
  `gflow_feedback` return shape (`status` included), the name rule's allowed directional marks,
  the `warnings` member in `docs/ERRORS.md`, `display_names.py` and the browserless project
  paths in `AGENTS.md`, `README.md` and `docs/ARCHITECTURE.md`, and a **Changed** block in
  `docs/PROJECT_STATUS.md`. The council's request to run the MCP twins of #1808 and #1754 live
  produced the refusal rows above and [#1831](https://github.com/ffroliva/gflow-cli/issues/1831).
  Deferred: stale line citations in `docs/FLOW_WIRE_RPCS.md` (present since earlier releases)
  and maintainer routing for the `flow-changelog` job.
