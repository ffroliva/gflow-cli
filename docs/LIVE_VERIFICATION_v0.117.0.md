# Live verification — v0.117.0

Evidence for v0.117.0. Rows for each change were gathered on its pull-request head before merge
and restate the evidence recorded in each pull request. The release rows were run on the release
branch cut from `develop` at `a2dd8422` on 2026-12-10.

## Environment

| | |
|---|---|
| Profile | One profile served `flow.google.com`, with no paid Google AI plan |
| Entrypoint | CLI (`.venv` of the tree under test, never the installed release), the MCP tool functions where an e2e test calls them, and the e2e suite |
| OS | Windows 11 (NTFS), system Google Chrome (`channel=chrome`) |
| Tree | Change rows: each change on its pull-request head before merge. Release rows: the release branch at `a2dd8422` plus the version bump and release documents |
| Veo credits spent | Release rows: 8 credits, one text-to-video clip (balance 70 → 62). Change rows: none recorded beyond image quota |

## Account limits (not regressions)

The test profile has three limits that shape what could be run. None is a gflow defect:

- **No paid Google AI plan.** Flow refuses Nano Banana Pro (`GEM_PIX_2`) and the Nano Banana 3
  image-layer and layered-SVG calls with `PUBLIC_ERROR_MODEL_ACCESS_DENIED`; gflow exits 11 (layers,
  SVG) or skips the e2e case (#1964), with nothing charged.
- **1080p video export is disabled** for the account's plan; a 1080p upscale is refused by name and
  the 1080p e2e cases skip on that refusal (#1965).
- **Back-to-back runs are throttled.** Flow answers `PUBLIC_ERROR_UNUSUAL_ACTIVITY` (exit 10,
  `charged: no`) after a burst of runs and asks for a 30 to 60 minute cooldown, so live runs were
  spaced out.

## Summary

| Change | Surface | Verified live? | Cost |
|---|---|---|---|
| `image t2i` / `image i2i` accept Flow's `Z9cAtf` submit and `iFxMud` result wire beside `ogiZ0b` (#1954, #1955, #1957, PR #1963) | CLI `image t2i/i2i`, MCP `gflow_generate_image`, `gflow serve` (UI path) | **Not live-verified on the new wire:** no account available to the maintainers is served `Z9cAtf`/`iFxMud`. That path is covered by offline tests built from the reported traffic. The existing `ogiZ0b` path was verified live on the pull-request head: CLI `image t2i` and `image i2i --ref <local file>` under `ui_automation`, exit 0, one image each. Three MCP e2e cases were refused by Flow before generation (`PUBLIC_ERROR_UNUSUAL_ACTIVITY`, `charged: no`) on two runs 45 minutes apart. Release row below. The three issues stay open until a reporter served the new wire confirms | 0 Veo (image quota) |
| A prompt swallowed by a late Flow dialog is typed again (#1939, PR #1958) | Composer, `video extend`, `video edit`, `character create` | ✅ Real-Chromium BDD `test_changelog_dialog_prompt_typing_bdd.py` 3 passed; live under `ui_automation`: multi-line `image t2i` (twice), `image t2i` with a literal `@@`, `image i2i --ref`, all exit 0 with the readback matching on the first attempt; `test_character_create_from_prompts_bdd.py` (CLI and MCP) 4 passed. `video extend` and `video edit` were not run live (they spend Veo credits); they share the helper verified above | 0 Veo |
| Character slot images fall back to the `Zzl0ze` media URL when the labs route refuses (#1940, PR #1959) | `character create` read-back, CLI and MCP | ✅ `test_character_create_binds_parent_entity` passed (55.7 s). Live read-back of an existing two-slot character: by default both slot images downloaded from `Zzl0ze` as JPEG files (181 744 and 118 112 bytes); with the labs route forced first, `media.getMediaUrlRedirect` answered HTTP 401 for each slot and the `=s0` `Zzl0ze` URL returned the same files. `test_saga_slot_lookup_reads_each_body_and_face_media_id` was blocked: Flow refused its character-create setup step with `PUBLIC_ERROR_UNUSUAL_ACTIVITY` before the code under test ran | image quota |
| Nano Banana 3 image layers and layered SVG (PR #1960, based on #1953) | CLI `image layers` / `image svg`, MCP `gflow_decompose_image_layers` / `gflow_generate_svg_layers` | Partial, by account limit: CLI and MCP both reach Flow, Flow refuses `b7qELb` with `PUBLIC_ERROR_MODEL_ACCESS_DENIED`, gflow exits 11 with `charged: no`. The success path was run live by the contributor on a paid account (`1 passed`, 0 Veo credits), also under `ui_automation`. A paid-plan account is the external blocker for re-running it here. Release row below | 0 Veo |
| A just-created project is not read back before submit (#1931, PR #1961) | Direct route, any command that creates a project | ✅ `scripts/dev/measure_flow_reads.py --only "image t2i"`: direct requests 3 → 2 (no `ngNC2`). `test_direct_image_e2e.py`: 11 passed, 3 skipped, 4 failed; the changed path (`test_plain_t2i_is_generated_by_the_direct_transport`) passed; the 4 failures were Nano Banana Pro refusals (account limit), now skipped by #1964 | 0 Veo |
| A video upscale refused before rendering reports `charged: no` (PR #1962, refs #559) | CLI and MCP `video upscale` | ✅ `test_missing_project_upscale_extend_e2e.py` 4 passed (headed run observed three `MODEL_ACCESS_DENIED` replies on the exit-22 branch); `test_upscale_json_cli_e2e.py[image]` passed | $0 |
| A throttled or transient direct video upscale is not "scale not offered" (PR #1965, refs #559) | CLI and MCP `video upscale` | ✅ under `auto` and headed: both `*_refused_upscale_points_to_the_download_options` tests passed. The 1080p success cases failed with exit 10 `PUBLIC_ERROR_UNUSUAL_ACTIVITY` (account throttle, 11 refusals that evening); by design that refusal does not skip. The plan-refusal skip is pinned offline in both directions | $0 |
| e2e skips Nano Banana Pro cases when Flow refuses the model (PR #1964) | Tests only | ✅ live `test_direct_image_e2e.py`: the 4 nano-pro cases skip on the refusal; other cases passed apart from one `FileNotFoundError` on the first run (the local-file reference case; its cause is not recorded in the pull request and it did not recur on the second run) and an `UNUSUAL_ACTIVITY` throttle on the second | 0 Veo |
| Brazilian Portuguese README (PR #1945) | Documentation | Out of scope (docs) | - |

## Release rows (release branch)

Run on 2026-12-10 between 21:40 and 22:36 UTC, CLI from the release tree's `.venv`, live runs spaced
60 to 120 s apart.

| Run | Result | Ledger |
|---|---|---|
| Plain `gflow video t2v`, nothing injected (`live-verify` step 0) | ✅ First attempt at 21:40 refused by Flow before generation (`PUBLIC_ERROR_UNUSUAL_ACTIVITY`, exit 10, `charged: no`); after the cooldown, exit 0 at 22:17, `route: ui`, headed | 1 file; `ftypmp42`; 360x640, 8.0 s; `MEDIA_GENERATION_STATUS_SUCCESSFUL`; 1 963 592 bytes, opened |
| `gflow image t2i` with no `--project` (default transport) | ✅ exit 0, `route: direct`, headless; the command created its own project, the path #1961 changed | 1 file; JPEG `ff d8 ff`; 768x1376; 1 168 481 bytes |
| `gflow image t2i` with a two-line prompt, `--transport ui_automation` | ✅ exit 0, `route: ui`, headed. A second UI run at `GFLOW_CLI_LOG_LEVEL=INFO` logged `migrated.prompt_typed` once and no recovery or drift event (#1939); its result URL was on `flow-content.google`, the `ogiZ0b` delivery (#1963). The account is not served `Z9cAtf`/`iFxMud`, so that wire was not exercised | 1 file each; JPEG; 768x1376; 689 582 bytes |
| `gflow image layers` on the JPEG above | Account limit: Flow refused `b7qELb` with gRPC 7 `PUBLIC_ERROR_MODEL_ACCESS_DENIED`; exit 11, `charged: no` | no file, as designed |
| MCP: `test_migrated_host_e2e.py::test_e2e_mcp_t2i_reports_the_seed_flow_used` and `::test_e2e_mcp_i2i_runs_on_the_migrated_host` | t2i ✅ passed. i2i failed on an account limit: the case asks for `nano-pro` (`GEM_PIX_2`), which the account's model picker does not offer (offered: Nano Banana 2 Lite, 2.1, 3); this case has no model-refusal skip yet | MCP queued path: t2i result returned and downloaded |
| `gflow video upscale <the clip above> --scale 720p` | Account throttle: both direct submit attempts refused with `PUBLIC_ERROR_UNUSUAL_ACTIVITY`, exit 10, `charged: no`, balance unchanged at 62. The upscale outcome classes of #1962 and #1965 rest on their pull-request rows above | no file |

## Pre-tag gates

| Gate | Result |
|---|---|
| `/gflow:changelog` | `[Unreleased]` migrated to `[0.117.0] — 2026-12-10`; link footer `v0.116.0...v0.117.0` |
| `/gflow:check` | Hygiene, size, doc links, website PII, website mirror, council memory, plugin skills, commit trailers, release artifacts; `ruff check`, `ruff format --check`; `pyright src` 0 errors; `pytest -m "not live and not e2e and not smoke" -n 4 --dist worksteal --cov`: 13641 passed, 55 skipped, coverage 95% |
| `/gflow:doc-review` | Mechanical sections 1 to 7 pass after fixes (version labels in the browser-mode tables and `AGENTS.md`, the INDEX ledger cue). Council verdict: YELLOW across all 3 auditors, no Tier 1 finding. Tier 2 fixed in the release commit: the 1080p/720p upscale row in `DIRECT_TRANSPORT.md`, the paid-plan exit 11 in `USAGE.md`, `image layers`/`image svg` in the README feature lists, `llms.txt`, `docs/INDEX.md` and `ARCHITECTURE.md`, `cli_image_layers.py` in the `AGENTS.md` module list, a CHANGELOG label. Tier 3 deferred: capability keys for layers and SVG, a KNOWN_ISSUES entry for the unmeasured wire, stale line references in `FLOW_WIRE_RPCS.md` |

## Post-tag evidence

- Signed tag `v0.117.0` on `846ae16c` (SSH signature present).
- Release workflow run `48665132308`: `build-and-publish` success, `mcp-registry / publish` success.
- PyPI: `gflow-cli` 0.117.0, wheel and sdist (https://pypi.org/project/gflow-cli/0.117.0/).
- GitHub Release: https://github.com/ffroliva/gflow-cli/releases/tag/v0.117.0.
