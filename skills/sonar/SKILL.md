---
name: sonar
version: "1.0"
description: >
  Check the SonarCloud quality gate for a PR (or the current branch) and drive it to zero. Reports GREEN, or the exact PR-scoped new issues/hotspots/coverage gaps to fix.
---

# `/gflow:sonar [PR#]` — SonarCloud quality gate

The reusable Sonar primitive. `/gflow:check` is **local** and cannot see Sonar (it
is server-side, post-push); `/gflow:pr-council-review` is an LLM diff review, not the
gate verdict. This command answers one question: **is the SonarCloud gate green
(zero new issues) for this PR, and if not, exactly what must be fixed?**

`$ARGUMENTS` is the PR number. If empty, resolve it from the current branch
(`gh pr view --json number -q .number`). **`main` or `develop`** means the branch gate:
swap `&pullRequest=<N>` for `&branch=<name>` in every call below, and look for the CI run
with `gh run list --branch <name> --workflow ci.yml --commit <sha> --limit 1` (the commit
you are checking, not just the latest run). A branch can go red with
no code change: if the last analysis has a `QUALITY_PROFILE` event
(`GET /api/project_analyses/search?project=ffroliva_gflow-cli&branch=<name>`), SonarSource
changed the rules, and the new issues sit on unchanged code. Mark an issue false positive
only when the code is provably valid (2026-11-11: 55 x S6663 on `sqlite3.Row["col"]`), via
`POST /api/issues/bulk_change` with `do_transition=falsepositive` and the reason in `comment`.
The transition does not repaint the red check, so re-run the Sonar job afterwards
(`gh run rerun <run-id> --job <job-id>`) and read step 1 again.

Project: key `ffroliva_gflow-cli`, org `ffroliva-github` (see `sonar-project.properties`).
Quality gate: custom `Pristine (AAA, 90% coverage)` (gate ID `168256`) — **90% hard floor**
on both `new_coverage` and overall `coverage` (**target 95%**), AAA ratings (new and
overall), duplicated lines ≤ 3%, and 100% new security hotspots reviewed.
The CI scan sets `sonar.qualitygate.wait=true`, so a `SonarCloud scan` step that actually
concluded `success` confirms the gate passed — **not** a green `SonarCloud analysis` job
alone (when SonarCloud is unreachable, CI skips `SonarCloud scan` and the job still passes
with a warning), and **not** zero new PR issues (`new_maintainability_rating` stays `A`
with open findings, e.g. PR #2343 `7f44e56bf` `S3776`; fixed in #2348). Check GitHub FIRST,
then step 2 on PRs.

## Steps

**1. Check the GitHub check first (never trust the gate API while it's pending).**

```bash
gh pr checks <N> --json name,state,bucket,link | \
  jq -r '.[] | select(.name=="SonarCloud analysis") | "\(.bucket) \(.state) \(.link)"'
```

For a branch there is no PR check: read the job of the run found above instead,
`gh run view <run-id> --json jobs -q '.jobs[] | select(.name=="SonarCloud analysis")'`.

- `pass` → verify the run's `headSha` matches the reviewed SHA and `SonarCloud scan` concluded
  `success`: `gh run view <run-id> --json headSha,jobs -q '{sha: .headSha, scan: (.jobs[] | select(.name=="SonarCloud analysis") | .steps[] | select(.name=="SonarCloud scan") | .conclusion)}'`
  (PR run id is in `link`). `skipped`, cancelled, missing, or mismatched-SHA results **fail closed**
  (not GREEN). For a PR, **continue to step 2 even on `pass`**. For `develop` or `main`, an
  actual green CI run with `SonarCloud scan` `success` for the checked SHA is GREEN — the
  zero unresolved issues/hotspots rule applies to PRs only, not as a new branch-wide blocker;
  report any existing branch debt separately.
- `pending` → the SonarCloud job (~50s) runs *after* the ~3.5min test matrix; wait
  (`gh pr checks <N> --watch`; for a branch, `gh run watch <run-id>`) before reading the API, or the API returns the
  previous commit's verdict.
- `fail` → continue to step 2 to enumerate the exact failing conditions.

**2. Verify the SonarCloud API verdict (PR-scoped — run on both `pass` and `fail`).**

New-code issues live on the PR branch, NOT `main`. **Scope every call with
`&pullRequest=<N>`** or the API reports 0 and you chase phantoms. Read-only GETs on this
public project need no token; mutations in step 3 use `SONAR_TOKEN` from `.env.local`
inside a sandbox so it never lands in chat (`ctx_execute` if `curl` is blocked).

```bash
# PR commit SHA (must match reviewed SHA):
GET /api/project_pull_requests/list?project=ffroliva_gflow-cli
# Which gate conditions are ERROR:
GET /api/qualitygates/project_status?projectKey=ffroliva_gflow-cli&pullRequest=<N>
# Actual coverage against the 90% floor and 95% target (swap &branch=<name> on branches):
GET /api/measures/component?component=ffroliva_gflow-cli&pullRequest=<N>&metricKeys=new_coverage,coverage
# New issues (bugs/smells) with file:line + rule + creationDate:
GET /api/issues/search?componentKeys=ffroliva_gflow-cli&pullRequest=<N>&resolved=false
# Unreviewed security hotspots:
GET /api/hotspots/search?projectKey=ffroliva_gflow-cli&pullRequest=<N>&status=TO_REVIEW
```

**PR GREEN requires all five:** scan `success` for the reviewed SHA, `project_pull_requests/list`
`commit.sha` matching it, gate `status == "OK"`, unresolved `issues/search` `total == 0`, and
`hotspots/search` `TO_REVIEW` `paging.total == 0` (even if the gate passed). Fail closed on
unavailable, errored, or stale results. On `develop` or `main`, this zero-issues/hotspots rule
does not add a branch-wide blocker to a green branch CI run with `SonarCloud scan` `success`
for the checked SHA; swap `&pullRequest=<N>` for `&branch=<name>` to diagnose a failed branch
gate or report existing branch debt separately.

**3. Fix by condition — no gaming.**

- **`new_coverage < 90%` or `coverage < 90%`** (hard floor; **target 95%**) →
  - Below 90% fails the quality gate: add **real** unit tests for the uncovered lines
    (usually a new orchestration/`_run_*`/helper). There is NO mark-safe shortcut and
    NEVER widen `sonar.coverage.exclusions` to dodge it.
  - Between 90.0% and 94.9% clears the hard gate, but is below the **95% target**: report
    the gap explicitly in the verdict and close uncovered testable branches where
    practical without fake tests or exclusion widening.
- **`new_code_smells` / `new_maintainability_rating` (e.g. S1192 duplicated literal,
  S3776 cognitive complexity)** → fix at source. For a duplicated literal your diff
  merely *touched*, collapse it to one module-scope alias so it falls under the
  threshold (pyright/tests prove it's safe). For S7497, re-raise swallowed
  `asyncio.CancelledError`.
- **`new_security_hotspots_reviewed < 100%`** → only for a **genuine** false positive:
  `POST /api/hotspots/change_status` form body
  `hotspot=<key>&status=REVIEWED&resolution=SAFE&comment=<justification>` (204 = ok),
  then **re-run the SonarCloud job** so it reposts the GitHub status
  (`gh run rerun <run-id> --job <sonar-job-id>` — the coverage artifact is reused).
  Never mark a real hotspot SAFE.

**4. Push fixes, then re-verify** — on PRs, steps 1–2 (reviewed-SHA scan `success`, matching
`commit.sha`, gate `OK`, 0 unresolved PR issues, 0 unreviewed PR hotspots); on branches,
step 1 (actual green CI and `SonarCloud scan` `success` for the checked SHA).

## Output

- Verdict: **GREEN** — on PRs: reviewed-SHA scan `success`, matching `commit.sha`, gate `OK`,
  0 unresolved PR issues, 0 unreviewed PR hotspots; on branches (`develop`/`main`): actual
  green CI and `SonarCloud scan` `success` for the checked SHA (report any existing branch
  debt separately, with no new branch-wide blocker) — or **RED** / fail-closed with exact
  conditions and fix list (`file:line · rule · what to do`).
- Measured `new_coverage` and overall `coverage` vs **90% hard floor** and **95% target** (note
  90.0%–94.9% gaps; docs-only PRs omit `new_coverage` — report no numeric new coverage, not 0%).
- After any fix: re-confirm via steps 1–2 on PRs (or step 1 on branches) — a green job alone
  can hide a skipped scan and does not establish PR GREEN.

## Pipeline Continuation (Next Step Handoff)

Upon completing SonarCloud Quality Gate:
1. **Gate 🟢 GREEN:**
   - **PR:** Proactively announce: **"SonarCloud PR gate passed (0 unresolved issues, 0 unreviewed hotspots). Next step: merge PR."**
   - **Branch (`develop`/`main`):** Proactively announce: **"SonarCloud branch gate passed (`SonarCloud scan` succeeded for the checked SHA). Next step: Phase 10 Release Pipeline (`/gflow:release`)."** Report any existing branch debt separately rather than claiming zero unresolved issues.
2. **Gate 🔴 RED:** Fix identified code smells/coverage gaps, push, and re-run `/gflow:sonar <PR#>`.

## See also

- `docs/GITHUB.md` § SonarCloud Quality Gate — full policy + coverage-exclusion rationale.
- `/gflow:check` — the local pre-commit gates (coverage floor pre-empts `new_coverage`).
- Memory: [[sonarcloud-pr-issues-scope-s7497]], [[sonarcloud-new-code-gotchas]],
  [[sonarcloud-hotspot-review-workflow]], [[sonarcloud-setup]].
