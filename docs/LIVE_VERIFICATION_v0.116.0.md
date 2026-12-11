# Live verification — v0.116.0

Evidence for v0.116.0. Rows for each change were gathered on its pull-request head before merge;
the release rows below were run on the release branch cut from `develop` at `78be173b` (rebased onto `ad4e4631` to take PRs #1710 and #1871), on
2026-12-09. Rows for pull requests merged after 2026-12-07 restate the evidence recorded in each
pull request.

## Environment

| | |
|---|---|
| Profiles | Two profiles served `flow.google.com` |
| Entrypoint | CLI (`.venv` of the tree under test, never the installed release), the MCP tool functions where an e2e test calls them, and the e2e suite |
| OS | Windows 11 (NTFS), system Google Chrome (`channel=chrome`); macOS through the CI matrix (#1787) |
| Tree | Change rows: each change on its pull-request head before merge. Release rows: the release branch at the cut (`78be173b`, then `ad4e4631`, plus the version bump and release documents) |
| Veo credits spent | Change rows: 10 credits, one billed Veo 3.1 Lite submit in the PR #1915 spike. Release rows: 4 credits, one text-to-video clip |

## Summary

| Change | Surface | Verified live? | Cost |
|---|---|---|---|
| The short aliases `omni` and `flash` select Omni 1.2 Flash (#1379, PR #1876) | `tests/e2e/test_credit_cap_refusal_bdd.py -k "refuses or omni"`, a new scenario for MCP `model="omni"` | ✅ 3 passed: MCP `model="omni"` under `max_credits 3` was refused with exit 45 against Flow's quote of 4, the Omni 1.2 Flash quote; no submission attempted; balance unchanged. Flow's live catalog read on 2026-12-07 at 20:00 UTC still listed Omni 1.1 Flash with a retirement date of 2026-12-07 | $0 |
| A direct generation into a `--project` id Flow will not open exits 11 again (#1864, PR #1879) | `tests/e2e/test_missing_project_e2e.py` (CLI and MCP); `tests/e2e/test_direct_image_e2e.py` (owned project) | ✅ 2 passed for the missing project (exit 11 on the CLI, a configuration error over MCP); 14 passed, 3 skipped on owned projects. Spike: Flow's `ngNC2` read answers code 5 (not found) for the all-zero id and a random UUID, and the project frame for owned and freshly created projects. | $0 |
| An unresponsive upscale control ends with exit 23 (#1868, PR #1877) | `tests/e2e/test_upscale_json_cli_e2e.py` | ✅ The reported failure reproduced live on a catalogued clip whose generation had failed (`gflow data media <id> --check`: `not_found_on_flow`): the clip editor showed no video and a disabled download control, and the command ended with `UiSelectorDriftError`, exit 23, `charged: no`, `next_action: retry`, instead of exit 1. With the test restricted to successful items: image 2K `1 passed`, Veo 3.1 Lite no-scale `1 passed`; the 1080p video case skips by design (Flow answered exit 22, scale not offered, for the 8 newest successful Omni 1.2 Flash clips) | $0 |
| The browser transport closes Flow's bonus-credit promo before opening a new project (#1865, #1866, PR #1878) | `tests/e2e/test_credits_on_flow_bdd.py`, `tests/e2e/test_transports_e2e.py` (agent-mode tests); `tests/e2e/test_promo_dialog_new_project_bdd.py` (hermetic, in CI) | ✅ On the account the nightly canary failed on: `1 passed, 2 skipped` — the credits test reads the menu balance; both agent-mode tests open a new project (the step that failed nightly) and then skip because the account has no Agent composer toggle. Second account: `2 passed, 2 skipped`. The hermetic test fails without the fix with the canary's error and passes with it. The real promo dialog was not served during these runs | $0 |
| A lost page reply says whether its request was sent (#1867, PR #1880) | `tests/e2e/test_project_title_warnings_e2e.py` | Diagnostic only. The project create-and-rename test passed in 3 of 3 runs on the account the canary failed on; the failure did not reproduce, so the root cause is still open (#1867 remains open). The video test in the same file failed each time with `InsufficientCreditsError` (exit 37) because the account had 2 credits; it is unrelated to the rename | $0 |
| Instruction cards on flow.google.com are refused with exit 36 (#1812, PR #1870) | `tests/e2e/test_instructions_migrated_refusal_e2e.py` | ✅ 5 passed on the pull-request head before its rebase; release row below | $0 |
| macOS bare Chrome launches pass `--use-mock-keychain` (#1787, PR #1872) | `tests/auth/test_real_chrome_macos_keychain.py` on `macos-latest` (CI workflow dispatch on the branch); a contributor run on macOS hardware | ✅ CI run `47932715757`: `ProfileLease (macos-latest)` success, the keychain test ran; the contributor's hardware run read back the cookie Playwright wrote | $0 |
| `gflow data sync --names` says what it did not sync on flow.google.com (#1815, PR #1869) | `tests/e2e/test_data_sync_titles_e2e.py` | ✅ 1 passed | $0 |
| Clearer unknown-tool and tool-spec refusals (#1850, PR #1862) | `e2e_config` tests | ✅ 4 passed | $0 |
| `gflow voice tts` and `gflow_voice_tts`; `gflow audio narrate` deprecated (PR #1836) | `tests/e2e/test_audio_narrate_bdd.py` (Edge TTS) | ✅ 3 passed on the pull-request head; release row below | $0 |
| `gflow_list_tools` reports `requires_env` (#1845, PR #1852) | `tests/e2e/test_mcp_tool_refusal_e2e.py` (a real stdio server) | ✅ 3 passed on the pull-request head; release row below | $0 |
| `gflow audio generate PLAN` and `gflow_generate_audio` through ElevenLabs (#1797, PR #1848) | `tests/e2e/test_audio_generate_e2e.py` (`e2e_audio`, live provider) | ✅ 2 passed on the pull-request head, CLI and MCP twin; release row below | provider credits only, no Flow credits |
| `gflow video upscale` of a catalogued clip goes over direct HTTP at every scale (#1554, PR #1882) | `tests/e2e/test_direct_upscale_scales_e2e.py` (CLI x 4, MCP x 3); `tests/e2e/test_upscale_json_cli_e2e.py` (menu path) | ✅ `7 passed in 94.03s` on the final pull-request head, balance 50 before and after; two manual CLI runs on clips with no prior export took the submit path (`p0UkFb`): 1080p -> 1920x1080 and 720p -> 1280x720, `route: direct`. Menu path: `3 passed in 95.68s` | $0 |
| Avatar video recipe (PR #1859) | documentation and example files | No Flow surface changed | $0 |
| Nano Banana 3 (`nano3`) image model support (PR #1943) | CLI `image t2i/i2i`, MCP `gflow_generate_image` | Yes: direct-image `[nano3]`, i2i ref cap (14 refs), cross-project ref BDD passed; t2i nano2/nano3 re-run on final guard | 0 Veo (image quota) |
| `--format-prompt`/`--locale` on flow.google.com character editor (PR #1937) | CLI `character create`, MCP `gflow_character_create` | Yes: CLI+MCP, `4 passed in 238.46s` | 0 |
| Twice-refused default video upscale continues in download menu (PR #1930) | CLI `video upscale`, MCP `gflow_upscale_video` | Yes: `test_upscale_default_refused_fallback_e2e.py` `2 passed in 89.10s` (refusal injected in-process) | 0 |
| Measure start/end frames of different shapes (i2v) (PR #1936) | Docs | Spike run live (submits aborted); behaviour e2e out of scope; server acceptance unverified | 0 |
| Canary lists tests skipped for missing `GFLOW_CLI_E2E_PROJECT` (PR #1925) | CI/canary | Captions e2e under canary env `1 passed in 29.26s` | 0 |
| Upload error (exit 27) names per-cause `next_action` (PR #1917) | CLI+MCP error envelope | Yes: `test_upload_next_action_bdd.py` `10 passed in 372.59s`; unchanged `fix_input` path not provoked | 0 |
| One guard helper for direct-transport entry points (PR #1935) | Internal refactor | Yes anyway: image 2K upscale, upload, video upscale e2e `10 passed, 2 skipped` | 0 |
| Count Flow requests per command; record read-cache decision (PR #1932) | Dev tooling | Live measurement run on flow.google.com (two accounts) | 0 |
| Dismiss late changelog dialog before Add-media click (PR #1934) | Shared migrated transport (uploads, CLI+MCP) | Yes: `test_changelog_dialog_upload_bdd.py` `2 passed in 41.45s`; `image upload` ok; MCP not run separately | 0 |
| Character saga reads generated slot media ids; says when unreadable (PR #1875) | `movie run` / character create | Yes: `test_saga_slot_lookup_...` `1 passed in 98.66s` | image quota |
| More measured `--ref` shapes over direct HTTP (PR #1924) | CLI `image i2i`, MCP `gflow_generate_image` | Partial: `1 failed, 4 passed` - MCP nano-pro scenario refused `MODEL_ACCESS_DENIED` (daily allowance); last round not re-run | 0 Veo |
| Video upscale uses listing's current workflow over stale catalog row (PR #1923) | CLI+MCP video upscale | Yes: `-k stale_catalog_row` `3 passed in 83.92s` (CLI 270p/720p, MCP 270p) | 0 |
| Projects page load timeout is typed retryable (exit 9) (PR #1927) | CLI/MCP project create | Yes: live provocation exit 9 `TransportTimeoutError`; 2 e2e `2 passed in 80.87s` | 0 |
| Keep browser_cookie3 shadowcopy out of test workers (PR #1921) | Tests only | Out of scope (test suite) | - |
| wait=false MCP e2e checks description over tools/list (PR #1920) | Tests (MCP) | `test_mcp_wait_false_bdd.py` `3 passed` (with and without project) | image quota |
| Lead index/plan/account-safety docs with scope (PR #1919) | Docs | Out of scope (docs) | - |
| CHANGELOG correction for #1602 spike (PR #1918) | Docs | Out of scope (docs) | - |
| Spike: reuse another project's image as video frame (PR #1915) | Dev spike | Live: zero-credit run + one billed Veo 3.1 Lite submit + verification | 10 credits |
| Per-profile upload consent: `auth accept-upload-terms`, exit 46 (PR #1916) | CLI `auth`, all upload paths, MCP error | Yes: `test_upload_consent_e2e.py` `1 passed in 66.80s` (uploads aborted at route) | $0 |
| Spike: i2v/r2v attach upload on flow.google.com (PR #1913) | Dev spike | Spike run live; no product e2e | 0 |
| Twice-refused video upscale hint points to download options (PR #1910) | CLI+MCP video upscale | Yes: CLI+MCP refused-upscale e2e `2 passed in 43.38s` | 0 |
| Dependabot: 7 minor/patch bumps (playwright, fastapi, openai, edge-tts...) (PR #1857) | Runtime deps | None in body (Dependabot PR; CI only) | - |
| KNOWN_ISSUES: narrow #719 to affected uploads (PR #1909) | Docs | `test_image_upload_e2e.py` `1 passed` | 0 |
| MCP character create parity: blank body prompt, client-driven e2e (PR #1907) | MCP `gflow_character_create` | Yes: `4 passed in 253.15s` (CLI + MCP) | image quota |
| `data sync --names` backfills captions/presence from Zzl0ze (PR #1903) | CLI `data sync`, MCP twin | Yes: captions + titles e2e both pass | 0 |
| i2i reference an image from another project by id (PR #1902) | CLI `image i2i`, MCP | Yes: `3 passed in 113.83s` (CLI, MCP, unknown id exit 32) | image quota |
| Decouple video upscale e2e tests from shared Flow state (PR #1896) | Tests | `9 passed, 2 skipped in 644.46s` | 0 |
| Character Trash restore e2e guards promo (PR #1901) | Tests | 4 consecutive runs `1 passed` | 0 |
| Video upscale reads with no browser; routes uncatalogued clips (PR #1890) | CLI+MCP video upscale | Yes: `test_upscale_browserless_e2e.py` 13 CLI+MCP cases PASSED | 0 |
| Retype project title when Flow reverts before Enter (PR #1897) | CLI `project create/rename` | Yes: 4 of 5 passed (5th: exit 11 profile-locked, pre-Flow); 20-run capture | $0 |
| Direct HTTP image upscale over SPrCad (PR #1888) | CLI `image upscale`, MCP `gflow_upscale_image` | Yes: direct CLI+MCP 2K and menu e2e PASSED on `<profile>`; 4K by decision, unmeasured | 0 |
| Character from prompts on flow.google.com (PR #1887) | CLI `character create --face-prompt` | Yes: `3 passed` (x2); `--image` path not verified (consent dialog) | image quota |
| Record that video edit of existing clip reaches jIps6 (PR #1893) | Docs | `test_video_edit_migrated_e2e.py` `5 passed in 276.62s` | 0 |
| Crashed canary tier leaves failure streak alone (PR #1885) | CI/canary | Live probe with real access violation through runner, nothing posted | $0 |
| Refuse profile a failed `login --account` left signed in as another (PR #1886) | CLI `auth`/`credits`, MCP `gflow_get_credits` | Yes: `e2e_auth` `9 passed` | $0 |
| Keep plans/specs/spikes out of repo (hygiene gate) (PR #1884) | CI/contributor docs | Out of scope (CI/docs) | - |
| Telemetry e2e expects four new report fields (PR #1883) | Tests | `e2e_telemetry` `10 passed, 4 skipped` (upload needs deploy creds) | 0 |
| Docs site: landing title, per-page descriptions, IndexNow (PR #1858) | website only | No command, feature or Flow surface changed | $0 |
| Dependency updates; `gflow voice tts` retries an Edge stream that drops mid-way; Playwright pin 1.65.3 (PR #1871) | unit tests for the `IncompleteAudio` retry and the pin range; release row below | ✅ 2,728 passed on the merged head (speech synthesizers, pin test, transports); CI green; the Edge stream itself was not made to drop live | $0 |
| Editable story-to-movie example (PR #1710) | `examples/story-from-reference/` | ✅ The export reproduces the checked-in `movie.toml` byte for byte; `gflow movie run movie.toml --dry-run` lists 4 pending scenes with an empty home; 62 manifest tests passed | $0 |

## Release rows (release branch, cut from `develop` at `78be173b`, 2026-12-09)

The generation rows ran at `78be173b`; the voice row ran after the rebase onto `ad4e4631`.

The tree includes the dependency floors raised by PR #1857 (Playwright 1.65.3 among them), so the
generations below also exercise them.

| Check | Command | Result | Cost |
|---|---|---|---|
| Plain text-to-image (release gate) | `gflow image t2i "<prompt>" --profile <profile> --out-file <file> --json` | ✅ exit 0, `route: direct`, `visibility: headless`, `retried: false`; one JPEG (`ffd8ffe0`), 768 x 1376, 577,538 B | $0 |
| Plain text-to-video at cap 0 (`live-verify` step 0) | `gflow video t2v "<prompt>" --profile <profile> --max-credits 0 --json` | ✅ exit 45 before any send: `credit-cap-exceeded`, Flow quoted 4 credits on the settings pane, `charged: no`, `next_action: fix_input` | $0 |
| Plain text-to-video to a file | the same prompt and profile with `--max-credits 5 --out-file <file>` | ✅ exit 0, `quoted_credits: 4`, `route: ui`, `visibility: headed`, `retried: false`; one MP4 (`ftypmp42`), H.264 360 x 640 with AAC audio, 4.03 s, 1,365,544 B | 4 credits |
| Nano Banana 3 over MCP at the cut (#1922; PR #1943 recorded CLI runs only) | the `gflow_generate_image` tool function in process: `model="nano3"`, `aspect="9:16"`, `wait=True` | ✅ `status: completed`, `route: direct`, one JPEG (`ffd8ffe0`), 2,157,268 B | $0 (image quota) |
| An unknown `--tool` is refused while options are parsed (#1846) | `gflow image t2i "<prompt>" --tool <unknown>` and `gflow video t2v` with the same option, with an empty `GFLOW_CLI_HOME` | ✅ exit 2 in 1 s on both, a usage error naming the available tools; no profile read, no project, no browser (the home holds only `telemetry.db`) | $0 |
| Voice TTS at the cut on the newest edge-tts (PR #1871) | `tests/e2e/test_audio_narrate_bdd.py` (installed wheel of the release tree plus `edge-tts>=7.3.1`, which resolves to 7.4.x) | ✅ 3 passed, 1 skipped (Gemini TTS: no API key configured) in 18.2 s | $0 |

## Earlier release rows (a previous cut from `develop` at `a35550e1`, 2026-12-07)

| Check | Command | Result | Cost |
|---|---|---|---|
| Voice TTS and MCP tool listing at the cut | `tests/e2e/test_audio_narrate_bdd.py`, `tests/e2e/test_mcp_tool_refusal_e2e.py` | ✅ 7 passed, 1 skipped (Gemini TTS: no API key configured; Edge TTS covered) | $0 |
| Audio plan dry run at the cut (#1797) | `gflow audio generate <plan> --dry-run --json` with `ELEVENLABS_API_KEY` unset | ✅ exit 0, `dry_run: true`, one sound `planned` (2 s), `expected_cost: 20`, `spent: 0`; no output folder or manifest written | $0 |
| Video into a missing project at the cut (#1864) | `gflow video t2v "<prompt>" --project 00000000-0000-0000-0000-000000000000 --model omni-1.2-flash --duration 4 --resolution 360p --json` (direct route; no cap); and the same with `--model veo-lite --max-credits 10` (UI route) | ✅ direct: exit 11, `ConfigurationError`, `charged: no`, detail names Flow's project read answering NOT_FOUND and "Nothing was sent"; UI route: exit 11 from the `/404?reason=project` page. Balance unchanged (2 before, 2 after) | $0 |
| Telemetry fields `gen_bucket`, `active_days`, `surface`, `media_mix` (PR #1860) | `pytest -m e2e_telemetry tests/e2e/test_telemetry_local_e2e.py tests/e2e/test_telemetry_upload_e2e.py` (installed wheel) | ✅ 10 passed, 4 skipped (live upload needs the endpoint deployment credentials). The first run failed on a stale key list in the e2e test, which predated the four fields; the list was updated on the release branch. The endpoint deployed on 2026-12-07 at 16:37 UTC carries the commit that accepts the four fields | $0 |
| Instruction-card refusal at the cut (#1812) | `tests/e2e/test_instructions_migrated_refusal_e2e.py` | ✅ 5 passed in 58.0 s: exit 36 before any card read on the CLI and the MCP twins | $0 |

## Not verified

| Item | Blocker |
|---|---|
| #1864 for another account's project id | Only owned and nonexistent ids were available; a different answer than code 5 leaves the request to Flow, as before |
| #1866 agent-mode recovery after the editor opens | The accounts available here have no Agent composer toggle; the tests skip after the step that was fixed |
| #1867 root cause | Did not reproduce in 3 runs; the diagnostic reports which of the three remaining causes occurred on the next failure |
| #1379 after Flow removes Omni 1.1 Flash | Flow still listed the family at 20:00 UTC on the retirement date |
| #1554 4K over direct HTTP | Never sent: it needs an Ultra account and bills about 50 credits; its request key and refusal shape are assumptions |
| #1554 on a second account | All direct-upscale runs used one profile |
| PR #1924 final review round | The last live run before it was `1 failed, 4 passed`: the MCP `nano-pro` scenario was refused with `PUBLIC_ERROR_MODEL_ACCESS_DENIED` once the account's daily allowance was spent; the CLI scenarios passed |
| PR #1887 `character create --image` on flow.google.com | The account had not accepted Flow's image-rights dialog; the prompt paths were verified |
| PR #1888 image upscale at 4K over direct HTTP | Needs an Ultra account; 2K was verified on the CLI and the MCP twin |
| PR #1934 MCP upload paths with the late changelog dialog | Not run separately; they share the transport whose CLI path was verified |
| PR #1936 Flow's acceptance of mixed start and end frame shapes | Every submit was aborted in the browser by design ($0); the composer's handling was observed, the generation was not |
| PR #1883 telemetry live upload | Needs the endpoint's deployment credentials |

## Pre-tag gates

- `/gflow:check` on the release tree before the release documents: hygiene, size, doc links,
  website PII and mirror, council memory, plugin skills, commit trailers, ruff, format and
  pyright pass; `pytest -n 8 --dist worksteal`: 13,490 passed, 35 skipped in 225.5 s. After the
  rebase onto `ad4e4631` (PRs #1710, #1871) the same gates pass again, with the release
  documents in place: 13,497 passed, 35 skipped in 213.6 s.
- `/gflow:doc-review`: mechanical sections pass (version references, INDEX, evidence file, doc
  links, website mirror and PII, plugin skills, changelog footer, release artifacts). Council:
  completeness RED, cross-reference YELLOW, drift YELLOW. Every finding was a text fix and is
  applied in the release commit: the `character create --format-prompt`/`--locale` entries in the
  changelog, `KNOWN_ISSUES.md` and `docs/CHARACTER.md` (driven on flow.google.com since #1908);
  the restored telemetry entry (#1860); the #933 entry pointing to the shapes #1906 sends direct;
  Nano Banana 3 in `llms.txt`; the image-reference, audio-generate and telemetry lines in
  `docs/PROJECT_STATUS.md`; `KNOWN_ISSUES.md` #773 marked fixed in v0.116.0; the `image i2i`
  rows of `README.md` and `README.zh-CN.md`; the `audio generate` row of `README.zh-CN.md`;
  `cli_auth_upload_terms.py` in the `AGENTS.md` module list; the partial MCP `nano-pro` run named
  in the `docs/INDEX.md` cue; and the #1846 row above. Two release-tree errors found while
  migrating the changelog are also fixed: the `audio generate` entry sat under the released
  `[0.115.0]` section, and the new section had two `### Fixed` headings. Deferred: the
  `README.zh-CN.md` browser-mode table headers, an `ELEVENLABS_API_KEY` entry in
  `docs/CONFIGURATION.md` (documented in `docs/USAGE.md` and `.env.template`), and the #1911
  menu continuation in the `gflow_upscale_video` description.
