"""Live proof that instruction cards are refused on flow.google.com with exit 36 (#1812).

On an account served flow.google.com, gflow cannot drive instruction cards yet: the card
read (labs.google ``projectInitialData``) answered 404 there, and the card write
(``agentInfo``) needs a labs.google session token such an account does not have (exit 3,
measured 2026-12-07). These tests drive the real client and check that every door now
stops with exit 36 (``charged: no``) before either call: ``gflow instructions list`` and
``toggle-mode``, their MCP twins, and a ``gflow movie run`` whose second scene carries a
card, which must stop before scene 1.

A profile Flow serves labs.google drives its cards instead; each test then skips, since
the refusal is not reachable there. **Cost: $0.** The movie run is also capped at
``--max-credits 0``, so a regression is refused by the cap instead of billing a clip.
Opt-in: ``-m e2e_auth`` with ``GFLOW_CLI_E2E_PROFILE`` and ``GFLOW_CLI_E2E_PROJECT``.
"""

from __future__ import annotations

import asyncio
import json
import os
from pathlib import Path
from typing import Any

import pytest
from click.testing import CliRunner

pytestmark = [pytest.mark.e2e, pytest.mark.e2e_auth]

_LABS_SKIP = "Flow served this profile labs.google, where instruction cards are driven"


def _project() -> str:
    project = os.environ.get("GFLOW_CLI_E2E_PROJECT", "").strip()
    if not project:
        pytest.skip("GFLOW_CLI_E2E_PROJECT must name an existing Flow project id")
    return project


def _profile() -> str:
    return os.environ["GFLOW_CLI_E2E_PROFILE"].strip()


async def _invoke(args: list[str]) -> tuple[int, str]:
    from gflow_cli.cli import main

    # The command runs its own event loop, so it is invoked off this test's loop.
    result = await asyncio.to_thread(CliRunner().invoke, main, args)
    return result.exit_code, result.stdout


async def _list_refusal() -> dict[str, Any]:
    """The refusal of a $0 card read; skips when Flow served this profile labs.google."""
    args = ["instructions", "list", "--project", _project(), "--profile", _profile(), "--json"]
    code, stdout = await _invoke(args)
    if code == 0:
        pytest.skip(_LABS_SKIP)
    assert code == 36, stdout
    return json.loads(stdout)["error"]


def _assert_refused(error: dict[str, Any], route: str) -> None:
    assert error["type"].endswith("/flow-host-migrated"), error
    assert (error["charged"], error["next_action"]) == ("no", "none"), error
    assert error["route"] == route, error


async def test_cli_instructions_list_refuses_flow_google_com(e2e_profile_dir: Path) -> None:
    del e2e_profile_dir  # selects the real authenticated gflow home
    _assert_refused(await _list_refusal(), "projectInitialData")


async def test_mcp_instructions_list_refuses_flow_google_com(e2e_profile_dir: Path) -> None:
    from gflow_cli.mcp import tools

    del e2e_profile_dir
    result = await tools.gflow_instructions_list(project=_project(), profile=_profile())
    if result.get("status") == "ok":
        pytest.skip(_LABS_SKIP)
    _assert_refused(result["error"], "projectInitialData")


async def test_cli_toggle_mode_refuses_flow_google_com_before_any_patch(
    e2e_profile_dir: Path,
) -> None:
    del e2e_profile_dir
    await _list_refusal()  # skips on labs.google, where toggle-mode would really PATCH
    args = ["instructions", "toggle-mode", "--on", "--project", _project()]
    code, stdout = await _invoke([*args, "--profile", _profile()])
    # Exit 3 (AisandboxAuthError) would mean the PATCH was attempted.
    assert code == 36, stdout


async def test_mcp_toggle_mode_refuses_flow_google_com_before_any_patch(
    e2e_profile_dir: Path,
) -> None:
    from gflow_cli.mcp import tools

    del e2e_profile_dir
    await _list_refusal()
    result = await tools.gflow_instructions_toggle_mode(
        project=_project(), enabled=True, profile=_profile()
    )
    _assert_refused(result["error"], "agentInfo")


async def test_cli_movie_run_with_a_card_stops_before_scene_one(
    e2e_profile_dir: Path, tmp_path: Path
) -> None:
    del e2e_profile_dir
    await _list_refusal()  # exit 36 is asserted only on a profile served flow.google.com
    manifest = tmp_path / "movie.toml"
    manifest.write_text(
        f'title = "refusal"\nproject = "{_project()}"\n'
        '[[scenes]]\nid = "s1"\naction = "a teal origami crane on a table"\n'
        '[[scenes]]\nid = "s2"\naction = "the crane unfolds"\n'
        '[[scenes.instructions.card]]\ntitle = "Look"\ntext = "Warm grade."\n',
        encoding="utf-8",
    )
    out_dir = tmp_path / "out"
    args = ["movie", "run", str(manifest), "--profile", _profile(), "--max-credits", "0"]
    code, stdout = await _invoke([*args, "--out-dir", str(out_dir)])
    assert code == 36, stdout
    assert not list(out_dir.rglob("*.mp4")), "no clip may be generated before the refusal"
