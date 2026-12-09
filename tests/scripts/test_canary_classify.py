"""Unit tests for the nightly canary's verdict function (#502).

The canary's value rests entirely on RED meaning one thing: "code or Flow
drifted". The two ways to destroy that are classifying session rot as RED
(trains "just re-login", so real reds get ignored) and classifying a lease
collision as RED (fires whenever the maintainer had Chrome open). Both are
checked here, including the ordering that keeps them ahead of the generic
failure arm.

#502's DoD requires all four states to be reachable — this is that proof.
"""

from __future__ import annotations

from pathlib import Path

import pytest

from scripts.canary.run_canary import (
    AUTH_EXPIRED,
    DEFERRED,
    GREEN,
    RED,
    Result,
    classify,
    continuity,
    is_precondition_failure,
    load_state,
    missing_project_skips,
    parse_junit,
    render,
    save_state,
)

_LEASE_TRACEBACK = (
    "E   gflow_cli.errors.ProfileLockedError: Profile locked\nE   A live process holds this profile"
)
_AUTH_TRACEBACK = "E   gflow_cli.errors.AuthMissingError: no saved session"
_DRIFT_TRACEBACK = "E   gflow_cli.errors.UiSelectorDriftError: composer probe failed"


def test_all_passing_is_green() -> None:
    assert classify(auth_ok_before=True, pytest_rc=0, failure_text="") == GREEN


def test_failed_auth_probe_short_circuits_to_auth_expired() -> None:
    """The probe runs first, so the suite never ran — pytest_rc is None."""
    assert classify(auth_ok_before=False, pytest_rc=None, failure_text="") == AUTH_EXPIRED


def test_genuine_failure_is_red() -> None:
    assert (
        classify(
            auth_ok_before=True, pytest_rc=1, failure_text=_DRIFT_TRACEBACK, auth_ok_after=True
        )
        == RED
    )


def test_lease_collision_is_deferred_not_red() -> None:
    """Maintainer had gflow open. Neutral — nothing ran, nothing is broken."""
    assert classify(auth_ok_before=True, pytest_rc=1, failure_text=_LEASE_TRACEBACK) == DEFERRED


def test_mid_run_session_rot_is_auth_expired_not_red() -> None:
    """Healthy at the start, dead at the end: genuine rot, not drift."""
    assert (
        classify(
            auth_ok_before=True, pytest_rc=1, failure_text=_AUTH_TRACEBACK, auth_ok_after=False
        )
        == AUTH_EXPIRED
    )


def test_auth_shaped_failure_with_a_still_valid_session_is_red() -> None:
    """Regression guard for the first live run (2026-08-20).

    ``test_rest_upload_image_authenticates_after_sapisidhash`` failed with
    ``AuthExpiredError``, yet ``gflow auth status`` verified clean immediately
    afterwards. That is a real divergence between two auth surfaces, not
    session rot. A name-matching classifier reported it correctly only by
    accident (its list had missed ``AuthExpiredError`` entirely) — and once
    "fixed" by adding the name, it would have buried the finding as
    AUTH-EXPIRED. The still-valid session is what makes this RED.
    """
    aisandbox = "E   gflow_cli.errors.AuthExpiredError: Authentication expired: Unauthorized"
    assert (
        classify(auth_ok_before=True, pytest_rc=1, failure_text=aisandbox, auth_ok_after=True)
        == RED
    )


def test_lease_marker_wins_over_a_concurrent_drift_message() -> None:
    """Ordering guard: a lease collision can abort a test whose output also
    mentions drift. Contention is the cause; reporting RED would be a lie."""
    combined = f"{_DRIFT_TRACEBACK}\n{_LEASE_TRACEBACK}"
    assert classify(auth_ok_before=True, pytest_rc=1, failure_text=combined) == DEFERRED


@pytest.mark.parametrize("state", [GREEN, RED, AUTH_EXPIRED, DEFERRED])
def test_every_state_renders(state: str) -> None:
    """#502 DoD: all four states reachable and renderable."""
    body = render(Result(state=state), sha="abc1234", markers="e2e_auth", stamp="2026-08-20")
    assert state in body
    assert "abc1234" in body


def test_render_publishes_test_names_but_no_failure_text() -> None:
    """Sanitization contract: names are publishable, tracebacks are not."""
    result = Result(state=RED, failed=1, failing=("tests.e2e.test_x::test_y",))
    body = render(result, sha="abc1234", markers="e2e_auth", stamp="2026-08-20")
    assert "tests.e2e.test_x::test_y" in body
    assert "ProfileLockedError" not in body
    assert "Traceback" not in body


def test_parse_junit_counts_and_names(tmp_path) -> None:
    xml = tmp_path / "j.xml"
    xml.write_text(
        '<?xml version="1.0"?><testsuites><testsuite tests="3" failures="1" '
        'errors="0" skipped="1">'
        '<testcase classname="tests.e2e.test_a" name="test_ok"/>'
        '<testcase classname="tests.e2e.test_a" name="test_bad"><failure>boom</failure></testcase>'
        '<testcase classname="tests.e2e.test_a" name="test_skip"><skipped/></testcase>'
        "</testsuite></testsuites>",
        encoding="utf-8",
    )
    passed, failed, skipped, failing, _ = parse_junit(xml)
    assert (passed, failed, skipped) == (1, 1, 1)
    assert failing == ("tests.e2e.test_a::test_bad",)


def test_skips_for_a_missing_project_are_named_in_the_summary(tmp_path: Path) -> None:
    """#1904: a test skipped for want of GFLOW_CLI_E2E_PROJECT was only a count, so a canary
    registered without --project lost the captions and selector-drift coverage silently."""
    xml = tmp_path / "j.xml"
    xml.write_text(
        '<?xml version="1.0"?><testsuites><testsuite tests="3" failures="0" '
        'errors="0" skipped="2">'
        '<testcase classname="tests.e2e.test_sync" name="test_captions[D:/profiles/denon]">'
        '<skipped type="pytest.skip" message="set GFLOW_CLI_E2E_PROJECT to a project">'
        "tests\\e2e\\test_sync.py:76: set GFLOW_CLI_E2E_PROJECT to a project</skipped></testcase>"
        '<testcase classname="tests.e2e.test_c" name="test_opt_in[x]">'
        '<skipped message="set GFLOW_CLI_E2E_RUN_CHARACTER=1"/></testcase>'
        '<testcase classname="tests.e2e.test_a" name="test_ok"/>'
        "</testsuite></testsuites>",
        encoding="utf-8",
    )
    unconfigured = missing_project_skips(xml)
    assert unconfigured == ("tests.e2e.test_sync::test_captions",)
    assert missing_project_skips(tmp_path / "absent.xml") == ()

    body = render(
        Result(GREEN, passed=1, skipped=2, unconfigured=unconfigured), "abc1234", "e2e_auth", "s"
    )
    assert "GFLOW_CLI_E2E_PROJECT" in body
    assert "- `tests.e2e.test_sync::test_captions`" in body
    assert "test_opt_in" not in body
    assert "D:/profiles" not in body  # the parametrize id is stripped, as for failing tests
    assert "GFLOW_CLI_E2E_PROJECT" not in render(Result(GREEN, passed=1), "abc1234", "m", "s")


def test_parse_junit_missing_file_is_empty_not_an_error(tmp_path) -> None:
    """A crashed pytest writes no XML; the canary must still report, not blow up.

    Uses tmp_path, not a CWD-relative name: a stray file of that name in the
    working directory would send this down the parse branch and pass for the
    wrong reason.
    """
    assert parse_junit(tmp_path / "absent.xml") == (0, 0, 0, (), ())


def test_engine_downgrade_is_deferred_not_red() -> None:
    """Second gap found on the first live run (2026-08-20).

    Running against the other profile hit ProfileEngineDowngradeError (profile
    written by Chromium 151, bundled engine 149). Like ProfileLockedError — its
    named sibling in errors.py — it fails closed BEFORE any browser starts, so
    the run never reached Flow and cannot evidence drift. Both share
    ConfigurationError's exit 11, so only the class name discriminates.
    """
    downgrade = (
        "E   gflow_cli.errors.ProfileEngineDowngradeError: Profile was written "
        "by a newer Chromium: 151.0.7922.137 vs 149.0.7827.55"
    )
    assert classify(auth_ok_before=True, pytest_rc=1, failure_text=downgrade) == DEFERRED


def test_preserve_evidence_copies_junit_under_a_stamped_name(tmp_path, monkeypatch) -> None:
    """A RED must stay triageable after the next run overwrites the JUnit file."""
    from scripts.canary import run_canary

    junit = tmp_path / "canary-junit.xml"
    junit.write_text("<testsuites/>", encoding="utf-8")
    monkeypatch.setattr(run_canary, "JUNIT_PATH", junit)
    monkeypatch.setattr(run_canary, "CANARY_HOME", tmp_path / "home")

    kept = run_canary.preserve_evidence("2026-08-20 21:05 UTC")
    assert kept is not None
    assert kept.parent == tmp_path / "home"  # outside the checkout, so a re-clone keeps it
    assert kept.exists() and kept != junit
    assert kept.read_text(encoding="utf-8") == "<testsuites/>"


def test_preserve_evidence_is_a_noop_when_pytest_wrote_nothing(tmp_path, monkeypatch) -> None:
    """A crashed pytest leaves no XML; preserving must not raise on the way to publishing."""
    from scripts.canary import run_canary

    monkeypatch.setattr(run_canary, "JUNIT_PATH", tmp_path / "absent.xml")
    monkeypatch.setattr(run_canary, "CANARY_HOME", tmp_path / "home")
    assert run_canary.preserve_evidence("2026-08-20 21:05 UTC") is None


def test_a_crashed_tier_keeps_its_output_when_no_junit_was_written(tmp_path, monkeypatch) -> None:
    """#559 2026-12-07: pytest died (0xC0000005) after 31 min and wrote no JUnit.

    Its stderr held the faulthandler traceback, the only record of where it crashed, and
    the runner discarded it. Without a JUnit the output is the evidence.
    """
    from scripts.canary import run_canary

    monkeypatch.setattr(run_canary, "JUNIT_PATH", tmp_path / "absent.xml")
    monkeypatch.setattr(run_canary, "CANARY_HOME", tmp_path / "home")

    kept = run_canary.preserve_evidence(
        "2026-12-07 03:00 UTC", "Fatal Python error: Segmentation fault\n  File x.py"
    )
    assert kept is not None and kept.parent == tmp_path / "home" and kept.suffix == ".log"
    assert "Segmentation fault" in kept.read_text(encoding="utf-8")


def test_a_tier_that_exits_without_a_junit_says_so() -> None:
    """Zero counts from a crashed pytest are not zero failures; the report must say why."""
    from scripts.canary import run_canary

    note = run_canary.run_note(RED, 3221225477, "", failed=0)
    assert "0xC0000005" in note and "not the whole result" in note
    assert run_canary.run_note(RED, 1, "", failed=2) == ""
    assert "signal 11" in run_canary.run_note(RED, -11, "", failed=0)


def test_a_crash_after_the_junit_keeps_both_files(tmp_path, monkeypatch) -> None:
    """A JUnit written before a crash at shutdown keeps the traceback alongside it."""
    from scripts.canary import run_canary

    junit = tmp_path / "canary-junit.xml"
    junit.write_text("<testsuites/>", encoding="utf-8")
    monkeypatch.setattr(run_canary, "JUNIT_PATH", junit)
    monkeypatch.setattr(run_canary, "CANARY_HOME", tmp_path / "home")

    kept = run_canary.preserve_evidence("2026-12-07 03:00 UTC", "Fatal Python error")
    assert kept is not None and kept.suffix == ".xml"
    assert "Fatal" in kept.with_suffix(".log").read_text(encoding="utf-8")


def test_a_truncated_junit_reads_as_no_result(tmp_path) -> None:
    from scripts.canary import run_canary

    junit = tmp_path / "canary-junit.xml"
    junit.write_text("<testsuites><testsuite tests=", encoding="utf-8")
    assert run_canary.parse_junit(junit) == (0, 0, 0, (), ())


def test_main_reports_a_crash_and_keeps_its_output(tmp_path, monkeypatch) -> None:
    """The wiring: main() passes the missing JUnit and the output to both helpers."""
    from scripts.canary import run_canary

    published: list[str] = []
    monkeypatch.setattr(run_canary, "JUNIT_PATH", tmp_path / "absent.xml")
    monkeypatch.setattr(run_canary, "CANARY_HOME", tmp_path / "home")
    monkeypatch.setattr(run_canary, "probe_auth", lambda _p: True)
    monkeypatch.setattr(
        run_canary, "run_tiers", lambda *_a: (3221225477, "Fatal Python error: boom", 1.0)
    )
    monkeypatch.setattr(run_canary, "load_state", lambda: {})
    monkeypatch.setattr(run_canary, "save_state", lambda _s: None)
    monkeypatch.setattr(run_canary, "rpc_drift_section", lambda write=False: "")
    monkeypatch.setattr(run_canary, "model_drift_section", lambda _p: "")
    monkeypatch.setattr(run_canary, "publish", lambda _i, _s, body, *_a: published.append(body))
    monkeypatch.setattr("sys.argv", ["run_canary", "--profile", "p", "--issue", "1"])

    assert run_canary.main() == 0
    assert "0xC0000005" in published[0]
    kept = list((tmp_path / "home").glob("canary-red-*.log"))
    assert kept and "boom" in kept[0].read_text(encoding="utf-8")


# --- council-review regression guards (PR #560) -----------------------------


def test_marker_mentioned_in_source_does_not_demote_a_real_failure() -> None:
    """The worst failure mode a canary can have: publishing drift as 'ignore me'.

    Two tests in the e2e_auth tier mention ProfileLockedError in ordinary source
    — `test_incident_quality_e2e.py:123` in an assertion message and
    `test_cancellation_e2e.py:124` in a COMMENT — and pytest echoes the failing
    function's source into its traceback. A bare substring match therefore
    classified a genuine regression in those tests as DEFERRED. Anchoring on the
    raised-exception line is what fixes it.
    """
    echoed_source = (
        "    # cannot raise ProfileLockedError here.\n"
        '>   assert lock is not None, "no ProfileLockedError (contention) bundle produced"\n'
        "E   AssertionError: no ProfileLockedError (contention) bundle produced\n"
    )
    assert not is_precondition_failure(echoed_source)
    assert classify(True, 1, echoed_source, auth_ok_after=True) == RED


def test_real_raised_precondition_is_still_deferred() -> None:
    """Control for the guard above: the genuine raised form must still match."""
    raised = "E   gflow_cli.errors.ProfileLockedError: Profile locked\n"
    assert is_precondition_failure(raised)
    assert classify(True, 1, raised) == DEFERRED


def test_all_skipped_run_is_not_green() -> None:
    """pytest exits 0 when every test skips; every e2e test skips on a missing
    profile dir. Reporting that as GREEN would pin the dashboard green forever."""
    assert classify(True, 0, "", passed=0) == DEFERRED
    assert classify(True, 0, "", passed=3) == GREEN


def test_red_arm_requires_an_explicitly_false_post_probe() -> None:
    """Guards the None-vs-False distinction: a `not auth_ok_after` regression
    would silently downgrade every RED to AUTH-EXPIRED."""
    drift = "E   gflow_cli.errors.UiSelectorDriftError: composer probe failed"
    assert classify(True, 1, drift, auth_ok_after=None) == RED
    assert classify(True, 1, drift, auth_ok_after=True) == RED
    assert classify(True, 1, drift, auth_ok_after=False) == AUTH_EXPIRED


def test_parametrize_ids_never_reach_the_published_body(tmp_path) -> None:
    """A param id can carry a filesystem path, an email, or a prompt. Reproduced
    against the real render path before the fix; this pins it shut."""
    # Assembled at runtime, not a literal: check_repo_hygiene.py forbids
    # hardcoded Windows user paths in source, and this test needs one as DATA.
    win_path = "\\".join(["C:", "Users", "someone", "AppData", "profile_denon82"])
    leaky = f"test_p[{win_path}]"
    xml = tmp_path / "j.xml"
    xml.write_text(
        '<?xml version="1.0"?><testsuites>'
        '<testsuite tests="1" failures="1" errors="0" skipped="0">'
        f'<testcase classname="tests.e2e.test_x" name="{leaky}">'
        "<failure>secret traceback</failure></testcase>"
        "</testsuite></testsuites>",
        encoding="utf-8",
    )
    _, _, _, failing, _ = parse_junit(xml)
    body = render(Result(RED, 0, 1, 0, 1.0, failing), "abc1234", "e2e_auth", "2026-08-21")
    assert "profile_denon82" not in body
    assert "secret traceback" not in body
    assert "tests.e2e.test_x::test_p" in body


def test_parse_junit_counts_error_elements(tmp_path) -> None:
    """A fixture/setup error is the common e2e failure shape; it must count as
    failed, not inflate `passed`."""
    xml = tmp_path / "j.xml"
    xml.write_text(
        '<?xml version="1.0"?><testsuites>'
        '<testsuite tests="2" failures="0" errors="1" skipped="0">'
        '<testcase classname="t" name="ok"/>'
        '<testcase classname="t" name="boom"><error>setup failed</error></testcase>'
        "</testsuite></testsuites>",
        encoding="utf-8",
    )
    passed, failed, skipped, failing, _ = parse_junit(xml)
    assert (passed, failed, skipped) == (1, 1, 0)
    assert failing == ("t::boom",)


def test_parse_junit_aggregates_multiple_suites(tmp_path) -> None:
    xml = tmp_path / "j.xml"
    xml.write_text(
        '<?xml version="1.0"?><testsuites>'
        '<testsuite tests="2" failures="1" errors="0" skipped="0">'
        '<testcase classname="a" name="ok"/>'
        '<testcase classname="a" name="bad"><failure>x</failure></testcase></testsuite>'
        '<testsuite tests="1" failures="0" errors="0" skipped="0">'
        '<testcase classname="b" name="ok2"/></testsuite>'
        "</testsuites>",
        encoding="utf-8",
    )
    passed, failed, _, failing, _ = parse_junit(xml)
    assert (passed, failed) == (2, 1)
    assert failing == ("a::bad",)


def test_sync_refuses_a_dirty_tree_and_reports_rather_than_dying(monkeypatch) -> None:
    """A dirty tree must publish DEFERRED, not exit silently — silence is
    indistinguishable from 'the machine was off'."""
    from scripts.canary import run_canary

    calls: list[list[str]] = []

    class _Proc:
        def __init__(self, out: str = "", rc: int = 0) -> None:
            self.stdout, self.returncode = out, rc

    def fake_run(cmd, env=None, timeout=None):  # noqa: ANN001, ANN202
        calls.append(cmd)
        return _Proc(out="?? stray.txt" if cmd[:3] == ["git", "status", "--porcelain"] else "")

    monkeypatch.setattr(run_canary, "_run", fake_run)
    reason = run_canary.sync_to_develop()
    assert reason is not None and "local modifications" in reason
    assert not any("checkout" in c for c in calls), "must not touch the tree it refused"


def test_tier_run_captures_logs_into_the_junit(monkeypatch, tmp_path) -> None:
    """The tier must run pytest with ``junit_logging=all`` (#559/#561).

    A RED publishes only the failing test's NAME, and the preserved JUnit
    carries only the traceback. But the traceback of an auth 401 cannot say
    WHICH cookie carrier failed — and the answer is already logged, by
    ``client.context_cookie_state`` (the #222 diagnostic), which pytest
    captures and then discards. Without this flag every overnight RED is
    untriageable by construction: the one line that decides it is thrown away
    at the moment it is produced, and the failure only occurs unattended.
    """
    from scripts.canary import run_canary

    calls: list[list[str]] = []

    class _Proc:
        def __init__(self) -> None:
            self.stdout, self.stderr, self.returncode = "", "", 0

    def fake_run(cmd, env=None, timeout=None):  # noqa: ANN001, ANN202
        calls.append(cmd)
        return _Proc()

    monkeypatch.setattr(run_canary, "_run", fake_run)
    # run_tiers unlinks the JUnit first; the real path is the last run's only evidence.
    monkeypatch.setattr(run_canary, "JUNIT_PATH", tmp_path / "canary-junit.xml")
    run_canary.run_tiers("denon82", "e2e_auth")

    argv = calls[0]
    assert "-o" in argv, "no pytest -o override present"
    assert argv[argv.index("-o") + 1] == "junit_logging=all"


# --- failure-set continuity (#559) -------------------------------------------
#
# RED is correct and must not be demoted — the module docstring is emphatic that
# demoting a real regression under an ignore-me label is how the signal dies. But a
# red that has been IDENTICAL for three nights says something a fresh red does not,
# and the canary was throwing that away: every run posted the same comment, so a
# standing condition and brand-new drift looked the same. These pin the distinction.


def test_a_first_ever_failure_set_is_not_called_a_streak() -> None:
    state, note = continuity(None, ("tests.a::test_x",))
    assert state["runs"] == 1
    assert "consecutive" not in note


def test_an_unchanged_failure_set_counts_up_and_says_so() -> None:
    state, _ = continuity(None, ("tests.a::test_x", "tests.b::test_y"))
    for expected in (2, 3):
        state, note = continuity(
            state, ("tests.b::test_y", "tests.a::test_x")
        )  # order must not matter
        assert state["runs"] == expected
    assert "3 consecutive runs" in note
    assert "standing condition" in note


def test_a_changed_failure_set_resets_the_count_and_flags_it_as_new() -> None:
    state, _ = continuity(None, ("tests.a::test_x",))
    state, _ = continuity(state, ("tests.a::test_x",))
    assert state["runs"] == 2
    state, note = continuity(state, ("tests.a::test_x", "tests.c::test_z"))
    assert state["runs"] == 1
    assert "changed" in note.lower()


def test_a_green_run_clears_the_streak() -> None:
    state, _ = continuity(None, ("tests.a::test_x",))
    state, note = continuity(state, ())
    assert state["runs"] == 0 and note == ""


def test_the_streak_note_reaches_the_rendered_report() -> None:
    result = Result(RED, passed=1, failed=1, failing=("tests.a::test_x",))
    body = render(result, "abc1234", "e2e_auth", "2026-09-13 02:00 UTC", streak_note="UNCHANGED x4")
    assert "UNCHANGED x4" in body
    # The old flat line must not survive alongside it, or the report says both
    # "triage at your convenience" and "this has been broken for four nights".
    assert "Triage at your convenience" not in body


def test_render_without_a_streak_note_keeps_the_original_line() -> None:
    result = Result(RED, passed=1, failed=1, failing=("tests.a::test_x",))
    assert "Triage at your convenience" in render(result, "abc1234", "e2e_auth", "stamp")


def test_state_round_trips(tmp_path: Path) -> None:
    path = tmp_path / "canary-state.json"
    assert load_state(path) is None  # nothing yet is not an error
    save_state({"fingerprint": "abc", "runs": 3}, path)
    assert load_state(path) == {"fingerprint": "abc", "runs": 3}


@pytest.mark.parametrize("junk", ["", "{", "[]", "null"])
def test_a_corrupt_state_file_degrades_to_no_continuity(tmp_path: Path, junk: str) -> None:
    """The nightly run must never die because a disposable cache went bad."""
    path = tmp_path / "canary-state.json"
    path.write_text(junk, encoding="utf-8")
    assert load_state(path) is None


def test_save_state_survives_an_unwritable_path(tmp_path: Path) -> None:
    save_state({"runs": 1}, tmp_path / "no" / "such" / "dir" / "s.json")  # must not raise


def test_continuity_tolerates_a_hand_edited_state(tmp_path: Path) -> None:
    """`runs` arriving as a string, or missing, must not crash the report."""
    state, note = continuity({"fingerprint": "x", "runs": "not-a-number"}, ("t::a",))
    assert state["runs"] == 1 and note == ""


def test_the_project_reaches_the_e2e_child(monkeypatch: pytest.MonkeyPatch) -> None:
    """#1083: the migrated selector-drift e2e needs a project id; without one it skips,
    and an all-skipped drift check is the probe that watched nothing again."""
    from scripts.canary.run_canary import _child_env

    monkeypatch.delenv("GFLOW_CLI_E2E_PROJECT", raising=False)
    assert _child_env("p", "proj-1")["GFLOW_CLI_E2E_PROJECT"] == "proj-1"
    assert "GFLOW_CLI_E2E_PROJECT" not in _child_env("p", "")


def test_a_stale_session_is_renewed_before_it_is_called_expired(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """2026-10-22..24: denon82 read AUTH-EXPIRED three nights running, yet a browser run
    the same day refreshed its cookies and `auth status` then passed. `gflow auth renew`
    does that refresh headlessly at $0, so the canary renews once before giving up."""
    from scripts.canary import run_canary

    calls: list[list[str]] = []
    status_results = iter([1, 0])

    class _Proc:
        def __init__(self, rc: int) -> None:
            self.returncode = rc

    def fake_run(cmd: list[str], **_k: object) -> _Proc:
        calls.append(cmd[3:5])
        return _Proc(next(status_results) if cmd[4] == "status" else 0)

    monkeypatch.setattr(run_canary, "_run", fake_run)
    assert run_canary.probe_auth("p") is True
    assert calls == [["auth", "status"], ["auth", "renew"], ["auth", "status"]]


def test_a_session_renew_cannot_fix_is_still_expired(monkeypatch: pytest.MonkeyPatch) -> None:
    from scripts.canary import run_canary

    class _Proc:
        returncode = 1

    monkeypatch.setattr(run_canary, "_run", lambda *_a, **_k: _Proc())
    assert run_canary.probe_auth("p") is False


# --- a profile lock must not hide a real failure (#559, 2026-12-08) ----------

_LOCK_CASE_TEXT = (
    "E           PermissionError: [Errno 13] Permission denied\n"
    "E           gflow_cli.errors.ProfileLockedError: Profile locked: profile is locked\n"
)
_DRIFT_CASE_TEXT = (
    "E   gflow_cli.errors.UiSelectorDriftError: Flow UI selector drift: migrated video upscale\n"
)


def _mixed_junit(tmp_path: Path) -> Path:
    """The 2026-12-08 dry-run shape: lock failures beside real ones, one name parametrized."""
    xml = tmp_path / "j.xml"
    xml.write_text(
        '<?xml version="1.0"?><testsuites><testsuite tests="5" failures="4" errors="0" '
        'skipped="0">'
        '<testcase classname="tests.e2e.test_a" name="test_ok"/>'
        '<testcase classname="tests.e2e.test_lock" name="test_locked">'
        f'<failure message="lock">{_LOCK_CASE_TEXT}</failure></testcase>'
        '<testcase classname="tests.e2e.test_up" name="test_drift">'
        f'<failure message="drift">{_DRIFT_CASE_TEXT}</failure></testcase>'
        '<testcase classname="tests.e2e.test_win" name="test_place[a]">'
        f'<failure message="lock">{_LOCK_CASE_TEXT}</failure></testcase>'
        '<testcase classname="tests.e2e.test_win" name="test_place[b]">'
        '<failure message="AssertionError: window off-screen">E   AssertionError: off</failure>'
        "</testcase></testsuite></testsuites>",
        encoding="utf-8",
    )
    return xml


def test_parse_junit_separates_profile_preconditions_per_test(tmp_path: Path) -> None:
    """Classified per test case, not over the whole output; a name with one real case is real."""
    passed, failed, _, real, precondition = parse_junit(_mixed_junit(tmp_path))
    assert (passed, failed) == (1, 4)
    assert real == ("tests.e2e.test_up::test_drift", "tests.e2e.test_win::test_place")
    assert precondition == ("tests.e2e.test_lock::test_locked",)


def test_a_lock_beside_a_real_failure_is_red_not_deferred() -> None:
    """2026-12-08: 6 lock failures demoted 9 real ones (upscale drift, i2i timeout) to
    DEFERRED, the one label that says 'ignore me'."""
    combined = f"{_LOCK_CASE_TEXT}\n{_DRIFT_CASE_TEXT}"
    real = ("tests.e2e.test_up::test_drift",)
    assert classify(True, 1, combined, auth_ok_after=True, real_failures=real) == RED


def test_only_lock_failures_stay_deferred() -> None:
    assert classify(True, 1, _LOCK_CASE_TEXT, real_failures=()) == DEFERRED


def test_a_junit_of_only_preconditions_is_deferred_whatever_the_output_says() -> None:
    """The JUnit is the per-test record; the output may not carry the raised line."""
    locked = ("tests.e2e.test_lock::test_locked",)
    assert classify(True, 1, "", real_failures=(), precondition_failures=locked) == DEFERRED


def _run_main(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    junit: Path,
    probes: list[bool | None],
) -> tuple[list[tuple[str, str]], list[object]]:
    """main() against a JUnit under tmp_path; returns (published (state, body), saved states)."""
    from scripts.canary import run_canary

    published: list[tuple[str, str]] = []
    saved: list[object] = []
    answers = iter(probes)
    monkeypatch.setattr(run_canary, "JUNIT_PATH", junit)
    monkeypatch.setattr(run_canary, "CANARY_HOME", tmp_path / "home")
    monkeypatch.setattr(run_canary, "probe_auth", lambda _p: next(answers))
    monkeypatch.setattr(run_canary, "run_tiers", lambda *_a: (1, _LOCK_CASE_TEXT, 1.0))
    monkeypatch.setattr(run_canary, "load_state", lambda: {"fingerprint": "abc", "runs": 3})
    monkeypatch.setattr(run_canary, "save_state", saved.append)
    monkeypatch.setattr(run_canary, "preserve_evidence", lambda *_a: None)
    monkeypatch.setattr(run_canary, "rpc_drift_section", lambda write=False: "")
    monkeypatch.setattr(run_canary, "model_drift_section", lambda _p: "")
    monkeypatch.setattr(
        run_canary, "publish", lambda _i, state, body, *_a: published.append((state, body))
    )
    monkeypatch.setattr("sys.argv", ["run_canary", "--profile", "p", "--issue", "559"])
    assert run_canary.main() == 0
    return published, saved


def _drift_junit(tmp_path: Path) -> Path:
    xml = tmp_path / "drift.xml"
    xml.write_text(
        '<?xml version="1.0"?><testsuites><testsuite tests="1" failures="1" errors="0" '
        'skipped="0"><testcase classname="tests.e2e.test_up" name="test_drift">'
        f'<failure message="drift">{_DRIFT_CASE_TEXT}</failure></testcase>'
        "</testsuite></testsuites>",
        encoding="utf-8",
    )
    return xml


def test_main_reports_real_failures_and_notes_preconditions_apart(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    published, _ = _run_main(tmp_path, monkeypatch, _mixed_junit(tmp_path), [True, True])
    state, body = published[0]
    assert state == RED
    failing, _, noted = body.partition("**Not run (profile precondition):**")
    assert "test_up::test_drift" in failing and "test_win::test_place" in failing
    assert "test_lock::test_locked" in noted and "test_lock::test_locked" not in failing


def test_a_red_with_a_locked_test_leaves_the_streak_alone(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The locked test drops out of the fingerprint, so a streak update would reset the count
    and call an unchanged red 'new'. The run cannot say whether the set changed."""
    published, saved = _run_main(tmp_path, monkeypatch, _mixed_junit(tmp_path), [True, True])
    assert published[0][0] == RED
    assert saved == []
    assert "changed" not in published[0][1].lower()


def test_an_auth_expired_run_with_failures_leaves_the_streak_alone(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Session rot learned nothing about Flow, whatever tests it failed."""
    published, saved = _run_main(tmp_path, monkeypatch, _drift_junit(tmp_path), [True, False])
    assert published[0][0] == AUTH_EXPIRED
    assert saved == []


def test_a_locked_post_probe_does_not_turn_a_red_into_auth_expired(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """probe_auth answers None when the profile is locked: no verdict about the session."""
    published, _ = _run_main(tmp_path, monkeypatch, _drift_junit(tmp_path), [True, None])
    assert published[0][0] == RED


def test_a_locked_pre_probe_is_deferred_not_auth_expired(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    published, saved = _run_main(tmp_path, monkeypatch, tmp_path / "absent.xml", [None])
    state, body = published[0]
    assert state == DEFERRED
    assert "locked" in body
    assert saved == []


def test_probe_auth_reads_exit_11_as_no_verdict_and_does_not_renew(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """`gflow auth status` exits 11 (ConfigurationError, including ProfileLockedError) when it
    cannot open the profile; that says nothing about the session, and renew would hit the
    same lock."""
    from scripts.canary import run_canary

    calls: list[str] = []

    class _Proc:
        returncode = 11

    def fake_run(cmd: list[str], **_k: object) -> _Proc:
        calls.append(cmd[4])
        return _Proc()

    monkeypatch.setattr(run_canary, "_run", fake_run)
    assert run_canary.probe_auth("p") is None
    assert calls == ["status"]
