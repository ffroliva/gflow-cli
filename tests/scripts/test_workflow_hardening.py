"""Workflow-hardening gates (#565).

Offline regression locks for the CI/supply-chain hardening pass:

* every ``actions/checkout`` sets ``persist-credentials: false`` — the default
  leaves the job token in ``.git/config`` for the rest of the job (and inside
  any artifact built from the workspace);
* no ``run:`` block interpolates a ``${{ github.* }}`` context directly — that
  is template injection; the value must arrive through ``env:`` instead;
* the ``zizmor`` static analyser actually runs in CI, pinned;
* the release job does not restore a shared uv cache (cache-poisoning surface
  on the one workflow that publishes artefacts).

These duplicate the ``workflow-audit`` CI job on purpose: the job is the
authority, this is the copy that fails on a developer's machine — and in every
matrix leg — before a push burns a CI cycle.

**Why the duplication is kept** (#568, decided). A council reviewer proposed
cutting the three property tests as redundant with the zizmor rules running on
the same commit — and in CI they largely are: ``workflow-audit`` carries no
``if:`` guard, so it runs on every PR. Two things survive that objection:

* they need **no network**. ``uvx zizmor`` downloads before it audits; these run
  offline in well under a second, so they bite pre-push and in every matrix leg,
  which is where a hardening slip is cheapest to fix.
* every assertion has been **watched failing** against a deliberate revert —
  including the ``.yaml`` enumeration gap below. A guard never seen red is not a
  guard.

``test_ci_runs_the_zizmor_workflow_audit`` and
``test_docs_quote_the_zizmor_pin_that_ci_actually_runs`` were never in scope for
cutting: they check properties zizmor cannot check about itself — that the gate
exists, is pinned, and matches its own documentation.

One correction worth leaving here, because the opposite is easy to assume:
``develop`` has **no required status checks at all** (verified 2026-08-25), so on
the default branch neither this test job nor the zizmor job blocks a merge.
Both are required on ``main``. See #567.
"""

from __future__ import annotations

import re
from pathlib import Path
from typing import Any

import pytest
import yaml

ROOT = Path(__file__).resolve().parents[2]
WORKFLOWS = ROOT / ".github" / "workflows"

# uvx has no Dependabot ecosystem, so the zizmor bump is manual. ci.yml is the
# authority — it is where the gate actually runs — so the pin is DERIVED from it
# rather than restated here. A constant would be one more copy to keep in step,
# which is the failure this guards against (#568).
_ZIZMOR_PIN_RE = re.compile(r"\bzizmor==\d+\.\d+\.\d+\b")


def _workflow_paths(directory: Path = WORKFLOWS) -> list[Path]:
    """Every file GitHub would treat as a workflow — ``.yml`` **and** ``.yaml``.

    ``*.y*ml`` rather than one glob per extension: a workflow this enumeration
    misses is invisible to every assertion below, so it would escape the
    persist-credentials and template-injection guards entirely. Over-inclusion
    (a contrived ``x.yZZml``) is the safe direction; under-inclusion is not.
    """
    paths = sorted(directory.glob("*.y*ml"))
    assert paths, f"no workflows found under {directory}"
    return paths


def _load(path: Path) -> dict[str, Any]:
    return yaml.safe_load(path.read_text(encoding="utf-8"))


def _steps(doc: dict[str, Any]) -> list[dict[str, Any]]:
    return [
        step
        for job in (doc.get("jobs") or {}).values()
        for step in (job.get("steps") or [])
        if isinstance(step, dict)
    ]


def _workflow_audit_commands() -> str:
    """The shell commands ci.yml's ``workflow-audit`` job runs, joined."""
    ci = _load(WORKFLOWS / "ci.yml")
    audit = (ci.get("jobs") or {}).get("workflow-audit")
    assert audit is not None, "ci.yml: no 'workflow-audit' job"
    return " ".join(
        str(step.get("run", "")) for step in audit.get("steps") or [] if isinstance(step, dict)
    )


def _zizmor_pin_from_ci() -> str:
    """The exact ``zizmor==X.Y.Z`` spec ci.yml runs — the single source of truth."""
    match = _ZIZMOR_PIN_RE.search(_workflow_audit_commands())
    assert match is not None, (
        "ci.yml: workflow-audit must run zizmor pinned to an exact version "
        "(no 'zizmor==X.Y.Z' found) — an unpinned analyser silently changes "
        "what the gate enforces between runs"
    )
    return match.group(0)


@pytest.mark.parametrize("path", _workflow_paths(), ids=lambda p: p.name)
def test_every_checkout_disables_credential_persistence(path: Path) -> None:
    for step in _steps(_load(path)):
        if not str(step.get("uses", "")).startswith("actions/checkout@"):
            continue
        with_block = step.get("with") or {}
        assert with_block.get("persist-credentials") is False, (
            f"{path.name}: actions/checkout must set 'persist-credentials: false' "
            "(the default persists the job token in .git/config)"
        )


@pytest.mark.parametrize("path", _workflow_paths(), ids=lambda p: p.name)
def test_no_run_block_interpolates_a_github_context(path: Path) -> None:
    """Ban EVERY ``github.*`` context in a ``run:`` block — deliberately blanket.

    This is broader than zizmor's ``template-injection``, which is
    context-aware: a benign ``${{ github.run_id }}`` passes zizmor and fails
    here. That is the intended trade (#568). Narrowing to the
    attacker-controllable set was considered and rejected — that set is long and
    keeps moving (``event.*``, ``head_ref``, ``base_ref``, ``actor``,
    ``triggering_actor``, ``event.issue.title``, ...), and an allowlist that is
    wrong about one entry is a hole, whereas a blanket ban is at worst
    inconvenient. "Always go through ``env:``" is one rule a contributor can
    hold in their head, every workflow already complies, and the escape hatch is
    a single ``env:`` line.
    """
    pattern = re.compile(r"\$\{\{\s*github\.")
    for step in _steps(_load(path)):
        run = step.get("run")
        if not isinstance(run, str):
            continue
        assert not pattern.search(run), (
            f"{path.name}: run block interpolates a ${{{{ github.* }}}} context — "
            "pass it through 'env:' and reference the shell variable instead "
            "(template injection)"
        )


def test_workflow_enumeration_covers_the_yaml_extension(tmp_path: Path) -> None:
    """GitHub honours ``.yaml`` too, so the guard must (#568).

    Not hypothetical bookkeeping: a ``.yaml`` workflow the enumeration skips is
    checked by nothing in this module — it could persist credentials or
    interpolate an attacker-controlled context and every test here would still
    be green. Every workflow is ``.yml`` today, which is exactly why this needs
    a test rather than a habit.
    """
    (tmp_path / "a.yml").write_text("on: push\n", encoding="utf-8")
    (tmp_path / "b.yaml").write_text("on: push\n", encoding="utf-8")
    (tmp_path / "notes.md").write_text("not a workflow\n", encoding="utf-8")

    assert [p.name for p in _workflow_paths(tmp_path)] == ["a.yml", "b.yaml"]


def test_an_unpinned_zizmor_command_is_not_mistaken_for_a_pin() -> None:
    """The pin detector must reject a bare ``uvx zizmor``.

    A regex matching anything containing "zizmor" would let
    ``test_ci_runs_the_zizmor_workflow_audit`` pass on an unpinned gate — a
    guard that cannot fail.
    """
    assert _ZIZMOR_PIN_RE.search("uvx zizmor --offline .github/workflows/") is None
    assert _ZIZMOR_PIN_RE.search("uvx zizmor==1.29.0 --offline .github/workflows/") is not None


def test_ci_runs_the_zizmor_workflow_audit() -> None:
    commands = _workflow_audit_commands()
    assert _ZIZMOR_PIN_RE.search(commands), (
        "ci.yml: workflow-audit must run zizmor pinned to an exact version — "
        "an unpinned analyser silently changes what the gate enforces"
    )
    assert ".github/workflows" in commands, "ci.yml: workflow-audit must audit .github/workflows"


def test_docs_quote_the_zizmor_pin_that_ci_actually_runs() -> None:
    """``docs/GITHUB.md`` tells contributors to reproduce the gate locally, and
    claims the gate and the test "cannot drift apart silently" (#568).

    Nothing enforced that for the doc's own copy of the command. A bump to
    ci.yml would leave the doc quoting the previous analyser, so anyone
    following the documented command reproduces a *different* result from CI —
    while reading a sentence promising they cannot.
    """
    pin = _zizmor_pin_from_ci()
    doc = (ROOT / "docs" / "GITHUB.md").read_text(encoding="utf-8")
    assert pin in doc, f"docs/GITHUB.md must quote the pin ci.yml runs ({pin}) — bump both together"


def test_release_does_not_restore_a_shared_uv_cache() -> None:
    for step in _steps(_load(WORKFLOWS / "release.yml")):
        if str(step.get("uses", "")).startswith("astral-sh/setup-uv@"):
            with_block = step.get("with") or {}
            assert with_block.get("enable-cache") is False, (
                "release.yml: setup-uv must set 'enable-cache: false' — the publishing "
                "workflow must not restore a cache another workflow can write"
            )


# --- The MCP Registry publish wiring (#841) -------------------------------------
#
# These lock the shape of a bug that ran for every release that shipped with the
# automation and was caught by nobody: mcp-registry.yml triggered on
# `release: published`, release.yml created the Release with the default
# GITHUB_TOKEN, and GitHub starts no workflow runs from GITHUB_TOKEN-created
# events. Zero runs, ever, every check green throughout.
#
# The fix is to CALL the workflow from release.yml rather than trigger it. Each
# assertion below was verified to fail against the pre-fix file — the module's
# charter is that a guard never seen red is not a guard.

_REGISTRY_WORKFLOW = "mcp-registry.yml"


def _registry_doc() -> dict[str, Any]:
    return _load(WORKFLOWS / _REGISTRY_WORKFLOW)


def _triggers(doc: dict[str, Any]) -> dict[str, Any]:
    """A workflow's ``on:`` block. PyYAML parses bare ``on:`` as the boolean True."""
    return doc.get(True) if True in doc else doc.get("on")


def test_the_registry_publish_is_called_by_the_release_workflow() -> None:
    """release.yml must CALL the registry publish, after the PyPI upload.

    Triggering it by event is what failed for a year. ``needs:`` is also the only
    thing enforcing the ordering mcp-publisher requires: it reads the ``mcp-name:``
    token from the PUBLISHED PyPI README, so the wheel has to be up first.
    """
    jobs = _load(WORKFLOWS / "release.yml").get("jobs") or {}
    callers = {
        name: job
        for name, job in jobs.items()
        if str(job.get("uses", "")).endswith(_REGISTRY_WORKFLOW)
    }
    assert callers, (
        "release.yml does not call mcp-registry.yml. An event trigger cannot replace "
        "this: a Release created with the default GITHUB_TOKEN starts no workflow runs, "
        "which is why the registry publish never fired once (#841)"
    )
    for name, job in callers.items():
        needs = job.get("needs")
        needs = [needs] if isinstance(needs, str) else list(needs or [])
        assert "build-and-publish" in needs, (
            f"release.yml: job {name!r} calls the registry publish without "
            "`needs: build-and-publish`, so it can run before the wheel is on PyPI — "
            "mcp-publisher reads its ownership token from the published PyPI README"
        )


def test_the_registry_publish_is_not_wired_to_the_dead_release_trigger() -> None:
    """``on: release:`` here is the bug, not a belt-and-braces extra.

    Restoring it would double-publish on every release (once via the call, once via
    the event) the moment anyone made the Release with a user token.
    """
    triggers = _triggers(_registry_doc()) or {}
    assert "release" not in triggers, (
        "mcp-registry.yml declares an `on: release:` trigger. It never fired under the "
        "default GITHUB_TOKEN (#841), and if it ever did it would double-publish "
        "alongside the call from release.yml"
    )


def test_the_registry_publish_takes_a_required_version_on_every_trigger() -> None:
    """A run publishes whatever ``server.json`` the REF carries.

    Dispatching ``develop`` before the release back-merge landed republished the
    PREVIOUS version to the registry, green, on v0.76.0.
    """
    triggers = _triggers(_registry_doc()) or {}
    assert set(triggers) == {"workflow_call", "workflow_dispatch"}, (
        f"mcp-registry.yml triggers are {sorted(triggers)} — expected exactly "
        "workflow_call (the release path) and workflow_dispatch (manual re-run)"
    )
    for trigger, spec in triggers.items():
        version = ((spec or {}).get("inputs") or {}).get("version")
        assert version is not None, (
            f"mcp-registry.yml: {trigger} declares no `version` input — the run would "
            "publish whatever server.json the ref happens to carry (#841)"
        )
        assert version.get("required") is True, (
            f"mcp-registry.yml: {trigger}'s `version` input must be required; an "
            "optional one is an empty string on every hand-run dispatch (#841)"
        )


def test_the_release_skips_the_registry_for_a_prerelease() -> None:
    """An ``rc`` must never become the registry's ACTIVE listing.

    That listing is what PulseMCP and GitHub's MCP gallery ingest. The repo has
    shipped ten prerelease tags (v0.2.0a1 ... v0.6.0a6), and release.yml fires on
    every one of them.
    """
    jobs = _load(WORKFLOWS / "release.yml").get("jobs") or {}
    callers = [
        job for job in jobs.values() if str(job.get("uses", "")).endswith(_REGISTRY_WORKFLOW)
    ]
    assert callers, "release.yml does not call mcp-registry.yml"
    for job in callers:
        assert "prerelease" in str(job.get("if", "")), (
            "release.yml calls the registry publish with no prerelease guard, so a "
            "v1.2.3rc1 would be published as the registry's active listing"
        )


def test_the_prerelease_classification_has_exactly_one_definition() -> None:
    """The GitHub Release flag and the registry gate must not drift apart.

    As two copies of the same four-clause expression they eventually would, and the
    two consumers disagreeing is silent: a prerelease marked correctly on the Release
    but published to the registry anyway.
    """
    doc = _load(WORKFLOWS / "release.yml")
    build = (doc.get("jobs") or {})["build-and-publish"]
    assert "prerelease" in (build.get("outputs") or {}), (
        "release.yml: build-and-publish exposes no `prerelease` output, so the registry "
        "gate cannot share the classification the Release flag uses"
    )
    inline = [
        step
        for step in build.get("steps") or []
        if "contains(github.ref_name" in str(step.get("with", {}).get("prerelease", ""))
    ]
    assert not inline, (
        "release.yml: the prerelease expression is inlined on a step as well as being a "
        "job output — one definition, or the two copies will drift"
    )


def _coverage_floor_from_ci() -> int:
    """The integer ``--fail-under=N`` floor ``ci.yml`` enforces on combined coverage."""
    ci = _load(WORKFLOWS / "ci.yml")
    test_313 = (ci.get("jobs") or {}).get("test-313")
    assert test_313 is not None, "ci.yml: no 'test-313' job"
    commands = " ".join(
        str(step.get("run", ""))
        for step in (test_313.get("steps") or [])
        if isinstance(step, dict) and "coverage report" in str(step.get("run", ""))
    )
    match = re.search(r"--fail-under=(\d+)\b", commands)
    assert match is not None, (
        "ci.yml: test-313 'coverage report' step must enforce a --fail-under=N floor"
    )
    return int(match.group(1))


def test_ci_enforces_the_90_percent_coverage_floor() -> None:
    """CI's combined coverage step must hard-fail below 90%."""
    assert _coverage_floor_from_ci() >= 90


def test_skills_and_docs_match_ci_coverage_floor_and_target() -> None:
    """Skills and canonical docs must stay in lockstep with CI's coverage floor and 95% target."""
    floor = _coverage_floor_from_ci()

    sonar_skill = (ROOT / "skills" / "sonar" / "SKILL.md").read_text(encoding="utf-8")
    assert f"new_coverage < {floor}%" in sonar_skill
    assert "95%" in sonar_skill
    assert "new_coverage < 80%" not in sonar_skill

    check_skill = (ROOT / "skills" / "check" / "SKILL.md").read_text(encoding="utf-8")
    assert f"--cov-fail-under={floor}" in check_skill
    assert "95%" in check_skill

    plan_skill = (ROOT / "skills" / "plan" / "SKILL.md").read_text(encoding="utf-8")
    assert f"≥ {floor}% coverage" in plan_skill
    assert "95%" in plan_skill

    workflow_skill = (ROOT / "skills" / "workflow" / "SKILL.md").read_text(encoding="utf-8")
    assert f"{floor}%" in workflow_skill
    assert "95%" in workflow_skill

    floor_re = re.compile(rf"\b{floor}\s*%")
    target_re = re.compile(r"\b95\s*%")
    for rel in (
        "AGENTS.md",
        "CONTRIBUTING.md",
        "docs/GITHUB.md",
        "docs/DEVELOPMENT.md",
        "docs/AGENT_GUIDE.md",
    ):
        text = (ROOT / rel).read_text(encoding="utf-8")
        assert floor_re.search(text), f"{rel} must document the {floor}% coverage floor"
        assert target_re.search(text), f"{rel} must document the 95% coverage target"

    stale_80_re = re.compile(r"\b80\s*%")
    for rel in (
        "skills/sonar/SKILL.md",
        "skills/check/SKILL.md",
        "skills/plan/SKILL.md",
        "AGENTS.md",
        "docs/GITHUB.md",
        "docs/DEVELOPMENT.md",
        "docs/AGENT_GUIDE.md",
    ):
        text = (ROOT / rel).read_text(encoding="utf-8")
        assert not stale_80_re.search(text), f"{rel} still states a stale 80% coverage floor"


# --- /gflow:workflow routing and isolation ----------------------------------
# Structural locks for the workflow skill and the skills and docs it cites. The
# markdown is hard-wrapped, so prose asserts run on whitespace-normalised text.

_WORKFLOW = "skills/workflow/SKILL.md"
_COUNCIL = "skills/pr-council-review/SKILL.md"


def _text(rel: str) -> str:
    return (ROOT / rel).read_text(encoding="utf-8")


def _flat(text: str) -> str:
    return " ".join(text.split())


def _section(text: str, heading: str) -> str:
    """The body under ``heading`` up to the next heading of the same or higher level."""
    level = len(heading) - len(heading.lstrip("#"))
    start = text.index(heading + "\n")
    stop = re.compile(rf"^#{{1,{level}}} ", flags=re.MULTILINE)
    match = stop.search(text, start + len(heading) + 1)
    return text[start : match.start() if match else len(text)]


def _route_table() -> dict[str, tuple[int, list[str]]]:
    """Route id -> (row position, [who, council, route]) from the PR lane's table."""
    lane = _section(_text(_WORKFLOW), "### Pull request lane")
    rows = re.findall(r"^\| (R\d+[a-z]?) \| (.+) \|$", lane, flags=re.MULTILINE)
    return {rid: (i, [c.strip() for c in rest.split(" | ")]) for i, (rid, rest) in enumerate(rows)}


def test_route_rows_keep_their_order() -> None:
    table = _route_table()
    order = sorted(table, key=lambda rid: table[rid][0])
    assert order == ["R1", "R2", "R2a", "R3", "R4", "R5", "R6", "R7"]


def test_parked_draft_excludes_a_draft_blocked_only_on_its_e2e_run() -> None:
    who, council, route = _route_table()["R2a"][1]
    assert "external blocker" in who and "remaining fix" in who
    assert "e2e" in who and "not parked" in who and "R7" in who
    assert council == "not run"
    assert "PAUSED" in route and "predict" in route


def test_fork_routes_report_back_unless_a_takeover_is_needed() -> None:
    table = _route_table()
    _, r4_council, r4 = table["R4"][1]
    assert r4_council == "YELLOW or RED"
    assert r4.index("Report back and wait") < r4.index("Take over and report back")
    assert "7 days" in r4 and "nothing is re-posted" in r4
    _, r5_council, _ = table["R5"][1]
    # Every input is observable: R5 names its paths, never "another sensitive path".
    for path in ("`src/`", "`.github/`", "`pyproject.toml`", "`uv.lock`"):
        assert path in r5_council, path
    assert "another" not in r5_council
    _, r6_council, r6 = table["R6"][1]
    assert "R5's paths" in r6_council
    assert "route it as R4" in r6, "an R6 finding goes to the contributor, not a takeover"
    github = _flat(_text("docs/GITHUB.md"))
    assert "7 days" in github and "`src/`" in github
    rows = _text("docs/GITHUB.md").splitlines()
    recreate = next(line for line in rows if line.startswith("| Forked PR changes anything"))
    assert "`.github/`" in recreate and "`pyproject.toml`" in recreate
    # R4 and the Common mistakes row take over on R5's paths, not on `src/` alone.
    assert "R5's paths" in r4
    workflow = _text("skills/workflow/SKILL.md").splitlines()
    mistake = next(line for line in workflow if line.startswith("| Taking over every YELLOW"))
    assert "R5's paths" in mistake


def test_fork_gate_snippet_and_e2e_exemption_do_not_contradict_their_rules() -> None:
    council = _text("skills/pr-council-review/SKILL.md")
    snippet = council.split("```bash", 1)[1].split("```", 1)[0]
    assert "GFLOW_CLI_HOME" in snippet and "GFLOW_CLI_OUTPUT_DIR" in snippet
    assert "`tests/`.:" not in council
    agents = _flat(_text("AGENTS.md"))
    assert "exit-code plumbing)" not in agents, "an exit code is command behaviour"


def test_merge_gate_pins_the_sha_and_never_bypasses() -> None:
    gate = _flat(_section(_text(_WORKFLOW), "### The merge gate"))
    assert "--match-head-commit <REVIEWED_SHA>" in gate
    for match in re.finditer(r"--admin", gate):
        assert gate[max(0, match.start() - 8) : match.start()].endswith("never `"), gate
    sonar = [s for s in re.split(r"(?<=\.)\s", gate) if "SonarCloud" in s and "skipped" in s]
    assert sonar and all("fork PR that R6 admits" in s for s in sonar)
    assert "skipped by its Runs-when column" in gate


def test_merge_gate_reads_develops_own_run() -> None:
    """A branch-wide gate can fail on ``develop`` while every PR passes (#2009)."""
    gate = _flat(_section(_text(_WORKFLOW), "### The merge gate"))
    assert "latest CI run on `develop` succeeded, its SonarCloud scan included" in gate
    assert "still pending or not run is not a pass" in gate


def test_a_posted_maintainer_verdict_at_the_head_is_reused() -> None:
    lane = _flat(_section(_text(_WORKFLOW), "### Pull request lane"))
    assert "at its current head SHA" in lane and "do not re-run it" in lane
    assert "`OWNER`" in lane and "never a contributor's or a bot's" in lane


def test_iron_law_is_stated_once_and_cited() -> None:
    agents = _text("AGENTS.md")
    assert "IF YOU TOUCHED A COMMAND, A FEATURE, OR A FLOW SURFACE," in agents
    assert "external service" not in _flat(
        _section(agents, "### The Iron Law — done means verified by a run")
    )
    workflow = _text(_WORKFLOW)
    standing = _flat(_section(workflow, "## Standing rules — every phase, every lane"))
    assert "Iron Law and MCP parity, as [AGENTS.md" in standing
    step8 = next(line for line in workflow.splitlines() if line.startswith("| 8 |"))
    assert "a command, feature or Flow surface whose behaviour changed" in step8


def test_contributor_code_isolation_does_not_overclaim() -> None:
    standing = _flat(_section(_text(_WORKFLOW), "## Standing rules — every phase, every lane"))
    assert "`GFLOW_CLI_HOME` and `GFLOW_CLI_OUTPUT_DIR`" in standing
    assert "no secret" in standing and "`.env`" in standing
    assert "only stops accidental use" in standing and "`conftest.py`" in standing
    assert "no saved profile or credential is in reach" not in standing
    assert "never dropped" not in standing, "the agent-cap rule lives in pr-council-review"


def _d0_step() -> str:
    preflight = _section(_text(_COUNCIL), "## 0 · Pre-flight")
    return preflight[preflight.index("6. **Mechanical CI gate") :]


def test_fork_d0_runs_no_pr_tree_code_before_dispatch() -> None:
    step = _flat(_d0_step())
    head = step[: step.index("```")]
    assert "runs BEFORE dispatch)" not in head
    fork = next(s for s in re.split(r"(?<=\.)\s", head) if s.startswith("**On a fork PR"))
    before, _, after = fork.partition("before dispatch")
    assert "check_fork_pr_ci.py" in before and "gh pr checks" in before
    for tree_gate in ("ruff", "check_doc_links", "check_repo_hygiene", "uv run"):
        assert tree_gate not in before
    assert "after the reviewers report" in after
    assert "workflow § Standing rules" in head
    assert "gate the head locally, before" not in step


def test_council_reads_fork_heads_by_sha() -> None:
    council = _text(_COUNCIL)
    for stale in ("origin/<head_branch>", "origin/$head_branch", "origin/<head>"):
        assert stale not in council
    assert "pull/<N>/head" in council
    assert r"\(.original_commit_id[:8])" in council
    assert "never dropped" in _flat(_section(council, "## 4 · Dispatch the council"))


def test_issue_assessment_hands_a_pr_gate_back_to_the_pr_lane() -> None:
    hand_off = _flat(
        _section(
            _text("skills/issue-assessment/SKILL.md"),
            "### 6. Hand-off decision (graded, not a hard stop)",
        )
    )
    assert "../workflow/SKILL.md" in hand_off and "PR lane" in hand_off


def test_review_diff_is_pinned_to_the_reviewed_sha() -> None:
    council = _text(_COUNCIL)
    assert "gh pr diff <N>" not in council, "gh pr diff reads the live head, not REVIEWED_SHA"
    # The base is pinned too: a later fetch must not move it mid-review.
    assert "BASE_SHA=$(git rev-parse origin/<base_branch>)" in council
    assert "(base SHA: `<BASE_SHA>`)" in council, "reviewers must be handed the pinned base"
    assert "origin/<base_branch>...<REVIEWED_SHA>" not in council
    assert "git diff <BASE_SHA>...<REVIEWED_SHA>" in council
    assert "git diff --name-only <BASE_SHA>...<REVIEWED_SHA>" in council
    for row in ("`git diff <base>..HEAD`", "`git diff --name-only <base>..HEAD`"):
        assert row not in council, "branch mode diffs the pinned SHA too"
    # A stale origin/<base_branch> drags other people's develop commits into the diff.
    assert "git fetch origin <base_branch> pull/<N>/head" in council


def test_pr_lane_issue_numbers_and_duplicates_do_not_point_at_the_pr_itself() -> None:
    workflow = _text(_WORKFLOW)
    lane = _flat(workflow)
    # GitHub records closing keywords only on default-branch PRs; develop is not one.
    assert "whose body says `Closes #<N>`" in lane
    pr_row = next(line for line in workflow.splitlines() if line.startswith("| Pull request |"))
    assert "input PR excluded" in pr_row
    takeover = _flat(_section(workflow, "### Pull request lane"))
    assert "`Closes #<issue>`" in takeover and "links no issue" in takeover
    assert "Closes #N" not in takeover and "Refs #N" not in takeover


def test_sonar_docs_name_the_pr_gate_scope() -> None:
    dev = _flat(_text("docs/DEVELOPMENT.md"))
    assert "new-code conditions only" in dev and "--fail-under=90" in dev
    setup = _flat(_text("docs/superpowers/memory/sonarcloud-setup.md"))
    assert "changed lines vs `main`" not in setup
    assert "the PR's target branch" in setup
    github = _flat(_text("docs/GITHUB.md"))
    assert "changed lines vs `main`" not in github and "new-code** conditions only" in github
    rows = _text("docs/GITHUB.md").splitlines()
    recreate = next(line for line in rows if line.startswith("| Forked PR changes anything"))
    assert recreate.split(" | ")[0].endswith("`pyproject.toml` or `uv.lock`"), recreate


_SONAR_SKILL = "skills/sonar/SKILL.md"
_SONAR_REF_DOCS = ("docs/GITHUB.md", "docs/superpowers/memory/sonarcloud-setup.md")
_SONAR_PR_ENDPOINTS = tuple(
    f"GET /api/{p}ffroliva_gflow-cli&pullRequest=<N>{s}"
    for p, s in (
        ("qualitygates/project_status?projectKey=", ""),
        ("measures/component?component=", "&metricKeys=new_coverage,coverage"),
        ("issues/search?componentKeys=", "&resolved=false"),
        ("hotspots/search?projectKey=", "&status=TO_REVIEW"),
    )
)


def _assert_clauses(
    label: str, text: str, req: tuple[str, ...] = (), forb: tuple[str, ...] = ()
) -> None:
    for clause in forb:
        assert clause not in text, f"{label}: forbidden {clause!r}"
    for clause in req:
        assert clause in text, f"{label}: missing {clause!r}"


def _assert_sonar_skill_contract(raw_text: str) -> None:
    """Enforce the PR vs branch SonarCloud contract in ``skills/sonar/SKILL.md``."""
    sonar = _flat(raw_text)
    steps_start, output_start = raw_text.index("## Steps\n"), raw_text.index("## Output\n")
    intro = _flat(raw_text[:steps_start])
    steps = raw_text[steps_start:output_start]
    step1, step2 = (
        _flat(steps[: steps.index("**2.")]),
        _flat(steps[steps.index("**2.") : steps.index("**3.")]),
    )
    continuation = _flat(_section(raw_text, "## Pipeline Continuation (Next Step Handoff)"))

    checks_cmd = re.search(r"gh pr checks <N> --json ([^\s|]+).*?jq -r '([^']+)'", step1)
    assert (
        checks_cmd and "link" in checks_cmd.group(1).split(",") and ".link" in checks_cmd.group(2)
    ), "Step 1: gh pr checks must request `link` in --json and project `.link` in jq"
    for label, text, req, forb in (
        (
            "Intro",
            intro,
            (
                "`SonarCloud scan` step that actually concluded `success` confirms the gate passed",
                "skips `SonarCloud scan`",
                "job still passes",
            ),
            ("a green `SonarCloud analysis` check confirms the gate passed",),
        ),
        (
            "Step 1",
            step1,
            (
                "run's `headSha` matches the reviewed SHA",
                "--json headSha,jobs",
                "{sha: .headSha,",
                "`SonarCloud scan` concluded `success`",
                "For a PR, **continue to step 2 even on `pass`**",
                "zero unresolved issues/hotspots rule applies to PRs only",
                "not as a new branch-wide blocker",
                "report any existing branch debt separately",
            ),
            ("`pass` → GREEN **only if",),
        ),
        (
            "Step 2",
            step2,
            (
                "run on both `pass` and `fail`",
                "does not add a branch-wide blocker to a green branch CI run",
                "Scope every call with `&pullRequest=<N>`",
                "GET /api/project_pull_requests/list?project=ffroliva_gflow-cli",
                *_SONAR_PR_ENDPOINTS,
                "`project_pull_requests/list` `commit.sha` matching it",
                'gate `status == "OK"`',
                "unresolved `issues/search` `total == 0`",
                "`hotspots/search` `TO_REVIEW` `paging.total == 0`",
            ),
            (),
        ),
        (
            "Pipeline Continuation",
            continuation,
            (
                "**PR:**",
                "0 unresolved issues, 0 unreviewed hotspots",
                "**Branch (`develop`/`main`):**",
                "`SonarCloud scan` succeeded for the checked SHA",
                "existing branch debt separately",
            ),
            ("SonarCloud quality gate passed (zero new issues)",),
        ),
        (
            _SONAR_SKILL,
            sonar,
            ("gate `OK`",),
            ("unless branch-scoped API checks show unresolved issues",),
        ),
    ):
        _assert_clauses(label, text, req, forb)

    for label, text in (("Step 1", step1), ("Step 2", step2)):
        assert "fail closed" in text.lower(), f"{label}: must fail closed"
        assert not re.search(r"skip\s+step\s*2", text, flags=re.IGNORECASE), (
            f"{label}: skips step 2"
        )
    branch_handoff = continuation.split("**Branch (`develop`/`main`):**", 1)[1].split("2.", 1)[0]
    assert "zero new issues" not in branch_handoff.lower(), (
        "Pipeline Continuation: branch claims zero"
    )
    assert "no numeric new coverage" in sonar.lower()


def _assert_sonar_reference_doc_contract(raw_text: str, *, label: str) -> None:
    """Linked Sonar docs must not claim a green CI job alone proves the gate passed."""
    _assert_clauses(
        label,
        _flat(raw_text),
        (
            "skips `SonarCloud scan`",
            "job still passes",
            "`SonarCloud scan`",
            "concluded `success`",
            "checked SHA",
            "unresolved issues",
            "hotspots",
        ),
        ("gate genuinely passed",),
    )


def test_sonar_skill_requires_zero_pr_issues_and_hotspots_even_when_gate_ok() -> None:
    """A passing custom gate can still carry open PR smells (e.g. #2343 S3776)."""
    _assert_sonar_skill_contract(_text(_SONAR_SKILL))


@pytest.mark.parametrize("rel", _SONAR_REF_DOCS)
def test_sonar_reference_docs_require_successful_scan_step(rel: str) -> None:
    """Linked Sonar docs must require a successful scan step rather than a green job alone."""
    _assert_sonar_reference_doc_contract(_text(rel), label=rel)


_SONAR_MUTATIONS: dict[str, tuple[str, str, str, str]] = {
    "commit_sha": (_SONAR_SKILL, r"commit\.sha", "wrong.path", r"commit\.sha"),
    "head_sha": (_SONAR_SKILL, r"headSha", "wrongSha", r"headSha"),
    "pr_filter": (_SONAR_SKILL, r"&pullRequest=<N>", "&branch=develop", r"pullRequest"),
    "gate_ok": (_SONAR_SKILL, r"\bOK\b", "ERROR", r'status == "OK"'),
    "skip_step2": (
        _SONAR_SKILL,
        r"continue to step 2 even on `pass`",
        "skip step 2 on `pass`",
        r"step 2",
    ),
    "branch_zero_issues": (
        _SONAR_SKILL,
        r"`SonarCloud scan` succeeded for the checked SHA",
        "zero new issues",
        r"Pipeline Continuation",
    ),
    "github_green_job": (
        _SONAR_REF_DOCS[0],
        r"does \*\*not\*\* prove the gate passed",
        "means the gate genuinely passed",
        r"gate genuinely passed",
    ),
    "setup_green_check": (
        _SONAR_REF_DOCS[1],
        r"is \*\*not\*\* sufficient",
        "means the gate genuinely passed",
        r"gate genuinely passed",
    ),
}


@pytest.mark.parametrize("case_id", _SONAR_MUTATIONS)
def test_sonar_skill_contract_rejects_falsifications(case_id: str) -> None:
    """Each of the eight weakened-doc mutations must fail the contract independently."""
    rel, pattern, repl, expected_error = _SONAR_MUTATIONS[case_id]
    original = _text(rel)
    mutated = re.sub(pattern, repl, original)
    assert mutated != original, f"mutation must change {rel}"
    with pytest.raises(AssertionError, match=expected_error):
        if rel == _SONAR_SKILL:
            _assert_sonar_skill_contract(mutated)
        else:
            _assert_sonar_reference_doc_contract(mutated, label=rel)


def test_council_reads_and_gates_only_the_reviewed_sha() -> None:
    council = _text(_COUNCIL)
    snippet = council.split("```bash", 1)[1].split("```", 1)[0]
    # A fork's scripts never run in the primary checkout, even when HEAD matches.
    # In place only on an explicit IS_FORK=0; unset falls to the worktree.
    assert '"$IS_FORK" = 0' in snippet and "isCrossRepository" in council
    # A dirty tree would gate uncommitted edits, not REVIEWED_SHA.
    assert '[ -z "$(git status --porcelain)" ]' in snippet
    assert "never touch this checkout" not in snippet and "not a sandbox" in snippet
    branch_preflight = _flat(_section(council, "### Pre-flight (replaces § 0 steps 1, 3, 4)"))
    assert "Set `IS_FORK=0`" in branch_preflight
    assert "BASE_SHA=$(git rev-parse <base>)" in branch_preflight
    # A two-dot diff shows the base's newer commits as reversed hunks.
    assert "git diff <BASE_SHA>..<REVIEWED_SHA>" not in council
    assert "git diff --name-only <BASE_SHA>..<" not in council
    assert "git diff --quiet <base>..HEAD" not in council
    assert "git rev-list --count <base>..HEAD" in branch_preflight
    assert (
        "<base>..<REVIEWED_SHA>" not in council
        and "<base>..HEAD`" not in council.split("### Pre-flight (replaces", 1)[0]
    )
    assert "git cat-file -e <REVIEWED_SHA>^{commit}" in council
    assert "unless you have verified `git branch --show-current`" not in council
    memory = _text("docs/superpowers/memory/pr-council-review-stale-tree-reads.md")
    # The incident narrative may quote the old command; the instructions may not.
    assert "origin/<head" not in memory.split("1. Update", 1)[1]
    setup = _flat(_text("docs/superpowers/memory/sonarcloud-setup.md"))
    assert "a release PR targets `main`" in setup
    assert "overall conditions apply to branch analysis" in setup


def test_already_fixed_needs_the_fix_on_develop_or_a_tag() -> None:
    step = _flat(_text(_WORKFLOW))
    assert "git merge-base --is-ancestor <merge commit> origin/develop" in step
    assert "after `git fetch origin develop --tags`" in step
    # Without the operand, git tag --contains tests HEAD, not the fix.
    assert "`git tag --contains <merge commit> --list 'v*'`" in step, "only release tags count"


def test_formal_docs_rule_is_project_policy() -> None:
    assert "## Documentation language" in _text("CONTRIBUTING.md")


def test_every_ci_shard_report_is_named_by_the_jobs_that_sum_it() -> None:
    """A shard the count guard or the coverage step does not name is silently left out of it."""
    jobs = yaml.safe_load((ROOT / ".github/workflows/ci.yml").read_text(encoding="utf-8"))["jobs"]
    consumers = {
        "test-311-shard": {"test-311": "report-3.11-{}/"},
        "test-312-shard": {"test-312": "report-3.12-{}/", "sharpit": "report-3.12-{}/"},
        "test-314-shard": {"test-314": "report-3.14-{}/"},
        "test-313-shard": {"test-313": "shard-{}/", "sonar": "shard-{}/"},
    }
    assert set(consumers) == {name for name in jobs if name.endswith("-shard")}
    for producer, readers in consumers.items():
        specs = [s for s in jobs[producer]["strategy"]["matrix"]["shard"] if s != "e2e"]
        assert specs == [f"{k}/{len(specs)}" for k in range(1, len(specs) + 1)]
        for reader, path in readers.items():
            script = "\n".join(step.get("run", "") for step in jobs[reader]["steps"])
            pattern = re.escape(path).replace(r"\{\}", r"(\d+)")
            # Each command on its own: the count guard must not vouch for the coverage step.
            commands = [
                line
                for line in re.sub(r"(&&|\\)\s*\n", r"\1 ", script).splitlines()
                if re.search(pattern, line)
            ]
            assert commands, f"{reader} reads no shard report"
            for command in commands:
                named = {int(k) for k in re.findall(pattern, command)}
                assert named == set(range(len(specs))), f"{reader} drops a shard in: {command}"
