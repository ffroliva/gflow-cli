# Live verification — v0.118.0

Evidence for v0.118.0. Rows for each change were gathered on its pull-request head before or after
merge and restate the evidence recorded in each pull request. The release rows were run on the release
branch cut from `develop` at `67f67e5d1` on 2026-12-13.

## Environment

| | |
|---|---|
| Profile | A profile served `flow.google.com` |
| Entrypoint | CLI (`.venv` of the tree under test, never the installed release), the MCP tool functions where an e2e test calls them, and the e2e suite |
| OS | Windows 11 (NTFS), system Google Chrome (`channel=chrome`) |
| Tree | Change rows: each change on its pull-request head, or on `develop` where a row says so. Release rows: `develop` at `67f67e5d1` plus the version bump and release documents |

## Summary

| Change | Surface | Verified live? | Cost |
|---|---|---|---|
| Identification headers on requests to the configured LLM endpoint (PR #2065) | Prompt tools, transcription | Partial: on the release tree `gflow tools run creative-director` against the configured LLM endpoint exits 0 with an expanded prompt; the header contents were not captured | 0 Flow credits |
| Gemini API as a second image provider, with doctor check, model `providers` and history handling (PR #2065, #2071, #2076) | CLI `image t2i/i2i --provider gemini`, MCP `gflow_generate_image` | Yes: against the real API, the Gemini e2e file (3 passed), CLI `i2i` and `data download` of its result, MCP generate, storage off, a partial result and an interrupted run. Flow regressions: media trash e2e, CLI and MCP (8 passed); MCP Flow image (1 passed); Flow `image t2i` then `i2i --ref <media id>`. After #2071: Gemini e2e file, CLI image-to-image and `data download` (count not recorded). On the release tree `gflow doctor --json` reports `env.gemini_api` as pass with no key set. After #2076: Gemini e2e file, 3 passed; the junction refusal and the MCP route fields are covered offline only | Paid Gemini key (amount not recorded); 0 Flow credits |
| Warning when the image model in use is being retired (#2048, PR #2052) | CLI `image`, `run`, `image batch`, `models`, `doctor`; MCP; `gflow serve` | Partial: live `gflow models --refresh` and `gflow_list_models` both report `GEM_PIX_2` leaving on 2026-12-22. `test_image_model_retirement_e2e.py`: 2 skipped; CLI and MCP assert the warning against Flow, then skip because Flow refuses the model. No delivered Nano Banana Pro image was verified | Not recorded |
| Documentation for new readers: image-to-video page, Chinese page, Japanese README (PR #2019) | Docs, `gflow docs`, MCP `gflow://docs` | **Not live-verified:** no Flow surface changes. `gflow docs`, `gflow docs image-to-video`, `gflow docs quickstart-zh` and the MCP docs resource were run from the branch | - |
| Queued video tasks check `out_file` against the output directory on every path (#2036, PR #2067) | MCP queued video | Partial: `test_mcp_queued_video_writes_its_out_file`, headed: 1 passed, none skipped (queued text-to-video). No live run of the image-to-video, reference-to-video or single-clip edit paths is recorded | 4 Veo |
| `video edit` follows its clips when the submit reply cannot be read (#2041, PR #2062) | CLI `video edit`, MCP `gflow_edit_video` | Partial: the video edit scenario of `test_migrated_submit_body_loss_bdd.py` passed (1 passed, none skipped) with the reply dropped; `test_video_edit_migrated_e2e.py` without the paid test: 9 passed, 2 skipped. The local-file path and the MCP route have no lost-reply live run: each costs a billed edit | 8 Veo |
| A refused image submit no longer waits out its budget or counts as accepted (#2059, PR #2061, #2064) | Image commands, UI route | **Not live-verified:** the refusal itself is not reproduced live; no available account produces it on the UI route. `test_image_media_id_e2e.py` passed on both pull requests (success path only) | 0 (image quota only) |
| `video edit` of an existing clip works again (#1996, PR #2057) | CLI and MCP `video edit` | Yes: `test_video_edit_migrated_e2e.py` without the paid edit: 9 passed, 2 skipped (local-file paid edits); `test_e2e_one_paid_edit_of_a_project_clip`: 1 passed. One account and UI locale | 8 Veo |
| Video `--out-file` relocation keeps staged clips on a failed copy and checks confinement first (#2036, PR #2058) | CLI and MCP video `--out-file` | Partial: `test_t2v_at_a_measured_key_goes_direct_headless`, run headed, with `--out-file` into two new directories: 1 passed. The failed cross-filesystem copy, the Windows locked destination and the linked-directory refusal have no live run | 4 Veo |
| An image model the account may not use is a typed refusal (#2055, PR #2063) | CLI, MCP, `gflow serve` | Partial: CLI and MCP `nano-pro` on the direct route exit 11, `model-access-denied`, `charged: no`; `nano2` saved an image on the direct route and the composer. The `iFxMud` refusal layout is not measured; no live run of the `gflow serve` or character-creation behaviour is recorded | 0 credits |
| `gflow data download` settles the recovered catalog record (#2034, PR #2056) | CLI `data download` | Yes: `test_cli_download_settles_an_unfinished_catalog_record` on a copy of a real catalog: 1 passed, 0 skipped. The failed-download case has no recorded live run | 0 credits |
| Per-model daily quota is its own error, `model-quota-reached`, with `resets_at` (#1999, #2000, PR #2023, #2037, #2054) | CLI, MCP, `gflow serve`, batch rows | **Not live-verified:** the refusal needs a used-up daily limit, which was not available; covered by replayed replies only. The direct text-to-image test passed through the changed code | 0 credits |
| A refused submit with an unconfirmed abort reads `charged: maybe` (#1948, PR #2021) | Commands using the shared submit observer | **Not live-verified:** no live run of this case recorded | - |
| Generate commands exit 2 when an image is given as PROMPT (PR #2035, #2045) | CLI generate commands | **Not live-verified:** no Flow request changes. `test_config_e2e.py -m e2e_config` (installed wheel, no browser): 19 passed. Repeated on the release tree (`test_config_e2e.py`, in the 21 passed below) | $0 |
| `video i2v` warns when `--initial-frame` overrides a positional image (#2025, PR #2029) | CLI `video i2v` | **Not live-verified:** no Flow request changes. `test_config_e2e.py -m e2e_config` (installed wheel, no browser): 18 passed. Repeated on the release tree | $0 |
| `video edit` of a local clip continues when the pane has no model picker (#1946, PR #2022) | CLI and MCP `video edit` | Yes: `...[local_file]` of `test_e2e_edit_request_targets_the_source_and_carries_the_ref_at_zero_cost` passed on the merged head (1 passed; submit aborted). The changelog records a contributor's billed run on macOS; no billed run was made on the merged head | $0; contributor run 9 Veo |
| The newer-database-schema error says to restart the process (PR #2009) | Data catalog | Yes, on the release tree: a scratch catalog with a later migration recorded exits 16, `database schema 12 is newer than installed schema 11; if gflow was just upgraded, restart this process` | - |
| `gflow data list images` shows the model again (#2000, PR #2020) | CLI `data list images` | Yes, on the release tree: `data list images` on a real catalog, 20 of 20 rows carry `model` | - |
| A Flow submit sent behind another RPC in one batch is read (#1990, PR #1993) | Video and image observers | **Not live-verified:** batched path; no account available to the maintainers is served it. Unbatched controls passed (`-k 1990`; `test_e2e_t2i_runs_on_a_moved_account`) | 0 credits |
| `gflow data usage` (#2000, PR #2020) | CLI `data usage`, MCP `gflow_image_usage` | Yes, no Flow request: `test_data_usage_e2e.py` (console script and stdio MCP, seeded catalog): 1 passed; the command was also run against a real catalog | $0 |
| `video edit --count` / `gflow_edit_video(count=1..4)` (#1948, PR #2021) | CLI `video edit`, MCP `gflow_edit_video` | Yes: hand runs, CLI `--count 2` (2 of 2 clips) and MCP `count=1`; MCP `count=2` paid test passed on an earlier head; a later pull-request comment records both paid `--count 2` tests (CLI and MCP) passing on `develop` at `fc3c641d5`. A partial batch (exit 80) has no recorded live run | 12 + 6 Veo (hand runs), 12 Veo (earlier MCP test); later runs not recorded |
| `gflow auth open` (#1788, PR #2003) | CLI `auth open` | Partial: `test_auth_open_e2e.py` passed on Windows with a throwaway signed-out profile; it calls the launch function, not the CLI | $0 |
| Turkish README (PR #2001) | Documentation | **Not live-verified:** documentation and tests only; the README test files pass (17 tests) | - |
| Four `creative-director` image styles (PR #1979) | CLI `--tool`, MCP tools | Partial: live prompt expansion through an OpenAI-compatible endpoint; `character-sheet` 3 of 3 runs after its vocabulary change. Not verified: Flow images from the expanded prompts | 0 Flow credits |
| Nine additional image aspect ratios (#1967, PR #1978) | CLI, batch/run, MCP, catalog, OpenAI endpoints | Partial: all nine ratios by CLI `t2i`, one `i2i` and one MCP run on an account served the dropdown; e2e 7 passed (1 live MCP, 6 hermetic). Not run live: the refusal on an account without the dropdown. No live run of `run`/batch or the OpenAI endpoints is recorded | 0 credits |
| New website design and cookbook (PR #2072) | Website | **Not live-verified:** no command behaviour changes. Lighthouse and Chromium checks on a locally served build; Safari, Firefox and iOS not checked | - |
| Documentation diagrams render; new dark theme (PR #2075) | Website | **Not live-verified:** no Flow surface. Docs built and viewed; navigation to a diagram page checked on the deployed site | - |
| `movie run` no longer reports `charged: "no"` when another scene may have billed (#1968, PR #1992) | CLI and MCP `movie run` | **Not live-verified:** no live run of `movie run` recorded; offline regression tests only | - |
| A scene failing untyped before anything was sent is recorded as failed (#1968, PR #1992) | `movie run` | **Not live-verified:** no live run of `movie run` recorded; offline regression tests only | - |
| Project named `gflow (gflow-cli)`; Trendshift badge (PR #1980) | README, docs site, package description | **Not live-verified:** no live run recorded (documentation checks only) | - |
| `DataStore.open()` caches SQL migrations (PR #1969) | Data catalog | Partial: `test_catalog_aliases_e2e.py` passed on the release tree; the caching itself has no live observation | - |
| Remaining browser-engine timeouts and pre-write navigation errors are typed (#1928, PR #1975) | Commands driving the browser | **Not live-verified:** no live run recorded. Offline and hermetic headless-Chromium BDD only | - |
| A refused image upscale on the download-menu route is reported as a refusal (#559, PR #1995) | CLI and MCP `image upscale` | Partial: `test_image_upscale_timeout_bdd.py` passed; its refusal scenario uses a request that never reaches Flow. A real Flow refusal of `LcEY2c` after the change is not recorded | Not recorded |
| An untyped exception before submit reports `charged: "no"` (#1968, PR #1992) | All submitting commands | Partial: `test_untyped_presubmit_charged_bdd.py` is hermetic (3 scenarios pass). Live zero-credit controls (UI `image t2i`, video extend) passed through the new watch, not through an induced failure. The pull request records no live `video t2v/i2v/r2v` submit | 0 credits |
| Dropdown ratio refused before submit on experimental transports; exit 36 names the ratio (#1967, PR #1986) | Image commands | Partial: on the release tree, a media id from outside `--project` at `8:1` exits 36 naming the ratio, `charged: no`. The experimental-transport refusal was not reached live: under `evaluate_fetch` this account is served `flow.google.com` and exits 36 before the ratio check, and `bearer` stops at the profile-lease guard (exit 11) | - |
| UI-generated `iFxMud` images are recorded under their media id (#1988, PR #1989) | Image commands, `image upscale` | Yes: `test_image_media_id_e2e.py` passed; a new image upscaled to 2K by the recorded id | 0 credits |
| Two processes can open the catalog while migrations are pending (#1981, PR #1982) | Data catalog | **Not live-verified:** no Flow surface changes. Measured with real processes on Windows 11; `test_catalog_aliases_e2e.py` passes | $0 |
| Images from a status reply keep their real dimensions (#1973, PR #1977) | UI image route | Yes: `test_e2e_t2i_runs_on_a_moved_account` passes; live `image t2i --count 2` reported 1376x768 for both | 0 credits |
| Character entity read-back and slot downloads are retried (#1938, PR #1976) | CLI and MCP `character create`, `movie run` | Partial: `test_saga_slot_lookup_reads_each_body_and_face_media_id`: 1 passed; CLI `character create --image` then `character rm`, no warnings. No live run of the MCP path or of the failure and repair branches is recorded | 0 credits (image quota) |

## Release rows (release branch)

Run on 2026-12-13, CLI from the release tree's `.venv`.

| Run | Result | Evidence |
|---|---|---|
| Plain `gflow video t2v --aspect 16:9 --max-credits 16`, nothing injected (`live-verify` step 0) | ✅ exit 0, `route: ui`, quoted 4 credits, `MEDIA_GENERATION_STATUS_SUCCESSFUL` (balance 50 → 46) | 1 MP4 (`ftyp`), 640x360, 4.0 s, 1 505 344 bytes; a frame was opened |
| `gflow image t2i --aspect 1:1` | ✅ exit 0, `route: direct`, `NARWHAL` | JPEG `ff d8 ff`, 1024x1024, 700 189 bytes, opened |
| `gflow image i2i --ref <media id> --project <id>` on the image above | ✅ exit 0, `route: ui`, `ref_count: 1` | JPEG, 1024x1024, 169 916 bytes; the red mug is blue in the result |
| `gflow data usage --json` | ✅ one window for the Nano Banana 2.1 & 2 Lite pool with a count and a `resets_at` estimate | 0 credits |
| e2e: `test_data_usage_e2e.py`, `test_catalog_aliases_e2e.py`, `test_config_e2e.py` (installed wheel) | ✅ 21 passed; the MCP case below was skipped in this run for want of a project id | 0 credits |
| e2e: `test_migrated_host_e2e.py::test_e2e_mcp_t2i_reports_the_seed_flow_used` | ✅ 1 passed on the release tree (31.5 s) | 0 credits (image quota) |
| Gemini e2e (`e2e_gemini`) | Not repeated: apart from `__version__`, `src/` is identical to the tree of the #2076 run (3 passed) | paid Gemini key on that run |

## Pre-tag gates

| Gate | Result |
|---|---|
| `/gflow:changelog` | `[Unreleased]` migrated to `[0.118.0] — 2026-12-13`, its subsections merged; link footer `v0.117.0...v0.118.0`. Released sections restored to `main`'s text (#1995 had removed a blank line from 86 of them) |
| `/gflow:check` | Hygiene, size, doc links, website PII, website mirror, council memory, plugin skills, commit trailers, release artifacts; `ruff check`, `ruff format --check`; `pyright src` 0 errors; `pytest -m "not live and not e2e and not smoke" -n 4 --cov`: 14700 passed, 49 skipped, 1 failed, coverage 95%. The failure was the version smoke test reading stale package metadata in the release venv; after `uv sync --frozen` it passed, with the script, MCP and documentation tests (2109 passed) |
| `/gflow:doc-review` | Three auditors: completeness RED, cross-reference RED, drift YELLOW, one blocking finding each. Fixed in the release commit: the "images cost nothing" claim in `MCP.md`, the `gflow models` "no call to Flow" line in `llms.txt`, the Gemini speech header claim in the CHANGELOG, the `provider` parameter in the `MCP.md` signature, two modules in the `AGENTS.md` list, the landing page FAQ, the translated READMEs' version labels. Minor wording items deferred |

## Post-tag evidence

- Signed tag `v0.118.0` on `dc6fc864` (SSH signature present).
- Release workflow run `49176574026`: `build-and-publish` success, `mcp-registry / publish` success.
- PyPI: `gflow-cli` 0.118.0, wheel and sdist (https://pypi.org/project/gflow-cli/0.118.0/).
- GitHub Release: https://github.com/ffroliva/gflow-cli/releases/tag/v0.118.0.
