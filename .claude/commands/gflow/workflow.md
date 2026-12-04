---
description: >
  Use when handed a gflow-cli issue number, a PR number or a feature request to carry
  from start to finish ("work issue #N", "take PR #N", "add option X"), when resuming
  such a run, or when unsure which /gflow: skill comes next.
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
