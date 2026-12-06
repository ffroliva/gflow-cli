"""A refused project title stops the installed CLI before any Flow request (#1808).

The wheel is installed in a fresh venv and run as a subprocess against a per-test home that
holds a signed-out profile directory, so the commands would otherwise go on to open a
browser. A title carrying a bidi override exits 2 with ``bad-parameter`` instead, and the
home is byte-for-byte unchanged: no catalog, no incident bundle, no browser profile files.
No browser, no Flow account, no credits, no network.
"""

from __future__ import annotations

import json
import os
import subprocess
from pathlib import Path

import pytest

from tests.e2e.conftest import InstalledGFlow

pytestmark = [pytest.mark.e2e, pytest.mark.e2e_config]

MARKER = "SEEDED-MARKER-1808"
BAD = f"{MARKER}‮evil"

MAKE_PROFILE = """
from gflow_cli.auth import profile_dir
profile_dir("probe").mkdir(parents=True)
"""


def _snapshot(home: Path) -> dict[str, bytes]:
    return {str(p.relative_to(home)): p.read_bytes() for p in home.rglob("*") if p.is_file()}


@pytest.fixture
def env(installed_gflow: InstalledGFlow, tmp_path: Path) -> dict[str, str]:
    home = tmp_path / "home"
    home.mkdir()
    clean = {
        k: v
        for k, v in os.environ.items()
        if not k.upper().startswith(("GFLOW", "FLOW_CLI_")) and k.upper() != "PYTHONPATH"
    }
    clean.update(
        GFLOW_CLI_HOME=str(home),
        GFLOW_CLI_UPDATE_CHECK="0",
        GFLOW_CLI_TELEMETRY="0",
        PYTHONUTF8="1",
    )
    subprocess.run(
        [str(installed_gflow.python), "-c", MAKE_PROFILE], env=clean, check=True, timeout=60
    )
    return clean


@pytest.mark.parametrize(
    ("args", "field"),
    [
        (["project", "create", "--name", BAD], "title"),
        (["video", "t2v", "a tram at dusk", "--project-name", BAD], "project_name"),
    ],
    ids=["project-create", "video-t2v"],
)
@pytest.mark.parametrize("json_mode", [True, False], ids=["json", "text"])
def test_a_refused_title_exits_2_before_any_flow_request(
    installed_gflow: InstalledGFlow,
    env: dict[str, str],
    args: list[str],
    field: str,
    json_mode: bool,
) -> None:
    home = Path(env["GFLOW_CLI_HOME"])
    before = _snapshot(home)

    result = subprocess.run(
        [str(installed_gflow.gflow), *args, "--profile", "probe", *(["--json"] * json_mode)],
        cwd=home,
        env=env,
        capture_output=True,
        text=True,
        encoding="utf-8",
        timeout=120,
        check=False,
    )

    assert result.returncode == 2, result.stderr
    if json_mode:
        error = json.loads(result.stdout)["error"]
        assert error["type"] == "https://gflow-cli.dev/errors/bad-parameter"
        assert (error["charged"], error["next_action"]) == ("no", "fix_input")
        assert error["errors"] == [{"field": field, "rule": "forbidden_character", "limit": None}]
    else:
        assert f"{field} contains a control or invisible formatting character" in result.stderr
    assert MARKER not in result.stdout + result.stderr
    assert _snapshot(home) == before, "the refused command wrote to the gflow home"
