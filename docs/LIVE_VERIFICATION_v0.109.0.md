# Live verification — v0.109.0

Release ledger for v0.109.0, a minor release. It covers the issue wave merged since v0.108.0:
partial image results (#1477), saved-image checks (#1534), the default video upscale scale
(#1344), the read-only composer report in `gflow doctor` (#1386), the start+end guard's model-key
read (#1596, #1583), stray-verdict ordering on the migrated submit (#1529), Playwright 1.65
(#1337), the transport cleanups (#1577), and changes with no Flow surface (#1559, #1526, #1176,
#1407). It also records the issues closed with evidence and no code change (#1110, #1535, #1160,
#1401), and lists the changes merged to `develop` by other branches in this cycle with the pull
requests that carry their evidence.

## Environment

| | |
|---|---|
| Profiles | A funded profile served `flow.google.com` for every billed and most $0 runs; a second profile served `flow.google.com` (no Veo credits, daily `nano-pro` image quota used up late in the night) for $0 reads |
| Entrypoint | CLI, the MCP server (in-process), the MCP worker, and the BDD-bound e2e scenarios |
| OS | Windows 11 (NTFS), system Google Chrome (`channel=chrome`) |
| Tree | Each feature on its pull-request head before merge; the release run on `chore/release-v0.109.0`, cut from `develop` `d3b7347a` |
| Engine | playwright 1.61 on the feature heads before #1337; playwright 1.65.2 for the #1337 runs and the release tree |
| Veo credits spent | 4 for the release-tree text-to-video; one billed `video extend` for #1160; every other run $0 (images spend daily quota only, upscales at 720p/1080p spend none, guard and refusal runs abort before any submit) |

## Summary

| Change | Surface | Verified live? | Cost |
|---|---|---|---|
| Quote probe on the release tree | `video t2v "<prompt>" --model omni-1.2-flash --duration 4 --resolution 360p --count 1 --aspect 16:9 --max-credits 0 --json` | ✅ Exit 45, `quoted: 4`, `max_credits: 0`, `charged: no` | $0 |
| Release tree, plain text-to-video (live-verify step 0) | the same command with `--max-credits 4 --out-file t2v.mp4` | ✅ Exit 0, `route: ui`, `visibility: headless` (capped measured key, #1554), `retried: false`; MP4 `ftyp mp42`, h264 640x360, 4.03 s, 1.37 MB | 4 credits |
| Veo 3.1 `fl` start+end keys (#1583, PR #1594) | `tests/e2e/test_omni12_start_end_guard_e2e.py` | ✅ 12 passed (Omni 1.2, Veo 3.1 Fast, Veo 3.1 Lite; CLI and MCP; right and wrong frames); Veo 3.1 Quality skipped, balance below its cost | $0 (safety route aborts every submit) |
| Model key read without the prompt (#1596, PR #1619) | the same file with the prompt `"a slow dolly, veo_3 style"` | ✅ Omni 1.2 right frames 2 passed (the production guard let the valid body through), wrong frames 2 passed; Veo cases skipped, balance below their cost after the night's runs | $0 |
| Transport cleanups, narrowed slider catch (#1577, PR #1613) | `tests/e2e/test_credit_cap_refusal_bdd.py` | ✅ 2 passed (settings-pane quote read and cap refusal); 3 billed cases opt-in, skipped | $0 |
| Partial image result (#1477, PR #1614) | `test_direct_image_e2e.py::test_two_images_on_the_ui_transport_raise_no_missing_warning`, `test_direct_image_worker_e2e.py::test_the_worker_runs_a_queued_i2i_with_one_local_ref_at_count_two` | ✅ 2 passed: the full-count path is unchanged on the CLI and through the queued worker, with no partial members. A partial download cannot be provoked on demand; covered offline on both doors | daily image quota |
| Saved-image checks (#1534, PR #1621) | the same two tests, then `image t2i --json` (direct route) | ✅ 2 passed; the direct t2i returned `status: ok` with no `warnings` member — no false `aspect_mismatch`, `echoed_reference` or `tiny_file` on real Flow output | daily image quota |
| Default video upscale scale (#1344, PR #1615) | `test_upscale_json_cli_e2e.py::test_video_upscale_without_scale_exports_a_scale_flow_lists`, `test_migrated_upscale_e2e.py::test_mcp_video_upscale_default_scale_on_a_lite_clip_e2e` | ✅ 2 passed: a bare upscale of a catalogued Veo 3.1 Lite clip exports a listed free scale on the CLI and over MCP instead of exiting 22. The direct-refusal fallback has no live case (no clip is known to make Flow refuse direct 1080p) | $0 |
| Composer report (#1386, PR #1618) | `tests/e2e/test_doctor_composer_e2e.py`; `gflow doctor --composer <project> --profile <p> --json` | ✅ passed on both profiles (CLI and MCP agree); `composer.served` → `pass`, `composer=classic`. With the profile held by another local process the check reported the typed `ProfileLockedError` finding | $0 |
| Shared agent-only rule in the generation gate (#1386) | `test_direct_image_e2e.py::test_two_images_on_the_ui_transport_raise_no_missing_warning` on a tree containing #1618 | ✅ passed: a UI-composer image run goes through the gate that now calls the shared classifier | daily image quota |
| Stray-verdict ordering (#1529, PR #1622) | `test_migrated_host_e2e.py::test_e2e_mcp_i2i_runs_on_the_migrated_host`, the UI image test above | ✅ 2 passed. `test_e2e_t2i_runs_on_a_moved_account` fails identically on `develop` without this change (a stale assertion after t2i moved to the direct route, #1624). Stray and abort-failure orderings cannot be staged at $0; covered offline | daily image quota |
| Playwright 1.65 (#1337, PR #1616) | `test_auth_status_mcp_e2e.py`, `test_auth_verification_e2e.py`, the UI image test, `test_omni12_start_end_guard_e2e.py` | ✅ 6 + 1 + 4 passed on playwright 1.65.2, including the frame-upload path where 1.62 hung `video i2v` | $0 / daily image quota |
| Missing character in the `@` picker (#1110, closed, already fixed by #1333) | `tests/e2e/test_migrated_missing_character_mention_bdd.py` | ✅ 2 passed (CLI and MCP end in exit 32) | $0 |
| CJK caption font (#1535, closed, fixed by #1536) | `pytest -m e2e_media tests/e2e/test_video_captions_e2e.py` | ✅ 7 passed, 2 skipped, including the installed-wheel and MCP CJK glyph checks | $0 |
| Extend record and teardown warnings (#1160, closed) | `gflow video extend <clip> "<prompt>" --duration 4 --aspect 16:9` under `PYTHONASYNCIODEBUG=1 PYTHONTRACEMALLOC=20` | ✅ exit 0, extension written; no `extend_record_failed`, no `Future exception was never retrieved` | one billed extend |
| Windows WAL/SHM sidecars (#1559, PR #1611) | local SQLite files | Not a Flow surface. Windows ACL tests 247 passed locally; CI's Windows job ran the two dangling-symlink tests (12 skips there are the POSIX-mode tests) | $0 |
| AI-attribution check (#1526, PR #1612), skill follow-ups (#1176, PR #1609), documentation follow-ups (#1407, PR #1623), token-format audit (#1401, closed) | CI scripts, skills, docs | Not a Flow surface. The Docker image with the `chain` and `tts` extras was built and `gflow --version` ran in it (#1407) | $0 |

## Merged by other branches in this cycle

These changes reached `develop` through their own pull requests, each with its own evidence:
headless UI surfaces under `auto` (#1554: `video extend`, `media trash`/`restore`, `image i2i`
with one local reference, the 720p and 270p video exports, plain `movie run`, reference-to-video
from one local image, capped text-to-video at a measured key), the upscale refusal contract
(#1567, #1584, #1586, #1588, #1591, #1595, #1600, #1606), in-project image UUID frames for
`video i2v` (#1560), and JSON errors before the command runs (#1589, PR #1607). The release-tree
text-to-video above exercised the capped text-to-video headless default.

## Not verified live, with the reason

- Veo 3.1 Quality start+end, and the Veo cases of the #1596 run: the funded profile's balance was
  below those models' cost when they ran (Flow refuses before any submit, exit 37).
- A real partial image download (#1477) and the default upscale's direct-refusal fallback (#1344):
  neither can be provoked on demand against Flow.
- Stray-request and abort-failure orderings (#1529): they need Flow to send a second submit or a
  request to be refused mid-flight, which cannot be staged at $0.
- macOS, Linux and accounts served labs.google: blocked — no macOS or Linux machine with a signed-in
  Flow profile is available to this release, and none of the available accounts is served
  labs.google (#639).

## Pre-tag gates

- `/gflow:doc-review`: mechanical sections 1–7 pass (doc links, website mirror and PII, CHANGELOG
  footer, version sites); older `LIVE_VERIFICATION_v0.x` files absent from `docs/INDEX.md` are
  pre-existing. Council verdict: YELLOW across all three auditors, no RED and no fictional claim.
  Fixed in the release-prep commit: the MCP tool count in the README comparison tables (29 → 30),
  `llms.txt` and the README FAQ on which UI surfaces run headless, exit 80 and
  `_win_owner_only.py` in `AGENTS.md`, the `image upload` headless wording, #1542 in
  `docs/PROJECT_STATUS.md`, and the browser-mode table headers. Deferred: the README-count test
  checks only the first match per file (filed separately).
- `/gflow:check` on the release commit: recorded on the release pull request.
