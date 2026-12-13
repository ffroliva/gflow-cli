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


def test_account_capability():
    pytest.skip("Flow does not offer 1080p video export on this account's plan")


def test_opt_in():
    pytest.skip("needs a profile where Flow disables Extend (GFLOW_CLI_E2E_EXTEND_DISABLED=1)")
"""


@pytest.mark.parametrize(
    ("run_video", "outcomes"),
    [
        ("1", {"errors": 1, "failed": 2, "skipped": 2}),
        ("0", {"skipped": 5}),
    ],
)
def test_only_a_paid_run_fails_on_a_missing_fixture(
    pytester: pytest.Pytester,
    monkeypatch: pytest.MonkeyPatch,
    run_video: str,
    outcomes: dict[str, int],
) -> None:
    monkeypatch.setenv("GFLOW_CLI_E2E_RUN_VIDEO", run_video)
    pytester.syspathinsert(_ROOT)
    pytester.makeconftest("from tests.e2e.conftest import pytest_runtest_makereport")
    pytester.makepyfile(_TESTS)

    pytester.runpytest_inprocess("-p", "no:cacheprovider").assert_outcomes(**outcomes)
