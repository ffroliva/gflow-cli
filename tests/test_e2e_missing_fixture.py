"""A paid e2e run (``GFLOW_CLI_E2E_RUN_VIDEO=1``) must not skip for a missing fixture.

A skip exits 0, so a paid run that never reached its test reads as a pass. The rule is
the report hook in ``tests/e2e/conftest.py``, so it covers every e2e module.
"""

from __future__ import annotations

from pathlib import Path

import pytest

pytest_plugins = ["pytester"]

_ROOT = Path(__file__).parents[1]

_TESTS = """
import pytest


@pytest.fixture
def profile():
    pytest.skip("E2E tests require GFLOW_CLI_E2E_PROFILE")


def test_fixture_env_in_setup(profile):
    pass


def test_fixture_env_in_the_test():
    pytest.skip("GFLOW_CLI_E2E_PROJECT must be set (see module doc)")


def test_profile_directory():
    pytest.skip("profile dir not found: C:/x/profile_y")


def test_profile_without_session():
    pytest.skip("profile not found: C:/x/profile_y. Run `gflow auth login`")


def test_opt_in_that_names_a_fixture():
    pytest.skip("set GFLOW_CLI_E2E_RUN_CHARACTER=1, then GFLOW_CLI_E2E_CHARACTER_PROJECT")


def test_other_fixture_variable():
    pytest.skip("GFLOW_CLI_E2E_MEDIA_ID and GFLOW_CLI_E2E_PROJECT must be set")


def test_fixture_variable_sharing_a_prefix():
    pytest.skip("set GFLOW_CLI_E2E_CHARACTER_PROJECT to a project with saved characters")


def test_account_capability():
    pytest.skip("Flow does not offer 1080p video export on this account's plan")


def test_opt_in():
    pytest.skip("needs a profile where Flow disables Extend (GFLOW_CLI_E2E_EXTEND_DISABLED=1)")
"""


_FIXTURE_SKIPS = {
    "test_fixture_env_in_setup",
    "test_fixture_env_in_the_test",
    "test_profile_directory",
    "test_profile_without_session",
    "test_other_fixture_variable",
    "test_fixture_variable_sharing_a_prefix",
}
_OTHER_SKIPS = {"test_account_capability", "test_opt_in_that_names_a_fixture", "test_opt_in"}


@pytest.mark.parametrize(("run_video", "failing"), [("1", _FIXTURE_SKIPS), ("0", set())])
def test_only_a_paid_run_fails_on_a_missing_fixture(
    pytester: pytest.Pytester,
    monkeypatch: pytest.MonkeyPatch,
    run_video: str,
    failing: set[str],
) -> None:
    monkeypatch.setenv("GFLOW_CLI_E2E_RUN_VIDEO", run_video)
    # CI puts basetemp inside the repo. Without its own ini the inner session takes the
    # repo's rootdir, addopts and sharding conftest, and deselects its own tests.
    pytester.makeini("[pytest]")
    pytester.syspathinsert(_ROOT)
    pytester.makeconftest("from tests.e2e.conftest import pytest_runtest_makereport")
    pytester.makepyfile(_TESTS)

    _, skipped, failed = pytester.inline_run("-p", "no:cacheprovider").listoutcomes()

    assert {report.nodeid.rpartition("::")[2] for report in failed} == failing
    assert {report.nodeid.rpartition("::")[2] for report in skipped} == (
        _FIXTURE_SKIPS | _OTHER_SKIPS
    ) - failing
