# Headless-by-default `video extend` Implementation Plan

> **For agentic workers:** Run `/gflow:status --feature headless-ui-extend` to find the next
> unchecked task. Implement one task at a time. Run `/gflow:check` before every commit.

**Goal:** Under the default browser visibility (`auto`), `gflow video extend` on an account
served flow.google.com runs in a headless browser, on the CLI, the MCP tool and its queued
worker path. Explicit settings and the UI-transport kill switch keep their meaning.

**Architecture:** One helper, `extend_visibility(settings)` in `_cli_helpers.py` next to
`client_visibility`, plans the launch for the migrated extend. It returns headless under `auto`
unless `GFLOW_CLI_TRANSPORT=ui_automation` is set; an explicit setting wins through
`plan_visibility`. The two migrated extend callers (`cli_video._extend_migrated_session` and
`worker/daemon._run_video_extend_task`) pass it to `FlowApiClient(visibility=…)`. The labs
extend (`_extend_session`, `extend_chain`) is untouched and stays headed. The extend logic,
the route guard and the transport do not change. The `--json` result gains `route` and
`visibility` through the existing `json_output` helper.

**Predict verdict:** The predict run (2026-11-28) assessed a *direct* extend route: CAUTION 4.6/10.
Its Devil's Advocate named this plan's approach (headless UI, #1554) as the simpler path, and
the experiment it proposed passed (spike round 2). No new transport, auth or selector change
here, so no second predict run.

**Risk register:**

| Severity | Risk | Mitigation |
|---|---|---|
| Critical | A headless page is refused as unusual activity after a billed submit | No automatic retry or headed relaunch (pinned by a test); the refusal keeps its typed exit; remediation names `--browser-visibility headed` |
| High | Local `--source-video`, `--ref` or the slider behave differently headless | Task 1 measures them at $0 before they are included; anything that fails stays headed |
| High | The kill switch stops meaning "headed" | Routing test row; BROWSER_MODES wording unchanged |
| High | MCP queued path keeps launching headed | Worker passes the same helper; codec round-trip test |
| Medium | Teardown warnings after headless runs | Observed once at warning level, exit 0; tracked, not fixed here |

---

## File structure

### New files
```
tests/features/headless_ui_extend.feature
  offline routing scenarios (no tags)
tests/features/test_headless_ui_extend_steps.py
  binds them against extend_visibility and the worker's planning
```

### Modified files
```
src/gflow_cli/_cli_helpers.py           extend_visibility(settings)
src/gflow_cli/cli_video.py              _extend_migrated_session passes it; --json route/visibility
src/gflow_cli/worker/daemon.py          _run_video_extend_task passes it
tests/e2e/test_video_extend_migrated_e2e.py   asserts the reported visibility (expected_visibility)
tests/e2e/test_video_extend_mcp_e2e.py        same for the MCP twin
docs/BROWSER_MODES.md, AGENTS.md (§ Browser use), docs/MCP.md, the MCP extend docstring, CHANGELOG.md
```

---

## Task 1 — Measure the extend input shapes headless ($0)

**What:** Before any code, run the existing zero-cost extend e2e with the browser forced
headless, so the plan knows which shapes join the default.

**Files:** none (record the result in the decision log and the PR).

**Steps:**
- [x] Confirm the extend e2e passes `GFLOW_CLI_BROWSER_VISIBILITY` through. **It does not, for
  most of the file:** the CLI-subprocess and MCP tests inherit it, but the in-process tests
  (`_live_page`) build `UiAutomationTransport`, whose own-context launch hard-codes
  `headless=False` (`api/transports/ui_automation.py:238`). Task 6 handles this.
- [x] Measured instead with `scripts/dev/spike_direct_extend.py --capture --headless` (the
  production `run_extend` with the billed submit aborted), 2026-11-28, one account:

  | Shape | Headless | Headed control |
  |---|---|---|
  | in-project clip, default and `--duration 5` | `fZytfe` reached, guard approved | same |
  | local `--source-video` + `--duration 5` | uploaded, `fZytfe` reached (key `macaron_cookie_extend_5s`) | not run |
  | `--ref` (`og-image.png`) on an in-project clip | `ReferenceNotFoundError`: picker offered nothing | **same error** |
  | `--ref` (the e2e's generated PNG) on an uploaded source | passed (task 6 e2e, headless) | — |

**Outcome:** every shape behaves the same headless as headed. The `--ref` failure reproduces in
both modes with one image on an in-project clip ([#1581](https://github.com/ffroliva/gflow-cli/issues/1581)),
so it is not a headless finding. The helper takes no input-shape argument.

---

## Task 2 — Red tests: routing and no retry

**What:** Pin the new rule and the refusal guarantee before the code.

**Files:** `tests/features/headless_ui_extend.feature`, `tests/features/test_headless_ui_extend_steps.py`,
`tests/test_cli_helpers*.py` (or the module that already tests `client_visibility`).

**Tests created (red):**
- [x] `auto` + default transport → headless (scenario #1)
- [x] `headed` → headed; `headless` → headless (#2)
- [x] `auto` + `GFLOW_CLI_TRANSPORT=ui_automation` → headed (#3)
- [x] the labs extend session still launches headed under `auto` (#5)
- [x] a queued extend payload with `browser_visibility="headed"` plans headed on the worker (#19)
- [x] the extend path has no headed relaunch or second submit after a refusal: a fake page
  that answers the submit with the refusal card ends in the typed error with one submit (#9, #10)

Commit red, with the failing line in the message.

---

## Task 3 — `extend_visibility` and the two callers

**What:** Make task 2 green.

**Steps:**
- [x] Add `extend_visibility(settings)` to `_cli_helpers.py`: `plan_visibility(setting, (Route.UI,))`
  when `settings.transport == "ui_automation"`, else
  `plan_visibility(setting, ())`. Docstring cites the spike.
- [x] `cli_video._extend_migrated_session`: `FlowApiClient(profile_dir=…, visibility=extend_visibility(get_settings()))`.
- [x] `worker/daemon._run_video_extend_task`: pass `visibility=extend_visibility(settings)`
  (settings already carry the job's `browser_visibility`).
- [x] No change to `_extend_session` (labs) or `extend_chain`.

**Tests:** task 2 green; `tests/cli`, `tests/worker`, `tests/mcp` for extend unchanged and green.

---

## Task 4 — `--json` reports route and visibility

**What:** The extend result carries `route: "ui"` and the launch `visibility`, like the direct
shapes (scenario #16), so an agent and the e2e can tell which launch ran.

**Steps:**
- [x] Find where `_report_migrated_extend` builds the JSON; add the fields through the
  `json_output` helper at line 202 (or the same keys if the helper needs a result object).
- [x] The MCP tool's result exposes the same keys (check the queued result shape).

**Tests:** unit test on the JSON keys; MCP result test.

---

## Task 5 — MCP surface mirror

**What:** No new parameter; the existing `browser_visibility` now changes the default outcome.

**Steps:**
- [x] Walk the six mirror axes (`skills/check/SKILL.md` step 1b) for `gflow_extend_video`.
- [x] Update the tool docstring: extend runs headless under the default; `browser_visibility="headed"` shows the window.
- [x] Queued payload: `browser_visibility` round-trips through `worker/codec.py` (test from task 2).

---

## Task 6 — E2E under `auto`

**What:** The Iron Law run for both surfaces.

**Steps:**
- [x] In `test_video_extend_migrated_e2e.py` and `test_video_extend_mcp_e2e.py`, assert the
  reported `visibility` equals `expected_visibility()` where the test reads a JSON result.
- [x] Run the zero-cost suite under `auto` (unset visibility) on a profile with Extend enabled.
- [x] Run one billed extend under `auto` (`GFLOW_CLI_E2E_RUN_VIDEO=1`, about 4 credits): the
  JSON says `headless`, the clip is longer than its source.
- [x] Paste results (redacted) into the PR.

---

## Task 7 — Docs and changelog

**Steps:**
- [x] `docs/BROWSER_MODES.md`: the `video extend` row becomes headless under `auto` on
  flow.google.com (labs: headed); keep the kill-switch and forcing sections accurate.
- [x] `AGENTS.md` § Browser use: move extend out of the headed list; name the evidence.
- [x] `docs/MCP.md` extend entry, if it states visibility.
- [x] `CHANGELOG.md` `[Unreleased]`: one Changed entry with the override.
- [x] Comment on #1554 with the PR link; the issue stays open for the other surfaces (`Refs #1554`).

---

## Task 8 — Gates and review

- [ ] `/gflow:check` green.
- [ ] `/code-review xhigh` and `/ponytail-review xhigh`, then `/gflow:pr-council-review`.
- [ ] SonarCloud green.

---

## Definition of done

- [ ] All task steps checked off
- [ ] `/gflow:check` green (ruff / format / pyright / pytest ≥ 80% coverage)
- [ ] `CHANGELOG.md` `[Unreleased]` updated
- [ ] Docs updated (BROWSER_MODES, AGENTS.md, MCP)
- [ ] Every Critical + High scenario in `SCENARIO.md` has a test or a recorded measurement
- [ ] Task 2's red tests failed on develop for the expected reason
- [ ] E2E (zero-cost suite + one billed run) under `auto`, CLI and MCP, pasted in the PR
- [ ] Worktree clean

## Decision log

| Date | Decision | Why | Rejected |
|---|---|---|---|
| 2026-11-28 | Extend goes headless through the UI path, not a direct `fZytfe` route | A direct extension is never made the clip's current version; headless UI completed a billed run with the page's quote enforced ([spike](../../spikes/2026-11-28-direct-video-extend.md)) | Direct route (predict CAUTION 4.6/10; the step that makes an extension current is unmeasured) |
| 2026-11-28 | One helper in `_cli_helpers.py`, no new `Route` member | One surface; a new enum value would touch every `Route` match for a single caller | `Route.UI_HEADLESS`; a `MEASURED_HEADLESS_UI` registry (YAGNI until a second surface) |
| 2026-11-28 | No automatic headed retry after a headless refusal | A UI refusal arrives after the page sent a billed submit; relaunching would re-drive it | The direct path's one-time retry (measured unbilled only for `YhhmEf` / `eb1hJf`) |
| 2026-11-28 | Labs extend stays headed | No account here reaches labs.google; unmeasured | Including it |
| 2026-11-28 | All migrated extend input shapes join the headless default | Task 1: each shape behaves the same headless and headed; `--ref` fails in both (#1581) | Excluding `--ref` (would treat a mode-independent bug as a headless one) |
| 2026-11-28 | Task 6 e2e under `auto`: zero-cost suite 6 passed, 1 skipped (Extend enabled); one billed extend passed | `pytest -m e2e_auth` (CLI + MCP) and `-m e2e -k one_paid_extend` with `GFLOW_CLI_E2E_RUN_VIDEO=1`, profile served flow.google.com, Windows | — |
| 2026-11-28 | Task 6 must make the in-process extend e2e honour visibility | `_live_page` launches headed regardless (`ui_automation.py:238`), so those tests cannot prove the headless default | Relying on the CLI/MCP subprocess tests only (they cover 2 of 9 extend e2e tests) |
