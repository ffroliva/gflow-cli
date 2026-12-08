"""Live E2E: ``image upscale --scale 2k`` goes over direct HTTP (``SPrCad``), CLI and MCP (#1592).

The spike ``scripts/dev/spike_direct_image_upscale.py`` measured the direct 2K upscale at 0
credits on two accounts. These tests upscale the profile's newest catalogued image through the
CLI and through ``gflow_upscale_image`` and assert:

* ``route == "direct"`` and the transport's ``direct.image_upscale`` event (no download menu);
* a 2K-class image (long side >= 2000 px) in a JPEG or PNG file;
* the launch visibility: headless under ``auto``, or headed after Flow refused the headless
  token and the run retried once headed (``mint.retried``), as one measured account does;
* a balance the run left unchanged.

4K is never sent (Ultra only; it may spend credits).

    GFLOW_CLI_E2E_PROFILE=<profile> uv run pytest -m e2e_image -o faulthandler_timeout=0 \\
        tests/e2e/test_direct_image_upscale_e2e.py -v
"""

from __future__ import annotations

import asyncio
import json
import subprocess
import sys
from pathlib import Path
from typing import TYPE_CHECKING, Any

import pytest
import structlog
from PIL import Image

from gflow_cli.config import get_settings, reset_settings
from gflow_cli.data.queries import list_images
from gflow_cli.mcp import tools as mcp_tools
from tests.e2e._visibility import OUTER_VISIBILITY

if TYPE_CHECKING:
    from tests.e2e._redacted_env import RedactedEnv

pytestmark = [pytest.mark.e2e, pytest.mark.e2e_image]

_2K_LONG_SIDE_FLOOR = 2000


def _newest_image(env: RedactedEnv, monkeypatch: pytest.MonkeyPatch) -> tuple[str, str]:
    """The profile's newest catalogued image with a project: ``(media_id, project_id)``."""
    profile = env["GFLOW_CLI_PROFILE"]
    monkeypatch.delenv("GFLOW_CLI_DB_PATH", raising=False)
    if home := env.get("GFLOW_CLI_HOME"):
        monkeypatch.setenv("GFLOW_CLI_HOME", home)
    else:
        monkeypatch.delenv("GFLOW_CLI_HOME", raising=False)
    reset_settings()
    rows = list_images(
        db_path=get_settings().resolved_db_path(), profile=profile, limit=20, offset=0
    )
    reset_settings()
    row = next((r for r in rows if r.project_id), None)
    if row is None or row.project_id is None:
        pytest.skip(f"no catalogued image for profile {profile!r} to upscale")
    return row.media_id, row.project_id


def _gflow(env: RedactedEnv, *args: str) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        [sys.executable, "-m", "gflow_cli", *args],
        capture_output=True,
        text=True,
        check=False,
        env=env
        | {
            "GFLOW_CLI_TRANSPORT": "direct_http",
            "GFLOW_CLI_BROWSER_VISIBILITY": OUTER_VISIBILITY,
            "GFLOW_CLI_LOG_LEVEL": "INFO",
        },
    )


def _balance(env: RedactedEnv) -> int:
    proc = _gflow(env, "credits", "user", "--json")
    assert proc.returncode == 0, f"gflow credits failed (exit {proc.returncode})"
    return int(json.loads(proc.stdout)["credits"])


def _check_image(path: Path) -> None:
    data = path.read_bytes()
    assert data[:3] == b"\xff\xd8\xff" or data[:8] == b"\x89PNG\r\n\x1a\n", f"{path.name}"
    with Image.open(path) as im:
        assert max(im.size) >= _2K_LONG_SIDE_FLOOR, f"not 2K: {im.size}"


def _check_visibility(result: dict[str, Any], *, retried: bool) -> None:
    """Headless under ``auto``; headed only after a refused headless token was retried.

    The tests force ``direct_http``, so the outer kill switch does not apply; an explicit
    setting wins.
    """
    if OUTER_VISIBILITY in ("headed", "headless"):
        expected = OUTER_VISIBILITY
    else:
        expected = "headed" if retried else "headless"
    assert result["visibility"] == expected, (result, retried)


def test_cli_image_upscale_2k_goes_direct(
    e2e_env: RedactedEnv, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    media_id, project_id = _newest_image(e2e_env, monkeypatch)
    before = _balance(e2e_env)
    proc = _gflow(
        e2e_env,
        *("image", "upscale", media_id, "--scale", "2k", "--json"),
        *("--project", project_id, "--out", str(tmp_path)),
    )
    assert proc.returncode == 0, f"exit {proc.returncode}: {proc.stdout[-800:]}"
    result = json.loads(proc.stdout)
    assert result["route"] == "direct", result
    assert "direct.image_upscale" in proc.stderr, "the upscale did not take the direct route"
    _check_visibility(result, retried="mint.retried" in proc.stderr)
    _check_image(Path(result["path"]))
    assert _balance(e2e_env) == before


def test_mcp_image_upscale_2k_goes_direct(
    e2e_env: RedactedEnv,
    e2e_profile_dir: Path,
    monkeypatch: pytest.MonkeyPatch,
    install_log_capture: structlog.testing.LogCapture,
) -> None:
    del e2e_profile_dir  # selects the real authenticated gflow home
    media_id, project_id = _newest_image(e2e_env, monkeypatch)
    before = _balance(e2e_env)
    for key in ("GFLOW_CLI_DB_PATH", "GFLOW_CLI_OUTPUT_DIR"):
        monkeypatch.setenv(key, e2e_env[key])
    monkeypatch.setenv("GFLOW_CLI_TRANSPORT", "direct_http")
    monkeypatch.setenv("GFLOW_CLI_BROWSER_VISIBILITY", OUTER_VISIBILITY)
    reset_settings()
    try:
        result = asyncio.run(
            mcp_tools.gflow_upscale_image(
                media_id=media_id,
                scale="2k",
                project=project_id,
                profile=e2e_env["GFLOW_CLI_PROFILE"],
            )
        )
    finally:
        reset_settings()
    assert result.get("status") == "ok", result
    events = [str(e["event"]) for e in install_log_capture.entries]
    assert result["route"] == "direct", result
    assert "direct.image_upscale" in events, events
    _check_visibility(result, retried="mint.retried" in events)
    _check_image(Path(result["path"]))
    assert _balance(e2e_env) == before
