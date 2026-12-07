"""Live proof that instruction cards are refused on flow.google.com with exit 36 (#1812).

On an account served flow.google.com, gflow cannot drive instruction cards yet: the card
read goes through the labs.google brief route, which answered 404 (exit 7) there. These
tests drive the real client and check that every door now stops with exit 36
(``charged: no``) before that read: ``gflow instructions list``, its MCP twin, and a
``gflow movie run`` whose second scene carries a card, which must stop before scene 1.

A profile Flow serves labs.google lists its cards instead; the test then skips, since
the refusal is not reachable there. **Cost: $0.** The movie run is also capped at
``--max-credits 0``, so a regression is refused by the cap instead of billing a clip.
Opt-in: ``-m e2e_auth`` with ``GFLOW_CLI_E2E_PROFILE`` and ``GFLOW_CLI_E2E_PROJECT``.
"""

from __future__ import annotations

import asyncio
import json
import os
from pathlib import Path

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


async def test_cli_instructions_list_refuses_flow_google_com(e2e_profile_dir: Path) -> None:
    del e2e_profile_dir  # selects the real authenticated gflow home
    args = ["instructions", "list", "--project", _project(), "--profile", _profile(), "--json"]
    code, stdout = await _invoke(args)
    if code == 0:
        pytest.skip(_LABS_SKIP)
    assert code == 36, stdout
    error = json.loads(stdout)["error"]
    assert error["type"].endswith("/flow-host-migrated"), error
    assert (error["charged"], error["next_action"]) == ("no", "none"), error


async def test_mcp_instructions_list_refuses_flow_google_com(e2e_profile_dir: Path) -> None:
    from gflow_cli.mcp import tools

    del e2e_profile_dir
    result = await tools.gflow_instructions_list(project=_project(), profile=_profile())
    if result.get("status") == "ok":
        pytest.skip(_LABS_SKIP)
    error = result["error"]
    assert error["type"].endswith("/flow-host-migrated"), result
    assert (error["charged"], error["next_action"]) == ("no", "none"), result


async def test_cli_movie_run_with_a_card_stops_before_scene_one(
    e2e_profile_dir: Path, tmp_path: Path
) -> None:
    del e2e_profile_dir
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
    # Also exit 36 on a profile served labs.google under the default ``auto`` host: scene 1
    # (text-to-video in a project) would switch the run to flow.google.com before the card.
    assert code == 36, stdout
    assert not list(out_dir.rglob("*.mp4")), "no clip may be generated before the refusal"
