"""#1767 live: the composer's "not offered" refusal names the RUNNING profile's date.

On flow.google.com, a requested model the settings pane's menu leaves out stops the run
before submit (exit 11, charged no), and the message names the retirement date from the
catalog snapshot of the profile the run uses. The test writes a fresh snapshot carrying a
sentinel date on the e2e profile only, runs with ``GFLOW_CLI_PROFILE`` naming another
profile (so the default profile is not the running one), and asserts the sentinel.

Zero credits by construction: ``--max-credits 1`` refuses an offered model at Flow's quote
(exit 45, before submit), and a route backstop aborts any video submit RPC the page sends.
A model the e2e profile's menu offers is skipped with that reason; at least one requested
model must be absent from the menu for the refusal to be observable at all.

Needs ``GFLOW_CLI_E2E_PROFILE`` (a non-default, signed-in profile) and
``GFLOW_CLI_E2E_PROJECT`` (an existing flow.google.com project on it).
"""

from __future__ import annotations

import asyncio
import json
import os
from collections.abc import Iterator
from datetime import UTC, date, datetime
from pathlib import Path
from typing import Any

import pytest
from click.testing import CliRunner

from gflow_cli import config
from gflow_cli.api.model_catalog import FAMILY_KEY, CatalogSnapshot, FamilySnapshot
from gflow_cli.api.transports.ui_automation import UiAutomationTransport
from gflow_cli.cli import main
from gflow_cli.mcp import tools as mcp_tools
from gflow_cli.services import model_catalog as svc

from .conftest import missing_fixture

# The video tier, though it spends nothing: capped at 1 credit, and submits are aborted.
pytestmark = [pytest.mark.e2e, pytest.mark.e2e_video]

_SENTINEL = date(2031, 1, 2)
_NOT_RUNNING = "e2e-not-the-running-profile"
_PROMPT = "a single red paper kite above a quiet beach"
_VIDEO_RPCS = ("YhhmEf", "eb1hJf", "MZZa6b", "nprQif")
# CLI spelling, MCP spelling. Retiring models first: they are the likeliest to be gone.
_MODELS = [
    ("veo-quality", "veo_3_1_quality"),
    ("veo-fast", "veo_3_1_fast"),
    ("omni-flash", "omni_flash"),
    ("veo-lite", "veo_3_1_lite"),
    ("omni-1.2", "omni_1_2_flash"),
]


@pytest.fixture
def running(e2e_profile_dir: Path, e2e_env: dict[str, str]) -> Iterator[dict[str, Any]]:
    """A sentinel snapshot on the running profile, restored afterwards."""
    if os.environ.get("GFLOW_CLI_E2E_RUN_VIDEO", "") != "1":
        pytest.skip("set GFLOW_CLI_E2E_RUN_VIDEO=1 (capped at 1 credit; submits are aborted)")
    project = os.environ.get("GFLOW_CLI_E2E_PROJECT", "").strip()
    if not project:
        missing_fixture("set GFLOW_CLI_E2E_PROJECT to an existing flow.google.com project")
    path = e2e_profile_dir / svc.SNAPSHOT_FILENAME
    saved = path.read_bytes() if path.exists() else None
    snapshot = CatalogSnapshot(
        observed_at=datetime.now(UTC).replace(microsecond=0),
        families=tuple(FamilySnapshot(key, _SENTINEL) for key in FAMILY_KEY.values()),
    )
    assert svc.save_snapshot(e2e_profile_dir, snapshot)
    env = dict(e2e_env)
    env["GFLOW_CLI_PROFILE"] = _NOT_RUNNING  # the default profile is not the running one
    try:
        yield {
            "profile": e2e_profile_dir.name.removeprefix("profile_"),
            "project": project,
            "env": env,
        }
    finally:
        if saved is None:
            path.unlink(missing_ok=True)
        else:
            path.write_bytes(saved)


@pytest.fixture
def submits(monkeypatch: pytest.MonkeyPatch) -> list[str]:
    """Abort, and record, any video submit RPC the composer page sends."""
    original = UiAutomationTransport.setup
    attempts: list[str] = []

    async def guarded_setup(
        transport: UiAutomationTransport, profile_dir: Path, *, page: Any = None
    ) -> None:
        await original(transport, profile_dir, page=page)
        active = transport._page  # noqa: SLF001 - install a real browser route guard
        assert active is not None

        async def guard(route: Any) -> None:
            body = route.request.post_data or ""
            marker = next((r for r in _VIDEO_RPCS if r in route.request.url + body), None)
            if marker is None:
                await route.continue_()
                return
            attempts.append(marker)
            await route.abort()

        await active.route("**/batchexecute**", guard)

    monkeypatch.setattr(UiAutomationTransport, "setup", guarded_setup)
    return attempts


def _skip_if_offered(exit_code: int, model: str, detail: str) -> None:
    if exit_code == 45:
        pytest.skip(f"the running profile's menu offers {model} (quote refused at the cap)")
    assert exit_code == 11, detail


@pytest.mark.parametrize(("cli_model", "mcp_model"), _MODELS)
def test_e2e_cli_refusal_names_the_running_profiles_date(
    running: dict[str, Any], submits: list[str], cli_model: str, mcp_model: str
) -> None:
    del mcp_model
    config.reset_settings()
    args = ["video", "t2v", _PROMPT, "--profile", running["profile"]]
    args += ["--project", running["project"], "--model", cli_model]
    args += ["--max-credits", "1", "--json"]
    result = CliRunner().invoke(main, args, env=running["env"])
    error = json.loads(result.stdout or "{}").get("error") or {}

    _skip_if_offered(result.exit_code, cli_model, result.output)
    assert "is not offered" in error["detail"], error
    assert f"leaving on {_SENTINEL.isoformat()}" in error["detail"], error
    assert error["charged"] == "no"
    assert submits == []


@pytest.mark.parametrize(("cli_model", "mcp_model"), _MODELS)
def test_e2e_mcp_refusal_names_the_running_profiles_date(
    running: dict[str, Any],
    submits: list[str],
    monkeypatch: pytest.MonkeyPatch,
    cli_model: str,
    mcp_model: str,
) -> None:
    del cli_model
    for key, value in running["env"].items():
        monkeypatch.setenv(key, value)
    config.reset_settings()
    result = asyncio.run(
        mcp_tools.gflow_generate_video(
            prompt=_PROMPT,
            mode="t2v",
            model=mcp_model,
            max_credits=1,
            profile=running["profile"],
            project=running["project"],
            wait=True,
        )
    )
    error = result.get("error") or {}

    _skip_if_offered(error.get("exit_code", 0), mcp_model, str(result))
    assert "is not offered" in error["detail"], error
    assert f"leaving on {_SENTINEL.isoformat()}" in error["detail"], error
    assert error["charged"] == "no"
    assert submits == []
