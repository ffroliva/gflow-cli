"""A malformed user tool file stops the installed CLI with a configuration error (#1844).

The wheel is installed in a fresh venv and run as a subprocess against a per-test home that
holds a malformed ``tools/*.toml``. ``--tool storyboard:panels=4`` is checked while Click
parses the options, before any profile, project or browser is touched, so the command exits
11 with the configuration error instead of 2 with a usage error. No browser, no Flow account,
no credits, no network.
"""

from __future__ import annotations

import json
import os
import subprocess
from pathlib import Path

import pytest

from tests.e2e.conftest import InstalledGFlow

pytestmark = [pytest.mark.e2e, pytest.mark.e2e_config]


def _snapshot(home: Path) -> dict[str, bytes]:
    return {str(p.relative_to(home)): p.read_bytes() for p in home.rglob("*") if p.is_file()}


@pytest.fixture
def env(tmp_path: Path) -> dict[str, str]:
    home = tmp_path / "home"
    (home / "tools").mkdir(parents=True)
    (home / "tools" / "broken.toml").write_text("this is = not valid = toml", encoding="utf-8")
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
    return clean


@pytest.mark.parametrize("json_mode", [True, False], ids=["json", "text"])
def test_a_malformed_user_tool_file_exits_11(
    installed_gflow: InstalledGFlow, env: dict[str, str], json_mode: bool
) -> None:
    home = Path(env["GFLOW_CLI_HOME"])
    before = _snapshot(home)

    result = subprocess.run(
        [
            str(installed_gflow.gflow),
            "image",
            "t2i",
            "a tram at dusk",
            "--tool",
            "storyboard:panels=4",
            *(["--json"] * json_mode),
        ],
        cwd=home,
        env=env,
        capture_output=True,
        text=True,
        encoding="utf-8",
        timeout=120,
    )

    assert result.returncode == 11, (result.stdout, result.stderr)
    assert "Traceback" not in result.stderr
    if json_mode:
        payload = json.loads(result.stdout)
        assert payload["error"]["type"] == "https://gflow-cli.dev/errors/configuration"
        assert "broken" in payload["error"]["detail"]
        assert "broken.toml" in payload["error"]["remediation_hint"]
        assert "gflow docs tools" in payload["error"]["remediation_hint"]
        assert "gflow config list --show-origin" not in payload["error"]["remediation_hint"]
    else:
        assert "malformed TOML" in result.stderr
        assert "broken" in result.stderr
        assert "gflow docs tools" in result.stderr
        assert "gflow config list --show-origin" not in result.stderr
    assert _snapshot(home) == before  # no profile, catalog or browser state was written


def test_a_bad_tool_spec_is_refused_before_anything_is_written(
    installed_gflow: InstalledGFlow, env: dict[str, str]
) -> None:
    """#1846: an image-only style on a video command is a usage error found while parsing."""
    home = Path(env["GFLOW_CLI_HOME"])
    (home / "tools" / "broken.toml").unlink()
    before = _snapshot(home)

    result = subprocess.run(
        [
            str(installed_gflow.gflow),
            "video",
            "t2v",
            "a tram at dusk",
            "--tool",
            "creative-director:style=cinema",
        ],
        cwd=home,
        env=env,
        capture_output=True,
        text=True,
        encoding="utf-8",
        timeout=120,
    )

    assert result.returncode == 2, (result.stdout, result.stderr)
    assert "unknown video style 'cinema'" in result.stderr
    assert "Traceback" not in result.stderr
    assert _snapshot(home) == before


def test_an_unknown_tool_uses_usage_wording_without_configuration_prefix(
    installed_gflow: InstalledGFlow, env: dict[str, str]
) -> None:
    """#1850: `--tool nope` exits 2 with plain usage wording, not 'Configuration error:'."""
    home = Path(env["GFLOW_CLI_HOME"])
    (home / "tools" / "broken.toml").unlink()
    before = _snapshot(home)

    result = subprocess.run(
        [str(installed_gflow.gflow), "image", "t2i", "a tram at dusk", "--tool", "nosuch"],
        cwd=home,
        env=env,
        capture_output=True,
        text=True,
        encoding="utf-8",
        timeout=120,
    )

    assert result.returncode == 2, (result.stdout, result.stderr)
    assert "unknown tool 'nosuch'" in result.stderr
    assert "Configuration error:" not in result.stderr
    assert _snapshot(home) == before
