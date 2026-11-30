# Live verification — v0.111.0 (staging)

Staging ledger for v0.111.0, started before the release so that `/gflow:release` begins from the
evidence gathered while the issue wave merged. It is completed on the release tree (live-verify
step 0, pre-tag gates) at release time.

## Environment

| | |
|---|---|
| Profiles | Three profiles: one served `flow.google.com` at a balance of 0 Veo credits (Flow disables Extend there), one served `flow.google.com` with 50 credits (Flow disables Extend at account level, and text-to-video was refused as unusual activity on 2026-11-30), and one that reads its balance but cannot reach Flow (exit 39) |
| Entrypoint | CLI, the MCP server (in-process), and the e2e suite |
| OS | Windows 11 (NTFS), system Google Chrome (`channel=chrome`) |
| Tree | Each change on its pull-request head before merge |
| Veo credits spent | none: every run $0 (aborted or refused before any submit; images spend daily quota only) |

## Summary

| Change | Surface | Verified live? | Cost |
|---|---|---|---|
| Drift-probe picker hardening (#1643, PR #1649) | `tests/e2e/test_migrated_selector_drift_e2e.py` on the PR head | ✅ 1 passed, `0 need attention`; five picker entries graded ok, `[Lower Priority]` n/a; the settings label read the same before and after the Image/Video switch | $0 |
| Held profile reported as unavailable (#1640, PR #1648) | `tests/e2e/test_auth_status_mcp_e2e.py`, `tests/e2e/test_auth_verification_e2e.py`; `gflow auth status` with the profile free and held | ✅ 6 passed (CLI path and MCP twin); free: "Flow session verified", exit 0; held by a real Chrome: `profile_unavailable` (TargetClosedError), exit 1, not "signed out" | $0 |
| Late bonus-credit promo (#1641, PR #1655) | `video extend <clip> --max-credits 0` on the account that shows the promo | ✅ before: unhandled `TimeoutError` at the add-clip click, exit 1; after: `migrated.promo_dismissed`, the run reaches the Extend menu and Flow's disabled item is a typed exit 35, `charged: no` | $0 |
| Late bonus-credit promo, e2e (#1641, PR #1655) | `tests/e2e/test_video_extend_migrated_e2e.py::test_e2e_a_disabled_extend_item_is_a_typed_refusal_not_a_timeout` on the affected account; `image i2i --ref <local png>` | ✅ 1 passed on the final head (31.7 s); before the change every case of that file failed at the add-clip click on this account. i2i with a local reference: exit 0 | $0 / daily image quota |
| `image upload` on flow.google.com (#1200, PR #1653) | `tests/e2e/test_image_upload_e2e.py` on the zero-balance account | ✅ 1 passed (228 s): an upload without `--project` (new project), a second with `--project --json`, then `image i2i --ref <id>` bound the id in place without a second upload | $0 / daily image quota |
| Entity-only reference-to-video (#1213, PR #1656) | CLI usage and routing (offline); billed `tests/e2e/test_migrated_r2v_character_bdd.py -k only_the_character` | Offline only: the billed scenario exists and is blocked (see below) | — |
| Client lifecycle log contract (#1266, PR #1654) | tests and docs | Not a Flow surface | — |
| `[Lower Priority]` at a zero balance (#1639, spike) | the drift e2e's picker read on the zero-balance account | ✅ answered as far as this account allows: no `[Lower Priority]` entry is offered; issue kept open | $0 |
| `character rm` moves a character to Trash (#1445, character half; PR #1646) | `tests/e2e/test_character_create_from_files_bdd.py -k removed` on the zero-balance account | ✅ 1 passed on the reviewed head and again on develop after the merge (59.5 s): after `rm` the character is absent from `character list` and `character show` (exit 11), and restoring it from the Trash tile brings it back | $0 |

## Not verified live, with the reason

- Extend with a landscape local `--ref` (#1581): blocked. Flow disables Extend on both accounts
  that reach it (zero balance on one, account level on the other), so the reference picker is
  never opened. The #1641 fix removes the promo that blocked the earlier attempt.
- The fallback-only race in #1640 (Chrome held between the cookie read and the flow.google.com
  probe): not reproducible on demand; a held profile is caught first by the cookie read. Covered by
  the pull request's unit tests.
- Billed Veo runs (#1213 entity-only reference-to-video e2e, #1412, #1459, #1352): blocked. No
  funded profile that Flow accepts for video generation is available.
- Media Trash for #1445 (`media trash` on a character-bearing item): not verified in this release;
  #1445 stays open for that half. The `@Name` change split from #1646 continues in #1661.
- macOS, Linux and accounts served labs.google: blocked. No such machine or account is available.
