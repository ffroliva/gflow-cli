---
name: sonar
version: "1.0"
description: >
  Verify the SonarCloud scan for a PR or branch. Report the gate result and any PR findings that need a fix.
---

# `/gflow:sonar [PR#]` — SonarCloud quality gate

For a PR, check both the scan and the unresolved findings. A custom quality gate can pass
with open issues. For example, #2343 passed with an open S3776 issue. #2348 fixed it.

Use the PR number in `$ARGUMENTS` or look it up with `gh pr view --json number -q .number`.
For `main` or `develop`, find the exact run with
`gh run list --branch <name> --workflow ci.yml --commit <sha> --limit 1`. Match the branch
name and `commit.sha` in `GET /api/project_branches/list?project=ffroliva_gflow-cli` before
reporting branch metrics. Use `&branch=<name>` on the four diagnostic endpoints in step 2.

SonarCloud classifies `develop` as `SHORT` and `main` as `LONG`. Only a long-lived branch
supports `GET /api/project_analyses/search?project=ffroliva_gflow-cli&branch=<name>`.
A `QUALITY_PROFILE` event there can explain new issues in unchanged code. Mark an issue
as a false positive only with evidence that the code is valid, as for the 55 S6663 findings
on `sqlite3.Row["col"]` on 2026-11-11. Use `POST /api/issues/bulk_change` with
`do_transition=falsepositive` and the reason in `comment`. After the transition, rerun the job
with `gh run rerun <run-id> --job <job-id>` and repeat step 1.

Project: key `ffroliva_gflow-cli`, org `ffroliva-github` (see `sonar-project.properties`).
Quality gate: custom `Pristine (AAA, 90% coverage)` (gate ID `168256`) — **90% hard floor**
on both `new_coverage` and overall `coverage` (**target 95%**), AAA ratings (new and
overall), duplicated lines ≤ 3%, and 100% new security hotspots reviewed.
With `sonar.qualitygate.wait=true`, a `SonarCloud scan` step that concluded `success`
confirms the gate passed. When the service is unavailable, CI skips `SonarCloud scan`
and the job still passes with a warning.

## Steps

**1. Verify the GitHub run and scan.**

```bash
gh pr checks <N> --json name,state,bucket,link | \
  jq -r '.[] | select(.name=="SonarCloud analysis") | "\(.bucket) \(.state) \(.link)"'
```

Use the run ID in the job link or the branch run found above.

```bash
gh run view <run-id> --json headSha,jobs -q '{sha: .headSha, scan: (.jobs[] | select(.name=="SonarCloud analysis") | .steps[] | select(.name=="SonarCloud scan") | .conclusion)}'
```

- On `pending`, wait with `gh run watch <run-id>`. The dashboard may still show an older commit.
- On `pass`, check that `headSha` matches the reviewed SHA and `SonarCloud scan` concluded
  `success`. Fail closed on a skipped, missing or cancelled scan or a mismatched SHA.
- For a PR, **continue to step 2 even on `pass`**. On a branch, verify the CI run succeeded and
  report any existing branch debt separately. The zero unresolved issues/hotspots rule applies to PRs only.
- On `fail`, read the scanner log and use step 2 to identify failed conditions for the same revision.

**2. Check the PR analysis.**

For a PR, run on both `pass` and `fail`. Match its number in `project_pull_requests/list` first.
The remaining four endpoints return results for the requested project or revision. Scope every call
with `&pullRequest=<N>` for PRs. Public reads require no token. For mutations in step 3, use
`SONAR_TOKEN` from `.env.local` inside a sandbox so it stays out of chat.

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
for the checked SHA. Swap `&pullRequest=<N>` for `&branch=<name>` to diagnose a failed branch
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

**4. Push fixes and repeat the checks on the new commit.** Verify the scan on both branches
and PRs. Recheck all five conditions on a PR.

## Output

Report the revision, run URL, scan result, gate status and any failing conditions.
Give the path, line, rule and proposed fix for each issue. Compare measured coverage
with the **90% floor** and **95% target**. When SonarCloud omits `new_coverage` on
a documentation change, report no numeric new coverage.

## Pipeline Continuation (Next Step Handoff)

- **PR** Report GREEN only with gate `OK`, matching revisions, a successful scan,
  0 unresolved issues, 0 unreviewed hotspots. Return to the remaining merge gates.
- **Branch (`develop`/`main`)** Report GREEN when CI passed and `SonarCloud scan` succeeded for the checked SHA.
  Report existing branch debt separately before continuing the requested workflow.
- **RED** Address the failure and run `/gflow:sonar` again.

## See also

- `docs/GITHUB.md` § SonarCloud Quality Gate — full policy + coverage-exclusion rationale.
- `/gflow:check` — the local pre-commit gates (coverage floor pre-empts `new_coverage`).
- Memory: [[sonarcloud-pr-issues-scope-s7497]], [[sonarcloud-new-code-gotchas]],
  [[sonarcloud-hotspot-review-workflow]], [[sonarcloud-setup]].
