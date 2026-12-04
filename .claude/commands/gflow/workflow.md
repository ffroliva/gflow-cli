---
description: >
  Single entry point for gflow-cli development. Given an issue number, a PR number or a
  feature request, gathers context, decides whether the problem is valid, picks the lane
  (bug, feature, pull request) and drives spike → predict → scenario → plan → execute →
  check → review → e2e → doc-review in order, spec first and test first, ending at a PR
  a human merges.
---

# `/gflow:workflow <issue # | PR # | request>`

**Read `skills/workflow/SKILL.md` and follow its protocol now**, passing `$ARGUMENTS` as
the issue number, PR number or feature request to drive.

> Do **not** call `Skill(skill="workflow")` — the repo's `skills/*/SKILL.md` files are
> plain Markdown, not Skill-tool-invocable (only `.claude/commands/gflow/*` are). Read the
> file directly instead.

The skill routes; each phase is owned by the skill it names. It keeps a resumable run log
at `.local/workflow/<ref>.md`, so invoking it again with the same argument continues the
run instead of restarting it.
