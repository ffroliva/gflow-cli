---
name: workflow
version: "1.0"
description: >
  Use when handed a gflow-cli GitHub issue number, a pull request number, or a
  feature request to carry from start to finish — "work issue #N", "fix #N",
  "take PR #N", "get PR #N merged", "add option X", "build X" — or when resuming
  such a run, or unsure which /gflow: skill comes next.
---

# `workflow` — one entry point from an issue, a PR or a request to a reviewable PR

Every phase here is owned by another skill. This file says **which skill, in what
order, what artifact proves it ran, and when the run stops.** The steps themselves live
in the linked skills; the pipeline and its continuation table live in
[AGENTS.md § Standard Workflow Sequence](../../AGENTS.md#standard-workflow-sequence);
the bug route lives in [issue-resolve § The Bug Lane](../issue-resolve/SKILL.md). Do not
copy them here — a second copy of a checklist drifts.

## Standing rules — every phase, every lane

- **Spec before code.** The spec is the `Scenario:` blocks from
  [scenario](../scenario/SKILL.md) and the tasks in the [plan](../plan/SKILL.md). No
  production code is written before both exist, except in the Bug Lane, whose
  regression test is its spec.
- **Test first.** A failing test that fails for the expected reason precedes every
  change; then the smallest change that passes it. Where the harness provides an
  engineering-standards mode (for example `/ub-mode`), load it before the first edit.
- **Hexagonal boundaries.** Domain logic stays free of Playwright, HTTP and file I/O;
  Flow, the browser and the filesystem stay behind adapters. YAGNI is a review
  dimension (D14 in [pr-council-review](../pr-council-review/SKILL.md)), not a taste.
- **The two laws hold unchanged:** the Iron Law (a touched Flow surface gets its e2e
  run, or a named external blocker) and MCP parity (every CLI capability has an MCP
  twin or a recorded reason) — [AGENTS.md § Working discipline](../../AGENTS.md#working-discipline--verify-before-you-act).
- **The action envelope:**
  [issue-resolve § Autonomy envelope](../issue-resolve/SKILL.md#autonomy-envelope-the-action-contract),
  with two additions this workflow owns: it posts the report-back comment on a
  contributor's PR, and it merges **only** through [The merge gate](#the-merge-gate). It
  never pushes to `main` or `develop`, and never spends Veo credits without the
  maintainer's explicit consent in this session.
- **A STOP from any skill ends the run.** Report it with its artifact; do not route
  around it.
- **Keep a run log** at `.local/workflow/<ref>.md` (`<ref>` = `issue-N`, `pr-N` or a
  slug; `.local/` is excluded from git). Append one entry per phase: the verdict, the
  artifact path, each decision with its reason, each dead end, each skipped phase with
  its reason. The log is what makes the run resumable.

## Phase 0 — Intake

1. **Classify the argument.** A number is an issue or a PR; ask GitHub which:
   `gh api repos/{owner}/{repo}/issues/<N> --jq '.pull_request != null'`
   (`true` → PR lane input). Free text → feature lane with no issue.
2. **Resume, do not restart.** If `.local/workflow/<ref>.md` exists, read it and continue
   at the first phase without an exit artifact.
3. **Check what is already in flight or done.** For a PR input, `<N>` here is the issue
   it links (from its body or `closingIssuesReferences`), and the input PR itself is
   excluded. Run `gh pr list --state all --search "<N>"`,
   `gh issue view <N> --json closedByPullRequestsReferences` and
   `git ls-remote --heads origin | grep -i "<N>"`, and grep `CHANGELOG.md` for `#<N>`.
   For a free-text request, run the same searches on its two or three key terms
   (`gh issue list --state all --search`, `gh pr list --state all --search`); a matching
   issue becomes the run's input.
   A **merged** PR that fixes it ends the run with the `FIXED-IN-RELEASE` row of
   Phase 1; an **open** PR or a pushed branch owned by someone else stops the run until
   it is reconciled.
4. **Gather context:** the issue or PR body and every comment, linked issues and PRs,
   [docs/INDEX.md](../../docs/INDEX.md) for the touched area, and
   [known-issues](../known-issues/SKILL.md) when auth or reCAPTCHA is involved. For a
   request that may already be served, search the command surface first
   (`docs/USAGE.md`, `docs/CAPABILITIES.md`, `gflow --help --json`).

**Exit:** the run log exists with the input, its type, and the in-flight result.

## Phase 1 — Is the problem valid? (gate)

| Input | Skill | Continue when | Stop when |
|---|---|---|---|
| Bug report | [issue-assessment](../issue-assessment/SKILL.md) | `CONFIRMED-BUG` → Bug lane. `LIKELY-BUG / NEEDS-E2E` **whose assessment names the cause at `<file>:<line>`** → Bug lane, with the external blocker carried into the PR, which says `Refs #N`, not `Closes #N` | `NEEDS-INFO`, `DUPLICATE` / `KNOWN-ISSUE`, `WORKING-AS-INTENDED` / `INVALID`, `WONTFIX / OUT-OF-SCOPE`, or a `LIKELY-BUG / NEEDS-E2E` with no cause at `<file>:<line>` — the drafted reply (naming the diagnostic that would decide it) goes to the maintainer, nothing is posted |
| Any issue already fixed (Phase 0 found the merged PR) | — | — | `FIXED-IN-RELEASE`: draft a reply asking the reporter to confirm on the release that carries the fix |
| Feature request | the premise check below | the capability is absent or partial → Feature lane | it already exists → stop with the command that serves it |
| Pull request | the linked issue (the PR body when none) takes the bug-report or feature-request row above, then the premise check below | the PR addresses a valid problem → PR lane | it solves a different problem, or the linked issue fails its row |

**Bug or feature?** The issue's labels decide (`bug`, `enhancement`); without one, the
issue template it was filed with; without either, whether it reports behaviour that
differs from the documented behaviour (bug) or asks for behaviour nobody documented
(feature). A request for an option, command or MCP field that does not exist is a
feature. A comment that raises a **new symptom** becomes its own issue (drafted, not
posted); it does not widen this run.

**The premise check** (features and PRs): restate the problem in one sentence, find
where the code and the docs already handle it, and say what is missing. For a PR, re-read
the linked issue (or the PR body when there is none) and judge whether the change solves
*that* problem or a narrower one. External PRs follow
[GITHUB § Scenario Matrix](../../docs/GITHUB.md#scenario-matrix).

**Any claim that a Flow surface is broken, missing or impossible** — from the reporter
or from your own reading — goes through [spike](../spike/SKILL.md) before a verdict. When
no account here can reach the surface, the verdict names that as its external blocker
instead of guessing.

**Exit:** a verdict in the run log, with its evidence.

## Phase 2 — Run the lane

### Bug lane

Run [issue-resolve](../issue-resolve/SKILL.md) end to end. It owns the Bug Lane
(spike → root cause → BDD → TDD → fix → e2e), its predict gate for transport, auth,
selector and schema changes, `/gflow:check`, the draft PR and the council review. Then
apply [The merge gate](#the-merge-gate) and continue at Phase 3.

A confirmed bug that fails issue-resolve's
[preconditions](../issue-resolve/SKILL.md#preconditions-all-required-before-any-code-change)
because its fix is cross-cutting rather than localized goes to the feature lane with the
issue as its input: step 0, then step 2 (predict); step 1 only when its "Runs when" holds.

### Feature lane — spec-driven

| # | Skill | Runs when | Exit artifact |
|---|---|---|---|
| 0 | isolate and claim, as in [issue-resolve § 1](../issue-resolve/SKILL.md#1-isolate-and-claim), on a `feature/<slug>` branch off `origin/develop` | always | branch pushed; the issue claimed, when there is one |
| 1 | [spike](../spike/SKILL.md) | the Flow surface's behaviour is unmeasured or an absence is claimed | `docs/superpowers/spikes/<date>-<slug>.md` |
| 2 | [predict](../predict/SKILL.md) | the change touches a transport, auth, selectors or a schema | GO / CAUTION (STOP ends the run) |
| 3 | [scenario](../scenario/SKILL.md) | always | `Scenario:` blocks, bound per their surface |
| 4 | [plan](../plan/SKILL.md) | always | `docs/superpowers/plans/<date>-<slug>/PLAN.md`, **approved by the maintainer** — the run pauses here for that approval |
| 5 | orchestrate *or* in-session | see below | every plan task checked |
| 6 | [check](../check/SKILL.md) | always | all gates green |
| 7 | [pr-council-review](../pr-council-review/SKILL.md) | always (pre-PR: `/gflow:branch-review`) | consensus GREEN, findings fixed test-first |
| 8 | `pytest -m e2e` → [live-verify](../live-verify/SKILL.md) | a Flow surface was touched | the e2e result, or the named blocker |
| 9 | [doc-review](../doc-review/SKILL.md), scoped to the changed docs | docs or operator-facing behaviour changed | verdict and fix list applied |
| 10 | open a **draft** PR into `develop`, then [sonar](../sonar/SKILL.md), then [The merge gate](#the-merge-gate) | always | draft PR open, SonarCloud gate green; merged only if the gate passes |

**Step 5 — execution.** When the plan has several independent tasks and the harness
provides the `plan-orchestrator` and `execute-orchestrated` skills, hand the reviewed
plan to `plan-orchestrator` (it builds the task ledger) and run it with
`execute-orchestrated`. Before the handoff, commit the approved plan (its `## Task N`
headings are the ledger's task list) and make it name `develop` as its base branch; the
final PR still goes from the `feature/<slug>` branch of step 0, whatever integration
branch the orchestrator uses internally. Otherwise execute in this session, one task at a time from
[status](../status/SKILL.md), each test first. Either way the plan is frozen: a task that
cannot be done as written goes back to step 4, not into an improvised change.

A step skipped by its "Runs when" column is recorded in the run log with the reason.
Skipping step 0, 3, 4, 6, 7 or 10 is not available.

### Pull request lane

Run [pr-council-review](../pr-council-review/SKILL.md) on the PR at its head SHA (record it
as `REVIEWED_SHA`); it triages every review comment, including automated ones. Then take
the **first** row that matches. Every input is observable: `isCrossRepository`,
`isDraft`, `mergeable`, the council verdict, the changed paths, and the request's wording.

| # | The PR is | Council | Route |
|---|---|---|---|
| R1 | any | RED because the premise fails (it solves a different problem, or its issue fails Phase 1) | **Report back, no takeover.** Post the findings on the PR; route the underlying issue through this workflow from Phase 0 |
| R2 | a contributor's draft (`isDraft`) | any | **Report back.** Post the findings; the contributor is still working, so nothing is taken over |
| R3 | ours (same-repo branch) | YELLOW or RED | **Fix it.** Fix every must-fix finding test first on its branch (merge `origin/develop` first if it conflicts), run [check](../check/SKILL.md), re-run the council; repeat until GREEN. Three rounds without GREEN stop the run with the open findings |
| R4 | a contributor's (fork) | YELLOW or RED | **Take over and report back** (below) |
| R5 | a contributor's (fork) | GREEN, and it changes anything under `src/` | **Take over and report back**, so SonarCloud runs on trusted code ([GITHUB § Scenario Matrix](../../docs/GITHUB.md#scenario-matrix)) |
| R6 | a contributor's (fork), or conflicts with `develop` | GREEN, nothing under `src/` changed | Ready. If it conflicts, take over (below); otherwise go to [The merge gate](#the-merge-gate) |
| R7 | ours | GREEN | Ready: go to [The merge gate](#the-merge-gate) |

**Take over and report back.** Ownership means the work gets finished, and the
contributor gets the credit:

1. Branch from the contributor's head so their commits and authorship stay:
   `gh pr checkout <N>`, then `git switch -c <type>/<slug>` (the type their change is:
   `bugfix/`, `feature/`, `docs/`), and push it.
2. Fix every must-fix finding test first; run [check](../check/SKILL.md).
3. Open a draft PR into `develop` whose body opens with `Based on #<N> by @<author>` and
   links the issue it closes. Run the council on it, then [sonar](../sonar/SKILL.md).
4. **Post one comment on the original PR:** thanks, the council's findings, the link to
   the takeover PR, and that it will be closed as superseded when the takeover merges.
   Close the original PR, with a link, once the takeover merges.

Feature-lane steps 8 and 9 (e2e, doc-review) apply to a PR in this lane exactly as they
apply to a feature.

### The merge gate

The run merges **only when every line holds**; otherwise it ends at a ready PR and a
human merges.

- The request explicitly asks for the merge ("merge it", "get it merged").
- The council verdict on `REVIEWED_SHA` is GREEN, and the PR head is still `REVIEWED_SHA`.
- Every required check has passed — none pending, none failing — and SonarCloud is green,
  or skipped only on a fork PR that R6 admits.
- The Iron Law holds: the e2e run happened, or its external blocker is named in the PR.
- The PR targets `develop` and is not a release PR (release PRs follow
  [release](../release/SKILL.md) and are never squashed).

Then: mark the PR ready if it is a draft, run
`gh pr merge <N> --squash --match-head-commit <REVIEWED_SHA>` (never `--admin`), and pull
`develop`. A merge that fails on the SHA pin means the PR moved: review again, do not retry.

## Phase 3 — Hand off

Report, from the run log: the input and its verdict, every phase with its artifact or its
recorded skip reason, what was verified by a run and what is blocked (and by what), the
PR link, and the next phase named by the
[Pipeline Continuation Mandate](../../AGENTS.md#pipeline-continuation-mandate). Leave the
worktree clean: no untracked scratch files outside `.local/`.

## Common mistakes

| Mistake | Correction |
|---|---|
| Writing code before the verdict | Phase 1 is a gate; an invalid issue has no fix |
| Copying a skill's steps into the run | Load the skill and follow it; this file only orders them |
| Treating a skipped phase as done | A skip is a log entry with a reason, not an artifact |
| Calling the run finished at "tests pass" | The run finishes at a PR with its gates and its e2e result, or a named blocker |
| Merging because the request says "get it merged" or "CI is green" | The request is one line of the merge gate; the council verdict, the checks and the SHA pin are the others |
| Asking a contributor to fix a YELLOW or RED finding and waiting | Ownership: take it over (R4), credit them, report back |
| Taking over a PR whose premise failed | R1: a wrong premise is reported, not finished |
| Reading "just go", "it's tiny" or "skip the ceremony" as permission to skip a gate | Urgency changes nothing here: the gate's own "Runs when" column decides |
