"""Regression tests for documentation as a required merge gate."""

from __future__ import annotations

import runpy
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]


def test_ci_runs_markdown_link_check() -> None:
    workflow = (ROOT / ".github/workflows/ci.yml").read_text(encoding="utf-8")

    assert "scripts/ci/check_doc_links.py" in workflow


def test_impeccable_routine_includes_documentation_gate() -> None:
    agents = (ROOT / "AGENTS.md").read_text(encoding="utf-8")

    assert "uv run python scripts/ci/check_doc_links.py" in agents
    assert "Documentation is a first-class deliverable" in agents


def test_agent_guide_documents_production_ready_checklist() -> None:
    guide = (ROOT / "docs/AGENT_GUIDE.md").read_text(encoding="utf-8")

    assert "## Production-ready checklist" in guide
    assert "Memory is updated" in guide


def test_pull_request_template_requires_documentation_review() -> None:
    template = (ROOT / ".github/PULL_REQUEST_TEMPLATE.md").read_text(encoding="utf-8")

    assert "Documentation updated or explicitly marked not applicable" in template
    assert "`uv run python scripts/ci/check_doc_links.py`" in template


# The e2e-evidence rule is stated in three places that must not drift apart:
# the PR template asks for it, AGENTS.md states it for agents, CONTRIBUTING.md
# for humans. A silently deleted line here is how the rule dies — PR #671
# arrived with eight offline test files and zero e2e because nothing asked.
def test_pull_request_template_requires_e2e_evidence() -> None:
    template = (ROOT / ".github/PULL_REQUEST_TEMPLATE.md").read_text(encoding="utf-8")

    assert "**E2E evidence provided**" in template
    assert "`tests/e2e/`" in template


def test_e2e_evidence_rule_is_stated_for_agents_and_contributors() -> None:
    agents = (ROOT / "AGENTS.md").read_text(encoding="utf-8")
    contributing = (ROOT / "CONTRIBUTING.md").read_text(encoding="utf-8")

    # Scoped to Flow surfaces — a docs-only change cannot produce an e2e run.
    assert "required for every behavior change that touches a Flow surface" in agents
    # live-verify is a narrative ledger, not a re-runnable regression; the two
    # are complementary and the docs must keep saying so.
    assert "never runs `pytest -m e2e`" in agents
    assert "**E2E is required, not optional.**" in contributing
    assert "E2E is the evidence layer." in contributing


# `gflow video batch` was removed as a nonfunctional stub (production-readiness
# hardening, task A1). These are the operator-facing docs that must not tell
# a user to run a command that no longer exists. Historical text (CHANGELOG
# entries for past releases, docs/LIVE_VERIFICATION_*.md, docs/superpowers/
# specs and plans) is deliberately excluded — it records what happened, not
# what to do today.
CURRENT_OPERATOR_DOCS: tuple[str, ...] = (
    "README.md",
    "AGENTS.md",
    # llms.txt is ingested verbatim by LLMs, which makes a stale claim in it more
    # costly than in any prose doc — yet it sat outside this gate for 22 releases
    # while still advertising `gflow video batch` as "queued for Phase B". Found
    # by the v0.63.0 doc-review council; the one file the gate most needed.
    "llms.txt",
    "docs/USAGE.md",
    "docs/USER_GUIDE.md",
    "docs/CONFIGURATION.md",
    ".env.template",
    "skills/gflow-cli/SKILL.md",
    "KNOWN_ISSUES.md",
    "docs/INDEX.md",
    "docs/ARCHITECTURE.md",
    "docs/AUTHENTICATION.md",
    "docs/PROJECT_STATUS.md",
    "website/docs/USAGE.md",
    "website/docs/ARCHITECTURE.md",
    "website/docs/AUTHENTICATION.md",
    "website/docs/CONFIGURATION.md",
    "website/docs/KNOWN_ISSUES.md",
    "website/docs/USER_GUIDE.md",
)


def test_current_docs_do_not_instruct_video_batch() -> None:
    for rel_path in CURRENT_OPERATOR_DOCS:
        text = (ROOT / rel_path).read_text(encoding="utf-8")

        assert "gflow video batch" not in text, f"{rel_path} still references gflow video batch"


def test_changelog_unreleased_notes_video_batch_removal() -> None:
    changelog = (ROOT / "CHANGELOG.md").read_text(encoding="utf-8")
    # The video batch removal shipped in v0.41.0; check the release section.
    start = changelog.index("## [0.41.0]")
    end = changelog.index("\n## [", start + 1)
    section = changelog[start:end].lower()

    assert "video batch" in section
    assert "removed" in section


# Production-readiness hardening (task F1, design spec §9), revised for v0.108.0
# (#1371): `GFLOW_CLI_BROWSER_VISIBILITY` defaults to `auto` (headless mint for the
# measured direct shapes, headed for the Flow UI surfaces), and the deprecated
# `GFLOW_CLI_HEADLESS=false` now means `auto`. CONFIGURATION.md is the canonical
# reference doc and must state the default, the alias mapping and the kill switch.
def test_current_docs_describe_auto_default_and_alias() -> None:
    text = (ROOT / "docs/CONFIGURATION.md").read_text(encoding="utf-8")
    section = text.split("### `GFLOW_CLI_BROWSER_VISIBILITY`", 1)[1].split("\n### ", 1)[0]
    assert "**Default:** `auto`" in section
    assert "headless" in section and "headed" in section
    assert "GFLOW_CLI_TRANSPORT=ui_automation" in section
    alias = text.split("### `GFLOW_CLI_HEADLESS`", 1)[1].split("\n### ", 1)[0]
    assert "GFLOW_CLI_HEADLESS=false` is **`auto`**" in alias
    assert "`gflow doctor` flags it" in alias


# 2026-09-07: two sessions worked this repo at once. One held the `denon82`
# lease; the other read `ProfileLockedError` as a stale lock, took a process
# list as better evidence than the lease, and killed eighteen Chrome processes
# — nine of them belonging to the running e2e suite. The lease was correct
# throughout. `tests/scripts/test_spike_profile_lease.py` pins the code half
# (no dev script launches Chrome outside a lease); nothing pins the half that
# would actually have prevented it, which is an instruction to an operator.
# A rule that lives only in a postmortem is a rule the next session never sees.
def test_spike_skill_forbids_killing_browsers_on_an_unheld_profile() -> None:
    text = (ROOT / "skills/spike/SKILL.md").read_text(encoding="utf-8")
    assert "Never kill Chrome processes to clear the way." in text
    assert "`ProfileLockedError` is the lease working, not a stale lock." in text
    # The alternatives must stay named: a prohibition with no cheap next step
    # is the kind an operator under pressure talks itself out of.
    assert "wait, or spike on a different profile" in text


# PR #982 (2026-10-15): the council posted three must-fix items about what a live
# profile would do — a false success on `/about`, a traceback on a held profile, a
# doc sentence "disproved" by someone else's run — all inferred from reading code.
# The spike skill already says a guess is not a finding; the council never loaded it.
def test_council_review_routes_live_behaviour_findings_through_spike() -> None:
    council = (ROOT / "skills/pr-council-review/SKILL.md").read_text(encoding="utf-8")
    spike = (ROOT / "skills/spike/SKILL.md").read_text(encoding="utf-8")

    assert "### Spike gate" in council
    assert "[`spike`](../spike/SKILL.md)" in council
    # The two honest outcomes; there is no third one called "likely".
    assert "**CONFIRMED**" in council
    assert "**PLAUSIBLE — unmeasured**" in council
    # Agents must tag how they know, so the synthesizer can find the guesses.
    assert "`evidence: read | ran | spiked`" in council
    # The cap must live in the consensus rule itself; prose after the tally is too late.
    consensus = council.split("3. **Consensus rule:**", 1)[1].split("4. **Deduplicate", 1)[0]
    assert "PLAUSIBLE — unmeasured live-behaviour findings" in consensus
    # And the spike skill must name the council as a consumer.
    assert "[`pr-council-review`](../pr-council-review/SKILL.md)" in spike


def test_link_check_follows_links_to_the_documentation_site(tmp_path: Path) -> None:
    check_file = runpy.run_path(str(ROOT / "scripts/ci/check_doc_links.py"))["check_file"]
    (tmp_path / "website/docs").mkdir(parents=True)
    (tmp_path / "website/docs/USAGE.md").write_text("", encoding="utf-8")
    site = "https://ffroliva.github.io/gflow-cli/docs/"
    page = tmp_path / "README.md"
    page.write_text(
        f"[a]({site}USAGE/#x) [b]({site}) [c]({site}GONE/) [d]({site}USAGE?utm=1)\n",
        encoding="utf-8",
    )

    assert [target for _, target, _ in check_file(page, tmp_path)] == [f"{site}GONE/"]
