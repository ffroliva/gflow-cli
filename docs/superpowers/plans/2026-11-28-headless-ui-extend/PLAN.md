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
- [ ] Confirm the extend e2e passes `GFLOW_CLI_BROWSER_VISIBILITY` through to the CLI
  subprocess and the MCP tool (`tests/e2e/_visibility.py`); if it clears it, set it in the run.
- [ ] `GFLOW_CLI_BROWSER_VISIBILITY=headless uv run pytest -m e2e_auth -p no:randomly
  tests/e2e/test_video_extend_migrated_e2e.py tests/e2e/test_video_extend_mcp_e2e.py` on a
  profile with Extend enabled (background run, lease the profile).
- [ ] Record per test: pass / fail / skip. The shapes are the submit contract, the
  out-of-project refusal, the foreign-aspect guard, the zero cap (exit 45, CLI and MCP), and
  local upload + `--duration 5` + `--ref`.

**Outcome rule:** a shape whose test fails headless stays headed in task 3, with the failure
recorded. If every shape passes, the helper takes no input-shape argument.

---

## Task 2 — Red tests: routing and no retry

**What:** Pin the new rule and the refusal guarantee before the code.

**Files:** `tests/features/headless_ui_extend.feature`, `tests/features/test_headless_ui_extend_steps.py`,
`tests/test_cli_helpers*.py` (or the module that already tests `client_visibility`).

**Tests created (red):**
- [ ] `auto` + default transport → headless (scenario #1)
- [ ] `headed` → headed; `headless` → headless (#2)
- [ ] `auto` + `GFLOW_CLI_TRANSPORT=ui_automation` → headed (#3)
- [ ] the labs extend session still launches headed under `auto` (#5)
- [ ] a queued extend payload with `browser_visibility="headed"` plans headed on the worker (#19)
- [ ] (if task 1 excluded a shape) that shape plans headed under `auto`
- [ ] the extend path has no headed relaunch or second submit after a refusal: a fake page
  that answers the submit with the refusal card ends in the typed error with one submit (#9, #10)

Commit red, with the failing line in the message.

---

## Task 3 — `extend_visibility` and the two callers

**What:** Make task 2 green.

**Steps:**
- [ ] Add `extend_visibility(settings)` to `_cli_helpers.py`: `plan_visibility(setting, (Route.UI,))`
  when `settings.transport == "ui_automation"` (or a shape excluded by task 1), else
  `plan_visibility(setting, ())`. Docstring cites the spike.
- [ ] `cli_video._extend_migrated_session`: `FlowApiClient(profile_dir=…, visibility=extend_visibility(get_settings()))`.
- [ ] `worker/daemon._run_video_extend_task`: pass `visibility=extend_visibility(settings)`
  (settings already carry the job's `browser_visibility`).
- [ ] No change to `_extend_session` (labs) or `extend_chain`.

**Tests:** task 2 green; `tests/cli`, `tests/worker`, `tests/mcp` for extend unchanged and green.

---

## Task 4 — `--json` reports route and visibility

**What:** The extend result carries `route: "ui"` and the launch `visibility`, like the direct
shapes (scenario #16), so an agent and the e2e can tell which launch ran.

**Steps:**
- [ ] Find where `_report_migrated_extend` builds the JSON; add the fields through the
  `json_output` helper at line 202 (or the same keys if the helper needs a result object).
- [ ] The MCP tool's result exposes the same keys (check the queued result shape).

**Tests:** unit test on the JSON keys; MCP result test.

---

## Task 5 — MCP surface mirror

**What:** No new parameter; the existing `browser_visibility` now changes the default outcome.

**Steps:**
- [ ] Walk the six mirror axes (`skills/check/SKILL.md` step 1b) for `gflow_extend_video`.
- [ ] Update the tool docstring: extend runs headless under the default; `browser_visibility="headed"` shows the window.
- [ ] Queued payload: `browser_visibility` round-trips through `worker/codec.py` (test from task 2).

---

## Task 6 — E2E under `auto`

**What:** The Iron Law run for both surfaces.

**Steps:**
- [ ] In `test_video_extend_migrated_e2e.py` and `test_video_extend_mcp_e2e.py`, assert the
  reported `visibility` equals `expected_visibility()` where the test reads a JSON result.
- [ ] Run the zero-cost suite under `auto` (unset visibility) on a profile with Extend enabled.
- [ ] Run one billed extend under `auto` (`GFLOW_CLI_E2E_RUN_VIDEO=1`, about 4 credits): the
  JSON says `headless`, the clip is longer than its source.
- [ ] Paste results (redacted) into the PR.

---

## Task 7 — Docs and changelog

**Steps:**
- [ ] `docs/BROWSER_MODES.md`: the `video extend` row becomes headless under `auto` on
  flow.google.com (labs: headed); keep the kill-switch and forcing sections accurate.
- [ ] `AGENTS.md` § Browser use: move extend out of the headed list; name the evidence.
- [ ] `docs/MCP.md` extend entry, if it states visibility.
- [ ] `CHANGELOG.md` `[Unreleased]`: one Changed entry with the override.
- [ ] Comment on #1554 with the PR link; the issue stays open for the other surfaces (`Refs #1554`).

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
