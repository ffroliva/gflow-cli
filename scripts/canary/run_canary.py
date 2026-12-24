#!/usr/bin/env python3
"""Nightly live-e2e canary — local scheduled run, published to a rolling issue (#502).

Hosted CI cannot run the live tiers: they need a real authenticated Chrome
profile, and Google bot-detection / reCAPTCHA / ToS make hosted auth infeasible.
So the canary runs on the maintainer's machine — where the warm profile already
lives — and publishes a sanitized result to GitHub.

Four states, and the canary **gates nothing** (a gate on a machine that might be
off is self-DoS):

    GREEN         every selected tier passed AND at least one test actually ran
    RED           auth was healthy but a $0 tier failed -> real drift/regression
    AUTH-EXPIRED  session rot; expected maintenance, not a regression
    DEFERRED      nothing conclusive ran (profile precondition, or all skipped)

Keeping AUTH-EXPIRED and DEFERRED out of RED is the whole point: RED must always
mean "code or Flow drifted", never "please re-login" or "you had Chrome open".
Otherwise the signal trains red-blindness and dies. The converse matters just as
much — see ``_PRECONDITION_RE`` for why a real failure must never be *demoted*
to DEFERRED.

Every comment also carries an ``RPC-DRIFT`` section (#1218, ``rpc_drift.py``): whether the
catalogued batchexecute ids are still in the JavaScript Flow serves, checked with no cookies
and no browser. It has its own five outcomes (OK / ID-GONE / MODULES-CHANGED /
PARSE-CHANGED / INCONCLUSIVE), and like everything here it gates nothing: it never changes
the run's state or title. A ``MODEL-DRIFT`` section follows (#1550): ``gflow doctor``'s
``models.catalog_drift`` check for the canary's profile, which compares Flow's model catalog
with gflow's model list. It gates nothing either.

Scope: ``-m "e2e_auth or canary"`` ($0). ``e2e_auth`` mints no reCAPTCHA token; ``canary``
is a pinned three-image probe that does (see ``DEFAULT_MARKERS``). Whole generation tiers
are refused outright (see ``_MANUAL_ONLY_MARKERS``) — a promise in a docstring is not
enforcement.

Publishing is sanitized for a public repo: SHA, counts, duration, failure class,
and failing (or project-skipped) test *base* names. Never raw logs, profile paths, prompts, signed
URLs, or parametrize ids.

Usage:
    # dry run — execute for real, print the payload, touch nothing on GitHub
    python scripts/canary/run_canary.py --profile ffroliva --dry-run

    # real run (rolling issue #559 must already exist; the canary never opens one)
    python scripts/canary/run_canary.py --profile ffroliva --issue 559

Exit codes: always 0 unless the canary ITSELF broke (bad args, gh failure).
The Flow-side verdict lives in the issue, not in this process's exit code —
a scheduled task that reports failure by exiting non-zero just fills the
Windows event log with noise nobody reads.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import time
import xml.etree.ElementTree as ET
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[2]
_ISSUE_REPO = "ffroliva/gflow-cli"  # the rolling issue lives here, whatever the checkout says
JUNIT_PATH = REPO_ROOT / "tmp" / "canary-junit.xml"
PROJECT_JUNIT_PATH = REPO_ROOT / "tmp" / "canary-project-junit.xml"
PROJECT_TESTS = ("tests/e2e/test_data_sync_captions_e2e.py",)
#: The canary's history (streak state, RED evidence, rpc_drift's archive) lives OUTSIDE the
#: checkout: the remedy for a broken clone is a re-clone (#1747), and on 2026-12-03 the
#: re-clone deleted all three because they sat in ``tmp/``.
CANARY_HOME = Path.home() / ".gflow-canary"
#: Last run's failure fingerprint, so a report can say whether today's red is the same
#: red. Local-only and disposable: losing it costs one run's worth of continuity, which is
#: why nothing here fails when it cannot be read.
STATE_PATH = CANARY_HOME / "canary-state.json"

GREEN, RED, AUTH_EXPIRED, DEFERRED = "GREEN", "RED", "AUTH-EXPIRED", "DEFERRED"
#: Joining test ids on a character no test id can contain keeps the fingerprint
#: honest — a separator that could appear in a name would collide sets.
NUL_SEP = chr(0)

# Wall-clock cap on the tier. Task Scheduler's own limit (register_task.ps1, two hours)
# kills the process before it can publish — a hung browser would produce silence, which
# reads identically to "the machine was off". Cap here instead so a hang still reports.
# Measured 2026-12-03: the 205-test e2e_auth tier was still moving at the old 45-minute
# cap (single 1080p-export tests take 5-7 minutes), so the cap is sized for the tier.
_TIER_TIMEOUT_S = 95 * 60
_PROJECT_TIMEOUT_S = 15 * 60
_BROWSER_INSTALL_TIMEOUT_S = 4 * 60  # the three caps leave 6 min of the 2 h task to report
_TIMEOUT_MARK = "CanaryTimeout"
#: `gflow auth status` exit code for a ConfigurationError (ProfileLockedError included).
_NO_AUTH_VERDICT_RC = 11
_LOCKED_NOTE = (
    "`gflow auth status` exited 11: the profile is locked by another process or "
    "misconfigured, so the session was never read and no test ran"
)

# Tiers that drive a REAL generation against the live account. #502 is explicit that
# they stay manual; relying on the default value of --markers is not enforcement.
# Note the reason is not uniformly "credits": e2e_video spends Veo credits, while the
# image tiers cost nothing and instead draw on the daily image cap and exercise
# reCAPTCHA. Either way the WHOLE tier is not safe to run unattended.
_MANUAL_ONLY_MARKERS = ("e2e_image", "e2e_video", "e2e_batch", "e2e_character", "smoke")

# The one exception is the `canary` marker: three named $0 image tests (one plain t2i, one
# i2i from a local reference, one MCP generation), so the nightly exercises the headless
# reCAPTCHA mint, which no e2e_auth test reaches. Three images a night against the daily
# cap, zero credits. tests/scripts/test_canary_selection.py pins the list.
DEFAULT_MARKERS = "e2e_auth or canary"

# Deselected from every run whatever --markers says. A test can carry e2e_auth (or canary)
# beside a credit tier: credit_cap_refusal.feature tags billed scenarios @e2e_auth, so only
# a test-side opt-in check stood between the nightly and a spend. e2e_image is absent on
# purpose: the probe itself carries it.
_NEVER_SELECTED = tuple(m for m in _MANUAL_ONLY_MARKERS if m != "e2e_image")


def tier_expression(markers: str) -> str:
    """The -m expression actually run; the caller's is parenthesized so `a or b` stays guarded."""
    return f"({markers}) and not ({' or '.join(_NEVER_SELECTED)})"


# Profile-state preconditions: they fail closed BEFORE any browser starts, so
# nothing was exercised and the run says nothing about Flow.
#
# This MUST anchor on the raised-exception line, never a bare substring. Two
# tests in the e2e_auth tier mention ProfileLockedError in ordinary source — one
# in an assertion message, one in a *comment* — and pytest echoes the failing
# function's source into the traceback. A substring match therefore demoted a
# genuine regression in those tests to DEFERRED, i.e. published real drift under
# the one label that says "ignore me". Found by council review of PR #560.
_PRECONDITION_RE = re.compile(
    r"^E\s+[\w.]*(ProfileLockedError|ProfileEngineDowngradeError):",
    re.MULTILINE,
)


@dataclass(frozen=True)
class Result:
    state: str
    passed: int = 0
    failed: int = 0
    skipped: int = 0
    duration_s: float = 0.0
    failing: tuple[str, ...] = ()
    note: str = ""
    #: Failing tests that never reached Flow (a profile precondition), listed apart.
    precondition: tuple[str, ...] = ()
    #: Tests skipped because no GFLOW_CLI_E2E_PROJECT was given (#1904), listed apart.
    unconfigured: tuple[str, ...] = ()
    project_run: str = ""


def is_precondition_failure(text: str) -> bool:
    """True when pytest output carries a RAISED profile-precondition exception."""
    return _PRECONDITION_RE.search(text) is not None


def classify(
    auth_ok_before: bool,
    pytest_rc: int | None,
    failure_text: str,
    auth_ok_after: bool | None = None,
    passed: int = 1,
    real_failures: tuple[str, ...] = (),
    precondition_failures: tuple[str, ...] = (),
) -> str:
    """Pure verdict function — the only place a state is decided.

    ``pytest_rc`` is None when the suite never ran (the pre-probe failed first).
    ``auth_ok_after`` is None when no post-probe was needed (nothing failed).
    ``passed`` defaults to 1 so callers testing only the failure arms need not
    supply it; the zero case is what the green arm guards against.
    ``real_failures`` / ``precondition_failures`` split the failing tests by whether they
    stopped at a profile precondition (``parse_junit``). Any real one makes the run a verdict
    about Flow: on 2026-12-08 six lock failures demoted nine real ones to DEFERRED (#559).
    With no JUnit both are empty and the output decides.

    Session rot is distinguished from drift by **re-probing after the run**, not
    by pattern-matching error names. An ``AuthExpiredError`` from the aisandbox
    upload path looks exactly like session rot, but if the session still
    verifies clean seconds later it was a real divergence between two auth
    surfaces. An auth-shaped failure whose session is *still valid* is drift.

    A green run that executed nothing is not green: every e2e test skips when the
    profile directory is missing, and pytest exits 0 on an all-skipped run. That
    would pin the dashboard to GREEN forever after a profile move.
    """
    if not auth_ok_before:
        return AUTH_EXPIRED
    if pytest_rc == 0:
        return GREEN if passed > 0 else DEFERRED
    if not real_failures and (precondition_failures or is_precondition_failure(failure_text)):
        return DEFERRED
    if auth_ok_after is False:
        # Healthy at the start and not now: genuine rot.
        return AUTH_EXPIRED
    return RED


def continuity(
    previous: dict[str, object] | None, failing: tuple[str, ...]
) -> tuple[dict[str, object], str]:
    """Pure — how this run's failure set relates to the last one's.

    RED is never demoted here, and that is deliberate: the module docstring's whole
    warning is that labelling a real regression "ignore me" is how the signal dies.
    This only ADDS what a single run cannot say.

    The distinction it restores is the one #559 lost. A canary that posts an identical
    comment every night makes a **standing condition** — a capability Flow took away
    from this account, already understood and tracked — indistinguishable from **fresh
    drift**, which is the thing the canary exists to catch. Three nights of the same six
    failures were read as noise for exactly this reason: the set being *unchanged* was
    the informative part, and nothing reported it.

    Order-insensitive: pytest promises no stable order, and a reshuffle is not new.
    """
    fingerprint = hashlib.sha256(NUL_SEP.join(sorted(failing)).encode()).hexdigest()[:12]
    if not failing:
        return {"fingerprint": "", "runs": 0}, ""
    prior_fp = str((previous or {}).get("fingerprint", ""))
    try:
        prior_runs = int((previous or {}).get("runs", 0) or 0)  # pyright: ignore[reportArgumentType]
    except (TypeError, ValueError):
        # The state file is disposable and hand-editable; a bad `runs` means "no
        # continuity known", never a crashed nightly run.
        prior_runs = 0
    if prior_fp == fingerprint and prior_runs:
        runs = prior_runs + 1
        return {"fingerprint": fingerprint, "runs": runs}, (
            f"**Unchanged for {runs} consecutive runs.** The same tests failing the same "
            "way is the shape of a standing condition — a capability this account lost, "
            "or a known-broken surface — not of fresh drift. If an issue already tracks "
            "it, link that issue here and stop re-triaging it nightly. If none does, it "
            "needs one: a red nobody owns is how a canary trains red-blindness."
        )
    note = ""
    if prior_fp and prior_runs:
        note = (
            "**The failing set changed since the last run.** Whatever else is standing, "
            "something here is new — this is the arm worth looking at today."
        )
    return {"fingerprint": fingerprint, "runs": 1}, note


def load_state(path: Path = STATE_PATH) -> dict[str, object] | None:
    """Never raises: a missing, truncated or hand-edited state file must degrade to
    "no continuity known", never take the nightly run down with it."""
    try:
        loaded = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    return loaded if isinstance(loaded, dict) else None


def save_state(state: dict[str, object], path: Path = STATE_PATH) -> None:
    """Best-effort, same reason."""
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps(state), encoding="utf-8")
    except OSError:
        pass


def _run(
    cmd: list[str],
    env: dict[str, str] | None = None,
    timeout: float | None = None,
) -> subprocess.CompletedProcess[str]:
    # Files, not pipes: a pipe is read until every process holding it exits, so a browser or
    # node process that outlives the command would hold the canary past ``timeout``.
    with (
        tempfile.TemporaryFile("w+", errors="replace") as out,
        tempfile.TemporaryFile("w+", errors="replace") as err,
    ):
        proc = subprocess.run(  # noqa: S603 - fixed argv, no shell
            cmd, cwd=REPO_ROOT, env=env, stdout=out, stderr=err, check=False, timeout=timeout
        )
        out.seek(0)
        err.seek(0)
        return subprocess.CompletedProcess(cmd, proc.returncode, out.read(), err.read())


def _child_env(profile: str, project: str = "") -> dict[str, str]:
    env = dict(os.environ)
    env["GFLOW_CLI_E2E_PROFILE"] = profile
    if project:
        env["GFLOW_CLI_E2E_PROJECT"] = project
    else:
        env.pop("GFLOW_CLI_E2E_PROJECT", None)
    # FORCE_COLOR leaks ANSI into plain-text assertions and reds ~26 CLI tests.
    env.pop("FORCE_COLOR", None)
    # The opt-in that lets a billed test spend; the nightly never spends.
    env.pop("GFLOW_CLI_E2E_RUN_VIDEO", None)
    return env


def probe_auth(profile: str) -> bool | None:
    """`gflow auth status` probes the Flow session endpoint — no credits.

    A failed probe gets one headless `gflow auth renew` and a second probe before it counts
    as expired: on 2026-10-22..24 a stale-but-renewable denon82 session read AUTH-EXPIRED
    three nights running, and nothing short of a human re-login would have cleared it.

    None means no verdict: exit 11 is a ConfigurationError (a held profile lock among them),
    raised before the session is read, and a renew would stop at the same place.
    """

    def status() -> int:
        cmd = [sys.executable, "-m", "gflow_cli", "auth", "status", "--profile", profile]
        return _run(cmd).returncode

    rc = status()
    if rc == 0:
        return True
    if rc == _NO_AUTH_VERDICT_RC:
        return None
    _run([sys.executable, "-m", "gflow_cli", "auth", "renew", "--profile", profile])
    rc = status()
    if rc == _NO_AUTH_VERDICT_RC:
        return None
    return rc == 0


def run_tiers(profile: str, markers: str, project: str = "") -> tuple[int, str, float]:
    """Run the selected $0 tiers. Returns (returncode, combined_output, seconds)."""
    JUNIT_PATH.parent.mkdir(parents=True, exist_ok=True)
    # pytest writes the JUnit only when the session finishes; a run killed at the cap would
    # otherwise be reported with the previous night's counts.
    JUNIT_PATH.unlink(missing_ok=True)
    started = time.monotonic()
    # junit_logging=all folds pytest's captured stdout/log into the JUnit, so a
    # preserved RED carries the run's structlog output and not just a traceback.
    # An auth 401's traceback cannot say WHICH cookie carrier failed; the
    # `client.context_cookie_state` line (the #222 diagnostic) answers exactly
    # that and is otherwise captured and discarded. The failure only reproduces
    # unattended, so a red that drops it is untriageable by construction
    # (#559/#561). The JUnit already stays local — it already carries raw
    # tracebacks — so this exposes nothing the sanitization contract covers.
    argv = [
        sys.executable, "-m", "pytest",
        "-m", tier_expression(markers),
        "--junitxml", str(JUNIT_PATH),
        "-o", "junit_logging=all",
        "-q", "--no-header",
    ]  # fmt: skip
    try:
        proc = _run(argv, env=_child_env(profile), timeout=_TIER_TIMEOUT_S)
    except subprocess.TimeoutExpired:
        # Report the hang rather than letting Task Scheduler kill us silently.
        return (
            1,
            f"E   {_TIMEOUT_MARK}: tier exceeded the wall-clock cap",
            time.monotonic() - started,
        )
    return proc.returncode, f"{proc.stdout}\n{proc.stderr}", time.monotonic() - started


def run_project_tests(profile: str, project: str) -> tuple[int, str, float]:
    """Run the pinned, short project-backed coverage after the main canary tier."""
    PROJECT_JUNIT_PATH.parent.mkdir(parents=True, exist_ok=True)
    PROJECT_JUNIT_PATH.unlink(missing_ok=True)
    started = time.monotonic()
    argv = [
        sys.executable, "-m", "pytest", *PROJECT_TESTS,
        "-m", "e2e",
        "--junitxml", str(PROJECT_JUNIT_PATH), "-o", "junit_logging=all",
        "-v", "--no-header",
    ]  # fmt: skip
    try:
        proc = _run(argv, env=_child_env(profile, project), timeout=_PROJECT_TIMEOUT_S)
    except subprocess.TimeoutExpired:
        return (
            1,
            f"E   {_TIMEOUT_MARK}: project run exceeded the wall-clock cap",
            time.monotonic() - started,
        )
    return proc.returncode, f"{proc.stdout}\n{proc.stderr}", time.monotonic() - started


def run_note(state: str, rc: int, output: str, failed: int = 1) -> str:
    """The **Reason:** line for a run whose counts alone would mislead."""
    if state == DEFERRED and rc == 0:
        return "every selected test skipped — nothing exercised Flow"
    if _TIMEOUT_MARK in output:
        return (
            f"the tier ran past its {_TIER_TIMEOUT_S // 60}-minute cap and was stopped, so no "
            "test result was recorded; the zero counts are not zero failures"
        )
    if rc != 0 and failed == 0:
        # No failing test explains the exit: pytest itself crashed, before or after writing
        # its JUnit. 0xC0000005 is a Windows access violation (#559, 2026-12-07); a negative
        # code is the POSIX signal that killed it.
        exit_text = f"on signal {-rc}" if rc < 0 else f"with 0x{rc & 0xFFFFFFFF:08X}"
        return (
            f"pytest exited {exit_text} with no failing test recorded, so the counts "
            "are not the whole result"
        )
    return ""


def _case_name(case: ET.Element) -> str:
    # Test NAMES are publishable; the parametrize id is NOT a name.
    # pytest embeds raw param values in `name`, so a case id built
    # from a profile directory would carry an absolute filesystem
    # path — or an email, or a prompt — straight into a public issue.
    # Reproduced, not theorised. Dropping the `[...]` suffix keeps the
    # test findable and closes the channel entirely.
    return f"{case.get('classname', '')}::{case.get('name', '').split('[', 1)[0]}"


def missing_project_skips(path: Path) -> tuple[str, ...]:
    """Names of the tests that skipped because ``GFLOW_CLI_E2E_PROJECT`` was not set (#1904).

    Only the name is published, never the skip message. A missing or truncated JUnit is none.
    """
    try:
        root = ET.parse(path).getroot()  # noqa: S314 - our own pytest output
    except (OSError, ET.ParseError):
        return ()
    names: dict[str, None] = {}
    for case in root.iter("testcase"):
        for skip in case.findall("skipped"):
            if "GFLOW_CLI_E2E_PROJECT" in f"{skip.get('message', '')} {skip.text or ''}":
                names[_case_name(case)] = None
    return tuple(names)


def parse_junit(
    path: Path,
) -> tuple[int, int, int, tuple[str, ...], tuple[str, ...]]:
    """Return (passed, failed, skipped, real_failing, precondition_failing) from the JUnit.

    Failing tests are judged per test case: a name is real if ANY of its cases failed for a
    reason other than a raised profile precondition, so one locked parametrization cannot
    hide its sibling's regression. A missing or truncated JUnit is no result.
    """
    try:
        root = ET.parse(path).getroot()  # noqa: S314 - our own pytest output
    except (OSError, ET.ParseError):  # absent, or truncated by a crash mid-write
        return 0, 0, 0, (), ()
    total = failures = errors = skipped = 0
    real: dict[str, None] = {}
    precondition: dict[str, None] = {}
    for suite in root.iter("testsuite"):
        total += int(suite.get("tests", 0))
        failures += int(suite.get("failures", 0))
        errors += int(suite.get("errors", 0))
        skipped += int(suite.get("skipped", 0))
        for case in suite.iter("testcase"):
            name = _case_name(case)
            for problem in (*case.findall("failure"), *case.findall("error")):
                if is_precondition_failure(problem.text or ""):
                    precondition[name] = None
                else:
                    real[name] = None
    failed = failures + errors
    pre_only = tuple(n for n in precondition if n not in real)
    return total - failed - skipped, failed, skipped, tuple(real), pre_only


def preserve_evidence(stamp: str, output: str = "") -> Path | None:
    """Keep the failing JUnit so a RED stays triageable days later.

    ``JUNIT_PATH`` is overwritten every run, so without this a Monday red is gone
    by Wednesday. Stays LOCAL and out of the issue — it carries raw tracebacks,
    which the sanitization contract keeps off a public repo. Kept in ``CANARY_HOME``,
    so re-cloning the checkout does not delete it. A pytest that crashed writes no
    JUnit; then its output, which holds the faulthandler traceback, is the evidence.
    """
    if not JUNIT_PATH.exists() and not output:
        return None
    slug = stamp.replace(":", "").replace(" ", "-")
    log = CANARY_HOME / f"canary-red-{slug}.log"
    kept = CANARY_HOME / f"canary-red-{slug}.xml" if JUNIT_PATH.exists() else log
    try:
        CANARY_HOME.mkdir(parents=True, exist_ok=True)
        if JUNIT_PATH.exists():
            shutil.copyfile(JUNIT_PATH, kept)
        if output:
            log.write_text(output, encoding="utf-8")
    except OSError as exc:
        # Best-effort, like save_state: an unwritable home must not stop the publish.
        print(f"evidence not preserved: {type(exc).__name__}")
        return None
    print(f"evidence preserved: {kept}")
    return kept


def render(result: Result, sha: str, markers: str, stamp: str, streak_note: str = "") -> str:
    headline = {
        GREEN: "All selected $0 tiers passed.",
        RED: "A $0 tier failed while auth was healthy — real drift or regression.",
        AUTH_EXPIRED: "Session rot, not a regression. Re-login and the next run clears it.",
        DEFERRED: "Nothing conclusive ran. Neutral — this says nothing about Flow.",
    }[result.state]

    lines = [
        f"### {result.state} — {stamp}",
        "",
        headline,
        "",
        f"| commit | `{sha}` |",
        "| --- | --- |",
        f"| markers | `{markers}` |",
        f"| passed | {result.passed} |",
        f"| failed | {result.failed} |",
        f"| skipped | {result.skipped} |",
        f"| duration | {result.duration_s:.1f}s |",
    ]
    if result.note:
        lines += ["", f"**Reason:** {result.note}"]
    if result.project_run:
        lines += ["", f"**Project run:** {result.project_run}"]
    if result.failing:
        lines += ["", "**Failing:**", ""]
        lines += [f"- `{name}`" for name in result.failing]
    if result.precondition:
        lines += ["", "**Not run (profile precondition):**", ""]
        lines += [f"- `{name}`" for name in result.precondition]
    if result.unconfigured:
        lines += ["", "**Skipped (no `GFLOW_CLI_E2E_PROJECT`; register with `-Project`):**", ""]
        lines += [f"- `{name}`" for name in result.unconfigured]
    if result.state == RED:
        # The streak note REPLACES the flat line rather than sitting beside it:
        # "triage at your convenience" next to "this has been red for four nights"
        # is a report arguing with itself, and a reader believes the softer half.
        tail = streak_note or "Canary gates nothing. Triage at your convenience."
        lines += ["", f"> {tail}"]
    return "\n".join(lines)


def rpc_drift_section(write: bool = False) -> str:
    """The RPC-DRIFT report (#1218), appended to every run's comment whatever its state.

    It needs no profile and no auth, so it runs on AUTH-EXPIRED and DEFERRED nights too. It
    reports and never changes the run's state or title. ``write`` archives a new build's
    inventory; only the real nightly passes it, so a dry run cannot use up the diff.

    Imported here, not at the top: this runs after ``sync_to_develop()``, so the first import
    of ``rpc_drift`` loads the pulled file. (The re-exec only fires when ``run_canary.py``
    itself changed.) The import sits inside the try: a pulled module that fails to import
    must cost this section, never the night's whole comment. Never raises.
    """
    try:
        if str(REPO_ROOT) not in sys.path:
            sys.path.insert(0, str(REPO_ROOT))  # run as a script, `scripts` is not importable
        from scripts.canary import rpc_drift  # noqa: PLC0415

        return rpc_drift.render(rpc_drift.check(write=write))
    except Exception as exc:  # noqa: BLE001 - class name only: messages can carry URLs
        return (
            "#### RPC-DRIFT INCONCLUSIVE\n\nThe check itself failed. Says nothing about Flow."
            f"\n\n**Reason:** {type(exc).__name__}"
        )


def model_drift_section(profile: str) -> str:
    """The MODEL-DRIFT report (#1550): doctor's model-catalog check, read with ``profile``.

    The finding's severity and summary only (family keys, display names, dates: Flow's public
    model list, never account data). Imported late for the same reason as ``rpc_drift``.
    Never raises.
    """
    try:
        from gflow_cli.config import get_settings  # noqa: PLC0415
        from gflow_cli.services import doctor  # noqa: PLC0415

        [finding] = doctor.check_model_catalog(get_settings(), profile)
        return f"#### MODEL-DRIFT {finding.severity.upper()}\n\n{finding.summary}"
    except Exception as exc:  # noqa: BLE001 - class name only: messages can carry URLs
        return (
            "#### MODEL-DRIFT INCONCLUSIVE\n\nThe check itself failed. Says nothing about Flow."
            f"\n\n**Reason:** {type(exc).__name__}"
        )


def publish(issue: int, state: str, body: str, stamp: str, dry_run: bool) -> None:
    title = f"[{state}] gflow nightly canary — {stamp}"
    if dry_run:
        print(f"--- DRY RUN: would set title ---\n{title}\n--- would comment ---\n{body}\n")
        return
    # Never `gh issue create`: issue spam trains red-blindness (#502).
    # --repo: gh must not resolve the repository from the checkout, or a broken
    # checkout silences the very report that would say it is broken.
    repo = ["--repo", _ISSUE_REPO]
    edit = _run(["gh", "issue", "edit", str(issue), *repo, "--title", title])
    if edit.returncode != 0:
        raise SystemExit(f"gh issue edit failed: {edit.stderr.strip()}")
    comment = _run(["gh", "issue", "comment", str(issue), *repo, "--body", body])
    if comment.returncode != 0:
        raise SystemExit(f"gh issue comment failed: {comment.stderr.strip()}")
    print(f"published {state} to issue #{issue}")


_REEXEC_GUARD = "GFLOW_CANARY_REEXECED"
_SCRIPT_PATH = Path(__file__).resolve()


def _script_digest(path: Path = _SCRIPT_PATH) -> str:
    """SHA-256 of this script, or "" when it cannot be read.

    Unreadable degrades to "unchanged" deliberately: updating one night late is a
    nuisance, re-running forever is an outage.
    """
    try:
        return hashlib.sha256(path.read_bytes()).hexdigest()
    except OSError:
        return ""


def _maybe_rerun_after_pull(digest_before: str, digest_now: str | None = None) -> None:
    """Re-run this script once if the pull just changed it.

    `--pull` updates this file and then keeps executing the copy Python loaded at
    startup, so a runner change only takes effect the FOLLOWING night. #572 added
    `-o junit_logging=all` to make a RED carry the structlog line that decides
    #561; the next run pulled it and still produced a log-less RED, because the
    pre-pull copy was the one running. The failure is invisible — it reads as "the
    fix did not work".

    Uses `subprocess.run`, never `os.execv`: on Windows execv does not replace the
    process image (the CRT spawns a new process and terminates this one), so the
    PID changes and Task Scheduler can read the task as finished. A supervising
    process keeps the scheduler's view intact and propagates the child's code.

    Two independent loop guards — either is sufficient on its own:
      1. `_REEXEC_GUARD` in the child's env, checked first here.
      2. The digest comparison: no content change, no re-run.
    """
    if os.environ.get(_REEXEC_GUARD):
        return
    now = _script_digest() if digest_now is None else digest_now
    if not now or not digest_before or now == digest_before:
        return
    print(f"canary.reexec_after_pull: {digest_before[:12]} -> {now[:12]}")
    child_env = dict(os.environ)
    child_env[_REEXEC_GUARD] = "1"
    proc = subprocess.run(  # noqa: S603 - our own script, fixed interpreter
        [sys.executable, str(_SCRIPT_PATH), *sys.argv[1:]],
        env=child_env,
        check=False,
    )
    raise SystemExit(proc.returncode)


def sync_to_develop() -> str | None:
    """Fast-forward the checkout to ``origin/develop`` and refresh deps.

    Returns None on success, or a human-readable reason the sync was refused —
    the caller publishes that as DEFERRED rather than dying silently. A
    scheduled task that exits before publishing is indistinguishable from a
    machine that was switched off.

    REFUSES on any local modification rather than resetting over it: a nightly
    task that can destroy uncommitted work is a far worse bug than a stale
    canary. Point the task at a dedicated clone.

    Deps are re-synced too — pulling source without the lockfile's dependency
    tree turns a routine bump on develop into an import error, i.e. a false RED.
    """
    status = _run(["git", "status", "--porcelain"])
    if status.returncode != 0:
        # Empty stdout here is not "clean": a lost .git reads exactly like one.
        return "not a git checkout (git status failed); re-clone the canary's RepoRoot"
    if status.stdout.strip():
        return "checkout has local modifications; point the task at a dedicated clone"
    if _run(["git", "fetch", "origin", "develop"]).returncode != 0:
        return "git fetch origin develop failed"
    if _run(["git", "checkout", "--force", "origin/develop"]).returncode != 0:
        return "git checkout origin/develop failed"
    if _run(["uv", "sync", "--quiet"]).returncode != 0:
        return "uv sync failed after pull; dependency tree may be stale"
    return None


def install_chromium() -> str | None:
    """Install the synced Playwright's Chromium build (a no-op when present).

    Runs after ``sync_to_develop()`` and ``_maybe_rerun_after_pull()`` so a
    Playwright bump in ``uv.lock`` installs its matching browser build once,
    with the synced environment's interpreter and the pulled runner. Returns
    a sanitized DEFERRED reason on failure or timeout, never a product RED.
    """
    cmd = [sys.executable, "-m", "playwright", "install", "chromium"]
    try:
        proc = _run(cmd, timeout=_BROWSER_INSTALL_TIMEOUT_S)
    except subprocess.TimeoutExpired:
        return (
            f"playwright install chromium timed out after "
            f"{_BROWSER_INSTALL_TIMEOUT_S // 60} minutes"
        )
    except OSError as exc:
        return f"playwright install chromium could not start ({type(exc).__name__})"
    if proc.returncode != 0:
        return f"playwright install chromium failed after pull (exit {proc.returncode})"
    return None


def main() -> int:
    p = argparse.ArgumentParser(
        description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter
    )
    p.add_argument("--profile", default=os.environ.get("GFLOW_CLI_E2E_PROFILE", ""))
    p.add_argument("--issue", type=int, default=int(os.environ.get("GFLOW_CANARY_ISSUE", 0)))
    p.add_argument(
        "--markers", default=DEFAULT_MARKERS, help="pytest -m expression ($0 tiers only)"
    )
    p.add_argument(
        "--project",
        default=os.environ.get("GFLOW_CLI_E2E_PROJECT", ""),
        help="-Project runs the pinned project tests in a separate short run; "
        "the main tier never gets it",
    )
    p.add_argument("--dry-run", action="store_true", help="execute, print payload, skip GitHub")
    p.add_argument(
        "--pull",
        action="store_true",
        help="fast-forward to origin/develop, re-sync deps, and install Chromium; "
        "refuses a dirty tree",
    )
    args = p.parse_args()

    manual_only = [m for m in _MANUAL_ONLY_MARKERS if m in args.markers]
    if manual_only:
        raise SystemExit(
            f"--markers selects generation tiers {manual_only}. The canary never drives a "
            "real generation unattended (#502); run those manually via /gflow:live-verify."
        )
    if not args.profile:
        raise SystemExit("--profile (or GFLOW_CLI_E2E_PROFILE) is required")
    if not args.issue and not args.dry_run:
        raise SystemExit("--issue (or GFLOW_CANARY_ISSUE) is required; the canary never opens one")

    stamp = datetime.now(UTC).strftime("%Y-%m-%d %H:%M UTC")
    digest_before = _script_digest() if args.pull else ""
    refused = sync_to_develop() if args.pull else None
    if args.pull and refused is None:
        # Only after a SUCCESSFUL pull — a refused sync changed nothing, and
        # re-running on a refusal would just repeat the refusal. Installing
        # Chromium after the re-exec check runs it once, with the synced
        # Playwright and the pulled runner.
        _maybe_rerun_after_pull(digest_before)
        refused = install_chromium()
    sha = _run(["git", "rev-parse", "--short", "HEAD"]).stdout.strip() or "unknown"

    output = ""
    if refused:
        result = Result(state=DEFERRED, note=refused)
    elif (auth_ok := probe_auth(args.profile)) is None:
        result = Result(state=DEFERRED, note=_LOCKED_NOTE)
    elif auth_ok:
        rc, output, secs = run_tiers(args.profile, args.markers)
        # The Failing list and the streak fingerprint are the tests that reached Flow.
        passed, failed, skipped, real, precondition = parse_junit(JUNIT_PATH)
        skips = missing_project_skips(JUNIT_PATH)
        project_summary = ""
        if args.project:
            project_rc, project_output, project_secs = run_project_tests(args.profile, args.project)
            pp, pf, ps, project_failing, project_precondition = parse_junit(PROJECT_JUNIT_PATH)
            try:
                project_root = ET.parse(PROJECT_JUNIT_PATH).getroot()  # noqa: S314 - pytest output
            except (OSError, ET.ParseError):
                project_names: set[str] = set()
            else:
                project_names = {_case_name(case) for case in project_root.iter("testcase")}
            covered_skips = tuple(name for name in skips if name in project_names)
            skipped -= len(covered_skips)
            skips = tuple(name for name in skips if name not in project_names)
            passed += pp
            failed += pf
            skipped += ps
            real = tuple(dict.fromkeys((*real, *project_failing)))
            precondition = tuple(dict.fromkeys((*precondition, *project_precondition)))
            secs += project_secs
            rc = rc or project_rc
            output += "\n" + project_output
            state_label = (
                "timed out"
                if _TIMEOUT_MARK in project_output
                else ("passed" if project_rc == 0 else "failed")
            )
            project_summary = (
                f"{state_label} ({pp} passed, {pf} failed, {ps} skipped; {project_secs:.1f}s)"
            )
        # Re-probe only when something failed and it was not ONLY a profile
        # precondition: the post-probe separates session rot from real
        # divergence, and it costs ~45s we should not spend on a green.
        after: bool | None = None
        if rc != 0 and (real or not (precondition or is_precondition_failure(output))):
            after = probe_auth(args.profile)
        state = classify(True, rc, output, after, passed, real, precondition)
        note = run_note(state, rc, output, failed)
        result = Result(
            state,
            passed,
            failed,
            skipped,
            secs,
            real,
            note,
            precondition=precondition,
            unconfigured=skips,
            project_run=project_summary,
        )
    else:
        result = Result(state=classify(False, None, ""))

    # A dry run writes nothing to CANARY_HOME: it is shared by every checkout on the
    # machine, so a developer's dry run would overwrite the nightly's streak and evidence.
    if result.state == RED and not args.dry_run:
        preserve_evidence(stamp, output)

    # Continuity is only meaningful for runs that actually reached a verdict about
    # Flow. AUTH-EXPIRED and DEFERRED learned nothing, so they must leave the streak
    # untouched rather than reset it — otherwise one night with Chrome open erases
    # the fact that a red has been standing for a week. A RED with no failing test is a
    # crashed tier (#559, 2026-12-07): it recorded no result, so it learned nothing either.
    # A RED with a locked test cannot say whether the set changed: the locked test is
    # missing from the fingerprint, so comparing would reset the count and call it new.
    streak_note = ""
    if result.state == GREEN or (
        result.state == RED and result.failing and not result.precondition
    ):
        state, streak_note = continuity(load_state(), result.failing)
        if not args.dry_run:
            save_state(state)

    report = render(result, sha, args.markers, stamp, streak_note)
    publish(
        args.issue,
        result.state,
        f"{report}\n\n{rpc_drift_section(write=not args.dry_run)}"
        f"\n\n{model_drift_section(args.profile)}",
        stamp,
        args.dry_run,
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
