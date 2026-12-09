"""Live E2E: a twice-refused default video upscale falls back to the download menu (#1911).

``gflow video upscale <id>`` with no ``--scale`` tries 1080p over direct HTTP first. Here
the direct ``p0UkFb`` submit is answered in-process with the refusal frame Flow returned on
the account measured in #1573 (gRPC 7, ``PUBLIC_ERROR_UNUSUAL_ACTIVITY``), so nothing reaches
Flow and no altered token is sent; the reply classifier, the retry loop's relaunch and
second attempt, and the fallback all run unchanged. The real download menu then exports
720p or the 270p GIF (never 1080p again), in the page with its own token. The CLI and the
MCP tool are each run once, in-process, so the patch applies to both, at the outer
``GFLOW_CLI_BROWSER_VISIBILITY`` (default ``auto``).

Asserts: two direct ``p0UkFb`` attempts, a ``ui`` route, a 720p mp4 or a GIF, and an
unchanged credit balance. A clip that already holds a 1080p export sends no ``p0UkFb``
(nothing to refuse) and is passed over; the skip names every clip passed over, so a
catalog in which every recent clip holds one is visible rather than silent. 4K is never
requested (the default never picks it).

    GFLOW_CLI_E2E_PROFILE=<profile> uv run pytest -m e2e_auth -o faulthandler_timeout=0 \\
        tests/e2e/test_upscale_default_refused_fallback_e2e.py -v
"""

from __future__ import annotations

import asyncio
import json
from pathlib import Path
from typing import TYPE_CHECKING, Any

import httpx
import pytest
from click.testing import CliRunner

from gflow_cli.api.transports import migrated_composer as mc
from gflow_cli.api.transports.direct_http._gateway import SubmitAttempt
from gflow_cli.api.transports.migrated_video_upscale import mp4_track_dimensions
from gflow_cli.cli import main
from gflow_cli.config import reset_settings
from gflow_cli.mcp import tools as mcp_tools
from tests.e2e import test_direct_upscale_scales_e2e as scales
from tests.e2e._visibility import OUTER_VISIBILITY
from tests.e2e.test_direct_upscale_scales_e2e import _balance, _real_rows, _seed

if TYPE_CHECKING:
    from tests.e2e._redacted_env import RedactedEnv

pytestmark = [pytest.mark.e2e, pytest.mark.e2e_auth]

_OMNI = "AND model = 'omni_1_2_flash'"
#: Recent clips tried: a clip that already holds a 1080p export sends no p0UkFb.
_CANDIDATES = 20
_STATUS = [7, None, [["type.googleapis.com/google.rpc.ErrorInfo", [mc.UNUSUAL_ACTIVITY_REASON]]]]
_REFUSAL = ")]}'\n\n1234\n" + json.dumps(
    [["wrb.fr", "p0UkFb", None, None, None, _STATUS, "generic"]]
)


@pytest.fixture
def refused_env(
    e2e_env: RedactedEnv, e2e_profile_dir: Path, monkeypatch: pytest.MonkeyPatch
) -> dict[str, Any]:
    """The real home and profile, the test's own catalog, and a refused direct p0UkFb."""
    del e2e_profile_dir  # selects the real authenticated gflow home
    world: dict[str, Any] = {"env": e2e_env, "submits": 0}
    real_open = SubmitAttempt._open  # pyright: ignore[reportPrivateUsage]

    async def refused_open(
        self: SubmitAttempt, client: httpx.AsyncClient, request: httpx.Request
    ) -> httpx.Response:
        if request.url.params.get("rpcids") != "p0UkFb":
            return await real_open(self, client, request)
        world["submits"] += 1
        self.sent = True  # as a real send would mark it; the refusal is classified not billed
        return httpx.Response(200, text=_REFUSAL, request=request)

    monkeypatch.setattr(scales, "_TRIES", _CANDIDATES)
    world["rows"] = _real_rows(e2e_env, monkeypatch, _OMNI)
    world["before"] = _balance(e2e_env)
    for key in ("GFLOW_CLI_DB_PATH", "GFLOW_CLI_OUTPUT_DIR"):
        monkeypatch.setenv(key, e2e_env[key])
    monkeypatch.setenv("GFLOW_CLI_TRANSPORT", "direct_http")
    monkeypatch.setenv("GFLOW_CLI_LOG_LEVEL", "INFO")
    monkeypatch.setenv("GFLOW_CLI_BROWSER_VISIBILITY", OUTER_VISIBILITY)
    monkeypatch.delenv("GFLOW_CLI_MAX_CREDITS", raising=False)
    monkeypatch.setattr(SubmitAttempt, "_open", refused_open)
    reset_settings()
    return world


def _check_output(path: Path, scale: str) -> None:
    data = path.read_bytes()
    if scale == "270p":
        assert data[:4] == b"GIF8", f"{path.name} is not a GIF"
        return
    dims = mp4_track_dimensions(data)
    assert dims is not None and min(dims) == 720, f"{path.name} is {dims}"


def _finish(world: dict[str, Any], passed: list[str]) -> None:
    if not world.get("done"):
        pytest.skip(f"no candidate sent p0UkFb (each holds a 1080p export): {passed}")
    reset_settings()
    assert _balance(world["env"]) == world["before"]  # nothing was billed


def _check_result(world: dict[str, Any], result: dict[str, Any]) -> None:
    assert world["submits"] == 2, world["submits"]
    assert result["route"] == "ui", result
    assert result["scale"] in ("720p", "270p"), result  # never 1080p again
    _check_output(Path(result["path"]), result["scale"])
    world["done"] = True


def test_cli_default_upscale_refused_twice_falls_back_to_the_menu(
    refused_env: dict[str, Any], tmp_path: Path
) -> None:
    world, passed = refused_env, []
    env = world["env"]
    for row in world["rows"]:
        media_id, project_id = row[0], row[1]
        _seed(env, row)
        world["submits"] = 0
        result = CliRunner().invoke(
            main,
            [
                *("video", "upscale", media_id, "--json", "--profile", env["GFLOW_CLI_PROFILE"]),
                *("--project", project_id, "--out", str(tmp_path / media_id)),
            ],
        )
        if world["submits"] == 0:
            passed.append(f"{media_id}: no p0UkFb sent (exit {result.exit_code})")
            continue
        assert result.exit_code == 0, result.output
        _check_result(world, json.loads(result.stdout))
        break
    _finish(world, passed)


def test_mcp_default_upscale_refused_twice_falls_back_to_the_menu(
    refused_env: dict[str, Any],
) -> None:
    world, passed = refused_env, []
    env = world["env"]
    for row in world["rows"]:
        _seed(env, row)
        world["submits"] = 0
        result = asyncio.run(
            mcp_tools.gflow_upscale_video(
                media_id=row[0],
                project=row[1],
                profile=env["GFLOW_CLI_PROFILE"],
                browser_visibility=OUTER_VISIBILITY,
            )
        )
        if world["submits"] == 0:
            passed.append(f"{row[0]}: no p0UkFb sent ({result.get('status')})")
            continue
        assert result.get("status") in ("completed", "ok"), result
        _check_result(world, result)
        break
    _finish(world, passed)
