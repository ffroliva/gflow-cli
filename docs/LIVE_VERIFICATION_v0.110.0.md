# Live verification — v0.110.0

Release ledger for v0.110.0, a minor release. It covers the issue wave merged since v0.109.0: the
zero-balance read and its exit-37 refusal (#1632), the reference picker on extend, reference-to-video
and the image-to-image fallback (#1626, Refs #1581), the video model picker in the nightly drift
check (#622), the success-path log levels on flow.google.com (#1400), the route-aware image e2e
tests (#1624), and changes with no Flow surface (#1627, #1533, #1511). It also records the issues
closed with evidence and no code change (#1343, #1244, #884, #1499, #796, #730).

## Environment

| | |
|---|---|
| Profiles | Two profiles served `flow.google.com`: one at a balance of 0 Veo credits (zero-balance reads, $0 e2e, images on the daily quota) and one funded profile (reference attach, the release-tree text-to-video) |
| Entrypoint | CLI, the MCP server (in-process), and the e2e suite |
| OS | Windows 11 (NTFS), system Google Chrome (`channel=chrome`) |
| Tree | Each change on its pull-request head before merge; the release runs on `chore/release-v0.110.0`, cut from `develop` `2cb0a9ec` |
| Veo credits spent | none: the release-tree text-to-video was refused before billing (below); every run $0 (images spend daily quota only; refusal and guard runs abort before any submit) |

## Summary

| Change | Surface | Verified live? | Cost |
|---|---|---|---|
| Quote probe on the release tree | `video t2v "<prompt>" --model omni-1.2-flash --duration 4 --resolution 360p --count 1 --aspect 16:9 --max-credits 0 --json` | ✅ Exit 45, `quoted: 4`, `max_credits: 0`, `charged: no` | $0 |
| Release tree, plain text-to-video (live-verify step 0) | the same command with `--max-credits 4 --out-file t2v.mp4` on the funded profile | ❌ Blocked by Flow: three attempts (headless, headless after a 45-minute cooldown, headed) each ended `PUBLIC_ERROR_UNUSUAL_ACTIVITY` (gRPC 7, exit 10, nothing charged). The headed refusal shows the block is on the account, not the browser mode. No other profile could stand in: one is at a zero balance, the other cannot reach Flow (exit 39) | $0 |
| Release tree, bare text-to-video at a zero balance (#1632) | `video t2v "<prompt>" --json` on the zero-balance profile | ✅ Exit 37, `InsufficientCreditsError`, `charged: no`, detail "Flow reports a balance of 0 credits; nothing was sent."; no submit RPC in the log | $0 |
| Zero balance (#1632, PR #1635) | `tests/e2e/test_credits_mcp_e2e.py` with `GFLOW_CLI_E2E_ZERO_BALANCE=1`; `gflow credits user --json` on the release tree | ✅ 3 passed (direct read, browser read, exit-37 gate before any send); the release-tree CLI read returns `status: ok`, `credits: 0`, exit 0 (exit 7 on v0.109.0, raw frame `[null, 1, 2, 2, null, null, [<ts>]]`) | $0 |
| Reference picker (#1626, Refs #1581) | `test_migrated_host_e2e.py::test_e2e_r2v_two_local_refs_bind_as_media_chips_at_zero_cost`; `image i2i` with one local `--ref` | ✅ r2v: 1 passed (two media chips, two ids, the guarded submit body carries both; nothing sent); i2i: one image generated, `migrated.references_attached count=1`, `image_submit_guarded outcome=passed references=1 body_media=1` | $0 / daily image quota |
| Video model picker in the drift check (#622, PR #1638) | `tests/e2e/test_migrated_selector_drift_e2e.py` | ✅ 1 passed, `0 need attention`; five picker entries graded ok, `[Lower Priority]` n/a; the pane opened in Image mode, so the switch-and-restore path ran, and the settings label read the same before and after | $0 |
| Success-path log levels (#1400, PR #1636) | `gflow auth status` at the default log level; `image t2i` under `GFLOW_CLI_TRANSPORT=ui_automation` | ✅ `develop` before the change printed `auth_migrated_host_fallback_authenticated`; the release tree prints neither it nor `context_cookie_seed_unavailable`, and verifies the session | $0 / daily image quota |
| Route-aware image e2e (#1624, PR #1634) | `test_migrated_host_e2e.py`: the t2i, warm-client and `nano2.1` MCP tests | ✅ 3 passed on the default transport (direct events) and 3 passed under `ui_automation` (composer events); the t2i test failed on `develop` before the change | daily image quota |
| Film image recipe (#1533, PR #1625) | the recipe's commands in Git Bash on Windows | ✅ one `image t2i` and two `image i2i` exited 0; JPEG saved under the requested `.png` name as documented; PNG conversion produced three 1376x768 files | daily image quota |
| Disabled Extend item (#1244, closed, fixed by #1348); MCP extend through the worker (#884, closed) | `test_e2e_a_disabled_extend_item_is_a_typed_refusal_not_a_timeout`, `test_mcp_extend_with_a_zero_cap_is_refused_before_any_submit` on a zero-balance profile | ✅ 2 passed in 16.66 s | $0 |
| README tool counts (#1627), Chinese README links (#1511), closed issues #1343, #1499, #796, #730 | tests, docs, audits | Not a Flow surface. #1627: 8 passed, and 2 failed with a table count edited to 29 | $0 |
| `av` 18.1.1 dev dependency (#1631) and the dependency group bumps (#1629, #1630) | lockfile, CI actions | Not a Flow surface. The 95 tests that import `av` pass on the release tree; the full suite ran on it | $0 |

## Not verified live, with the reason

- The release-tree plain text-to-video (live-verify step 0): blocked on Flow's bot check, which we do not control, on the
  only funded profile (three refusals, nothing charged, see the summary). The text-to-video code
  changed in this release only at the zero-balance check, which ran live on the release tree.
- Extend with a local `--ref` image on Windows (#1581, kept open): blocked. On the zero-balance
  profile Flow disables Extend, and on the funded profile a bonus-credits dialog intercepts clicks
  on every project load (#1641). The contributor's own runs on macOS are recorded on PR #1626.
- `[Lower Priority]` models at a zero balance (#1639): no available account offers a
  `[Lower Priority]` entry (the drift check graded it absent).
- macOS, Linux and accounts served labs.google: blocked. No macOS or Linux machine with a
  signed-in Flow profile is available to this release, and none of the available accounts is
  served labs.google (#639).

## Pre-tag gates

- `/gflow:check` on the release tree: hygiene, size, doc links, website mirror and PII, council memory, plugin skills, commit trailers, `ruff check`, `ruff format --check` (883 files) and `pyright src` (0 errors) pass; the offline suite ran 9991 passed and 33 skipped with 94 % coverage, plus `tests/test_smoke.py` (2 passed) once the editable install was re-synced to the bumped version.
- `/gflow:doc-review`: mechanical sections 1–7 pass. Council: completeness YELLOW, cross-reference RED, drift YELLOW, with no claim that contradicts the code. The RED was the stale latest-release cue in `docs/INDEX.md` and the browser-mode version labels; fixed in the release-prep commit together with the zero-balance wording in `docs/USAGE.md` and `docs/MCP.md`, the exit-32 picker wait, and stale line references in `docs/FLOW_WIRE_RPCS.md`.
