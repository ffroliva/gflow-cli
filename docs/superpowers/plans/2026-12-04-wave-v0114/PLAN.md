# Bug wave for v0.114.0

**Goal:** resolve five open bug reports and the three open pull requests on `develop`, then
release v0.114.0 (a minor release, because #1774 adds a `gflow doctor` finding).

**Selection.** The open issues labelled `bug` on 2026-12-04 were #1773, #1772, #1761, #773 and
#719. #773 and #719 have only items left that wait on a policy decision or a live occurrence
(their measurable parts shipped earlier), so the wave takes #1772/#1773 (one cause), #1761, and
the three follow-ups filed during v0.113.0 that are bugs in behaviour: #1769, #1767 and #1775.
Reserves: #719 shape B, #1754. #1379 stays untouched until Flow actually removes Omni 1.1.

**Measured before planning (2026-12-04).**

| Item | Measurement | Result |
|---|---|---|
| #1772/#1773 | `scripts/dev/spike_image_model_picker_1773.py` on build `20261203.00_p0` ([spike](../../spikes/2026-12-04-image-model-picker-1773.md)) | The radio variant served here has one `arrow_drop_down` button; the dropdown variant is not served to any available account. Root cause from the #1772 report's DOM reading. |
| #1775 | `gflow models list --refresh --json` on a live profile, 09:36Z | Flow's catalog dates three video families `2026-12-07`; the static table says `2026-12-05`. |
| #1769 | Code reading of `migrated_recover.py` | A load that lists only the older version is never reloaded; the watch waits out 45 s on one page and exits 6. |
| #1767 | Code reading of `_mc_settings_pane.py:_select_model` | The refusal calls `retires_on_default_profile`, so it reads the default profile's snapshot, not the running profile's. |
| #1761 | Code reading of four routes | Each route lets an untyped error after an accepted submit leave without `completed_media_ids`. |

Profiles at planning: two reach Flow (50 and 18 credits); two are signed out. On the first,
Extend is disabled at the account level.

**Method.** Every bug walks the Bug Lane
([`skills/issue-resolve/SKILL.md`](../../../../skills/issue-resolve/SKILL.md)); every change is
test-first (a failing test seen red for the right reason before the fix); one pull request per
task into `develop`. A task is done when its red test, `/gflow:check`, the e2e test for the
touched surface (or a named external blocker), Linux CI, the SonarCloud gate, and two
independent reviews (`/code-review xhigh`, `/ponytail-review xhigh`) are all green, the docs are
updated in the same pull request, and the MCP mirror axes (`skills/check/SKILL.md` step 1b) are
checked.

## Task 1: The image model picker and the aspect dropdown (#1772, #1773)

- [x] Red (13 tests, seen failing on `develop`): `tests/api/transports/test_image_aspect_dropdown.py`,
      `tests/api/transports/test_image_model_menu_open.py`.
- [x] `_visible_model_picker` excludes `.aspect-ratio-menu-trigger`; `_select_image_aspect` binds
      the aspect from the dropdown's `[role='menuitemradio']` items by the ratio token, read back
      from the trigger with a bounded poll; a missing ratio or a readback that never shows the
      choice is exit 23 without a wrong click.
- [x] An image model menu that does not open, or an expired picker click, is exit 23, not exit 1.
- [x] The aspect option click goes through `_click`, and `[role='menuitemradio']` is added to
      the overlays `_close_pane` and the pre-submit gate treat as ours.
- [x] A regression through `apply_image_settings` with both triggers present asserts the model
      menu and the aspect menu each receive the right click.
- [x] AGENTS.md records the ratio token as a third locale exception, qualified: the dropdown is
      reported on one locale (`id`, with `zh-CN` in a second report), and the radio variant is
      the one measured here.
- [x] The agent-only composer's image aspect (`agent_only_composer.py`) still assumes radios; it
      is recorded in the pull request as not ported to the dropdown (no account is served it).
- [x] e2e: `tests/e2e/test_migrated_image_model_switch_bdd.py` (`e2e_image`, 0 credits) on the
      radio variant. The dropdown variant is a named blocker: no available account is served
      it. The reporters are asked on the issues to run the branch before the release; the pull
      request merges with `Refs` without waiting for them, and the release asks again.
- [x] Pull request `Refs #1772, #1773`.

## Task 2: Static retirement dates follow Flow's catalog (#1775)

- [x] Red: a test asserting the static date for `abra`, `veo_3_1_fast` and `veo_3_1_quality` is
      `2026-12-07`.
- [x] `RETIRES_ON` in `src/gflow_cli/api/model_catalog.py` and its docstring; the tests that
      derive "on the day" and "past the day" cases from it; KNOWN_ISSUES, README (both languages,
      including the anchor links), USAGE, `llms.txt`, the two skills, and the generated mirrors.
- [x] The recorded catalog fixture (`tests/fixtures/flow_htrjv_model_families.json`) and every
      test pinned to `2026-12-05` move with the table; recorded parser inputs stay as captured.
- [x] e2e: `tests/e2e/test_model_catalog_drift_e2e.py` (`e2e_auth`, 0 credits) gains an assertion
      that the three families report no `retirement date moved` line, seen failing on `develop`
      first. It is only meaningful while Flow still lists the families, so it runs before
      2026-12-07; the release therefore ships on 2026-12-04 or 2026-12-05.
- [x] Order: after #1774 (same files); #1541's `README.tr.md` is updated by whichever lands second.

## Task 3: The retired-model refusal reads the running profile (#1767)

- [x] Red: with snapshots on two profiles, the refusal raised for the non-default profile names
      that profile's date, entered through both UI transport callers (`run_video` and
      `run_video_edit`), plus the absent-snapshot and explicit-null cases.
- [x] `MigratedComposer` takes the profile directory from the UI transport and `_select_model`
      reads `retires_on_local` for it; `retires_on_default_profile` is removed if it loses its
      last caller.
- [x] e2e: the refusal fires for any requested model the menu leaves out, before submit (0
      credits). A live run requests a model the running profile's menu does not offer (for
      example Quality on a tier without it) on a non-default profile whose snapshot date differs
      from the default's, and asserts the running profile's date. If every available profile's
      menu offers every mapped model, that is recorded as the blocker.
- [x] Order: after Task 1 (same file).

## Task 4: An extension not yet listed reloads the clip route (#1769)

- [ ] Red: `tests/api/transports/test_migrated_recover.py`, a first load listing only the older
      version and a second load listing the extension; `read_clip` returns the extension after
      two loads.
- [ ] Also red: a listing that never shows the named version ends at the deadline with no
      other version taken, and stays bounded when the listing grace is zero; and a stale reply
      from load 1, or an unrelated frame, arriving on load 2 does not start load 2's grace.
- [ ] `_As29sWatch` resets its grace timer per load, and ends a load that lists records but not
      the named version once the grace has passed, so the existing loop reloads, paced so a zero
      grace cannot spin. It applies only when a version is named and a URL is required (the
      status check is unchanged). These reloads do not count against the lost-body attempts;
      the 45 s deadline is unchanged.
- [ ] e2e: `tests/e2e/test_extend_download_current_version_bdd.py` tightened to require exit 0
      and the extension's workflow id (`e2e_video`, about 4 credits) on a profile where Extend is
      enabled; otherwise the blocker is recorded. The listing race is not deterministic, so the
      e2e is a regression check and the offline tests are the evidence that a reload happens;
      the run's log records the number of route loads.

## Task 5: Accepted media ids survive an unexpected error (#1761, routes 1–3)

- [x] Red, one test per route: the agent-only composer after the first media, the labs video
      poll, `video extend` on flow.google.com after the accepted submit, and the labs extend
      chain's untyped poll error.
- [x] Each route records the accepted ids before any optional callback runs, and wraps the
      whole post-acceptance span, poll and download/save, with the existing
      `attach_submit_evidence` (with the quote where the route has one); the labs extend chain
      treats any non-`GFlowError` poll failure as it treats `ValueError`.
- [x] The save after `run_extend` (`write_asset_async` in `_flow_media_edit.py`
      `extend_video_migrated`) moves inside the evidence wrapper, so a save failure after an
      accepted extend carries the id and the quote. Red test for it.
- [x] The labs extend chain updates `spent` first and runs `on_submitted` inside the
      post-acceptance `try`, routed through `_poll_failure`. Red test for it.
- [x] One CLI `--json` and one MCP error-payload assertion show the ids, `charged: maybe` and
      `retryable: false`.
- [x] `docs/ERRORS.md` lists the new routes.
- [x] Credit budget: the one profile with Extend enabled is shared with Task 4; Task 4's run
      goes first, and an exhausted balance is recorded as the blocker.
- [x] e2e: the extend route through an injected failure after the accepted submit, on a profile
      where Extend is enabled. The agent-only and labs routes are offline only (no account is
      served the agent-only composer; labs.google redirects to flow.google.com on every profile).

## Task 6: A page closed after the submit click is not retryable (#1761, route 4)

- [x] Red: a page closed anywhere from the submit click to the parsed reply in
      `submit_and_observe` (the click, the listing read, the reply wait) is reported with
      `retryable: false`, `charged: maybe` and `next_action: reconcile`, not as exit 15; a page
      closed before the click stays retryable. The same red test for
      `submit_images_and_observe`.
- [x] Both windows reuse `_is_target_closed` and raise `_outcome_unknown` with `next_action`
      set to `reconcile` at the raise site.
- [x] `docs/ERRORS.md`: the sentence "Any other failure at or after the click keeps the class
      default" is corrected to describe the closed-page case.
- [x] e2e: a hermetic browser test (real Chromium, a local page that closes itself on the click
      event) proves the classification against Playwright's real closed-page error, with no
      second submit. Closing a live Flow page after a video submit would spend credits on a
      generation nobody keeps, so the live layer is not run.
- [x] Order: after Task 5.

## Task 7: Open pull requests

- [x] #1774 (credit price drift, #1555): council review; confirm the SonarCloud analysis ran.
- [ ] #1710 (editable reference-to-story example): council review; merge with credit. Reviewed YELLOW; waits for the contributor, not in v0.114.0.
- [ ] #1541 (Turkish README): council review; merge with credit if the review is green. Reviewed RED; waits for the contributor, not in v0.114.0.

## Task 8: Release v0.114.0

- [x] `docs/LIVE_VERIFICATION_v0.114.0.md`: every item with its run or its named blocker.
- [ ] `/gflow:release` end to end; then ask the #1772 and #1773 reporters to confirm.

## Council record

Rounds of `/gflow:llm-council` on this plan are recorded below with each reviewer's verdict.

### Round 1 (2026-12-04): GO-WITH-CHANGES from all three seats

Seats: Claude (`general-purpose` agent), Codex (`codex exec -s read-only`), Antigravity
(`gemini-4-neon-high`, plan mode). Every finding was taken into the tasks above:

- Task 1: route the option click through `_click`, treat the aspect menu as an own overlay,
  test both triggers through `apply_image_settings`, qualify the locale evidence, record the
  agent-only sibling, ask the reporters to run the branch.
- Task 2: move the recorded catalog fixture and pinned tests; the drift e2e asserts the three
  families explicitly; ship before 2026-12-07; order after #1774.
- Task 3: enter the red test through both callers; the live blocker was removable (the refusal
  fires for any model the menu omits, at 0 credits), so a live run replaces it.
- Task 4: per-load grace reset, paced reloads, deadline tests; the e2e is a regression check.
- Task 5: wrap download and save too; record ids before callbacks; CLI and MCP assertions.
- Task 6: a hermetic real-browser test replaces "offline only"; `next_action` set explicitly.
- Ordering: Task 1 -> Task 3; Task 5 -> Task 6; #1774 -> Task 2 -> #1541; the composer contract
  fixture is re-recorded in each pull request that changes a recorded method.

### Round 2 (2026-12-04)

- Claude: GO. Added default: if the other tasks are not merged by 2026-12-05, Task 2 ships
  with #1774 as v0.113.1 and v0.114.0 carries the rest, so the date fix stays useful.
- Antigravity: GO-WITH-CHANGES, four implementation details, all taken in:
  - Task 4: grace must not be armed by an unrelated frame on a later load. The implementation
    arms it only when the clip route's own status reply yields a record on the current load.
  - Task 5: the save after `run_extend` (`_flow_media_edit.py`) moves inside the evidence
    wrapper; the labs extend chain's `on_submitted` callback runs inside the post-acceptance
    `try`, after `spent` is updated.
  - Task 6: guard the whole span from the click to the parsed reply, shared with
    `submit_images_and_observe`, and update `docs/ERRORS.md` (the "any other failure keeps the
    class default" sentence).
- Codex: re-run (the first round-2 call read no prompt); verdict recorded below when it lands.
- Codex (re-run): GO, no remaining blocking findings.

### Round 3 (2026-12-04)

- Antigravity: GO-WITH-CHANGES: its round-2 items were recorded but not yet in the Task 4-6
  checklists, and Task 4 lacked a test for a stale or unrelated frame on a later load. All
  folded into the checklists above.

### Round 4 (2026-12-04)

- Antigravity: GO. Every seat has now returned GO: Claude (round 2), Codex (round 2 re-run),
  Antigravity (round 4).

## Execution notes

- Task 4 (#1769): a live run with a 120 s wait made 16 route loads without the extension being
  listed. A later read showed that the versions a load lists arrive together, and that Flow's
  delay before listing a new version varies from about 50 s to more than three minutes
  (`docs/superpowers/spikes/2026-12-04-extend-version-listing-lag.md`). The task leaves
  v0.114.0 as a draft pull request; #1769 stays open until the slow case has a contract and
  extend credits allow a measurement.
