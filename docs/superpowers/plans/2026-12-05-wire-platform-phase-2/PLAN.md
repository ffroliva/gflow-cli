# Wire platform, phase 2 (#1229)

**Goal:** finish the open slices of #1229 phase 2 and the input-validation gap found while
fixing #1784: validated project titles and character names (#1808), the missing
`project_title_unconfirmed` warning on CLI output (#1804), a measured read cache decision
(#1801), direct project creation (#1798), project title sync (#1799), a served-host path for
every `projectInitialData` caller (#1802), and `gflow feedback` (#1803).

**Shipped before this plan (2026-12-05).** #1805 keeps a verified project when its rename reply
is lost (closes #1784). #1806 records the direct lifecycle and changelog spikes. #1807 adds the
scheduled changelog watcher (closes #1800). The full offline suite on `develop` at `7d06ea14`:
11,689 passed, 54 skipped, 0 failed.

**Evidence on file.**

| Item | Evidence | Result |
|---|---|---|
| #1798 | [spike](../../spikes/2026-12-05-direct-project-lifecycle-and-changelog-feed.md), one account | Direct `jHPbke`, `o8DA4` and `QI2zvc` answer 200 and read back through `ngNC2` and `UpteDb`. |
| #1798 | Pre-implementation review (`/gflow:predict`) | CAUTION. Reshaped slice: direct `jHPbke` with the title only, no rename or delete; any failure after the send is `RpcResponseUnavailableError` (`charged: no`, `next_action: reconcile`), never a browser create; off by default until a second account is measured. |
| #1799 | same spike | `UpteDb` pages 100 projects per call with a 28-character next token; `ngNC2` returns `[id, [title]]`. |
| #1808 | Public bundle read, no account | The title input has no `maxlength` and no client-side length check exists; any limit is server-side and unmeasured. |

**Method.** Each feature walks the project lifecycle: spike where a claim about Flow is in
play, `/gflow:predict` for a transport, auth, selector or schema change, `/gflow:scenario`, then
test-first implementation (a failing test seen red for the right reason before the change). One
pull request per task into `develop`. A task is done when its red test, `/gflow:check`, the e2e
test for the touched surface (or a named external blocker), CI, the SonarCloud gate, and two
independent reviews (`/code-review xhigh`, `/ponytail-review xhigh`) are green, the docs are
updated in the same pull request, and the MCP mirror axes (`skills/check/SKILL.md` step 1b) are
checked. No task spends Flow credits. Tasks that write to a Flow account (create, rename, trash
a project) cost 0 credits, run on a probe profile, and move what they create to Trash.

## Task 1: Measure Flow's project title limit (#1808)

**Tier:** complex

- [ ] `scripts/dev/spike_project_title_limit_1808.py`, holding the profile lease: create one
      project, rename it to titles of 100, 255, 256, 1,000 and 10,000 characters and to one
      mixed-script title (accented text and an emoji), read each back through `ngNC2`, then
      move the project to Trash.
- [ ] Record per length: accepted, truncated (to what length, counted in code points or UTF-16
      units) or refused (with the reply).
- [ ] Spike note `docs/superpowers/spikes/<date>-project-title-limit.md`. The cap `N` is Flow's
      limit when one exists, otherwise a documented gflow cap.

## Task 2: One validated type for project titles and character names (#1808)

**Tier:** complex
**Depends on:** Task 1

- [ ] Red: a domain test for `project_title()` and `character_name()` (strip, refuse empty,
      refuse Unicode categories Cc and Cf, cap at `N`, keep non-ASCII text); a CLI test per
      option that takes a project title or character name (exit 2, `bad-parameter` under
      `--json`); an MCP test per tool parameter, sent through the server, asserting the
      `bad-parameter` envelope.
- [ ] Domain rule (stdlib only) raising `ValueError` with a message that never quotes the
      input; shared `Annotated` types; one Click parameter type wrapping a `TypeAdapter`.
- [ ] Error contract as recorded on #1808: `bad-parameter`, exit 2, `charged: no`,
      `next_action: fix_input`, an `errors` member of `{field, rule, limit}`; no input in the
      detail or the logs.
- [ ] Measure whether a `maxLength` in the MCP schema is rejected by the SDK before the tool
      body runs; keep the limit out of the schema if it is.
- [ ] Parity gate: every CLI option and MCP parameter that carries a project title or a
      character name uses the shared type.
- [ ] Docs: `docs/ERRORS.md` (`errors` member), `docs/USAGE.md`, `docs/MCP.md`, CHANGELOG.

## Task 3: `project_title_unconfirmed` in CLI `--json` warnings (#1804)

**Tier:** standard

- [ ] Red: `video t2v/i2v/r2v --project-name`, `video extend`, `video edit` and
      `project create` with a title Flow did not keep: `--json` carries `warnings` with the
      shape `ProjectInfo.title_warnings()` gives `image t2i`; the console prints the same line.
- [ ] Wire the warnings through each command's result.
- [ ] Docs: `docs/USAGE.md` per command, CHANGELOG.

## Task 4: Count Flow reads per command (#1801)

**Tier:** standard

- [ ] A read counter at the two choke points every Flow read passes (the direct batchexecute
      sender and the page RPC path), keyed by RPC id and route, emitted as one structured log
      event at command exit. No change in behaviour.
- [ ] `scripts/dev/count_flow_reads.py` runs one typical invocation of each main read and
      generation command on a probe profile with credit-free arguments, and tabulates the
      counts.

## Task 5: Decide the read cache (#1801)

**Tier:** complex
**Depends on:** Task 4

- [ ] From the counts: either one cache port (`get`/`put` with TTL, keyed by profile and RPC
      id, with in-memory and SQLite adapters) or aligned TTL rules for the existing per-read
      caches. Writes are never cached and invalidate the keys they touch; no cached value
      feeds a `--max-credits` decision beyond the staleness that decision tolerates.
- [ ] Decision record in `docs/superpowers/spikes/`, with the counts. An implementation, if
      warranted, gets its own plan.

## Task 6: Measure direct project creation on a second account (#1798)

**Tier:** complex

- [ ] On a Flow account other than the one in the 2026-12-05 spike: at least ten timed direct
      `jHPbke` creates with a title (one non-ASCII), one of them after the session's
      `__Secure-1PSIDTS` window; each read back through `ngNC2` and moved to Trash.
- [ ] Capture the request header names (no values) of a page-issued `jHPbke` and of the direct
      one, and compare them.
- [ ] Spike note. A refusal or a header difference that Flow enforces stops Task 7 and goes
      back to `/gflow:predict`.

## Task 7: Direct project creation, off by default (#1798)

**Tier:** complex
**Depends on:** Task 6

- [ ] `/gflow:scenario` on the reshaped slice.
- [ ] Red: a lost reply after the send ends in `RpcResponseUnavailableError` (`charged: no`,
      `next_action: reconcile`) and never in a browser create; a pre-send failure falls back
      to the browser path; a host pinned to labs skips the direct tier.
- [ ] Direct `jHPbke` with the title, behind a writes switch that is off by default, with its
      own write timeout; `jHPbke` on the write allow-list only; `--json` gains `route` like
      `media trash`.
- [ ] e2e on a probe profile (0 credits); docs in `docs/FLOW_WIRE_RPCS.md`,
      `docs/CONFIGURATION.md`, CHANGELOG.

## Task 8: Sync project titles from Flow (#1799)

**Tier:** complex
**Depends on:** Task 5, Task 7

- [ ] Red: a project renamed in Flow shows its new title in `gflow project show` and
      `gflow data` after a refresh; every other column keeps its COALESCE rule (#1022);
      unknown projects are not inserted.
- [ ] Read `UpteDb` page by page directly; update titles for known `(profile,
      flow_project_id)` rows; never on a generation's critical path. When it runs follows the
      Task 5 decision.
- [ ] MCP mirror per step 1b; docs and CHANGELOG.

## Task 9: Inventory the `projectInitialData` callers (#1802)

**Tier:** standard

- [ ] For each caller (`fetch_project_listing` and its users, character reads, the agent brief,
      extend's model resolution): the host it runs on, whether a `flow.google.com` path
      exists, and what the user sees without one, measured on the served host.
- [ ] Record the table on #1802 and in `docs/FLOW_WIRE_RPCS.md`.

## Task 10: A served-host path for each uncovered caller (#1802)

**Tier:** complex
**Depends on:** Task 9

- [ ] One spike and one pull request per caller without a path; the labs arm stays.

## Task 11: Predict and scenarios for `gflow feedback` (#1803)

**Tier:** complex

- [ ] `/gflow:predict` with the security persona on the allow-list schema, then
      `/gflow:scenario` for the redaction edge cases.

## Task 12: `gflow feedback` (#1803)

**Tier:** complex
**Depends on:** Task 11

- [ ] Red: the draft carries only allow-listed fields; tokens, cookies, prompts, file paths and
      account identifiers never appear (seeded into the incident and asserted absent);
      nothing is sent without `--submit`, and `--submit` shows the exact body first.
- [ ] CLI command, MCP twin that returns the draft only, docs and CHANGELOG.

## Task 13: Release

**Tier:** standard
**Depends on:** Task 2, Task 3, Task 5, Task 7, Task 8, Task 10, Task 12

- [ ] `/gflow:release`: changelog, check, live-verify, doc-review.
