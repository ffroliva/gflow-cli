# Live verification — v0.111.0

Evidence for v0.111.0. Rows from the 2026-11-30 issue wave were gathered on each pull-request
head before merge; the release rows below were run on the release tree (`chore/release-v0.111.0`
cut from `develop` at `157dfcad`, version 0.111.0) on 2026-12-01.

## Environment

| | |
|---|---|
| Profiles | Three profiles: one served `flow.google.com` at a balance of 0 Veo credits (Flow disables Extend there), one served `flow.google.com` with 50 credits (Flow disables Extend at account level, and text-to-video was refused as unusual activity on 2026-11-30), and one that reads its balance but cannot reach Flow (exit 39) |
| Entrypoint | CLI, the MCP server (in-process), and the e2e suite |
| OS | Windows 11 (NTFS), system Google Chrome (`channel=chrome`) |
| Tree | Wave rows: each change on its pull-request head before merge. Release rows: the release tree at `157dfcad` (0.111.0) |
| Veo credits spent | Wave rows: none. Release rows: 12 credits on the 50-credit profile (two text-to-video clips at 4 each and one entity-only reference-to-video at 4; balance 42 → 30), plus 8 credits on #1665's pull-request head (two `@Name` reference-to-video clips) |

## Summary

| Change | Surface | Verified live? | Cost |
|---|---|---|---|
| Drift-probe picker hardening (#1643, PR #1649) | `tests/e2e/test_migrated_selector_drift_e2e.py` on the PR head | ✅ 1 passed, `0 need attention`; five picker entries graded ok, `[Lower Priority]` n/a; the settings label read the same before and after the Image/Video switch | $0 |
| Held profile reported as unavailable (#1640, PR #1648) | `tests/e2e/test_auth_status_mcp_e2e.py`, `tests/e2e/test_auth_verification_e2e.py`; `gflow auth status` with the profile free and held | ✅ 6 passed (CLI path and MCP twin); free: "Flow session verified", exit 0; held by a real Chrome: `profile_unavailable` (TargetClosedError), exit 1, not "signed out" | $0 |
| Late bonus-credit promo (#1641, PR #1655) | `video extend <clip> --max-credits 0` on the account that shows the promo | ✅ before: unhandled `TimeoutError` at the add-clip click, exit 1; after: `migrated.promo_dismissed`, the run reaches the Extend menu and Flow's disabled item is a typed exit 35, `charged: no` | $0 |
| Late bonus-credit promo, e2e (#1641, PR #1655) | `tests/e2e/test_video_extend_migrated_e2e.py::test_e2e_a_disabled_extend_item_is_a_typed_refusal_not_a_timeout` on the affected account; `image i2i --ref <local png>` | ✅ 1 passed on the final head (31.7 s); before the change every case of that file failed at the add-clip click on this account. i2i with a local reference: exit 0 | $0 / daily image quota |
| `image upload` on flow.google.com (#1200, PR #1653) | `tests/e2e/test_image_upload_e2e.py` on the zero-balance account | ✅ 1 passed (228 s): an upload without `--project` (new project), a second with `--project --json`, then `image i2i --ref <id>` bound the id in place without a second upload | $0 / daily image quota |
| Entity-only reference-to-video (#1213, PR #1656) | billed `tests/e2e/test_migrated_r2v_character_bdd.py -k only_the_character` on the release tree | ✅ 1 passed (82 s) on the second run: `video generate` with only a saved character resolved to r2v and wrote the clip. The first run was refused by Flow with `PUBLIC_ERROR_UNUSUAL_ACTIVITY` (exit 10, nothing charged) | 4 credits |
| Client lifecycle log contract (#1266, PR #1654) | tests and docs | Not a Flow surface | — |
| `[Lower Priority]` at a zero balance (#1639, spike) | the drift e2e's picker read on the zero-balance account | ✅ answered as far as this account allows: no `[Lower Priority]` entry is offered; issue kept open | $0 |
| `character rm` moves a character to Trash (#1445, character half; PR #1646) | `tests/e2e/test_character_create_from_files_bdd.py -k removed` on the zero-balance account | ✅ 1 passed on the reviewed head and again on develop after the merge (59.5 s): after `rm` the character is absent from `character list` and `character show` (exit 11), and restoring it from the Trash tile brings it back | $0 |


### Release tree (`157dfcad`, 0.111.0, 2026-12-01)

| Change | Surface | Verified live? | Cost |
|---|---|---|---|
| Plain text-to-image, direct line (release gate) | `gflow image t2i "<prompt>" --profile <50-credit profile>` (new project) | ✅ exit 0, `route: direct`, `visibility: headless`, `retried: false`; events `direct.minted`, `direct.frame_built`, `direct.image_post`; one JPEG, 632,860 bytes | daily image quota |
| Plain text-to-video, release gate (`live-verify` step 0) | `gflow video t2v "<prompt>" --max-credits 0`, then `--max-credits 4` | ✅ at cap 0: exit 45, `quoted: 4`, `charged: no`; at cap 4: exit 0, one MP4 (1,401,804 bytes), `route: ui`, `visibility: headed` — a capped request without an explicit measured model key is not a direct shape (`direct.fallback_to_ui`, `reason: unsupported_shape`), as BROWSER_MODES.md states | 4 credits |
| Plain text-to-video, direct line | `gflow video t2v "<prompt>"` with no cap (new project) | ✅ exit 0, `route: direct`, `visibility: headless`, `retried: false`, `omni_1_2_flash`, portrait, 4 s; events `direct.minted`, `direct.frame_built`, `direct.video_post`, `direct.video_poll`; one MP4, 1,329,578 bytes | 4 credits |
| Accepted media ids in the error envelope (#1658) | `tests/e2e/test_credit_cap_refusal_bdd.py -m "e2e_auth and not e2e_video"` | ✅ 2 passed (CLI and the MCP twin `gflow_generate_video`), exercising the reshaped base envelope. A failure after Flow accepts a submit is covered offline: it needs a billed submit that then fails, which cannot be induced | $0 |
| `@Name` through the active catalog (#1661, PR #1665) | `tests/e2e/test_migrated_image_character_mention_bdd.py`, `test_migrated_missing_character_mention_bdd.py` (`-m e2e_image`) | ✅ 4 passed: CLI with an uploaded reference, the id-only refusal (exit 36), the missing character on the CLI (exit 32) and over MCP (`reference-not-found`). The two "binds the character" scenarios fail on `develop` as well and are tracked as #1682 (they read a UI event the direct image route does not emit). On PR #1665's head, a capped `video r2v "@<character> ..."` passed on the CLI and its MCP twin (one clip each) | $0 (8 credits on the PR head) |
| Upload-rights dialog fail-fast; clip reference routed to `video edit` (#1540, PR #1674) | `tests/e2e/test_video_edit_migrated_e2e.py::...[local_file]` | ✅ 1 passed: a local clip and a reference image uploaded through the changed uploader; the checked `jIps6` request targets the clip and carries the reference, aborted before Flow | $0 |
| Agent guidance and docs resources (#1604, PR #1672); TEXT logging (#1675, PR #1676); sponsors token note (PR #1659); usage-stats test (PR #1673); dev lockfile (PR #1679) | offline suites | Not a Flow surface | — |

## Not verified live, with the reason

- Extend with a landscape local `--ref` (#1581): blocked. Flow disables Extend on both accounts
  that reach it (zero balance on one, account level on the other), so the reference picker is
  never opened. The #1641 fix removes the promo that blocked the earlier attempt.
- The fallback-only race in #1640 (Chrome held between the cookie read and the flow.google.com
  probe): not reproducible on demand; a held profile is caught first by the cookie read. Covered by
  the pull request's unit tests.
- Billed Veo runs for #1412, #1459, #1352: blocked by the credit budget of the one funded
  profile (30 credits left after this release's runs); #1213 ran and passed (above).
- Media Trash for #1445 (`media trash` on a character-bearing item): not verified in this release;
  #1445 stays open for that half. The `@Name` change split from #1646 continues in #1661.
- macOS, Linux and accounts served labs.google: blocked on hardware and on an account we do not
  control; no such machine or account is available.

- The upload-rights dialog itself (#1540): blocked. Triggering it needs a profile whose Flow upload
  consent is cleared, and gflow must never accept it again on the owner's behalf (no account we
  control can be put back in that state safely). The fail-fast is covered offline.

## Pre-tag gates

- `/gflow:check` on the release tree: hygiene, size, doc links, website mirror and PII, council memory, plugin skills, commit trailers, release artifacts, `ruff check`, `ruff format --check` and `pyright src` (0 errors) pass. The offline suite: 10133 passed, 53 skipped; the 7 failures were rerun alone, where 6 pass (load-sensitive under a memory-constrained parallel run) and 1 (`tests/test_smoke.py::test_imports_succeed`) compares `__version__` with the installed distribution metadata of the shared environment used for the run, which still read 0.110.0; the eight version sites agree (`check_repo_hygiene`).
- `/gflow:doc-review`: council completeness YELLOW, cross-reference YELLOW, drift YELLOW, no RED. Tier 1 and Tier 2 fixes applied in the release-prep commit: version labels, the OVERVIEW direct-HTTP list and character rule, result fields (`route`, `visibility`, `retried`) in USAGE, the skill, llms.txt and USER_GUIDE, the MCP error-envelope members, the `video edit` scope on flow.google.com, the `character create` rows, and the INDEX latest ledger. Three findings were checked against the code and issues and found already correct. Council reports are local only.
