"""E2E: project create past flow.google.com's home walkthrough.

Binds ``tests/features/home_walkthrough_new_project.feature`` (``@e2e @e2e_auth``), see
``docs/E2E_TESTING.md`` § BDD-bound e2e. The CLI runs against the live home::

    GFLOW_CLI_E2E_PROFILE=<profile> uv run pytest -m e2e \\
        tests/e2e/test_home_walkthrough_new_project_bdd.py -v

Cost: $0 in credits. It leaves one empty project titled ``gflow-e2e-864-walkthrough-*``.
"""

from __future__ import annotations

import asyncio
from pathlib import Path
from typing import Any

import pytest
from pytest_bdd import given, scenarios, then, when

from gflow_cli.config import reset_settings
from tests.e2e._home_tab import show_home_walkthrough
from tests.e2e.test_project_create_e2e import _UUID, _gflow, _title

scenarios("../features/home_walkthrough_new_project.feature")


@pytest.fixture(autouse=True)
def _auto_host(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("GFLOW_CLI_FLOW_HOST", raising=False)
    reset_settings()


@given("a profile on which Flow's home walkthrough is open and has never been ended")
def _walkthrough_up(e2e_profile_dir: Path) -> None:
    asyncio.run(show_home_walkthrough(e2e_profile_dir))


@when('the user runs "gflow project create"', target_fixture="created")
def _create(e2e_env: dict[str, str]) -> dict[str, Any]:
    # A browserless create would pass without ever meeting the tour. Set in place: copying
    # the mapping would drop its redaction.
    e2e_env["GFLOW_CLI_WIRE_WRITES"] = "0"
    return _gflow(e2e_env, "project", "create", "--name", _title("walkthrough"))


@then("the command succeeds and returns the new project's id")
def _returns_id(created: dict[str, Any]) -> None:
    assert _UUID.fullmatch(created["project_id"]), created
    print(f"created project {created['project_id']}")
